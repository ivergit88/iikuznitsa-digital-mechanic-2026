// Record a single live browser take with live local narration.
const fs = require("node:fs");
const path = require("node:path");
const {spawnSync} = require("node:child_process");
const {performance} = require("node:perf_hooks");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const ROOT = path.resolve(__dirname, "..");
const OUTPUT = path.resolve(process.env.DEMO_OUTPUT_DIR || process.argv[2] || path.join(ROOT,"var","demo"));
const STATE_DIR = path.resolve(process.env.DEMO_STATE_DIR || path.join(ROOT,"var"));
const APP_URL = process.env.DEMO_URL || "http://127.0.0.1:8750";
const MODEL_NAME = process.env.MODEL_NAME || "qwen2.5:7b";
const MAX_TAKE_MS = 150000;
const PIPER_EXE = process.env.PIPER_EXE || "piper";
const PIPER_MODEL = process.env.PIPER_MODEL;
const PIPER_CONFIG = process.env.PIPER_CONFIG;
const MUX_PYTHON = process.env.MUX_PYTHON || "python";
const timings = [];
const speech = [];
const pause = ms => new Promise(resolve => setTimeout(resolve,ms));

function mark(label,start) {
  return +((performance.now()-start)/1000).toFixed(2);
}

function wavData(file) {
  const wav=fs.readFileSync(file);
  if(wav.toString("ascii",0,4)!=="RIFF"||wav.toString("ascii",8,12)!=="WAVE")
    throw new Error(`Invalid narration WAV: ${file}`);
  let offset=12,format,sampleRate,channels,bits,data;
  while(offset+8<=wav.length) {
    const name=wav.toString("ascii",offset,offset+4),size=wav.readUInt32LE(offset+4),body=offset+8;
    if(name==="fmt ") {format=wav.readUInt16LE(body);channels=wav.readUInt16LE(body+2);sampleRate=wav.readUInt32LE(body+4);bits=wav.readUInt16LE(body+14);}
    if(name==="data") {data=wav.subarray(body,body+size);break;}
    offset=body+size+(size%2);
  }
  if(format!==1||channels!==1||bits!==16||!sampleRate||!data)
    throw new Error(`Expected mono 16-bit PCM WAV, got format=${format}, channels=${channels}, bits=${bits}`);
  return {sampleRate,samples:new Int16Array(data.buffer,data.byteOffset,data.byteLength/2)};
}

const narrator = [
  ["workbench","Выбрана машина. Проверю результат акустической записи."],
  ["diagnosis","Проверка показывает возможный ранний впрыск топлива."],
  ["page53","Открываю руководство по двигателю. Страница пятьдесят три."],
  ["draft","Проверю состав работ."],
  ["priorityLow","Выбираю низкий приоритет. Осмотр при следующей проверке."],
  ["priorityHigh","Меняю приоритет на высокий. Осмотр до выпуска в рейс."],
  ["receipt","Заявка отправлена. Служба выдала номер."],
  ["question","Как проверить угол опережения впрыска топлива? Задаю вопрос по руководству."],
  ["answer","Помощник нашёл ответ в руководстве."],
  ["page257","Открываю страницу двести пятьдесят семь."],
  ["retake","Запись непригодна. Повторите акустическую проверку."],
  ["mismatch","Для этой машины класс ошибки не подходит."],
  ["mismatch-guard","Заявку не отправляем. Сначала нужно проверить двигатель. Допуск определяет специалист технического контроля."],
];

function synthesizeNarration() {
  if(!PIPER_MODEL) throw new Error("Set PIPER_MODEL to the local Russian Piper voice model.");
  const config=PIPER_CONFIG||`${PIPER_MODEL}.json`;
  const clips=[];
  for(const [key,text] of narrator) {
    const input=path.join(OUTPUT,`voice-${key}.txt`),file=path.join(OUTPUT,`voice-${key}.wav`);
    fs.writeFileSync(input,`${text}\n`,"utf8");
    const result=spawnSync(PIPER_EXE,["--model",PIPER_MODEL,"--config",config,"--input_file",input,
      "--output_file",file,"--length-scale","1.05","--sentence-silence","0.24"],{encoding:"utf8",timeout:30000});
    if(result.error||result.status!==0) throw new Error(`Piper failed for ${key}: ${result.error?.message||result.stderr}`);
    const data=wavData(file);
    clips.push({key,text,file,sampleRate:data.sampleRate,sampleCount:data.samples.length,duration:+(data.samples.length/data.sampleRate).toFixed(2)});
  }
  if(new Set(clips.map(c=>c.sampleRate)).size!==1) throw new Error("Piper narration sample rates do not match.");
  fs.writeFileSync(path.join(OUTPUT,"narration-plan.json"),JSON.stringify(clips,null,2)+"\n");
  return clips;
}

async function clickSmooth(page,locator) {
  await locator.waitFor({state:"visible",timeout:8000});
  await locator.evaluate(el=>{
    const rect=el.getBoundingClientRect();
    if(rect.top<24||rect.bottom>innerHeight-24) el.scrollIntoView({behavior:"smooth",block:"center"});
  });
  await pause(320);
  const box=await locator.boundingBox();
  if(box) await page.mouse.move(box.x+box.width/2,box.y+box.height/2,{steps:12});
  await pause(100);
  await locator.click({timeout:8000});
}

const muxScript = String.raw`
import av, hashlib, json, sys
from pathlib import Path
source=Path(sys.argv[1]); voice=Path(sys.argv[2]); destination=Path(sys.argv[3])
video=av.open(str(source)); audio=av.open(str(voice)); output=av.open(str(destination),"w",format="webm")
vin=next(s for s in video.streams if s.type=="video"); ain=next(s for s in audio.streams if s.type=="audio")
vout=output.add_stream_from_template(vin); aout=output.add_stream_from_template(ain)
packets=[]
for stream,target in ((vin,vout),(ain,aout)):
    for packet in video.demux(stream) if stream.type=="video" else audio.demux(stream):
        if packet.dts is None: continue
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
if v.codec_context.name not in {"vp8","vp9"}: raise SystemExit(f"unexpected browser video codec: {v.codec_context.name}")
if a.codec_context.name!="opus": raise SystemExit(f"audio is not live Opus: {a.codec_context.name}")
print(json.dumps({"duration_s":duration,"video_codec":v.codec_context.name,"audio_codec":a.codec_context.name,
 "audio_rate":a.rate,"frames_verified_identical":frame_count,"file_bytes":destination.stat().st_size},ensure_ascii=False))
check.close()
`;

async function main() {
  fs.mkdirSync(OUTPUT,{recursive:true});
  const clips=synthesizeNarration();
  const health=await fetch(APP_URL+"/health",{signal:AbortSignal.timeout(3000)});
  if(!health.ok) throw new Error(`Product server is not healthy at ${APP_URL}`);
  const usagePath=path.join(STATE_DIR,"usage.jsonl"),usageStartOffset=fs.existsSync(usagePath)?fs.statSync(usagePath).size:0;
  const browser=await chromium.launch({executablePath:process.env.BROWSER_EXECUTABLE,
    args:["--autoplay-policy=no-user-gesture-required"]});
  const context=await browser.newContext({viewport:{width:1440,height:1000},locale:"ru-RU",reducedMotion:"reduce",
    recordVideo:{dir:OUTPUT,size:{width:1440,height:1000}}});
  const page=await context.newPage();page.setDefaultTimeout(9000);
  const start=performance.now(),eventTimes={};
  const frame=name=>page.screenshot({path:path.join(OUTPUT,`frame-${name}.png`)});
  const event=async(key,label)=>{eventTimes[key]=await page.evaluate(()=>+( (performance.now()-window.__recordingEpoch)/1000).toFixed(3));timings.push({label,seconds:eventTimes[key]});};
  const say=async key=>{
    const result=await page.evaluate(key=>new Promise((resolve,reject)=>{
      const state=window.__voiceCapture,buffer=state.buffers[key];
      if(!buffer) return reject(new Error(`No prepared narration cue for ${key}`));
      const source=state.context.createBufferSource();source.buffer=buffer;source.connect(state.destination);
      const start=+( (performance.now()-window.__recordingEpoch)/1000).toFixed(3);
      source.onended=()=>resolve({start,end:+((performance.now()-window.__recordingEpoch)/1000).toFixed(3)});
      source.start();
    }),key);
    speech.push({key,text:narrator.find(item=>item[0]===key)[1],...result});
  };
  const wait=async ms=>pause(ms);
  try {
    await page.goto(APP_URL,{waitUntil:"domcontentloaded"});
    await page.locator("#vehicle").waitFor({state:"attached"});
    await page.locator("#diagnose").waitFor({state:"attached"});
    const readyUntil=Date.now()+12000;
    while(await page.locator("#diagnose").isDisabled()&&Date.now()<readyUntil) await pause(150);
    if(await page.locator("#diagnose").isDisabled()) throw new Error("Final workspace did not finish loading.");

    const cuePayload=clips.map(c=>[c.key,fs.readFileSync(c.file).toString("base64")]);
    await page.evaluate(async cues=>{
      const context=new AudioContext({latencyHint:"interactive"}),destination=context.createMediaStreamDestination();
      await context.resume();
      const recorder=new MediaRecorder(destination.stream,{mimeType:"audio/webm;codecs=opus",audioBitsPerSecond:128000});
      const chunks=[];recorder.ondataavailable=e=>{if(e.data.size) chunks.push(e.data);};
      const buffers={};
      for(const [key,encoded] of cues){const raw=Uint8Array.from(atob(encoded),char=>char.charCodeAt(0));buffers[key]=await context.decodeAudioData(raw.buffer);}
      recorder.start(1000);
      window.__voiceCapture={context,destination,recorder,chunks,buffers};
      window.__recordingEpoch=performance.now();
    },cuePayload);
    await page.locator("#vehicle").selectOption("M333YK47");
    await page.locator("#session").selectOption("S-0005");
    await pause(500);await frame("01-workbench");await event("workbench","Рабочее место готово");await say("workbench");await wait(1000);

    const diagnosisResponse=page.waitForResponse(r=>r.url().endsWith("/api/diagnose")&&r.request().method()==="POST");
    await clickSmooth(page,page.getByRole("button",{name:"Получить диагностику",exact:true}));
    const diagnosis=await (await diagnosisResponse).json();
    if(diagnosis.diagnostic?.session_id!=="S-0005"||!String(diagnosis.summary?.hypothesis||"").includes("ранний впрыск")) throw new Error("S1 diagnosis did not match M333YK47/S-0005.");
    await page.getByRole("heading",{name:"Возможен ранний впрыск топлива"}).waitFor();
    await frame("02-c1");await event("diagnosis","Диагностика С1");await say("diagnosis");await wait(1700);

    await clickSmooth(page,page.locator("#verdict").getByRole("button",{name:/Основание:.*стр\. 53/}));
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    await frame("03-page-53");await event("page53","Физическая страница 53");await say("page53");await wait(1900);
    await clickSmooth(page,page.getByRole("button",{name:"Закрыть",exact:true}));await pause(220);

    await clickSmooth(page,page.getByRole("button",{name:"Подготовить заявку",exact:true}));
    await page.locator("#draftUrgency").waitFor({state:"visible"});
    await page.getByRole("heading",{name:"Заявка на дефектовку"}).waitFor();
    await frame("04-draft");await event("draft","Черновик заявки");await say("draft");
    const urgency=page.locator("#draftUrgency");
    if(await urgency.inputValue()!=="low") {
      await urgency.selectOption("low");
      await page.getByText("На следующей проверке.",{exact:true}).waitFor({timeout:12000});
    }
    await frame("05-priority-low");await event("priorityLow","Срок дефектовки установлен на низкий приоритет");await say("priorityLow");await wait(1000);
    await urgency.selectOption("high");
    await page.getByText("До выпуска в рейс.",{exact:true}).waitFor({timeout:12000});
    if(await page.locator("#draftUrgency").inputValue()!=="high") throw new Error("High priority did not persist.");
    await frame("06-priority-high");await event("priorityHigh","Срок дефектовки изменён на высокий приоритет");await say("priorityHigh");await wait(1200);

    const confirmation=page.waitForResponse(r=>r.url().endsWith("/api/confirm")&&r.request().method()==="POST");
    await clickSmooth(page,page.getByRole("button",{name:"Подтвердить и отправить",exact:true}));
    const confirmed=await (await confirmation).json(),ticketId=confirmed.ticket_id;
    if(!/^TKT-\d+$/.test(String(ticketId||""))) throw new Error(`Official test TOIR did not return a valid receipt: ${ticketId}`);
    await page.getByText(new RegExp(`Заявка принята · ${ticketId}`)).waitFor();
    await frame("07-receipt");await event("receipt",`Квитанция ${ticketId}`);await say("receipt");await wait(1800);

    const question=page.getByLabel("Вопрос по руководству");
    await clickSmooth(page,question);await question.pressSequentially("Как проверить угол опережения впрыска топлива?",{delay:25});
    await event("question","Вопрос о проверке впрыска набран");await say("question");
    const answerResponse=page.waitForResponse(r=>r.url().endsWith("/api/ask")&&r.request().method()==="POST",{timeout:50000});
    await clickSmooth(page,page.getByRole("button",{name:"Задать вопрос",exact:true}));
    const answer=await (await answerResponse).json();
    if(answer.mode!=="model"||!answer.evidence?.some(item=>item.pdf_page===257)) throw new Error(`Answer did not use the model and physical page 257: mode=${answer.mode}`);
    await page.locator("#conversation").getByRole("button",{name:/стр\. 257/}).last().waitFor({state:"visible"});
    await frame("08-answer-page-257");await event("answer","Ответ модели со страницей 257");await say("answer");await wait(1700);
    await clickSmooth(page,page.locator("#conversation").getByRole("button",{name:/стр\. 257/}).last());
    await page.locator("#sourceImg").evaluate(img=>img.decode());
    await frame("09-physical-page-257");await event("page257","Открыта физическая страница 257");await say("page257");await wait(1600);
    await clickSmooth(page,page.getByRole("button",{name:"Закрыть",exact:true}));

    await page.locator("#vehicle").selectOption("P456AT178");await page.locator("#session").selectOption("S-0003");await pause(300);
    const retakeResponse=page.waitForResponse(r=>r.url().endsWith("/api/diagnose")&&r.request().method()==="POST");
    await clickSmooth(page,page.getByRole("button",{name:"Получить диагностику",exact:true}));
    const retake=await (await retakeResponse).json();
    if(retake.diagnostic?.status!=="check_failed") throw new Error("S3 did not produce the retake case.");
    await page.locator("#verdict").getByText("Повторите акустический замер.",{exact:true}).waitFor();
    await frame("10-retake");await event("retake","С3: повторный замер");await say("retake");await wait(1300);

    await page.locator("#vehicle").selectOption("Y652CK98");await page.locator("#session").selectOption("S-0132");await pause(300);
    const mismatchResponse=page.waitForResponse(r=>r.url().endsWith("/api/diagnose")&&r.request().method()==="POST");
    await clickSmooth(page,page.getByRole("button",{name:"Получить диагностику",exact:true}));
    const mismatch=await (await mismatchResponse).json();
    if(mismatch.diagnostic?.session_id!=="S-0132"||!mismatch.summary?.classification_conflict) throw new Error("S-0132 engine classification conflict was missing.");
    if(mismatch.summary?.title!=="Ошибка классификации") throw new Error(`Unexpected mismatch title: ${mismatch.summary?.title}`);
    const verdict=page.locator("#verdict");await verdict.getByText("Ошибка классификации",{exact:true}).waitFor();
    if(await verdict.locator(".headline,.source-link,.draftbtn").count()!==0) throw new Error("Mismatch displayed a manual source, work draft, or send action.");
    await frame("11-engine-mismatch");await event("mismatch","С-0132: ошибка классификации");await say("mismatch");await wait(500);
    await say("mismatch-guard");await wait(1200);

    const duration=(performance.now()-start)/1000;
    if(duration*1000>MAX_TAKE_MS) throw new Error(`Continuous take exceeded ${MAX_TAKE_MS/1000}s (${duration.toFixed(2)}s).`);
    const liveAudio=await page.evaluate(()=>new Promise((resolve,reject)=>{
      const state=window.__voiceCapture;state.recorder.onerror=e=>reject(new Error(e.error?.message||"Audio recording error"));
      state.recorder.onstop=async()=>{try{const blob=new Blob(state.chunks,{type:state.recorder.mimeType});resolve({base64:await blobToBase64(blob),type:blob.type});}catch(error){reject(error);}};
      state.recorder.stop();
      function blobToBase64(blob){return new Promise((res,rej)=>{const reader=new FileReader();reader.onload=()=>res(String(reader.result).split(",")[1]);reader.onerror=rej;reader.readAsDataURL(blob);});}
    }));
    if(!liveAudio.base64||!liveAudio.type.includes("audio/webm")) throw new Error(`Live narration recording failed: ${liveAudio.type}`);
    const audioPath=path.join(OUTPUT,"live-narration.webm");fs.writeFileSync(audioPath,Buffer.from(liveAudio.base64,"base64"));
    const raw=page.video();await context.close();
    const sourceVideo=path.join(OUTPUT,"screen-continuous.webm");await raw.saveAs(sourceVideo);await browser.close();

    const muxScriptPath=path.join(OUTPUT,"mux_verify.py"),verifiedVideo=path.join(OUTPUT,"digital-mechanic.webm"),finalVideo=path.join(ROOT,"docs","digital-mechanic.webm");
    fs.writeFileSync(muxScriptPath,muxScript,"utf8");
    const mux=spawnSync(MUX_PYTHON,[muxScriptPath,sourceVideo,audioPath,verifiedVideo],{encoding:"utf8",timeout:90000});
    if(mux.error||mux.status!==0) throw new Error(`Continuous media mux/verification failed: ${mux.error?.message||mux.stderr}`);
    const muxProof=JSON.parse(mux.stdout.trim().split(/\r?\n/).at(-1));
    fs.copyFileSync(verifiedVideo,finalVideo);

    const usageText=fs.existsSync(usagePath)?fs.readFileSync(usagePath,"utf8"):"";
    const usage=usageText.slice(usageStartOffset).trim().split(/\r?\n/).filter(Boolean).map(line=>JSON.parse(line));
    const modelCall=[...usage].reverse().find(row=>row.step==="chat_tool");
    if(!modelCall) throw new Error(`No model usage row was recorded at ${usagePath}.`);
    const metadata={timestamp:new Date().toISOString(),video:finalVideo,ticketId,urgency:"high",
      session:"M333YK47/S-0005; P456AT178/S-0003; Y652CK98/S-0132",
      engineMismatch:{vehicle:"Y652CK98",engine:"ЗМЗ-5234.10",session:"S-0132",title:"Ошибка классификации",hasManualSource:false,hasWorkDraft:false,hasTicket:false},
      model:MODEL_NAME,modelCall:{timeUnix:modelCall.time,model:modelCall.model,inputTokens:modelCall.input,outputTokens:modelCall.output,seconds:modelCall.seconds,step:modelCall.step},
      expectedPages:[53,257],duration:+duration.toFixed(3),timings,eventTimes,speech,mux:muxProof,
      privateAppUrl:APP_URL,usageFile:usagePath,liveAudio:audioPath,unmodifiedScreenRecording:sourceVideo};
    fs.writeFileSync(path.join(OUTPUT,"recording.json"),JSON.stringify(metadata,null,2)+"\n");
    console.log(JSON.stringify(metadata,null,2));
  } catch(error) {
    await context.close().catch(()=>{});await browser.close().catch(()=>{});throw error;
  }
}

main().catch(error=>{console.error(error.stack||error);process.exitCode=1;});
