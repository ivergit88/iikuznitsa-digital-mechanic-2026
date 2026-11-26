// Record one continuous, unedited walkthrough against a running local product.
const fs = require("node:fs");
const path = require("node:path");
const {performance} = require("node:perf_hooks");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const ROOT = path.resolve(__dirname, "..");
const OUTPUT = path.resolve(process.argv[2] || "var/demo");
const MODEL_NAME = "qwen2.5:7b";
const APP_URL = process.env.DEMO_URL || "http://127.0.0.1:8750";
const MAX_TAKE_MS = 44100;
const timings = [];
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

function mark(label, start) {
  timings.push({label, seconds:+((performance.now()-start)/1000).toFixed(2)});
}

async function clickSmooth(page, locator) {
  await locator.waitFor({state:"visible", timeout:7000});
  await locator.evaluate(el=>{
    const rect=el.getBoundingClientRect();
    if(rect.top<24 || rect.bottom>innerHeight-24) el.scrollIntoView({behavior:"smooth",block:"center"});
  });
  await pause(320);
  const box = await locator.boundingBox();
  if (box) await page.mouse.move(box.x+box.width/2, box.y+box.height/2, {steps:12});
  await pause(100);
  await locator.click({timeout:7000});
}

async function main() {
  fs.mkdirSync(OUTPUT, {recursive:true});
  const health = await fetch(APP_URL+"/health", {signal:AbortSignal.timeout(3000)});
  if (!health.ok) throw new Error(`Product server is not healthy at ${APP_URL}`);
  const browser = await chromium.launch({executablePath:process.env.BROWSER_EXECUTABLE,headless:true});
  const context = await browser.newContext({viewport:{width:1440,height:1000},locale:"ru-RU",
    reducedMotion:"no-preference",recordVideo:{dir:OUTPUT,size:{width:1440,height:1000}}});
  const page = await context.newPage();
  page.setDefaultTimeout(7000);
  const start = performance.now();
  const holdUntil = seconds => pause(Math.max(0,seconds*1000-(performance.now()-start)));
  const frame = async name => page.screenshot({path:path.join(OUTPUT,`frame-${name}.png`)});
  try {
    await page.goto(APP_URL,{waitUntil:"domcontentloaded"});
    await page.locator("#vehicle").waitFor({state:"attached"});
    await page.locator("#diagnose").waitFor({state:"attached"});
    const readyUntil = Date.now()+8000;
    while (await page.locator("#diagnose").isDisabled() && Date.now()<readyUntil) await pause(100);
    if (await page.locator("#diagnose").isDisabled()) throw new Error("Product workspace did not finish loading");
    await page.locator("#vehicle").selectOption("M333YK47");
    await page.locator("#session").selectOption("S-0005");
    await pause(700);
    await frame("01-workbench");
    mark("Рабочее место готово",start);

    const diagnosisResponse = page.waitForResponse(r=>r.url().endsWith("/api/diagnose")&&r.request().method()==="POST");
    await holdUntil(2);
    await clickSmooth(page,page.getByRole("button",{name:"Получить диагностику",exact:true}));
    const diagnosis = await (await diagnosisResponse).json();
    if (diagnosis.diagnostic?.session_id !== "S-0005" || !String(diagnosis.summary?.hypothesis||"").includes("ранний впрыск"))
      throw new Error("C1 diagnosis does not match the verified M333YK47/S-0005 scenario");
    await page.getByRole("heading",{name:"Возможен ранний впрыск топлива"}).waitFor();
    await pause(950);
    mark("Диагностика C1",start);

    await holdUntil(8);
    await clickSmooth(page,page.locator("#verdict").getByRole("button",{name:/Основание:.*стр\. 53/}));
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    await pause(1300);
    await frame("02-page-53");
    mark("Физическая страница 53",start);
    await holdUntil(12.5);
    await clickSmooth(page,page.getByRole("button",{name:"Закрыть",exact:true}));
    await pause(250);

    await clickSmooth(page,page.getByRole("button",{name:"Подготовить заявку",exact:true}));
    await page.getByRole("button",{name:"Подтвердить и отправить",exact:true}).waitFor({state:"visible"});
    await pause(900);
    await frame("03-draft");
    const confirmation = page.waitForResponse(r=>r.url().endsWith("/api/confirm")&&r.request().method()==="POST");
    await holdUntil(18);
    await clickSmooth(page,page.getByRole("button",{name:"Подтвердить и отправить",exact:true}));
    const confirmed = await (await confirmation).json();
    const ticketId = confirmed.ticket_id;
    if (!ticketId) throw new Error("Official test TOIR did not return a ticket number");
    await page.getByText(new RegExp(`Заявка принята · ${ticketId}`)).waitFor();
    await pause(1150);
    await frame("04-ticket");
    mark(`Заявка ${ticketId}`,start);

    await holdUntil(20);
    const question=page.getByLabel("Вопрос по руководству");
    await clickSmooth(page,question);
    await question.pressSequentially("Как проверить угол опережения впрыска топлива?",{delay:21});
    const answerResponse = page.waitForResponse(r=>r.url().endsWith("/api/ask")&&r.request().method()==="POST",{timeout:35000});
    await clickSmooth(page,page.getByRole("button",{name:"Задать вопрос",exact:true}));
    const answer = await (await answerResponse).json();
    if (answer.mode !== "model" || !answer.evidence?.some(item=>item.pdf_page===257))
      throw new Error(`Free manual query was not answered by local model with page 257: mode=${answer.mode}`);
    await page.locator("#conversation").getByRole("button",{name:/стр\. 257/}).last().waitFor({state:"visible"});
    await pause(700);
    await frame("05-manual-answer");
    mark(`Свободный запрос Qwen ${MODEL_NAME}; страница 257`,start);

    await holdUntil(31.6);
    await clickSmooth(page,page.locator("#conversation").getByRole("button",{name:/стр\. 257/}).last());
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    await pause(1300);
    await frame("06-page-257");
    mark("Открыта физическая страница 257",start);
    await clickSmooth(page,page.getByRole("button",{name:"Закрыть",exact:true}));

    await holdUntil(35.1);
    await page.locator("#vehicle").selectOption("P456AT178");
    await page.locator("#session").selectOption("S-0003");
    await pause(500);
    const retakeResponse = page.waitForResponse(r=>r.url().endsWith("/api/diagnose")&&r.request().method()==="POST");
    await clickSmooth(page,page.getByRole("button",{name:"Получить диагностику",exact:true}));
    const retake = await (await retakeResponse).json();
    if (retake.diagnostic?.status !== "check_failed") throw new Error("C3 did not produce the unusable-recording retake case");
    await page.locator("#verdict").getByText("Повторите акустический замер.",{exact:true}).waitFor();
    await pause(1600);
    await frame("07-retake");
    mark("C3: повторить акустический замер",start);

    const left = MAX_TAKE_MS - (performance.now()-start);
    if (left < 0) throw new Error(`One-take route exceeded ${MAX_TAKE_MS/1000}s (${(performance.now()-start)/1000}s)`);
    await pause(left);
    const raw = page.video();
    await context.close();
    const silent = path.join(OUTPUT,"digital-mechanic-silent.webm");
    await raw.saveAs(silent);
    await browser.close();
    const metadata = {video:silent,ticketId,session:"M333YK47/S-0005 then P456AT178/S-0003",
      model:MODEL_NAME,expectedPages:[53,257],scheduledSeconds:MAX_TAKE_MS/1000,timings,
      usageFile:path.resolve(process.env.DEMO_STATE_DIR || path.join(ROOT,"var"),"usage.jsonl")};
    fs.writeFileSync(path.join(OUTPUT,"recording.json"),JSON.stringify(metadata,null,2)+"\n");
    console.log(JSON.stringify(metadata,null,2));
  } catch(error) {
    await context.close().catch(()=>{});
    await browser.close().catch(()=>{});
    throw error;
  }
}

main().catch(error=>{console.error(error.stack||error);process.exitCode=1;});
