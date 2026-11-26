// Deterministic responsive and action-path checks for the mechanic interface.
// Usage: node tools/mobile-ui-smoke.cjs baseline|after
const fs = require("node:fs");
const path = require("node:path");
const {spawn, execFileSync} = require("node:child_process");
const assert = require("node:assert/strict");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const REPO = path.resolve(__dirname, "..");
const OUTPUT = path.resolve(process.env.UI_OUTPUT || path.join(REPO, "var", "mobile-ui"));
const PYTHON = process.env.PYTHON || "python";
const MATERIALS = process.env.MATERIALS_DIR || path.join(REPO, "materials");
const MOCK = process.env.MOCK_DIR || path.join(MATERIALS, "verified-mocks", "neurodvs_hackathon_mock_2026-11-16");
const PORT = process.env.UI_PORT || "28760";
const APP_URL = `http://127.0.0.1:${PORT}`;
const BROWSER = process.env.BROWSER_EXECUTABLE;
const PLATE_FIXTURE = process.env.UI_PLATE_FIXTURE || path.join(OUTPUT,"plate-fixture.png");
fs.mkdirSync(OUTPUT,{recursive:true});

const wait = ms => new Promise(resolve=>setTimeout(resolve,ms));
async function waitHealthy(url) {
  for(let i=0;i<80;i++) {
    try {const r=await fetch(url+"/health",{signal:AbortSignal.timeout(800)});if(r.ok)return;}
    catch {}
    await wait(500);
  }
  throw new Error("UI target did not become healthy: "+url);
}
function launchApp() {
  const state=path.join(OUTPUT,"state-"+Date.now());fs.mkdirSync(state,{recursive:true});
  const env={...process.env,TEMP:OUTPUT,TMP:OUTPUT,MATERIALS_DIR:MATERIALS,MOCK_DIR:MOCK,
    STATE_DIR:state,MOCK_ML_URL:process.env.MOCK_ML_URL || "http://127.0.0.1:8001",
    MOCK_TOIR_URL:process.env.MOCK_TOIR_URL || "http://127.0.0.1:8002"};
  const log=path.join(OUTPUT,"local-app.log");
  const child=spawn(PYTHON,["-m","uvicorn","mechanic.app:app","--host","127.0.0.1","--port",PORT],
    {cwd:REPO,env,windowsHide:true,stdio:["ignore",fs.openSync(log,"a"),fs.openSync(log,"a")]});
  return {child,state};
}
async function open(browser,url,width,height) {
  const context=await browser.newContext({viewport:{width,height},locale:"ru-RU",reducedMotion:"reduce"});
  const page=await context.newPage();
  const consoleErrors=[];page.on("pageerror",error=>consoleErrors.push(error.message));
  await page.goto(url,{waitUntil:"domcontentloaded"});
  await page.getByLabel("Акустическая проверка").waitFor({state:"visible",timeout:15000});
  await page.waitForFunction(()=>!document.querySelector("#diagnose").disabled);
  return {context,page,consoleErrors};
}
async function diagnose(page) {
  const action=page.getByRole("button",{name:"Получить диагностику"});
  await action.waitFor({state:"visible"});
  await page.waitForFunction(()=>!document.querySelector("#diagnose").disabled);
  await action.click();
  await page.locator("#verdict .status").waitFor({state:"visible",timeout:15000});
}
async function geometry(page) {
  return page.evaluate(()=>{
    const rect=selector=>{const element=document.querySelector(selector);if(!element)return null;const r=element.getBoundingClientRect();return {x:Math.round(r.x),y:Math.round(r.y),width:Math.round(r.width),height:Math.round(r.height),visible:r.width>0&&r.height>0};};
    const counts=Object.fromEntries([".selection",".result",".decision-summary",".chat",".history","#sourceStage","#sourceImg"].map(s=>[s,rect(s)]));
    const recommendation=rect(".decision-summary .quickfact:first-child");
    const diagnoseButton=rect("#diagnose");
    return {viewport:{width:innerWidth,height:innerHeight},document:{width:document.documentElement.scrollWidth,height:document.documentElement.scrollHeight},horizontalOverflow:document.documentElement.scrollWidth>innerWidth,regions:counts,primaryNextStepVisible:Boolean(recommendation&&recommendation.y>=0&&recommendation.y+recommendation.height<=innerHeight),diagnoseButtonVisible:Boolean(diagnoseButton&&diagnoseButton.y>=0&&diagnoseButton.y+diagnoseButton.height<=innerHeight)};
  });
}
async function assertNoOverflow(page) {
  const result=await geometry(page);
  assert.equal(result.horizontalOverflow,false,"Horizontal overflow at viewport "+JSON.stringify(result.viewport));
  return result;
}
async function snapshot(page,name,fullPage=false) {
  const target=path.join(OUTPUT,name);
  await page.screenshot({path:target,fullPage,animations:"disabled"});
  return target;
}
async function baseline(browser) {
  const result={mode:"baseline",url:process.env.UI_BASE_URL||"http://127.0.0.1:8750",screenshots:{},measurements:{}};
  for(const [label,width,height] of [["mobile",360,800],["desktop",1440,960]]) {
    const {context,page,consoleErrors}=await open(browser,result.url,width,height);
    await diagnose(page);
    result.measurements[label]=await assertNoOverflow(page);
    result.screenshots[label]=await snapshot(page,"before-"+label+"-diagnosis.png");
    result.screenshots[label+"Full"]=await snapshot(page,"before-"+label+"-full.png",true);
    result["consoleErrors_"+label]=consoleErrors;
    await context.close();
  }
  return result;
}
async function after(browser) {
  const result={mode:"after",url:APP_URL,screenshots:{},measurements:{},checks:{}};
  let opened=await open(browser,APP_URL,360,800);
  let {context,page,consoleErrors}=opened;
  try {
    assert.equal(await page.locator("#vehicle option").count(),50,"All 50 vehicles should be available");
    const searchWidth=await page.locator("#vehicleSearch").evaluate(e=>e.getBoundingClientRect().width);
    assert.ok(searchWidth>=300,"Phone vehicle search should fill the picker column");
    result.measurements.mobileSearchWidth=searchWidth;
    await page.locator("#vehicleSearch").fill("C991PH47");
    assert.match(await page.locator("#vehicleCount").innerText(),/1 из 50/);
    assert.equal(await page.locator("#vehicle option").count(),2,"Current selection remains available alongside one search match");
    await page.locator("#vehicleSearch").fill("");
    result.checks.search="50 vehicle options, one precise match, responsive native picker";

    // This synthetic number fixture exercises the actual local OCR path, with no
    // submitted customer image and no LLM call.
    if (!process.env.UI_PLATE_FIXTURE && !fs.existsSync(PLATE_FIXTURE)) {
      const generate = "from pathlib import Path; from runpy import run_path; import sys; " +
        "plate_image = run_path('tests/test_plate.py')['plate_image']; " +
        "Path(sys.argv[1]).write_bytes(plate_image('C991 PH47'))";
      execFileSync(PYTHON, ["-c", generate, PLATE_FIXTURE], {cwd:REPO, windowsHide:true});
    }
    await page.getByText("Выбрать машину по фото номера (необязательно)",{exact:true}).click();
    await page.locator("#platePhoto").setInputFiles(PLATE_FIXTURE);
    await page.getByRole("button",{name:"Распознать номер"}).click();
    await page.getByText("C991PH47",{exact:true}).last().waitFor();
    assert.equal(await page.getByRole("button",{name:"Подтвердить машину"}).isDisabled(),true);
    await page.locator('input[name="plate-choice"][value="C991PH47"]').check();
    await page.getByRole("button",{name:"Подтвердить машину"}).click();
    await page.getByText("Подтверждена машина C991PH47",{exact:false}).waitFor();
    assert.equal(await page.locator("#vehicle").inputValue(),"C991PH47");
    assert.equal(await page.locator("#plateLookup").evaluate(e=>e.open),false,"Photo control collapses after confirming the match");
    result.checks.photo="Synthetic plate image was read by actual local OCR; exact candidate required explicit confirmation";

    // Return to the release's main scenario without submitting any more images.
    await page.locator("#vehicleSearch").fill("M333YK47");
    await page.locator("#vehicle").selectOption("M333YK47");
    await page.locator("#session").selectOption("S-0005");
    assert.equal(await page.locator("#plateState").innerText(),"","Manual vehicle changes clear the old OCR result");
    await diagnose(page);
    assert.match(await page.locator("#verdict").innerText(),/Что проверить|Проверить первым|Подтвержденные детали/);
    result.measurements.mobileDiagnosis=await assertNoOverflow(page);
    assert.equal(result.measurements.mobileDiagnosis.primaryNextStepVisible,true,"Mechanic's first recommended action stays in the initial post-diagnosis viewport");
    result.screenshots.mobileDiagnosis=await snapshot(page,"after-mobile-diagnosis.png");
    result.screenshots.mobileDiagnosisFull=await snapshot(page,"after-mobile-diagnosis-full.png",true);

    const sourceButton=page.getByRole("button",{name:/Номинал двигателя:.*стр\. 8$/});
    await sourceButton.focus();await page.keyboard.press("Enter");
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    const initialWidth=await page.locator("#sourceImg").evaluate(e=>({rect:e.getBoundingClientRect().width,inline:e.style.width,computed:getComputedStyle(e).width,natural:e.naturalWidth}));
    await page.getByRole("button",{name:"Увеличить страницу"}).focus();await page.keyboard.press("Enter");
    await page.waitForFunction(()=>document.querySelector("#sourceStage").scrollWidth>document.querySelector("#sourceStage").clientWidth, null, {timeout:3000});
    const zoomed=await page.locator("#sourceImg").evaluate(e=>({width:e.getBoundingClientRect().width,inline:e.style.width,computed:getComputedStyle(e).width,natural:e.naturalWidth,stage:document.querySelector("#sourceStage").getBoundingClientRect().width,scroll:document.querySelector("#sourceStage").scrollWidth,label:document.querySelector("#zoomLabel").textContent}));
    console.log("Zoom geometry",JSON.stringify({initialWidth,zoomed}));
    assert.ok(zoomed.width>initialWidth.rect&&zoomed.scroll>zoomed.stage,"Zoom should expose a scrollable larger page");
    result.measurements.zoom={initialWidth,zoomed};
    result.screenshots.mobileSourceZoom=await snapshot(page,"after-mobile-page-zoom.png");
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#source").evaluate(e=>e.open),false,"Escape closes the page viewer");
    result.checks.source="physical page 8 opens; zoom control increases width and enables overflow; Escape closes dialog";

    await page.getByRole("button",{name:"Подготовить заявку"}).focus();await page.keyboard.press("Enter");
    await page.getByRole("button",{name:"Подтвердить и отправить"}).waitFor();
    result.screenshots.mobileDraft=await snapshot(page,"after-mobile-draft.png");
    if(process.env.UI_SKIP_CONFIRM==="1") {
      result.checks.ticket="Reused prior end-to-end confirmation (TKT-0010) in after-mobile-receipt.png; this regression run sent no second ticket";
    } else {
      await page.getByRole("button",{name:"Подтвердить и отправить"}).focus();await page.keyboard.press("Enter");
      await page.getByText(/Заявка принята · TKT-/).waitFor({timeout:15000});
      result.screenshots.mobileReceipt=await snapshot(page,"after-mobile-receipt.png");
      assert.match(await page.locator("#draft").innerText(),/TKT-/);
      await page.getByText("История машины",{exact:true}).click();
      await page.getByText(/S-0005 · TKT-/).waitFor();
      result.checks.ticket="One explicit confirmation displayed a real mock ticket ID and history receipt";
    }

    await page.getByLabel("Вопрос по руководству").fill("Можно ли своим ходом перегнать машину на базу?");
    await page.getByRole("button",{name:"Задать вопрос"}).click();
    await page.getByText(/Согласуйте решение со специалистом ОТК/).waitFor();
    result.checks.travel="guard response and handoff visible";

    await page.locator("#vehicleSearch").fill("P456AT178");
    await page.locator("#vehicle").selectOption("P456AT178");
    await page.locator("#session").selectOption("S-0003");
    await diagnose(page);
    assert.match(await page.locator("#verdict").innerText(),/Повторите акустический замер/);
    assert.equal(await page.locator("#verdict .headline").count(),0,"Failed-recording action should not repeat the status badge");
    assert.equal(await page.locator("#verdict .action").count(),1,"Failed-recording next step appears once");
    assert.equal(await page.getByRole("button",{name:"Подготовить заявку"}).count(),0);
    result.checks.failedRecording="check_failed recommends another measurement; no draft button";

    await page.locator("#session").selectOption("S-0001");
    await diagnose(page);
    assert.match(await page.locator("#verdict").innerText(),/Отклонений не обнаружено/);
    assert.equal(await page.locator("#verdict .headline").count(),0,"Normal next step should not repeat the status badge");
    assert.equal(await page.locator("#verdict .action").count(),1,"Normal next step appears once");
    assert.equal(await page.getByRole("button",{name:"Подготовить заявку"}).count(),0);
    result.checks.normal="normal has a distinct result and no draft button";

    await page.locator("#vehicleSearch").fill("C991PH47");
    await page.locator("#vehicle").selectOption("C991PH47");
    await page.locator("#session").selectOption("S-0148");
    await diagnose(page);
    const warningText=await page.locator("#verdict").innerText();
    assert.match(warningText,/помех|56%/i);
    assert.match(warningText,/Подтвержденные детали/);
    result.checks.warning="S-0148 stays distinct and shows warning/confidence with confirmed inspected parts only";
    result.screenshots.mobileWarning=await snapshot(page,"after-mobile-warning.png");

    await page.locator("#vehicleSearch").fill("");
    await page.getByRole("button",{name:"Главный механик"}).click();
    await page.locator("#fleetSearch").fill("P227BB78");
    await page.locator("#fleetlist .fleetrow").first().waitFor({state:"visible"});
    assert.equal(await page.locator("#fleetlist .fleetrow").count(),1);
    result.screenshots.mobileFleet=await snapshot(page,"after-mobile-fleet-search.png");
    result.measurements.mobileFleet=await assertNoOverflow(page);
    result.checks.fleet="Search quickly narrows the 50-vehicle management list to one pair";
    result.consoleErrors_mobile=consoleErrors;
  } finally {await context.close();}

  opened=await open(browser,APP_URL,1440,960);({context,page,consoleErrors}=opened);
  try {
    await diagnose(page);
    result.measurements.desktopDiagnosis=await assertNoOverflow(page);
    result.screenshots.desktopDiagnosis=await snapshot(page,"after-desktop-diagnosis.png");
    result.screenshots.desktopDiagnosisFull=await snapshot(page,"after-desktop-diagnosis-full.png",true);
    await page.getByRole("button",{name:/Основание:.*стр\. 53$/}).click();
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    result.screenshots.desktopSource=await snapshot(page,"after-desktop-source.png");
    result.measurements.desktopSource=await geometry(page);
    await page.keyboard.press("Escape");
    result.consoleErrors_desktop=consoleErrors;
  } finally {await context.close();}
  return result;
}

async function main() {
  const mode=process.argv[2];
  assert.ok(["baseline","after"].includes(mode),"Usage: node tools/mobile-ui-smoke.cjs baseline|after");
  let server=null,browser=null;
  try {
    let url;
    if(mode==="baseline") url=process.env.UI_BASE_URL||"http://127.0.0.1:8750";
    else {server=launchApp();url=APP_URL;}
    await waitHealthy(url);
    browser=await chromium.launch({executablePath:BROWSER,headless:true});
    const result=mode==="baseline"?await baseline(browser):await after(browser);
    const report=path.join(OUTPUT,mode+"-geometry.json");
    fs.writeFileSync(report,JSON.stringify(result,null,2)+"\n","utf8");
    console.log(JSON.stringify({mode,report,screenshots:result.screenshots,measurements:result.measurements,checks:result.checks},null,2));
  } finally {
    if(browser) await browser.close();
    if(server?.child?.pid) {
      server.child.kill();
      await wait(500);
    }
  }
}
main().catch(error=>{console.error(error.stack||error);process.exitCode=1;});
