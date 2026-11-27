// Record one real, continuous browser take of the mechanic workflow.
// No screenshots are produced and manual page image requests are blocked.
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const {spawnSync} = require("node:child_process");
const {performance} = require("node:perf_hooks");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const {CUES, synthesize} = require("./demo_narration.cjs");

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

const muxScript = String.raw`
import av, hashlib, json, sys
from pathlib import Path
source=Path(sys.argv[1]); voice=Path(sys.argv[2]); destination=Path(sys.argv[3])
audio_offset=float(sys.argv[4])
video=av.open(str(source)); audio=av.open(str(voice)); output=av.open(str(destination),"w",format="webm")
vin=next(s for s in video.streams if s.type=="video"); ain=next(s for s in audio.streams if s.type=="audio")
vout=output.add_stream_from_template(vin); aout=output.add_stream_from_template(ain)
packets=[]
for stream,target in ((vin,vout),(ain,aout)):
    container=video if stream.type=="video" else audio
    for packet in container.demux(stream):
        if packet.dts is None: continue
        if stream.type=="audio":
            offset_ticks=round(audio_offset/packet.time_base)
            packet.dts+=offset_ticks
            if packet.pts is not None: packet.pts+=offset_ticks
        timestamp=float(packet.dts*packet.time_base)
        packet.stream=target
        packets.append((timestamp,packet))
for _,packet in sorted(packets,key=lambda item:item[0]): output.mux(packet)
output.close(); video.close(); audio.close()
check=av.open(str(destination)); v=next(s for s in check.streams if s.type=="video"); a=next(s for s in check.streams if s.type=="audio")
duration=float(check.duration/av.time_base); frame_count=0; mismatch=None
with av.open(str(source)) as original, av.open(str(destination)) as result:
    old=iter(original.decode(video=0)); new=iter(result.decode(video=0))
    while True:
        try: left=next(old)
        except StopIteration:
            try: next(new); mismatch="mux has extra video frames"
            except StopIteration: pass
            break
        try: right=next(new)
        except StopIteration: mismatch="mux is missing video frames"; break
        if hashlib.sha256(left.to_ndarray(format="rgb24").tobytes()).digest()!=hashlib.sha256(right.to_ndarray(format="rgb24").tobytes()).digest():
            mismatch=f"video frame {frame_count} changed"; break
        frame_count+=1
if mismatch: raise SystemExit(mismatch)
if len(check.streams.video)!=1 or len(check.streams.audio)!=1: raise SystemExit("expected one video and one audio stream")
if v.codec_context.name not in {"vp8","vp9","av1"}: raise SystemExit(f"unexpected browser video codec: {v.codec_context.name}")
if a.codec_context.name!="opus": raise SystemExit(f"audio is not live Opus: {a.codec_context.name}")
if duration<=0 or duration>180: raise SystemExit(f"muxed video exceeds 180 seconds: {duration}")
print(json.dumps({"duration_s":duration,"video_codec":v.codec_context.name,"audio_codec":a.codec_context.name,
 "audio_rate":a.rate,"frames_verified_identical":frame_count,"file_bytes":destination.stat().st_size},ensure_ascii=False))
check.close()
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
  const {clips: narrationClips, plan: narrationPlan} = synthesize({outputDir: OUTPUT});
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
  const speech = [];
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.BROWSER_EXECUTABLE,
    args: ["--autoplay-policy=no-user-gesture-required"],
  });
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
  let audioProof;
  try {
    context = await browser.newContext({
      viewport: VIEWPORT,
      locale: "ru-RU",
      reducedMotion: "reduce",
      recordVideo: {dir: OUTPUT, size: VIEWPORT},
    });
    const videoStart = performance.now();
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
    const cuePayload = narrationClips.map(clip => [clip.key, fs.readFileSync(clip.file).toString("base64")]);
    await page.evaluate(async cues => {
      const context = new AudioContext({latencyHint: "interactive"});
      const destination = context.createMediaStreamDestination();
      await context.resume();
      const mimeType = "audio/webm;codecs=opus";
      if (!MediaRecorder.isTypeSupported(mimeType)) throw new Error(`Browser cannot record ${mimeType}.`);
      const recorder = new MediaRecorder(destination.stream, {mimeType, audioBitsPerSecond: 128000});
      const chunks = [];
      recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
      const buffers = {};
      for (const [key, encoded] of cues) {
        const raw = Uint8Array.from(atob(encoded), character => character.charCodeAt(0));
        buffers[key] = await context.decodeAudioData(raw.buffer);
      }
      // Keep the capture clock running through pauses, including the live model call.
      const silence = context.createConstantSource();
      silence.offset.value = 0;
      silence.connect(destination);
      recorder.start(1000);
      silence.start();
      window.__voiceCapture = {context, destination, recorder, chunks, buffers};
      window.__recordingEpoch = performance.now();
    }, cuePayload);
    const audioOffset = (performance.now() - videoStart) / 1000;
    const say = async key => {
      const cue = CUES.find(item => item[0] === key);
      must(cue, `Unknown narration cue: ${key}`);
      const timing = await page.evaluate(cueKey => new Promise((resolve, reject) => {
        const state = window.__voiceCapture;
        const buffer = state.buffers[cueKey];
        if (!buffer) return reject(new Error(`No prepared narration cue for ${cueKey}`));
        const source = state.context.createBufferSource();
        source.buffer = buffer;
        source.connect(state.destination);
        const start = +((performance.now() - window.__recordingEpoch) / 1000).toFixed(3);
        source.onended = () => resolve({start, end: +((performance.now() - window.__recordingEpoch) / 1000).toFixed(3)});
        source.start();
      }), key);
      speech.push({key, text: cue[1], ...timing});
    };
    await page.locator("#vehicle option[value='M333YK47']").waitFor({state: "attached", timeout: 20000});
    await selectCase(page, "M333YK47", "S-0005");
    mark("workbenchReady");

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
    await say("s1");

    const mismatchMarks = page.locator("#inspectionForm").getByLabel("Метки не совпали", {exact: true});
    await mismatchMarks.check();
    must(await mismatchMarks.isChecked(), "The inspection form did not select 'Метки не совпали'.");
    const inspectionResult = await responseAfter(page, "/api/inspection", () =>
      page.locator("#inspectionForm").getByRole("button", {name: "Сохранить результат осмотра", exact: true}).click());
    must(inspectionResult.body.inspection?.finding === "abnormal", "The saved inspection did not retain abnormal marks.");
    must(inspectionResult.body.draft_available === true, "Saving mismatched marks did not unlock the work draft.");
    await page.getByText("Сохранено: метки не совпали.", {exact: true}).waitFor();
    mark("inspectionSaved");
    await say("inspection");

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
    await say("answer");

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

    const revised = await responseAfter(page, "/api/draft", () => urgency.selectOption("high"));
    draftUpdate = revised.body;
    must(draftUpdate.payload?.urgency === "high", "The updated urgency was not saved as high.");
    must(draftUpdate.recommended_urgency === "medium", "The draft's original recommendation was not retained.");
    await page.getByText("До выпуска в рейс.", {exact: true}).waitFor();
    mark("urgencySet");
    await say("priorityHigh");

    const receipt = await responseAfter(page, "/api/confirm", () =>
      page.locator("#draft").getByRole("button", {name: "Подтвердить и отправить", exact: true}).click());
    ticketId = receipt.body.ticket_id;
    must(/^TKT-\d+$/.test(String(ticketId || "")), `TOiR returned an invalid receipt: ${ticketId}`);
    await page.getByText(`Заявка принята · ${ticketId}`, {exact: true}).waitFor();
    mark("receipt");
    must(marks.modelAnswer < marks.receipt, "The Qwen angle answer did not arrive before the receipt.");
    await say("receipt");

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
    await say("travelGuard");

    await selectCase(page, "P456AT178", "S-0003");
    const s3 = await diagnose(page);
    diagnosisS3 = s3.body;
    must(diagnosisS3.diagnostic?.session_id === "S-0003" && diagnosisS3.summary?.tone === "failed",
      "P456AT178/S-0003 did not produce the failed acoustic recording case.");
    await page.locator("#verdict").getByText("Повторите акустический замер.", {exact: true}).waitFor();
    mark("s3FailedRecording");
    await say("s3");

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
    await say("mismatch");

    must(observed.manualPageRequests === 0, "A manual page image was requested during the recording.");
    must(pageErrors.length === 0, `The browser reported page errors: ${pageErrors.join("; ")}`);
    const usageRows = readUsageSince(usagePath, usageStartOffset).filter(row => row.step === "chat_tool");
    must(usageRows.length === 1, `Expected exactly one Qwen chat-tool call, found ${usageRows.length}.`);
    modelCall = usageRows[0];
    must(modelCall.model === MODEL_NAME && Number.isFinite(modelCall.input) && Number.isFinite(modelCall.output) &&
      Number.isFinite(modelCall.seconds), "The Qwen usage row did not contain model, token counts, and elapsed time.");
    must(speech.length === narrationClips.length, "The live narration did not play every prepared cue.");

    const demoElapsedSeconds = +((performance.now() - started) / 1000).toFixed(3);
    mark("procedureComplete");
    must(demoElapsedSeconds < MAX_VIDEO_SECONDS, `The demo exceeded ${MAX_VIDEO_SECONDS}s.`);
    const liveAudio = await page.evaluate(() => new Promise((resolve, reject) => {
      const state = window.__voiceCapture;
      state.recorder.onerror = event => reject(new Error(event.error?.message || "Audio recording error"));
      state.recorder.onstop = async () => {
        try {
          const blob = new Blob(state.chunks, {type: state.recorder.mimeType});
          const base64 = await new Promise((res, rej) => {
            const reader = new FileReader();
            reader.onload = () => res(String(reader.result).split(",")[1]);
            reader.onerror = () => rej(reader.error || new Error("Could not read the recorded narration."));
            reader.readAsDataURL(blob);
          });
          await state.context.close();
          resolve({base64, type: blob.type});
        } catch (error) { reject(error); }
      };
      state.recorder.stop();
    }));
    must(liveAudio.base64 && liveAudio.type.includes("audio/webm"),
      `Live narration recording failed: ${liveAudio.type}`);
    const audioPath = path.join(OUTPUT, "live-narration.webm");
    fs.writeFileSync(audioPath, Buffer.from(liveAudio.base64, "base64"));
    const video = page.video();
    await context.close();
    const rawVideoPath = await video.path();
    const screenVideoPath = path.join(OUTPUT, "screen-continuous.webm");
    await video.saveAs(screenVideoPath);
    await browser.close();
    context = null;

    const muxScriptPath = path.join(OUTPUT, "mux_verify.py");
    videoPath = path.join(OUTPUT, "digital-mechanic-candidate.webm");
    fs.writeFileSync(muxScriptPath, muxScript, "utf8");
    const checked = spawnSync(PYTHON, [muxScriptPath, screenVideoPath, audioPath, videoPath, String(audioOffset)],
      {encoding: "utf8", timeout: 90000});
    if (checked.error || checked.status !== 0) {
      throw new Error(`Continuous audio mux/frame verification failed: ${checked.error?.message || checked.stderr || checked.stdout}`);
    }
    videoProof = JSON.parse(checked.stdout.trim().split(/\r?\n/).at(-1));
    must(videoProof.duration_s <= MAX_VIDEO_SECONDS && videoProof.audio_codec === "opus" &&
      videoProof.frames_verified_identical > 1,
      "PyAV verification did not confirm live audio, identical frames, and a take within 180 seconds.");
    audioProof = {codec: videoProof.audio_codec, sampleRate: videoProof.audio_rate,
      cueCount: speech.length, speechSeconds: narrationPlan.totalSpeechSeconds, previewFile: narrationPlan.previewFile};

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
      audioProof,
      narration: {plan: narrationPlan, speech, audioOffset},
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
