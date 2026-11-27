"use strict";
const $ = id => document.getElementById(id);
let fleet = [], selected, generation, revision = 0, diagnosis, draft, busy = false;
let inspectionState = null, ticketAttempt = null, handoffs = [];
let fleetBand = "Все", fleetQuery = "";
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const option = (text, value) => new Option(text, value);
const percent = n => n == null ? "нет оценки" : Math.round(n * 100) + "%";
const date = s => new Date(s).toLocaleDateString("ru-RU", {day:"2-digit",month:"2-digit",year:"numeric",timeZone:"Europe/Moscow"});
const quality = {good:"хорошее",warning:"помехи",bad:"непригодная запись"};
const statuses = {normal:"норма",anomaly:"отклонение",check_failed:"сбой записи"};
const chatInput = setupChatInput(controls);
function message(text="", error=false) {
  $("message").textContent = text;
  $("message").className = error ? "error" : "";
}
function controls() {
  $("diagnose").disabled = busy || generation == null;
  $("askShortcut").disabled = busy || generation == null;
  chatInput.update(busy || generation == null);
  document.querySelectorAll("button.action-btn,#draftUrgency").forEach(b=>b.disabled=busy);
}
function focusResult(node) {
  if (!node) return;
  node.focus({preventScroll:true});
  const top = node.getBoundingClientRect().top;
  if (matchMedia("(max-width: 760px)").matches || top < 0 || top > innerHeight * .72) {
    const behavior = matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
    node.scrollIntoView({block:"start",behavior});
  }
}
async function api(path, data) {
  const init = data === undefined ? {} : {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)};
  const r = await fetch("/api/"+path, init);
  if (!r.ok) {
    let problem; try { problem = await r.json(); } catch {}
    throw new Error(typeof problem?.detail === "string" ? problem.detail : "Сервис временно недоступен. Повторите действие.");
  }
  return r.json();
}
let selectionQueue = Promise.resolve();
async function changePair() {
  const rev = ++revision;
  chatInput.reset();
  const pair = {vehicle_id:selected.vehicle_id, session_id:$("session").value};
  generation = null; diagnosis = draft = inspectionState = ticketAttempt = null; busy = false;
  $("handoff").replaceChildren();
  $("draft").replaceChildren(); $("conversation").replaceChildren();
  $("verdict").replaceChildren(el("p","Получите диагностику для выбранной проверки.","empty"));
  $("question").value = ""; message(); controls(); showHistory();
  // Preserve the order of pair selections even when the user changes quickly.
  selectionQueue = selectionQueue.catch(()=>{}).then(async ()=>{
    if (rev !== revision) return;
    const result = await api("select",pair);
    if (rev === revision) { generation = result.generation; await restoreWorkplace(rev); }
  });
  try {await selectionQueue;} catch(e) { if(rev===revision) message(e.message,true); }
  controls();
}
function showHandoff() {
  const box=$("handoff");
  box.replaceChildren();
  const item=handoffs.find(row=>row.vehicle_id===selected.vehicle_id && row.session_id===$("session").value);
  if(!item)return;
  box.append(el("h3","Передача смены"),el("p",item.step),el("p",item.next_action,"detail"));
  if(item.sources?.length) {
    const sources=el("details");
    sources.append(el("summary",`Страницы руководств (${item.sources.length})`),refs(item.sources));
    box.append(sources);
  }
}
async function refreshHandoffs(rev) {
  const data=await api("handoffs");
  if(rev!==revision)return;
  handoffs=data.items;
  showHandoff();
}
async function restoreWorkplace(rev) {
  const [chat,inspection,receipts]=await Promise.all([
    api("chat?generation="+generation), api("inspection?generation="+generation),
    api("receipts"), refreshHandoffs(rev)
  ]);
  if (rev!==revision) return;
  inspectionState=inspection;
  $("conversation").replaceChildren();
  const words=chatInput.copy();
  for(const turn of chat.messages) {
    chatTurn(turn.role==="user"?words.you:words.mechanic,turn.text,turn.evidence);
  }
  ticketAttempt=receipts.findLast(row=>row.session_id===$("session").value) || null;
  if(ticketAttempt) {
    renderTicketAttempt();
  } else if(inspection.inspection) {
    const box=$("verdict");
    box.replaceChildren(el("p",findingLabel(inspection.inspection),"detail"));
    if(inspection.draft_available) {
      box.append(button("Продолжить оформление",()=>run(async()=>{
        const currentGeneration=generation;
        const fresh=await api("diagnose",{generation:currentGeneration,language:chatInput.language()});
        if(rev!==revision)return;
        const proposal=await api("draft",{generation:currentGeneration,urgency:inspection.resume_urgency||null});
        return ()=>{showDiagnosis(fresh);showDraft(proposal);};
      },"Восстанавливаю заключение…"),"action-btn"));
    }
  }
  showHistory();
}
function displayVehicle(sessionId) {
  selected = fleet.find(v=>v.vehicle_id===$("vehicle").value);
  if (!selected) return;
  const ordered = [...selected.sessions].sort((a,b)=>b.checked_at.localeCompare(a.checked_at));
  $("session").replaceChildren(...ordered.map(s=>option(date(s.checked_at)+" · "+s.session_id,s.session_id)));
  if (sessionId && ordered.some(s=>s.session_id===sessionId)) $("session").value=sessionId;
  $("context").textContent = [selected.name,selected.engine,selected.garage].filter(Boolean).join(" · ");
}
function setVehicle() {
  displayVehicle();
  return changePair();
}
function filterVehicles() {
  const query=$("vehicleSearch").value.trim().toLocaleLowerCase("ru-RU");
  const matches=fleet.filter(v=>matchesVehicle(v,query));
  const hits=$("vehicleHits");
  hits.replaceChildren();
  if(!query){$("vehicleCount").textContent=`В парке ${fleet.length} машин.`;return;}
  $("vehicleCount").textContent=matches.length?`Найдено машин: ${matches.length}`:"Совпадений нет. Попробуйте часть номера или название модели.";
  for(const v of matches){
    const row=button("",()=>chooseVehicle(v.vehicle_id),"vehicle-hit");
    row.append(el("strong",v.vehicle_id),el("span",v.name+" · "+v.engine));
    hits.append(row);
  }
}
function chooseVehicle(id) {
  $("vehicle").value=id;
  $("vehiclePicker").close();
  return setVehicle();
}
function openPicker(photo) {
  $("vehicleSearch").value="";filterVehicles();
  $("plateLookup").open=photo;
  $("vehiclePicker").showModal();
  $(photo?"platePhoto":"vehicleSearch").focus();
}
$("findVehicle").onclick=()=>openPicker(false);
$("findPhoto").onclick=()=>openPicker(true);
$("closePicker").onclick=()=>$("vehiclePicker").close();
$("vehiclePicker").onclose=()=>{
  photoRevision++;
  plateInput.value="";$("plateList").replaceChildren();
  $("plateState").textContent="";$("plateCandidates").hidden=true;
  $("readPlate").disabled=$("confirmPlate").disabled=true;
};
$("historyShortcut").onclick=()=>{
  const history=document.querySelector(".history");
  history.open=true;focusResult(history.querySelector("summary"));
};
$("askShortcut").onclick=()=>focusResult($("question"));
const plateInput=$("platePhoto");
let photoRevision=0;
plateInput.onchange=()=>{
  photoRevision++;
  $("readPlate").disabled=!plateInput.files?.length;
  $("plateCandidates").hidden=true;
  $("plateList").replaceChildren();
  $("confirmPlate").disabled=true;
  $("plateState").textContent=plateInput.files?.length?"Проверьте, что номер хорошо виден, затем запустите распознавание.":"";
};
async function plateImage(file) {
  const max=5*1024*1024;
  if(!["image/jpeg","image/png"].includes(file.type)) throw new Error("Выберите фото в формате JPEG или PNG.");
  if(file.size<=max) return file;
  if(file.size>25*1024*1024) throw new Error("Файл больше 25 МБ. Выберите фото меньшего размера.");
  if(!window.createImageBitmap) throw new Error("Не удалось уменьшить это фото. Выберите файл до 5 МБ.");
  const bitmap=await createImageBitmap(file);
  try {
    let scale=Math.min(1,2200/Math.max(bitmap.width,bitmap.height));
    for(let attempt=0;attempt<5;attempt++,scale*=.8){
      const canvas=document.createElement("canvas");
      canvas.width=Math.max(1,Math.round(bitmap.width*scale));canvas.height=Math.max(1,Math.round(bitmap.height*scale));
      const context=canvas.getContext("2d");if(!context) throw new Error("Браузер не смог подготовить фото.");
      context.drawImage(bitmap,0,0,canvas.width,canvas.height);
      const blob=await new Promise(resolve=>canvas.toBlob(resolve,"image/jpeg",.84-attempt*.06));
      if(blob?.size<=max) return blob;
    }
    throw new Error("Фото не удалось уменьшить до 5 МБ. Выберите файл меньшего размера.");
  } finally {bitmap.close?.();}
}
$("readPlate").onclick=async()=>{
  const file=plateInput.files?.[0];if(!file)return;
  const version=++photoRevision;
  const button=$("readPlate");button.disabled=true;$("plateState").textContent="Распознаю номер…";
  $("plateCandidates").hidden=true;$("plateList").replaceChildren();$("confirmPlate").disabled=true;
  try {
    const blob=await plateImage(file);
    const response=await fetch("/api/plate-read",{method:"POST",headers:{"Content-Type":blob.type},body:blob});
    let result={};try{result=await response.json();}catch{}
    if(version!==photoRevision)return;
    if(!response.ok) throw new Error(typeof result.detail==="string"?result.detail:"Распознавание недоступно. Выберите машину вручную.");
    if(result.text) $("plateState").textContent=result.text;
    const candidates=Array.isArray(result.matches)?result.matches.filter(m=>fleet.some(v=>v.vehicle_id===m.vehicle_id)):[];
    if(!candidates.length){$("plateState").textContent=result.message||result.text||"Не удалось уверенно сопоставить номер. Найдите машину вручную.";return;}
    const group="plate-choice";
    for(const match of candidates){
      const card=el("label",undefined,"plate-candidate");
      const radio=el("input");radio.type="radio";radio.name=group;radio.value=match.vehicle_id;
      const text=el("span",undefined,"plate-candidate-text");
      text.append(el("strong",match.vehicle_id),el("small",[match.name,match.garage?"Гараж "+match.garage:null].filter(Boolean).join(" · ")));
      card.append(radio,text);$("plateList").append(card);
      radio.addEventListener("change",()=>$("confirmPlate").disabled=false);
    }
    $("plateCandidates").hidden=false;
    $("plateState").textContent=result.message||`Найдено вариантов: ${candidates.length}. Проверьте карточку и подтвердите выбор.`;
  } catch(error) {
    if(version===photoRevision) $("plateState").textContent=(error instanceof TypeError)?"Распознавание временно недоступно. Выберите машину вручную.":error.message;
  } finally {if(version===photoRevision) button.disabled=!plateInput.files?.length;}
};
$("confirmPlate").onclick=async()=>{
  const chosen=document.querySelector('input[name="plate-choice"]:checked');if(!chosen)return;
  await chooseVehicle(chosen.value);
};
async function run(action, progress) {
  if (busy || generation == null) return;
  const rev = revision; busy=true; controls(); message(progress);
  try {const render = await action(); if (rev===revision) {message(); if (render) render();}}
  catch(e) {if(rev===revision) message(e.message,true);}
  finally {if(rev===revision){busy=false; controls();}}
}
function button(label, fn, cls="") {
  const b=el("button",label,cls); b.type="button"; b.addEventListener("click",fn); return b;
}
function refs(items=[]) {
  const wrap=el("div",undefined,"refs"), seen=new Set();
  for (const e of items) {
    const key=e.manual+" · стр. "+e.pdf_page;
    if (!seen.has(key)) wrap.append(button(key,()=>openPage(e),"ref"));
    seen.add(key);
  }
  return wrap;
}
function openPage(e) {
  const query = new URLSearchParams({manual:e.manual,page:String(e.pdf_page),key:e.page_key});
  $("sourceTitle").textContent=e.manual+" · физическая страница "+e.pdf_page;
  const image=$("sourceImg");
  image.src="/manual/page?"+query;
  $("source").showModal();
  updateZoom(1);
}
let sourceZoom=1;
function updateZoom(value) {
  sourceZoom=Math.max(1,Math.min(3,Math.round(value*4)/4));
  $("sourceCanvas").dataset.zoom=String(Math.round(sourceZoom*100));
  $("zoomLabel").textContent=Math.round(sourceZoom*100)+"%";
  $("zoomOut").disabled=sourceZoom<=1;
  $("zoomIn").disabled=sourceZoom>=3;
}

$("zoomOut").onclick=()=>updateZoom(sourceZoom-.25);
$("zoomReset").onclick=()=>updateZoom(1);
$("zoomIn").onclick=()=>updateZoom(sourceZoom+.25);
$("closeSource").onclick=()=>$("source").close();
function headingAndText(container,title,text) {
  if (text) container.append(el("h3",title),el("p",text,"detail"));
}
function citedPage(label, item) {
  if (!item) return null;
  const source=shortManual(item.manual);
  const link=button(label+" · "+source+" · стр. "+item.pdf_page,()=>openPage(item),"ref source-link");
  link.setAttribute("aria-label",`${label}: ${item.manual} · стр. ${item.pdf_page}`);
  link.title=`${item.manual} · физическая страница ${item.pdf_page}`;
  return link;
}
function shortManual(manual) {
  const codes=["236-3902150-Б РЭ","236.01.01 РК","536.3902150 РЭ","536.01.02 РК"];
  const code=codes.find(value=>manual.includes(value));
  if(code)return code;
  if(manual.includes("ЗМЗ-5234.10"))return "РК ЗМЗ-5234.10, изд. 5";
  if(manual.includes("ЗМЗ-40904.10"))return "РЭ/ТО/РК ЗМЗ-40904.10/40905.10, изд. 10";
  return manual;
}
function quickFact(title, content) {
  const item=el("div",undefined,"quickfact");
  item.append(el("strong",title,"fact-label"),content);
  return item;
}
function showDiagnosis(response) {
  diagnosis=response; draft=null; $("draft").replaceChildren();
  const d=response.diagnostic, s=response.summary, box=$("verdict");
  box.replaceChildren(el("p",s.title,"status "+s.tone));
  box.append(el("p",`${d.vehicle_id||selected.vehicle_id} · ${d.session_id} · ${selected.engine}`,"case-context"));
  if(s.hypothesis) box.append(el("h3",s.hypothesis,"headline"));
  if(s.observation) box.append(el("p",s.observation,"detail"));
  headingAndText(box,s.classification_conflict?"Почему результат отклонён":"Риск",s.risk);
  const metrics=el("div",undefined,"metrics");
  if(d.confidence!=null) metrics.append(el("span","Уверенность: "+percent(d.confidence)));
  metrics.append(el("span","Качество: "+(quality[d.signal_quality]||d.signal_quality)));
  if(d.anomaly_score!=null) metrics.append(el("span","Отклонение: "+percent(d.anomaly_score)));
  if(s.classification_conflict){
    const raw=el("details");
    raw.append(el("summary","Исходные оценки модели"),metrics);
    box.append(raw);
  }else box.append(metrics);
  const evidence=s.evidence||[];
  const conflicting=evidence.filter(item=>item.source_conflict);
  const note=conflicting.find(item=>item.conflict_note)?.conflict_note;
  const basis=evidence.find(e=>!e.specification && e.pdf_page===53) || evidence.find(e=>!e.specification);
  const workEvidence=s.procedure || evidence.find(e=>e.operation) || null;
  const timingCheck=evidence.find(e=>e.pdf_page===276 && e.manual.includes("236.01.01") && s.hypothesis==="Возможен ранний впрыск топлива");
  const quick=el("div",undefined,"decision-summary "+s.tone);
  quick.append(quickFact(s.hypothesis?"Проверить первым":"Следующий шаг",el("p",s.next_step,"action")));
  const citations=el("div",undefined,"fact-citations");
  if(basis && !(note && basis.source_conflict)) citations.append(citedPage("Основание",basis));
  if(timingCheck) citations.append(citedPage("Проверка угла, п. 6.5.4", timingCheck));
  if(workEvidence && workEvidence!==basis && workEvidence!==timingCheck && !(note && workEvidence.source_conflict))
    citations.append(citedPage(timingCheck?"Сверка меток, п. 5.12.1":"Порядок проверки",workEvidence));
  if(s.specification) citations.append(citedPage("Номинал двигателя",s.specification));
  if(citations.childElementCount) quick.append(quickFact("Источник",citations));
  if(s.tone==="anomaly"){
    const parts=el("p",s.parts?.length?s.parts.join(", "):"Подтвержденных деталей нет.","detail");
    quick.append(quickFact("Подтвержденные детали",parts));
  }
  box.append(quick);
  if(s.inspection_kind) {
    const inspection=el("div");
    box.append(inspection);
    renderInspection(inspection,s.inspection_kind);
  }
  if(note){
    const notice=el("section",undefined,"conflict-turn");
    notice.setAttribute("aria-label","Расхождение в руководствах");
    notice.append(el("h3","Расхождение в руководствах"),el("p",note,"detail"),refs(conflicting));
    box.append(notice);
  }
  if(s.specification) headingAndText(box,"Норматив двигателя",s.specification.specification||s.specification.answer);
  if(workEvidence?.answer){
    const details=el("details");
    details.append(el("summary","Порядок проверки по руководству"),
      el("p",workEvidence.answer,"detail"));
    box.append(details);
  }
  const shown=new Set([basis,workEvidence,timingCheck,s.specification].filter(Boolean));
  const remaining=evidence.filter(e=>!shown.has(e) && !(note && e.source_conflict));
  if(remaining.length){
    const details=el("details",undefined,"more-sources");
    details.append(el("summary",`Другие страницы руководства (${remaining.length})`),refs(remaining));
    box.append(details);
  }
  if(s.context_sources?.length) box.append(refs(s.context_sources));
  if(s.quality_note) box.append(el("p",s.quality_note,"detail"));
  if(s.can_draft && !s.inspection_kind) box.append(button("Подготовить заявку",makeDraft,"primary action-btn draftbtn"));
  if(ticketAttempt) renderTicketAttempt();
  logDiagnosis(response);
  showHistory();
  refreshHandoffs(revision).catch(()=>{});
  focusResult(document.querySelector(".result"));
}
function findingLabel(record) {
  const labels={normal:"Проверка завершена. Заявка не требуется.",abnormal:"Сохранено: метки не совпали.",
    insulator_damaged:"Сохранено: повреждение изолятора подтверждено."};
  return (labels[record.finding]||"Результат осмотра сохранён.")+
    (record.measured_angle!=null?" Измеренный угол: "+record.measured_angle+"°.":"");
}
function renderInspection(box,kind) {
  const timing=kind==="timing_marks", saved=inspectionState?.inspection;
  const form=el("form"); form.id="inspectionForm";
  const field=el("fieldset");
  field.append(el("legend",timing?"Результат сверки меток":"Результат осмотра свечи"));
  for(const [value,label] of (timing?[["normal","Метки совпали"],["abnormal","Метки не совпали"]]:
    [["normal","Изолятор цел"],["insulator_damaged","Изолятор повреждён"]])) {
    const line=el("label"),radio=el("input");
    radio.type="radio";radio.name="finding";radio.value=value;radio.required=true;
    radio.checked=saved?.finding===value;
    line.append(radio,document.createTextNode(label));field.append(line);
  }
  if(timing) {
    const angle=el("input"),label=el("label","Измеренный угол, ° (если измерен)");
    angle.type="number";angle.step="any";angle.id="measuredAngle";angle.name="angle";
    angle.value=saved?.measured_angle??"";label.htmlFor=angle.id;field.append(label,angle);
  }
  const submit=el("button","Сохранить результат осмотра","action-btn");
  submit.type="submit";field.append(submit);form.append(field);
  box.replaceChildren(form);
  const result=el("div");box.append(result);
  if(saved) {
    result.append(el("p",findingLabel(saved),"detail"));
    if(inspectionState.draft_available) result.append(button("Подготовить заявку",makeDraft,"primary action-btn draftbtn"));
  }
  form.oninput=()=>{result.replaceChildren();draft=null;$("draft").replaceChildren();};
  form.onsubmit=event=>{
    event.preventDefault();
    const values=new FormData(form),angle=values.get("angle");
    const data={generation,finding:values.get("finding")};
    if(angle!=null && angle!=="")data.measured_angle=Number(angle);
    run(async()=>{
      const response=await api("inspection",data);
      return ()=>{
        inspectionState=response;draft=null;$("draft").replaceChildren();renderInspection(box,kind);
        refreshHandoffs(revision).catch(()=>{});
      };
    },"Сохраняю результат осмотра…");
  };
}
function makeDraft() {return prepareDraft();}
function prepareDraft(urgency=null, focusUrgency=false) {
  return run(async()=>{
    const currentRevision=revision;
    try {
      const res=await api("draft",{generation,urgency});
      return ()=>{
        showDraft(res,focusUrgency);
      };
    } catch(error) {
      if(currentRevision===revision && draft) {
        draft=null;
        $("draft").replaceChildren(el("p","Проверьте состав и срок ещё раз перед отправкой."),
          button("Обновить черновик",()=>prepareDraft(urgency),"action-btn"));
      }
      throw error;
    }
  },"Подготовка состава заявки…");
}
const urgencyLabels={
  high:"Высокий - до выпуска в рейс",
  medium:"Средний - на ближайшем ТО",
  low:"Низкий - следующая проверка"
};
const urgencyTerms={
  high:"До выпуска в рейс.", medium:"На ближайшем ТО. До осмотра машина под наблюдением.",
  low:"На следующей проверке."
};
function showDraft(res,focusUrgency=false) {
  draft=res; const p=res.payload, box=$("draft");
  if(res.state==="sent") {showReceipt(res.ticket_id);return;}
  box.replaceChildren(el("h2","Заявка на дефектовку"));
  box.append(el("p",p.vehicle_id+" · "+p.session_id+" · "+p.anomaly_type,"context"));
  headingAndText(box,"Заключение",p.conclusion);
  const field=el("div",undefined,"draft-urgency");
  const label=el("label","Срок дефектовки"); label.htmlFor="draftUrgency";
  const select=el("select"); select.id=label.htmlFor;
  for(const [value,name] of Object.entries(urgencyLabels)) select.add(option(name,value));
  select.value=p.urgency;
  select.setAttribute("aria-describedby","urgencyTerm urgencyAdvice");
  select.onchange=()=>prepareDraft(select.value,true);
  const term=el("p",urgencyTerms[p.urgency],"detail"); term.id="urgencyTerm";
  const advice=el("p",res.urgency_reason,"context"); advice.id="urgencyAdvice";
  field.append(label,select,term,advice); box.append(field);
  const list=el("ul");p.operations.forEach(w=>list.append(el("li",w)));box.append(el("h3","Работы"),list);
  headingAndText(box,"Запасные части",p.spare_parts.length ? p.spare_parts.join(", ") : "Перечень пуст.");
  box.append(refs(p.references));
  box.append(button("Подтвердить и отправить",sendTicket,"primary action-btn draftbtn"));
  if(focusUrgency) select.focus({preventScroll:true});
  else focusResult(box);
}
function sendTicket() {return run(async()=>{
  const r=await api("confirm",{generation,draft_id:draft.draft_id});
  return ()=>showReceipt(r.ticket_id);
},"Отправка в тестовую ТОиР…");}
function showReceipt(ticketId,focus=true) {
    ticketAttempt={state:"sent",ticket_id:ticketId};
    renderTicketAttempt();
    if(focus) {
      showHistory();refreshHandoffs(revision).catch(()=>{});focusResult($("draft").querySelector(".receipt"));
    }
}
function renderTicketAttempt() {
  if(ticketAttempt.state==="sent") {
    const ticketId=ticketAttempt.ticket_id;
    const receipt=el("p","Заявка принята · "+ticketId,"receipt");receipt.setAttribute("role","status");receipt.tabIndex=-1;
    $("draft").replaceChildren(receipt,el("p",selected.vehicle_id+" · "+$("session").value,"context"));
  } else {
    const message=ticketAttempt.state==="uncertain"
      ?"Отправка была начата. Сверьте результат в ТОиР перед дальнейшими действиями."
      :"ТОиР отклонила заявку. Проверьте причину в журнале рабочего места.";
    $("draft").replaceChildren(el("p",message,"detail"));
  }
  $("verdict").querySelector(".draftbtn")?.remove();
  const field=$("inspectionForm")?.querySelector("fieldset");
  if(field) field.disabled=true;
  draft=null;
}
function chatTurn(who,text,evidence,reply) {
  const turn=el("div",undefined,"turn");
  const words=chatInput.copy();
  turn.lang=chatInput.language();
  turn.append(el("b",who),el("p",text));
  if(reply?.source_conflict){
    turn.classList.add("conflict-turn");
    turn.firstChild.after(el("h3",words.conflict));
  }
  if(reply?.original_text) {
    const details=el("details");
    details.append(el("summary",words.original));
    for(const original of [reply.russian_question,reply.original_text]) {
      const paragraph=el("p",original);paragraph.lang="ru";details.append(paragraph);
    }
    turn.append(details);
  }
  if(evidence?.length)turn.append(refs(evidence));
  $("conversation").append(turn);$("conversation").scrollTop=$("conversation").scrollHeight;
}
$("askform").onsubmit=e=>{
  e.preventDefault(); const question=$("question").value.trim();
  if(!question||$("ask").disabled)return;
  const words=chatInput.copy(), language=chatInput.language(), sentGeneration=generation;
  chatTurn(words.you,question); $("question").value="";
  run(async()=>{
    let r;
    try {r=await api("ask",{generation,question,language});}
    catch(error) {if(!$("question").value && generation===sentGeneration) $("question").value=question; throw error;}
    return ()=>{
      if(r.kind==="diagnosis") showDiagnosis(r);
      else if(r.kind==="draft"){showDraft(r);chatTurn(words.mechanic,r.text||"Проверьте состав заявки и подтвердите отправку.");}
      else chatTurn(words.mechanic,r.text,r.evidence,r);
    };
  },words.progress);
};
function logDiagnosis(result) {
  const s=result.summary, d=result.diagnostic;
  const text=result.text||[s.title,s.hypothesis,s.quality_note,s.next_step].filter(Boolean).join(". ").replaceAll("..",".");
  chatTurn(chatInput.copy().mechanic,d.vehicle_id+" · "+d.session_id+"\n"+text,s.evidence?.slice(0,1));
}
$("diagnose").onclick=()=>run(async()=>{
  const r=await api("diagnose",{generation,language:chatInput.language()});
  return ()=>showDiagnosis(r);
},"Получаю результат проверки…");
$("vehicle").onchange=()=>{
  photoRevision++;
  $("vehicleSearch").value="";filterVehicles();
  $("plateState").textContent="";$("plateLookup").open=false;
  $("plateCandidates").hidden=true;$("platePhoto").value="";
  $("readPlate").disabled=true;$("confirmPlate").disabled=true;
  setVehicle();
};
$("vehicleSearch").oninput=filterVehicles;
$("session").onchange=changePair;
function showHistory(){
  const box=$("history"); box.replaceChildren();const rows=el("div",undefined,"rows");
  for(const s of selected.sessions){
    const row=el("div",undefined,"histrow");const track=el("div",undefined,"track");
    if(s.anomaly_score!=null){const fill=el("span");fill.style.width=percent(s.anomaly_score);track.append(fill);}
    track.setAttribute("aria-hidden","true");
    const labels=el("div",undefined,"history-labels");
    const state=s.classification_conflict?"ошибка классификации":(statuses[s.status]||s.status);
    labels.append(el("strong",s.session_id),el("small",date(s.checked_at)+" · "+state));
    row.append(labels,track,el("span",s.anomaly_score==null?"Сбой записи":percent(s.anomaly_score),"history-score"));
    rows.append(row);
  }
  box.append(el("p","Оценка отклонения по проверкам","context"),rows);
  if(!generation)return;
  const r=revision;api("receipts").then(data=>{if(r===revision&&data.length)box.append(el("h3","Заявки этой машины"),...data.map(item=>el("p",item.session_id+" · "+(item.ticket_id||item.state),"context")));}).catch(()=>{});
}
function viewFleet(active) {
  if(active){chatInput.reset();controls();}
  $("work").hidden=active;$("fleetview").hidden=!active;
  for(const [id,flag] of [["worktab",!active],["fleettab",active]]) {
    if(flag)$(id).setAttribute("aria-current","page");else $(id).removeAttribute("aria-current");
  }
  if(active)renderFleet(fleetBand);
}
function renderFleet(filter){
  fleetBand=filter;
  const latest=v=>[...v.sessions].sort((a,b)=>b.checked_at.localeCompare(a.checked_at))[0];
  const order={"Карантин":0,"Требует внимания":1,"Норма":2};
  const vlist=fleet.map(v=>({v,s:latest(v)})).sort((a,b)=>order[a.v.band]-order[b.v.band]||(b.s.anomaly_score??0)-(a.s.anomaly_score??0));
  $("fleetstats").replaceChildren(...["Все","Карантин","Требует внимания","Норма"].map(g=>{
    const count=vlist.filter(x=>g==="Все"||x.v.band===g).length;
    const b=button(g+" · "+count,()=>renderFleet(g)); b.setAttribute("aria-pressed",String(g===filter));return b;
  }));
  const query=fleetQuery.toLocaleLowerCase("ru-RU");
  const filtered=vlist.filter(x=>(filter==="Все"||x.v.band===filter)&&matchesVehicle(x.v,query));
  $("fleetCount").textContent=query?`Найдено машин: ${filtered.length} из ${fleet.length}`:`Показано машин: ${filtered.length}`;
  $("fleetlist").replaceChildren(...filtered.map(({v,s})=>{
    const b=button("",async()=>{viewFleet(false);$("vehicle").value=v.vehicle_id;await setVehicle();$("historyShortcut").click();},"fleetrow");
    const state=el("span",v.band,"fleet-status");
    state.dataset.tone=String(order[v.band]);
    const next=el("span",v.next_action,"fleet-next");
    b.append(el("strong",v.vehicle_id),el("small",v.name+" · "+v.engine),el("small",date(s.checked_at),"fleet-date"),state,next);return b;
  }));
  if(!filtered.length){
    $("fleetlist").append(el("p","Машин по этим условиям нет.","detail"),button("Сбросить поиск и фильтр",()=>{
      $("fleetSearch").value=fleetQuery="";renderFleet("Все");
    }));
  }
}
$("fleetSearch").oninput=()=>{fleetQuery=$("fleetSearch").value;renderFleet(fleetBand);};
$("worktab").onclick=()=>viewFleet(false);$("fleettab").onclick=()=>viewFleet(true);
(async()=>{
  try{
    fleet=await api("fleet");
    const saved=await api("selection");
    $("vehicle").replaceChildren(...fleet.map(v=>option(v.vehicle_id+" · "+v.name,v.vehicle_id)));
    filterVehicles();
    if (!fleet.length) return;
    if (saved) {
      $("vehicle").value=saved.vehicle_id;
      displayVehicle(saved.session_id);
      generation=saved.generation;
      await restoreWorkplace(revision);
      controls();
    } else {
      const demo=fleet.find(v=>v.vehicle_id==="M333YK47");
      if (demo) $("vehicle").value=demo.vehicle_id;
      displayVehicle(demo ? "S-0005" : null);
      await changePair();
    }
    for(const id of ["findVehicle","findPhoto","historyShortcut"]) $(id).disabled=false;
  }catch(e){message(e.message,true);}
})();
