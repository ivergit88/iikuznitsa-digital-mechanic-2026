// One continuous recording of actions against a running product.
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const output = path.resolve(process.argv[2] || "var/demo");
  fs.mkdirSync(output, {recursive:true});
  const browser = await chromium.launch({executablePath:process.env.BROWSER_EXECUTABLE, headless:true});
  const context = await browser.newContext({viewport:{width:1440,height:1000}, locale:"ru-RU",
    recordVideo:{dir:output,size:{width:1440,height:1000}}});
  const page = await context.newPage();
  const video = page.video();
  const read = ms => new Promise(resolve=>setTimeout(resolve,ms));
  const click = name => page.getByRole("button",{name,exact:true}).click();
  const start = Date.now();
  try {
    await page.goto(process.env.DEMO_URL || "http://127.0.0.1:8750");
    await read(1800);
    await click("Получить диагностику");
    await page.locator("#verdict").getByText("Возможен ранний впрыск топлива",{exact:true}).waitFor();
    await page.getByText("Норматив двигателя",{exact:true}).waitFor();
    await read(2200);
    await page.getByRole("button",{name:/236-3902150-Б РЭ.*стр\. 8$/}).click();
    await page.locator("dialog img").evaluate(img=>img.decode());
    await read(2100);
    await click("Закрыть");
    await page.getByText("Порядок проверки по руководству",{exact:true}).click();
    await read(3200);
    await page.getByRole("button",{name:/236\.01\.01.*стр\. 257/}).first().click();
    await page.locator("dialog img").evaluate(img=>img.decode());
    await read(2100);
    await click("Закрыть");
    await click("Подготовить заявку");
    await page.getByRole("button",{name:"Подтвердить и отправить"}).waitFor();
    await read(2100);
    await click("Подтвердить и отправить");
    const receipt = page.getByText(/Заявка принята · TKT-/);
    await receipt.waitFor();
    console.log(await receipt.textContent());
    await read(2100);
    await page.getByLabel("Вопрос по руководству").fill("Как проверить угол опережения впрыска топлива?");
    const response = page.waitForResponse(r=>r.url().endsWith("/api/ask") && r.request().method()==="POST",{timeout:85000});
    await click("Задать вопрос");
    const reply = await (await response).json();
    console.log("Ответ по руководству",reply.mode,reply.evidence?.map(e=>e.pdf_page));
    if(!reply.evidence?.some(item=>item.pdf_page===257) || reply.mode!=="model") throw Error("Нет подтвержденного ответа модели");
    await read(2200);
    await page.getByLabel("Вопрос по руководству").fill("Можно ли своим ходом перегнать машину на базу?");
    await click("Задать вопрос");
    await page.getByText(/Согласуйте решение со специалистом ОТК/).waitFor();
    await read(2800);
    await page.getByLabel("Машина",{exact:true}).selectOption("P456AT178");
    await page.getByLabel("Акустическая проверка").selectOption("S-0003");
    await click("Получить диагностику");
    await page.locator("#verdict .action").filter({hasText:"Повторите акустический замер."}).waitFor();
    await read(3200);
    await click("Главный механик");
    await page.getByRole("heading",{name:"Состояние парка"}).waitFor();
    await read(2400);
    await page.locator("#fleetstats button").filter({hasText:"Карантин"}).click();
    await read(2200);
    await page.locator("#fleetlist .fleetrow").first().click();
    await page.locator("details.history[open] .histrow").first().waitFor();
    await read(2500);
    console.log("Длительность",Math.round((Date.now()-start)/1000),"с");
    if ((Date.now()-start)>60000) throw Error("Сценарий слишком длинный");
    await context.close();
    await video.saveAs(path.join(output,"digital-mechanic.webm"));
  } finally {await browser.close();}
}
main().catch(err=>{console.error(err);process.exitCode=1;});
