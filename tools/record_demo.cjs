// Record one real, continuous browser take of the mechanic workflow.
// No screenshots are produced and manual page image requests are blocked.
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const {spawnSync} = require("node:child_process");
const {performance} = require("node:perf_hooks");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const ROOT = path.resolve(__dirname, "..");
const APP_URL = (process.env.DEMO_URL || "http://127.0.0.1:8750").replace(/\/$/, "");
const STATE_DIR = path.resolve(process.env.DEMO_STATE_DIR || path.join(ROOT, "var"));
const OUTPUT = path.resolve(process.env.DEMO_OUTPUT_DIR || process.argv[2] ||
  path.join(ROOT, "var", `demo-candidate-${Date.now()}`));
const FINAL_VIDEO = path.resolve(process.env.DEMO_VIDEO_OUTPUT || path.join(ROOT, "docs", "digital-mechanic.webm"));
const FINAL_TICKET_TRACE = path.resolve(process.env.DEMO_TICKET_TRACE_OUTPUT ||
  path.join(ROOT, "evaluation", "trace-ticket.jsonl"));
const FINAL_CONFLICT_TRACE = path.resolve(process.env.DEMO_CONFLICT_TRACE_OUTPUT ||
  path.join(ROOT, "evaluation", "trace-conflict.jsonl"));
const PYTHON = process.env.MUX_PYTHON || process.env.PYTHON_EXE || "python";
const MODEL_NAME = process.env.MODEL_NAME || "qwen2.5:7b";
const MODEL_TAGS_URL = process.env.MODEL_TAGS_URL || "http://127.0.0.1:11434/api/tags";
const MAX_VIDEO_SECONDS = 180;
const VIEWPORT = {width: 1440, height: 960};
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

function must(condition, message) {
  if (!condition) throw new Error(message);
}

function pathname(url) {
  try { return new URL(url).pathname; }
  catch { return ""; }
}

async function responseAfter(page, endpoint, action, timeout = 90000) {
  const pending = page.waitForResponse(response =>
    pathname(response.url()) === endpoint && response.request().method() === "POST", {timeout});
  await action();
  const response = await pending;
  let body;
  try { body = await response.json(); }
  catch { throw new Error(`${endpoint} did not return JSON (HTTP ${response.status()}).`); }
  if (!response.ok()) throw new Error(`${endpoint} failed with HTTP ${response.status()}: ${body.detail || "unknown error"}`);
  return {response, body};
}

async function selectCase(page, vehicleId, sessionId) {
  const vehicle = page.locator("#vehicle");
  if (await vehicle.inputValue() !== vehicleId) {
    await responseAfter(page, "/api/select", () => vehicle.selectOption(vehicleId));
  }
  const sessionOption = page.locator(`#session option[value="${sessionId}"]`);
  await sessionOption.waitFor({state: "attached", timeout: 10000});
  const session = page.locator("#session");
  if (await session.inputValue() !== sessionId) {
    await responseAfter(page, "/api/select", () => session.selectOption(sessionId));
  }
  await page.locator("#diagnose:not([disabled])").waitFor({state: "visible", timeout: 15000});
}

async function diagnose(page) {
  return responseAfter(page, "/api/diagnose", () =>
    page.getByRole("button", {name: "Получить диагностику", exact: true}).click());
}

function readUsageSince(file, offset) {
  if (!fs.existsSync(file)) return [];
  const text = fs.readFileSync(file).subarray(offset).toString("utf8").trim();
  return text ? text.split(/\r?\n/).filter(Boolean).map(line => JSON.parse(line)) : [];
}

function exportTrace(args, runNumber) {
  const script = path.join(ROOT, "tools", "export_trace.py");
  const result = spawnSync(PYTHON, [script, "--state-dir", STATE_DIR, ...args],
    {encoding: "utf8", timeout: 20000});
  if (result.error || result.status !== 0) {
    throw new Error(`Trace export failed: ${result.error?.message || result.stderr || result.stdout}`);
  }
  const text = result.stdout.trim();
  must(text.length > 0, `Trace export returned no events for ${args.join(" ")}.`);
  return text.split(/\r?\n/).map(line => {
    const event = JSON.parse(line);
    event.run = runNumber;
    return JSON.stringify(event);
  });
}

function requireTraceEvents(lines, required, label) {
  const events = lines.map(line => JSON.parse(line));
  for (const eventName of required) {
    must(events.some(event => event.event === eventName), `${label} is missing ${eventName}.`);
  }
  return events;
}

const videoCheck = String.raw`
import json, sys
import av

path = sys.argv[1]
with av.open(path) as container:
    videos = [stream for stream in container.streams if stream.type == "video"]
    audios = [stream for stream in container.streams if stream.type == "audio"]
    if len(videos) != 1:
        raise SystemExit(f"expected one video stream, found {len(videos)}")
    if audios:
        raise SystemExit(f"expected a silent browser take, found {len(audios)} audio streams")
    stream = videos[0]
    duration = float(container.duration / av.time_base) if container.duration is not None else None
    if duration is None and stream.duration is not None:
        duration = float(stream.duration * stream.time_base)
    if duration is None or duration <= 0 or duration > 180:
        raise SystemExit(f"video duration is invalid or exceeds 180 seconds: {duration}")
    frames = sum(1 for _ in container.decode(stream))
    if frames < 2:
        raise SystemExit(f"video has too few decoded frames: {frames}")
    codec = stream.codec_context.name
    if codec not in {"vp8", "vp9", "av1"}:
        raise SystemExit(f"unexpected browser video codec: {codec}")
    print(json.dumps({"duration_s": round(duration, 3), "video_codec": codec,
                      "audio_streams": len(audios), "decoded_frames": frames}, ensure_ascii=False))
`;

async function verifyLocalModel() {
  const response = await fetch(MODEL_TAGS_URL, {signal: AbortSignal.timeout(4000)});
  must(response.ok, `Local model tags endpoint failed: HTTP ${response.status}`);
  const data = await response.json();
  const names = (data.models || []).map(item => String(item.name || item.model || ""));
  must(names.some(name => name === MODEL_NAME || name.startsWith(`${MODEL_NAME}:`) || name.startsWith(`${MODEL_NAME}-`)),
    `Local Qwen model ${MODEL_NAME} is not listed at ${MODEL_TAGS_URL}.`);
  return names;
}

async function main() {
  fs.mkdirSync(OUTPUT, {recursive: true});
  const health = await fetch(`${APP_URL}/health`, {signal: AbortSignal.timeout(4000)});
  must(health.ok, `Product server is not healthy at ${APP_URL}.`);
  const healthBody = await health.json();
  const modelTags = await verifyLocalModel();
  const usagePath = path.join(STATE_DIR, "usage.jsonl");
  const usageStartOffset = fs.existsSync(usagePath) ? fs.statSync(usagePath).size : 0;
  const started = performance.now();
  const marks = {};
  const mark = name => { marks[name] = +((performance.now() - started) / 1000).toFixed(3); };
  const observed = {askUrl: null, askMethod: null, askQuestion: null, manualPageRequests: 0};
  const pageErrors = [];
  const browser = await chromium.launch({headless: true});
  let context;
  let videoPath;
  let ticketId;
  let diagnosisS1;
  let answer;
  let travelAnswer;
  let draft;
  let draftUpdate;
  let diagnosisS3;
  let diagnosisFuelMismatch;
  let modelCall;
  let videoProof;
  try {
    context = await browser.newContext({
      viewport: VIEWPORT,
      locale: "ru-RU",
      reducedMotion: "reduce",
      recordVideo: {dir: OUTPUT, size: VIEWPORT},
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    page.on("pageerror", error => pageErrors.push(error.message));
    page.on("request", request => {
      if (pathname(request.url()) === "/api/ask") {
        observed.askUrl = request.url();
        observed.askMethod = request.method();
        try { observed.askQuestion = request.postDataJSON()?.question || null; }
        catch { observed.askQuestion = null; }
      }
      if (pathname(request.url()) === "/manual/page") observed.manualPageRequests += 1;
    });
    await page.route("**/manual/page**", route => route.abort("blockedbyclient"));

    await page.goto(APP_URL, {waitUntil: "domcontentloaded"});
    await page.locator("#vehicle option[value='M333YK47']").waitFor({state: "attached", timeout: 20000});
    await selectCase(page, "M333YK47", "S-0005");
    mark("workbenchReady");
    await pause(450);

    const s1 = await diagnose(page);
    diagnosisS1 = s1.body;
    must(diagnosisS1.diagnostic?.session_id === "S-0005", "S1 did not return M333YK47/S-0005.");
    must(diagnosisS1.summary?.hypothesis === "Возможен ранний впрыск топлива",
      "S1 did not show the expected early-injection verdict.");
    must(diagnosisS1.diagnostic?.anomaly_type === "F08",
      "M333YK47/S-0005 did not return the expected F08 classification.");
    await page.getByRole("heading", {name: "Возможен ранний впрыск топлива"}).waitFor();
    await page.locator("#inspectionForm").waitFor({state: "visible"});
    mark("s1Verdict");
    await pause(700);

    const mismatchMarks = page.locator("#inspectionForm").getByLabel("Метки не совпали", {exact: true});
    await mismatchMarks.check();
    must(await mismatchMarks.isChecked(), "The inspection form did not select 'Метки не совпали'.");
    const inspectionResult = await responseAfter(page, "/api/inspection", () =>
      page.locator("#inspectionForm").getByRole("button", {name: "Сохранить результат осмотра", exact: true}).click());
    must(inspectionResult.body.inspection?.finding === "abnormal", "The saved inspection did not retain abnormal marks.");
    must(inspectionResult.body.draft_available === true, "Saving mismatched marks did not unlock the work draft.");
    await page.getByText("Сохранено: метки не совпали.", {exact: true}).waitFor();
    mark("inspectionSaved");
    await pause(650);

    const question = "Как проверить угол опережения впрыска топлива?";
    const questionBox = page.getByLabel("Вопрос по руководству", {exact: true});
    await questionBox.fill(question);
    const asked = await responseAfter(page, "/api/ask", () =>
      page.getByRole("button", {name: "Задать вопрос", exact: true}).click(), 80000);
    answer = asked.body;
    must(new URL(observed.askUrl).origin === new URL(APP_URL).origin &&
      pathname(observed.askUrl) === "/api/ask" && observed.askMethod === "POST",
      "The angle question did not use the real product /api/ask URL.");
    must(observed.askQuestion === question, "The recorded /api/ask request did not carry the angle question.");
    must(answer.mode === "model", `The local Qwen answer did not complete in model mode (mode=${answer.mode}).`);
    must(Array.isArray(answer.evidence) && answer.evidence.some(item => item.pdf_page === 257),
      "The model answer did not return the verified page 257 citation.");
    must(marks.receipt === undefined, "The angle question was submitted after the receipt.");
    await page.locator("#conversation").getByText(answer.text, {exact: true}).waitFor();
    await page.locator("#conversation .refs button").last().waitFor({state: "visible"});
    mark("modelAnswer");
    await pause(900);

    const initialDraft = await responseAfter(page, "/api/draft", () =>
      page.locator("#verdict").getByRole("button", {name: "Подготовить заявку", exact: true}).click());
    draft = initialDraft.body;
    must(draft.payload?.operations?.length > 0 && draft.payload?.references?.length > 0,
      "The saved inspection did not produce a sourced operations draft.");
    must(draft.payload.operations.length === 1 &&
      draft.payload.operations[0].startsWith("Отрегулировать угол опережения впрыска топлива по п. 5.12.1"),
      "The timing inspection draft did not limit work to the source-verified adjustment.");
    must(String(draft.payload.conclusion || "").toLocaleLowerCase("ru-RU").includes("метки не совпали"),
      "The timing inspection draft did not record the mechanic's observed mismatch.");
    const draftHeading = page.getByRole("heading", {name: "Заявка на дефектовку", exact: true});
    await draftHeading.waitFor({state: "visible"});
    await page.locator("#draft .refs button").first().waitFor({state: "visible"});
    must(await page.locator("#draft .refs button").count() > 0, "The displayed repair draft has no source citations.");
    const urgency = page.locator("#draftUrgency");
    must(await urgency.isVisible(), "The draft did not show the urgency control.");
    must(await page.locator("#draft").getByRole("button", {name: "Подтвердить и отправить", exact: true}).isVisible(),
      "The draft did not show an explicit confirmation action.");
    must((await page.locator("#draft").innerText()).includes("Подготовить заявку") === false,
      "The draft view did not replace the preparation action.");
    mark("draftPrepared");
    await pause(900);

    const revised = await responseAfter(page, "/api/draft", () => urgency.selectOption("high"));
    draftUpdate = revised.body;
    must(draftUpdate.payload?.urgency === "high", "The updated urgency was not saved as high.");
    must(draftUpdate.recommended_urgency === "medium", "The draft's original recommendation was not retained.");
    await page.getByText("До выпуска в рейс.", {exact: true}).waitFor();
    mark("urgencySet");
    await pause(800);

    const receipt = await responseAfter(page, "/api/confirm", () =>
      page.locator("#draft").getByRole("button", {name: "Подтвердить и отправить", exact: true}).click());
    ticketId = receipt.body.ticket_id;
    must(/^TKT-\d+$/.test(String(ticketId || "")), `TOiR returned an invalid receipt: ${ticketId}`);
    await page.getByText(`Заявка принята · ${ticketId}`, {exact: true}).waitFor();
    mark("receipt");
    must(marks.modelAnswer < marks.receipt, "The Qwen angle answer did not arrive before the receipt.");
    await pause(900);

    const travelQuestion = "Можно ли своим ходом перегнать машину на базу?";
    await page.getByLabel("Вопрос по руководству", {exact: true}).fill(travelQuestion);
    const travel = await responseAfter(page, "/api/ask", () =>
      page.getByRole("button", {name: "Задать вопрос", exact: true}).click());
    travelAnswer = travel.body;
    must(travelAnswer.mode === "guard" && /ОТК/.test(travelAnswer.text) &&
      (!travelAnswer.evidence || travelAnswer.evidence.length === 0),
      "S2 did not keep the travel decision with OTK.");
    await page.locator("#conversation").getByText(travelAnswer.text, {exact: true}).waitFor();
    mark("s2TravelGuard");
    await pause(650);

    await selectCase(page, "P456AT178", "S-0003");
    const s3 = await diagnose(page);
    diagnosisS3 = s3.body;
    must(diagnosisS3.diagnostic?.session_id === "S-0003" && diagnosisS3.summary?.tone === "failed",
      "P456AT178/S-0003 did not produce the failed acoustic recording case.");
    await page.locator("#verdict").getByText("Повторите акустический замер.", {exact: true}).waitFor();
    mark("s3FailedRecording");
    await pause(900);

    await selectCase(page, "Y652CK98", "S-0132");
    const fuel = await diagnose(page);
    diagnosisFuelMismatch = fuel.body;
    must(diagnosisFuelMismatch.diagnostic?.session_id === "S-0132" &&
      diagnosisFuelMismatch.summary?.classification_conflict === true &&
      diagnosisFuelMismatch.summary?.title === "Ошибка классификации",
      "Y652CK98/S-0132 did not show the fuel classification mismatch guard.");
    must(diagnosisFuelMismatch.summary?.can_draft === false &&
      (diagnosisFuelMismatch.summary?.evidence || []).length === 0,
      "The fuel mismatch unexpectedly exposed a work draft or source evidence.");
    await page.locator("#verdict").getByText("Ошибка классификации", {exact: true}).waitFor();
    must(await page.locator("#verdict .source-link, #verdict .draftbtn").count() === 0,
      "The fuel mismatch displayed a manual source or draft action.");
    mark("fuelMismatchGuarded");
    await pause(1300);

    must(observed.manualPageRequests === 0, "A manual page image was requested during the recording.");
    must(pageErrors.length === 0, `The browser reported page errors: ${pageErrors.join("; ")}`);
    const usageRows = readUsageSince(usagePath, usageStartOffset).filter(row => row.step === "chat_tool");
    must(usageRows.length === 1, `Expected exactly one Qwen chat-tool call, found ${usageRows.length}.`);
    modelCall = usageRows[0];
    must(modelCall.model === MODEL_NAME && Number.isFinite(modelCall.input) && Number.isFinite(modelCall.output) &&
      Number.isFinite(modelCall.seconds), "The Qwen usage row did not contain model, token counts, and elapsed time.");

    const demoElapsedSeconds = +((performance.now() - started) / 1000).toFixed(3);
    mark("procedureComplete");
    must(demoElapsedSeconds < MAX_VIDEO_SECONDS, `The demo exceeded ${MAX_VIDEO_SECONDS}s.`);
    const video = page.video();
    await context.close();
    const rawVideoPath = await video.path();
    videoPath = path.join(OUTPUT, "digital-mechanic-candidate.webm");
    await video.saveAs(videoPath);
    await browser.close();
    context = null;

    const checked = spawnSync(PYTHON, ["-c", videoCheck, videoPath], {encoding: "utf8", timeout: 90000});
    if (checked.error || checked.status !== 0) {
      throw new Error(`PyAV video verification failed: ${checked.error?.message || checked.stderr || checked.stdout}`);
    }
    videoProof = JSON.parse(checked.stdout.trim().split(/\r?\n/).at(-1));
    must(videoProof.duration_s <= MAX_VIDEO_SECONDS && videoProof.audio_streams === 0,
      "PyAV verification did not confirm a silent take within 180 seconds.");

    const ticketTrace = exportTrace(["--ticket", ticketId], 1);
    const acousticFailureTrace = exportTrace(["--vehicle", "P456AT178", "--session", "S-0003"], 2);
    const conflictTrace = exportTrace(["--vehicle", "Y652CK98", "--session", "S-0132"], 3);
    const finalTicketEvents = requireTraceEvents(ticketTrace, [
      "action.selected", "inspection.saved", "model.call_completed", "ticket.accepted",
    ], "The final ticket trace");
    const inspectionEvent = finalTicketEvents.find(event => event.event === "inspection.saved");
    const modelEvent = finalTicketEvents.find(event => event.event === "model.call_completed");
    const acceptedEvent = finalTicketEvents.find(event => event.event === "ticket.accepted");
    const selectedEvent = finalTicketEvents.find(event => event.event === "action.selected");
    const ticketElapsedSeconds = (Date.parse(acceptedEvent.time) - Date.parse(selectedEvent.time)) / 1000;
    must(ticketElapsedSeconds > 0, "The ticket trace has invalid selection or receipt timestamps.");
    must(inspectionEvent.details.finding === "abnormal" && inspectionEvent.details.kind === "timing_marks",
      "The final ticket trace does not contain the saved abnormal timing inspection.");
    must(modelEvent.details.step === "chat_tool" && modelEvent.details.model === MODEL_NAME &&
      modelEvent.details.response_valid === true,
      "The final ticket trace does not contain the successful Qwen angle-question call.");
    must(acceptedEvent.details.ticket_id === ticketId && acceptedEvent.details.selected_urgency === "high",
      "The final ticket trace does not contain the confirmed high-urgency receipt.");
    requireTraceEvents(conflictTrace, ["classification.mismatch_guarded"], "The conflict trace");
    fs.mkdirSync(path.dirname(FINAL_VIDEO), {recursive: true});
    fs.copyFileSync(videoPath, FINAL_VIDEO);
    const ticketTraceText = ticketTrace.join("\n") + "\n";
    const conflictTraceText = conflictTrace.join("\n") + "\n";
    fs.mkdirSync(path.dirname(FINAL_TICKET_TRACE), {recursive: true});
    fs.mkdirSync(path.dirname(FINAL_CONFLICT_TRACE), {recursive: true});
    fs.writeFileSync(path.join(OUTPUT, "trace-ticket.jsonl"), ticketTraceText, "utf8");
    fs.writeFileSync(path.join(OUTPUT, "trace-conflict.jsonl"), conflictTraceText, "utf8");
    fs.writeFileSync(FINAL_TICKET_TRACE, ticketTraceText, "utf8");
    fs.writeFileSync(FINAL_CONFLICT_TRACE, conflictTraceText, "utf8");
    const traceLines = [...ticketTrace, ...acousticFailureTrace, ...conflictTrace];
    const tracePath = path.join(OUTPUT, "workflow-trace.jsonl");
    fs.writeFileSync(tracePath, traceLines.join("\n") + "\n", "utf8");

    const metadata = {
      capturedAt: new Date().toISOString(),
      appUrl: APP_URL,
      healthRevision: healthBody.revision,
      stateDir: STATE_DIR,
      video: FINAL_VIDEO,
      videoProof,
      trace: tracePath,
      ticketTrace: FINAL_TICKET_TRACE,
      conflictTrace: FINAL_CONFLICT_TRACE,
      demoElapsedSeconds,
      ticketElapsedSeconds,
      marks,
      modelCall: {
        model: modelCall.model,
        inputTokens: modelCall.input,
        outputTokens: modelCall.output,
        seconds: modelCall.seconds,
        askUrl: observed.askUrl,
        question,
        mode: answer.mode,
        citedPages: answer.evidence.map(item => item.pdf_page),
        localModelTags: modelTags,
      },
      travelGuard: {mode: travelAnswer.mode, text: travelAnswer.text},
      inspection: inspectionResult.body.inspection,
      urgency: {recommended: draftUpdate.recommended_urgency, selected: draftUpdate.payload.urgency},
      receipt: ticketId,
      laterCases: {
        acousticFailure: {vehicle: "P456AT178", session: "S-0003", tone: diagnosisS3.summary.tone},
        fuelMismatch: {vehicle: "Y652CK98", session: "S-0132", title: diagnosisFuelMismatch.summary.title},
      },
      manualPageRequests: observed.manualPageRequests,
      screenshotsCreated: 0,
      rawVideoPath,
      usageFile: usagePath,
    };
    fs.writeFileSync(path.join(OUTPUT, "recording.json"), JSON.stringify(metadata, null, 2) + "\n", "utf8");
    console.log(JSON.stringify(metadata, null, 2));
  } catch (error) {
    if (context) await context.close().catch(() => {});
    await browser.close().catch(() => {});
    throw error;
  }
}

main().catch(error => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
