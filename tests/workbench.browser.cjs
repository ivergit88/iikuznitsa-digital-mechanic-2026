// Run against a local installation with the issued fleet and both mock services.
const assert = require("node:assert/strict");
const {test} = require("node:test");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function mobileWorkbench(check) {
  const browser = await chromium.launch({executablePath: process.env.BROWSER_EXECUTABLE});
  try {
    const page = await browser.newPage({viewport: {width: 360, height: 800}, reducedMotion: "reduce"});
    await page.goto(process.env.LIVE_MECHANIC_URL || "http://127.0.0.1:8750");
    await page.waitForFunction(() => !document.querySelector("#diagnose").disabled);
    await check(page);
  } finally {
    await browser.close();
  }
}

test("reload restores the selected vehicle and sample", () => mobileWorkbench(async page => {
  await page.locator("#vehicle").selectOption("C991PH47");
  await page.locator("#session").selectOption("S-0148");
  await page.waitForFunction(() => !document.querySelector("#diagnose").disabled);
  await page.reload();
  await page.waitForFunction(() => !document.querySelector("#diagnose").disabled);
  assert.equal(await page.locator("#vehicle").inputValue(), "C991PH47");
  assert.equal(await page.locator("#session").inputValue(), "S-0148");
  await page.locator("#diagnose").click();
  await page.locator("#verdict .status").waitFor();
  assert.match(await page.locator("#verdict").innerText(), /C991PH47 · S-0148/);
}));

test("risk, confidence and first action fit the mobile result viewport", () => mobileWorkbench(async page => {
  await page.locator("#diagnose").click();
  await page.locator("#verdict .headline").waitFor();
  const bounds = await page.locator("#verdict").evaluate(verdict => {
    const risk = [...verdict.querySelectorAll("h3")].find(h => h.textContent === "Риск");
    return [risk.nextElementSibling, verdict.querySelector(".metrics"), verdict.querySelector(".quickfact .action")]
      .map(node => ({top: node.getBoundingClientRect().top, bottom: node.getBoundingClientRect().bottom}));
  });
  assert.ok(bounds.every(b => b.top >= 0 && b.bottom <= 800), JSON.stringify(bounds));
}));

test("each diagnostic action adds one verdict to the chat", () => mobileWorkbench(async page => {
  await page.locator("#diagnose").click();
  await page.locator("#verdict .headline").waitFor();
  const turns = page.getByRole("log").locator(".turn");
  assert.equal(await turns.count(), 1);
  assert.match(await turns.first().innerText(), /M333YK47 · S-0005[\s\S]*ранний впрыск/);
  await page.locator("#question").fill("Покажи диагностику");
  await page.locator("#ask").click();
  await page.waitForFunction(() => !document.querySelector("#ask").disabled);
  assert.equal(await turns.count(), 3, "one question and exactly one second verdict");
}));

test("a shift can resume its own inspection and share only the recorded outcome", async () => {
  const browser=await chromium.launch({executablePath:process.env.BROWSER_EXECUTABLE});
  try {
    const url=process.env.LIVE_MECHANIC_URL || "http://127.0.0.1:8750";
    const page=await browser.newPage();
    const selectSample=async (target,vehicle,sample)=>{
      await target.locator("#vehicle").selectOption(vehicle);
      await target.locator("#session").selectOption(sample);
      await target.waitForFunction(()=>!document.querySelector("#diagnose").disabled);
    };
    await page.goto(url);
    await page.locator("#diagnose").click();
    await page.getByLabel("Метки не совпали",{exact:true}).check();
    await page.getByRole("button",{name:"Сохранить результат осмотра"}).click();
    await page.getByRole("button",{name:"Подготовить заявку"}).click();
    await page.getByLabel("Срок дефектовки").selectOption("high");
    await page.getByText("До выпуска в рейс.",{exact:true}).waitFor();
    const question="Можно ли ехать на базу?";
    await page.locator("#question").fill(question);
    await page.locator("#ask").click();
    await page.getByRole("log").getByText(/Согласуйте решение/).waitFor();
    await selectSample(page,"C991PH47","S-0148");
    await selectSample(page,"M333YK47","S-0005");
    await page.reload();
    await page.getByRole("log").getByText(question,{exact:true}).waitFor();
    await page.getByRole("log").getByText(/Согласуйте решение/).waitFor();
    await page.getByRole("button",{name:"Продолжить оформление"}).click();
    await page.getByRole("button",{name:"Подтвердить и отправить"}).waitFor();
    assert.equal(await page.getByLabel("Срок дефектовки").inputValue(),"high");
    const nextShift=await browser.newPage();
    await nextShift.goto(url);
    await nextShift.locator("#handoff").getByRole("heading",{name:"Передача смены"}).waitFor();
    // A previous run on a persistent stand may already have a TOiR receipt for this pair.
    assert.match(await nextShift.locator("#handoff").innerText(),/метк|впрыск|регулировк|Заявка отправлена в ТОиР/i);
    assert.equal(await nextShift.getByRole("log").getByText(question,{exact:true}).count(),0);
    assert.equal(await nextShift.getByRole("button",{name:"Подтвердить и отправить"}).count(),0);
    await page.getByLabel("Метки совпали",{exact:true}).check();
    await page.getByRole("button",{name:"Сохранить результат осмотра"}).click();
    await page.getByText("Проверка завершена. Заявка не требуется.",{exact:true}).waitFor();
    await page.reload();
    await page.getByText("Проверка завершена. Заявка не требуется.",{exact:true}).waitFor();
    assert.equal(await page.getByRole("button",{name:"Продолжить оформление"}).count(),0);
  } finally {
    await browser.close();
  }
});

for (const width of [360, 1440]) {
  test(`search, diagnosis, confirmation and fleet navigation at ${width}px`, async () => {
    const browser = await chromium.launch({executablePath:process.env.BROWSER_EXECUTABLE});
    try {
      const page = await browser.newPage({viewport:{width,height:800}, reducedMotion:"reduce"});
      page.setDefaultTimeout(4500);
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      await page.goto(process.env.LIVE_MECHANIC_URL || "http://127.0.0.1:8750");
      const find = page.getByRole("button",{name:"Найти машину",exact:true});
      await find.click();
      const search = page.getByRole("searchbox",{name:"Номер, модель или двигатель"});
      await search.fill("несуществующая");
      await page.getByText("Совпадений нет. Попробуйте часть номера или название модели.").waitFor();
      assert.equal(await page.locator("#vehicle").inputValue(),"M333YK47");
      await search.fill("в 418 нк 98");
      const hit = page.getByRole("button",{name:/B418HK98.*МАЗ-5337/});
      await hit.focus();
      await hit.press("Enter");
      assert.equal(await page.locator("#vehicle").inputValue(),"B418HK98");
      assert.equal(await page.locator("#vehiclePicker").isVisible(),false);
      await page.locator("#vehicle").selectOption("M333YK47");
      await page.locator("#session").selectOption("S-0005");
      await page.locator("#diagnose").click();
      await page.getByRole("heading",{name:"Возможен ранний впрыск топлива"}).waitFor();
      if(width===360){
        await page.getByRole("button",{name:"Спросить по замеру"}).click();
        assert.ok(await page.locator("#question").evaluate(el=>document.activeElement===el));
      }
      const prepare = page.getByRole("button",{name:"Подготовить заявку"});
      assert.equal(await prepare.count(), 0, "the physical inspection must precede a repair draft");
      await page.getByRole("button", {name:/Проверка угла.*276/}).waitFor();
      await page.locator("#verdict").getByRole("button",{name:/Сверка меток.*257/}).click();
      await page.locator("#sourceImg").evaluate(img => img.decode());
      await page.locator("#closeSource").click();
      await page.getByLabel("Метки совпали",{exact:true}).check();
      await page.getByRole("button",{name:"Сохранить результат осмотра"}).click();
      await page.getByText("Проверка завершена. Заявка не требуется.",{exact:true}).waitFor();
      assert.equal(await prepare.count(), 0);
      await page.getByLabel("Метки не совпали",{exact:true}).check();
      await page.getByRole("button",{name:"Сохранить результат осмотра"}).click();
      await prepare.click();
      const confirm = page.getByRole("button",{name:"Подтвердить и отправить"});
      await confirm.waitFor();
      if (width === 360) {
        assert.ok(await page.locator("#draft h2").evaluate(el => el.getBoundingClientRect().top >= 0),
          "the whole draft heading should be visible when the draft opens");
      }
      const urgency=page.getByLabel("Срок дефектовки",{exact:true});
      assert.equal(await urgency.inputValue(),"medium");
      const change=page.waitForResponse(r=>r.url().endsWith("/api/draft") && r.request().method()==="POST");
      await urgency.selectOption("high");
      const revised=await (await change).json();
      assert.equal(revised.payload.urgency,"high");
      assert.equal(revised.recommended_urgency,"medium");
      await page.getByText("До выпуска в рейс.",{exact:true}).waitFor();
      assert.ok(await page.locator("#draft h2").evaluate(el => el.getBoundingClientRect().top < innerHeight));
      await confirm.click();
      const receipt=page.locator("#draft .receipt");
      await receipt.waitFor();
      const receiptText=await receipt.textContent();
      assert.match(receiptText,/Заявка принята · TKT-/);
      await page.locator("#diagnose").click();
      await page.waitForFunction(()=>!document.querySelector("#diagnose").disabled);
      assert.equal(await receipt.textContent({timeout:2000}),receiptText);
      assert.equal(await page.getByLabel("Метки не совпали",{exact:true}).isDisabled(),true);
      assert.equal(await page.getByRole("button",{name:"Сохранить результат осмотра"}).isDisabled(),true);
      assert.equal(await confirm.count(),0);
      await page.locator("#vehicle").selectOption("B418HK98");
      await page.locator("#session").selectOption("S-0009");
      await page.locator("#diagnose").click();
      const conflict=page.locator("#verdict").getByRole("region",{name:"Расхождение в руководствах"});
      await conflict.waitFor();
      assert.equal(await conflict.getByRole("button").count(),3);
      assert.match(await conflict.innerText(),/менее/);
      await page.locator("#vehicle").selectOption("Y652CK98");
      await page.locator("#session").selectOption("S-0132");
      await page.locator("#diagnose").click();
      await page.locator("#verdict .status").waitFor();
      const verdict=page.locator("#verdict");
      assert.match(await verdict.innerText(),/ошибк|расхождени|несовместим/i);
      assert.match(await verdict.innerText(),/повтор/i);
      assert.equal(await verdict.locator(".headline,.source-link,.draftbtn").count(),0);
      await page.locator("#fleettab").click();
      await page.locator("#fleetSearch").fill("zzzz");
      await page.getByRole("button",{name:"Сбросить поиск и фильтр"}).click();
      assert.equal(await page.locator("#fleetlist .fleetrow").count(),50);
      await page.locator("#fleetstats button").filter({hasText:"Карантин"}).click();
      await page.locator(".fleetrow").first().click();
      await page.locator(".history[open] .histrow").first().waitFor();
      await page.locator("#fleettab").click();
      assert.match(await page.locator("#fleetstats [aria-pressed=true]").innerText(), /Карантин/);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert.deepEqual(errors,[]);
    } finally {
      await browser.close();
    }
  });
}
