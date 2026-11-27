// Deterministic responsive and action-path checks for the mechanic interface.
// Usage: node tools/mobile-ui-smoke.cjs baseline|after
const fs = require("node:fs");
const path = require("node:path");
const {spawn, execFileSync} = require("node:child_process");
const assert = require("node:assert/strict");
const net = require("node:net");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const REPO = path.resolve(__dirname, "..");
const OUTPUT = path.resolve(process.env.UI_OUTPUT || path.join(REPO, "var", "mobile-ui"));
const PYTHON = process.env.PYTHON || "python";
const MATERIALS = process.env.MATERIALS_DIR || path.join(REPO, "materials");
const MOCK = process.env.MOCK_DIR || path.join(MATERIALS, "verified-mocks", "neurodvs_hackathon_mock_2026-11-16");
const PORT = Number(process.env.UI_PORT || "28760");
assert.ok(Number.isInteger(PORT)&&PORT>0&&PORT<=65535,"UI_PORT must be a valid TCP port");
const APP_URL = `http://127.0.0.1:${PORT}`;
const BROWSER = process.env.BROWSER_EXECUTABLE;
const PLATE_FIXTURE = process.env.UI_PLATE_FIXTURE || path.join(OUTPUT,"plate-fixture.png");
fs.mkdirSync(OUTPUT,{recursive:true});

const wait = ms => new Promise(resolve=>setTimeout(resolve,ms));
function assertLoopbackUrl(value,label) {
  const parsed=new URL(value);
  const host=parsed.hostname.replace(/^\[|\]$/g,"").toLowerCase();
  assert.ok(["127.0.0.1","localhost","::1"].includes(host),`${label} must use a loopback URL; got ${parsed.origin}`);
  return parsed.href.replace(/\/+$/g,"");
}
function assertPortAvailable(port) {
  return new Promise((resolve,reject)=>{
    const probe=net.createServer();
    probe.once("error",error=>reject(new Error(`UI_PORT ${port} is already in use: ${error.message}`)));
    probe.listen({host:"127.0.0.1",port,exclusive:true},()=>probe.close(error=>error?reject(error):resolve()));
  });
}
async function waitHealthy(url) {
  for(let i=0;i<80;i++) {
    try {const r=await fetch(url+"/health",{signal:AbortSignal.timeout(800)});if(r.ok)return;}
    catch {}
    await wait(500);
  }
  throw new Error("UI target did not become healthy: "+url);
}
function launchApp() {
  const mlUrl=assertLoopbackUrl(process.env.MOCK_ML_URL || "http://127.0.0.1:8001","MOCK_ML_URL");
  const toirUrl=assertLoopbackUrl(process.env.MOCK_TOIR_URL || "http://127.0.0.1:8002","MOCK_TOIR_URL");
  const modelUrl=assertLoopbackUrl(process.env.MODEL_BASE_URL || "http://127.0.0.1:11434/v1","MODEL_BASE_URL");
  const state=path.join(OUTPUT,`state-${process.pid}-${Date.now()}`);fs.mkdirSync(state,{recursive:true});
  const env={...process.env,TEMP:OUTPUT,TMP:OUTPUT,MATERIALS_DIR:MATERIALS,MOCK_DIR:MOCK,
    STATE_DIR:state,MOCK_ML_URL:mlUrl,MOCK_TOIR_URL:toirUrl,MODEL_BASE_URL:modelUrl};
  delete env.MODEL_API_KEY;
  const log=path.join(OUTPUT,`local-app-${PORT}.log`);
  const child=spawn(PYTHON,["-m","uvicorn","mechanic.app:app","--host","127.0.0.1","--port",String(PORT)],
    {cwd:REPO,env,windowsHide:true,stdio:["ignore",fs.openSync(log,"a"),fs.openSync(log,"a")]});
  return {child,state};
}
async function stopApp(child) {
  if(!child||child.exitCode!==null)return;
  const exited=new Promise(resolve=>child.once("exit",resolve));
  child.kill();
  await Promise.race([exited,wait(3000)]);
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
async function openVehiclePicker(page,photo=false) {
  await page.locator(photo?"#findPhoto":"#findVehicle").click();
  await page.locator("#vehiclePicker").waitFor({state:"visible"});
  if(photo) await page.locator("#plateLookup").waitFor({state:"visible"});
}
async function selectPair(page,vehicleId,sessionId) {
  await page.locator("#vehicle").selectOption(vehicleId);
  await page.locator("#session").selectOption(sessionId);
  await page.waitForFunction(()=>!document.querySelector("#diagnose").disabled);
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
  const result={mode:"baseline",url:assertLoopbackUrl(process.env.UI_BASE_URL||"http://127.0.0.1:8750","UI_BASE_URL"),screenshots:{},measurements:{}};
  for(const [label,width,height] of [["mobile",360,800],["desktop",1440,960]]) {
    const {context,page,consoleErrors}=await open(browser,result.url,width,height);
    await diagnose(page);
    assert.deepEqual(consoleErrors,[],`${label} page errors`);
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
    await openVehiclePicker(page);
    assert.equal(await page.locator("#vehicle option").count(),50,"All 50 vehicles should be available");
    assert.match(await page.locator("#vehicleCount").innerText(),/50/);
    const searchWidth=await page.locator("#vehicleSearch").evaluate(e=>e.getBoundingClientRect().width);
    assert.ok(searchWidth>=300,"Phone vehicle search should fill the picker column");
    result.measurements.mobileSearchWidth=searchWidth;
    await page.locator("#vehicleSearch").fill("C991PH47");
    assert.match(await page.locator("#vehicleCount").innerText(),/Найдено машин: 1/);
    assert.equal(await page.locator("#vehicleHits .vehicle-hit").count(),1,"A precise search should show one selectable match");
    assert.equal(await page.locator("#vehicle").inputValue(),"M333YK47","Searching does not change the current vehicle");
    await page.locator("#vehicleHits .vehicle-hit").click();
    await page.locator("#vehiclePicker").waitFor({state:"hidden"});
    await page.waitForFunction(()=>!document.querySelector("#diagnose").disabled);
    assert.equal(await page.locator("#vehicle").inputValue(),"C991PH47");
    result.checks.search="50 vehicles available; precise search selects its single matching vehicle";

    // This synthetic number fixture exercises the actual local OCR path, with no
    // submitted customer image and no LLM call.
    if (!process.env.UI_PLATE_FIXTURE && !fs.existsSync(PLATE_FIXTURE)) {
      const generate = "from pathlib import Path; from runpy import run_path; import sys; " +
        "plate_image = run_path('tests/test_plate.py')['plate_image']; " +
        "Path(sys.argv[1]).write_bytes(plate_image('C991 PH47'))";
      execFileSync(PYTHON, ["-c", generate, PLATE_FIXTURE], {cwd:REPO, windowsHide:true});
    }
    await openVehiclePicker(page,true);
    await page.locator("#platePhoto").setInputFiles(PLATE_FIXTURE);
    await page.getByRole("button",{name:"Распознать номер"}).click();
    const plateCandidate=page.locator('#plateCandidates input[name="plate-choice"][value="C991PH47"]');
    await plateCandidate.waitFor({state:"visible"});
    assert.equal(await page.getByRole("button",{name:"Подтвердить машину"}).isDisabled(),true);
    await plateCandidate.check();
    await page.getByRole("button",{name:"Подтвердить машину"}).click();
    await page.locator("#vehiclePicker").waitFor({state:"hidden"});
    await page.waitForFunction(()=>!document.querySelector("#diagnose").disabled);
    assert.equal(await page.locator("#vehicle").inputValue(),"C991PH47");
    result.checks.photo="Synthetic plate image was read by local OCR; the exact candidate required explicit confirmation";

    await selectPair(page,"M333YK47","S-0005");
    assert.equal(await page.locator("#plateState").innerText(),"","Manual vehicle changes clear the old OCR result");
    await diagnose(page);
    const mainVerdict=page.locator("#verdict");
    assert.ok(await mainVerdict.locator(".status").evaluate(e=>e.classList.contains("anomaly")),"The S-0005 result should be an anomaly");
    assert.match(await mainVerdict.locator(".headline").innerText(),/ранний впрыск/i);
    const chatDiagnosis=page.locator("#conversation .turn").filter({hasText:"M333YK47 · S-0005"});
    await chatDiagnosis.waitFor({state:"visible"});
    assert.equal(await chatDiagnosis.count(),1,"The diagnosis should be logged once in the mechanic chat");
    result.measurements.mobileDiagnosis=await assertNoOverflow(page);
    assert.equal(result.measurements.mobileDiagnosis.primaryNextStepVisible,true,"Mechanic's first recommended action stays in the initial post-diagnosis viewport");
    result.screenshots.mobileDiagnosis=await snapshot(page,"after-mobile-diagnosis.png");
    result.screenshots.mobileDiagnosisFull=await snapshot(page,"after-mobile-diagnosis-full.png",true);

    const sourceButton=mainVerdict.getByRole("button",{name:/Номинал двигателя:.*стр\. 8$/});
    await sourceButton.focus();await page.keyboard.press("Enter");
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    const initialWidth=await page.locator("#sourceImg").evaluate(e=>({rect:e.getBoundingClientRect().width,inline:e.style.width,computed:getComputedStyle(e).width,natural:e.naturalWidth}));
    await page.getByRole("button",{name:"Увеличить страницу"}).click();
    await page.waitForFunction(()=>document.querySelector("#sourceStage").scrollWidth>document.querySelector("#sourceStage").clientWidth, null, {timeout:3000});
    const zoomed=await page.locator("#sourceImg").evaluate(e=>({width:e.getBoundingClientRect().width,inline:e.style.width,computed:getComputedStyle(e).width,natural:e.naturalWidth,stage:document.querySelector("#sourceStage").getBoundingClientRect().width,scroll:document.querySelector("#sourceStage").scrollWidth,label:document.querySelector("#zoomLabel").textContent}));
    assert.ok(zoomed.width>initialWidth.rect&&zoomed.scroll>zoomed.stage,"Zoom should expose a scrollable larger page");
    assert.equal(zoomed.label,"125%","One zoom step should increase the page to 125 percent");
    result.measurements.zoom={initialWidth,zoomed};
    result.screenshots.mobileSourceZoom=await snapshot(page,"after-mobile-page-zoom.png");
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#source").evaluate(e=>e.open),false,"Escape closes the page viewer");
    result.checks.source="physical page 8 opens; zoom control increases width and enables overflow; Escape closes dialog";

    assert.equal(await mainVerdict.getByRole("button",{name:"Подготовить заявку"}).count(),0);
    await mainVerdict.getByLabel("Метки не совпали",{exact:true}).check();
    await mainVerdict.getByRole("button",{name:"Сохранить результат осмотра"}).click();
    await mainVerdict.getByRole("button",{name:"Подготовить заявку"}).click();
    const draft=page.locator("#draft");
    const confirm=draft.getByRole("button",{name:"Подтвердить и отправить"});
    await confirm.waitFor();
    result.screenshots.mobileDraft=await snapshot(page,"after-mobile-draft.png");
    const confirmRequest=page.waitForResponse(r=>r.url().endsWith("/api/confirm")&&r.request().method()==="POST");
    await confirm.click();
    const confirmResponse=await confirmRequest;
    assert.equal(confirmResponse.ok(),true,"The explicit confirmation should be accepted by the local TOiR mock");
    const receipt=await confirmResponse.json();
    assert.match(receipt.ticket_id,/^TKT-/);
    await draft.getByText(new RegExp(`Заявка принята · ${receipt.ticket_id}`),{exact:true}).waitFor({timeout:15000});
    result.screenshots.mobileReceipt=await snapshot(page,"after-mobile-receipt.png");
    await page.locator("#historyShortcut").click();
    await page.locator(".history").getByText(new RegExp(`S-0005 · ${receipt.ticket_id}`),{exact:true}).waitFor();
    result.checks.ticket=`One explicit confirmation returned ${receipt.ticket_id}, and its receipt appears in vehicle history`;

    await page.getByLabel("Вопрос по руководству").fill("Можно ли своим ходом перегнать машину на базу?");
    await page.getByRole("button",{name:"Задать вопрос"}).click();
    await page.getByText(/Согласуйте решение со специалистом ОТК/).waitFor();
    result.checks.travel="guard response and handoff visible";

    await selectPair(page,"P456AT178","S-0003");
    await diagnose(page);
    const failedVerdict=page.locator("#verdict");
    assert.ok(await failedVerdict.locator(".status").evaluate(e=>e.classList.contains("failed")));
    assert.match(await failedVerdict.locator(".decision-summary .action").innerText(),/Повторите акустический замер/);
    assert.equal(await failedVerdict.getByRole("button",{name:"Подготовить заявку"}).count(),0);
    result.checks.failedRecording="check_failed recommends another measurement; no draft button";
    result.screenshots.mobileFailed=await snapshot(page,"after-mobile-failed-recording.png");

    await selectPair(page,"P456AT178","S-0001");
    await diagnose(page);
    const normalVerdict=page.locator("#verdict");
    assert.ok(await normalVerdict.locator(".status").evaluate(e=>e.classList.contains("normal")));
    assert.match(await normalVerdict.innerText(),/Отклонений не обнаружено/);
    assert.equal(await normalVerdict.getByRole("button",{name:"Подготовить заявку"}).count(),0);
    result.checks.normal="normal has a distinct result and no draft button";
    result.screenshots.mobileNormal=await snapshot(page,"after-mobile-normal.png");

    await selectPair(page,"C991PH47","S-0148");
    await diagnose(page);
    const warningVerdict=page.locator("#verdict");
    assert.ok(await warningVerdict.locator(".status").evaluate(e=>e.classList.contains("anomaly")));
    const warningText=await warningVerdict.innerText();
    assert.match(warningText,/помех|56%/i);
    assert.match(warningText,/Подтвержденные детали/);
    result.checks.warning="S-0148 stays distinct and shows warning/confidence with confirmed inspected parts only";
    result.screenshots.mobileWarning=await snapshot(page,"after-mobile-warning.png");

    await selectPair(page,"B418HK98","S-0009");
    await diagnose(page);
    const sourceConflict=page.locator('#verdict section[aria-label="Расхождение в руководствах"]');
    await sourceConflict.waitFor({state:"visible"});
    assert.match(await sourceConflict.innerText(),/менее/i);
    assert.equal(await sourceConflict.getByRole("button").count(),3,"The conflicting guidance should expose all three cited pages");
    result.checks.sourceConflict="S-0009 surfaces its guidance conflict with three source links";
    result.screenshots.mobileSourceConflict=await snapshot(page,"after-mobile-source-conflict.png");

    await selectPair(page,"Y652CK98","S-0132");
    await diagnose(page);
    const guardVerdict=page.locator("#verdict");
    assert.ok(await guardVerdict.locator(".status").evaluate(e=>e.classList.contains("guard")));
    assert.match(await guardVerdict.innerText(),/ошибк|расхождени|несовместим/i);
    assert.match(await guardVerdict.innerText(),/повтор/i);
    assert.equal(await guardVerdict.getByRole("button",{name:"Подготовить заявку"}).count(),0);
    result.checks.classificationConflict="The untrusted class result requests another measurement and blocks a draft";
    result.screenshots.mobileClassificationConflict=await snapshot(page,"after-mobile-classification-conflict.png");

    await page.getByRole("button",{name:"Главный механик"}).click();
    await page.locator("#fleetSearch").fill("P227BB78");
    await page.locator("#fleetlist .fleetrow").first().waitFor({state:"visible"});
    assert.equal(await page.locator("#fleetlist .fleetrow").count(),1);
    result.screenshots.mobileFleet=await snapshot(page,"after-mobile-fleet-search.png");
    result.measurements.mobileFleet=await assertNoOverflow(page);
    result.checks.fleet="Fleet search narrows the 50-vehicle management list to one vehicle";
    assert.deepEqual(consoleErrors,[],"Mobile page errors");
    result.consoleErrors_mobile=consoleErrors;
  } finally {await context.close();}

  opened=await open(browser,APP_URL,1440,960);({context,page,consoleErrors}=opened);
  try {
    await diagnose(page);
    const desktopVerdict=page.locator("#verdict");
    assert.ok(await desktopVerdict.locator(".status").evaluate(e=>e.classList.contains("anomaly")));
    result.measurements.desktopDiagnosis=await assertNoOverflow(page);
    result.screenshots.desktopDiagnosis=await snapshot(page,"after-desktop-diagnosis.png");
    result.screenshots.desktopDiagnosisFull=await snapshot(page,"after-desktop-diagnosis-full.png",true);
    await desktopVerdict.getByRole("button",{name:/Основание:.*стр\. 53$/}).click();
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    result.screenshots.desktopSource=await snapshot(page,"after-desktop-source.png");
    result.measurements.desktopSource=await geometry(page);
    await page.keyboard.press("Escape");
    assert.deepEqual(consoleErrors,[],"Desktop page errors");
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
    if(mode==="baseline") url=assertLoopbackUrl(process.env.UI_BASE_URL||"http://127.0.0.1:8750","UI_BASE_URL");
    else {await assertPortAvailable(PORT);server=launchApp();url=APP_URL;}
    await waitHealthy(url);
    browser=await chromium.launch({executablePath:BROWSER,headless:true});
    const result=mode==="baseline"?await baseline(browser):await after(browser);
    const report=path.join(OUTPUT,mode+"-geometry.json");
    fs.writeFileSync(report,JSON.stringify(result,null,2)+"\n","utf8");
    console.log(JSON.stringify({mode,report,screenshots:result.screenshots,measurements:result.measurements,checks:result.checks},null,2));
  } finally {
    if(browser) await browser.close();
    if(server?.child?.pid) {
      await stopApp(server.child);
    }
  }
}
main().catch(error=>{console.error(error.stack||error);process.exitCode=1;});
