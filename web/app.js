"use strict";
const $ = id => document.getElementById(id);
let fleet = [], selected, generation, revision = 0, diagnosis, draft, busy = false;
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
function message(text="", error=false) {
  $("message").textContent = text;
  $("message").className = error ? "error" : "";
}
function controls() {
  $("diagnose").disabled = busy || generation == null;
  $("ask").disabled = busy || generation == null;
  document.querySelectorAll("button.action-btn").forEach(b=>b.disabled=busy);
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
  const pair = {vehicle_id:selected.vehicle_id, session_id:$("session").value};
  generation = null; diagnosis = draft = null; busy = false;
  $("draft").replaceChildren(); $("conversation").replaceChildren();
  $("verdict").replaceChildren(el("p","Получите диагностику для выбранной проверки.","empty"));
  $("question").value = ""; message(); controls(); showHistory();
  // Preserve the order of pair selections even when the user changes quickly.
  selectionQueue = selectionQueue.catch(()=>{}).then(async ()=>{
    if (rev !== revision) return;
    const result = await api("select",pair);
    if (rev === revision) generation = result.generation;
  });
  try {await selectionQueue;} catch(e) { if(rev===revision) message(e.message,true); }
  controls();
}
function setVehicle() {
  selected = fleet.find(v=>v.vehicle_id===$("vehicle").value);
  const ordered = [...selected.sessions].sort((a,b)=>a.checked_at.localeCompare(b.checked_at));
  $("session").replaceChildren(...ordered.map(s=>option(date(s.checked_at)+" · "+s.session_id,s.session_id)));
  $("session").value = ordered.at(-1).session_id;
  $("context").textContent = selected.engine+" · "+selected.name+" · "+selected.garage;
  return changePair();
}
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
  const query = new URLSearchParams({manual:e.manual,page:String(e.pdf_page)});
  $("sourceTitle").textContent=e.manual+" · физическая страница "+e.pdf_page;
  $("sourceImg").src="/manual/page?"+query;
  $("pdfLink").href="/manual/file?manual="+encodeURIComponent(e.manual)+"#page="+e.pdf_page;
  $("source").showModal();
}
$("closeSource").onclick=()=>$("source").close();
function headingAndText(container,title,text) {
  if (text) container.append(el("h3",title),el("p",text,"detail"));
}
function showDiagnosis(response) {
  diagnosis=response; draft=null; $("draft").replaceChildren();
  const d=response.diagnostic, s=response.summary, box=$("verdict");
  box.replaceChildren(el("p",s.title,"status "+s.tone));
  box.append(el("h3",s.hypothesis||s.next_step,"headline"));
  if(s.observation) box.append(el("p",s.observation,"detail"));
  if(s.hypothesis){box.append(el("h3","Что проверить первым"),el("p",s.next_step,"action"));}
  if(s.specification) {
    headingAndText(box,"Норматив двигателя",s.specification.specification);
    box.append(refs([s.specification]));
  }
  box.append(refs(s.evidence.filter(e=>!e.specification)));
  if(s.procedure){
    const details=el("details");details.append(el("summary","Порядок проверки по руководству"),
      el("p",s.procedure.answer,"detail"),refs([s.procedure]));box.append(details);
  }
  headingAndText(box,"Риск",s.risk);
  if(d.status==="anomaly") headingAndText(box,"Запасные части",s.parts.length?s.parts.join(", "):"Замена деталей пока не обоснована.");
  const metrics=el("div",undefined,"metrics");
  metrics.append(el("span","Качество: "+(quality[d.signal_quality]||d.signal_quality)));
  if(d.anomaly_score!=null) metrics.append(el("span","Отклонение: "+percent(d.anomaly_score)));
  if(d.confidence!=null) metrics.append(el("span","Уверенность: "+percent(d.confidence)));
  box.append(metrics);
  if(s.quality_note) box.append(el("p",s.quality_note,"detail"));
  if(s.can_draft) box.append(button("Подготовить заявку",makeDraft,"action-btn draftbtn"));
  showHistory();
}
function makeDraft() {return run(async()=>{const res=await api("draft",{generation});return ()=>showDraft(res);},"Подготовка состава заявки…");}
function showDraft(res) {
  draft=res; const p=res.payload, box=$("draft");
  box.replaceChildren(el("h2","Заявка на дефектовку"));
  box.append(el("p",p.vehicle_id+" · "+p.session_id+" · "+p.anomaly_type,"context"));
  headingAndText(box,"Заключение",p.conclusion);
  headingAndText(box,"Приоритет",({low:"Низкий",medium:"Средний",high:"Высокий"})[p.urgency]+(res.urgency_reason ? ". "+res.urgency_reason : ""));
  const list=el("ul");p.operations.forEach(w=>list.append(el("li",w)));box.append(el("h3","Работы"),list);
  headingAndText(box,"Запасные части",p.spare_parts.length ? p.spare_parts.join(", ") : "Перечень пуст.");
  box.append(refs(p.references),button("Подтвердить и отправить",sendTicket,"primary action-btn draftbtn"));
  box.scrollIntoView({block:"nearest"});
}
function sendTicket() {return run(async()=>{
  const r=await api("confirm",{generation,draft_id:draft.draft_id});
  return ()=>{
    $("draft").replaceChildren(el("p","Заявка принята · "+r.ticket_id,"receipt"),el("p",selected.vehicle_id+" · "+$("session").value,"context"));
    $("verdict").querySelector(".draftbtn")?.remove();
    draft=null; showHistory();
  };
},"Отправка в тестовую ТОиР…");}
function chatTurn(who,text,evidence) {
  const turn=el("div",undefined,"turn"); turn.append(el("b",who),el("p",text)); if(evidence?.length)turn.append(refs(evidence));
  $("conversation").append(turn);$("conversation").scrollTop=$("conversation").scrollHeight;
}
$("askform").onsubmit=e=>{
  e.preventDefault(); const question=$("question").value.trim();
  if(!question||busy)return;
  chatTurn("Вы",question); $("question").value="";
  run(async()=>{const r=await api("ask",{generation,question});return ()=>{
    if(r.kind==="diagnosis"){showDiagnosis(r);chatTurn("Механик","Результат проверки обновлен.");}
    else if(r.kind==="draft"){showDraft(r);chatTurn("Механик","Проверьте состав заявки и подтвердите отправку.");}
    else chatTurn("Механик",r.text,r.evidence);
  };},"Проверяю по руководству двигателя…");
};
$("diagnose").onclick=()=>run(async()=>{const r=await api("diagnose",{generation});return ()=>showDiagnosis(r);},"Получаю результат проверки…");
$("vehicle").onchange=setVehicle;$("session").onchange=changePair;
function showHistory(){
  const box=$("history"); box.replaceChildren();const rows=el("div",undefined,"rows");
  for(const s of selected.sessions){
    const row=el("div",undefined,"histrow");const track=el("div",undefined,"track");
    if(s.anomaly_score!=null){const fill=el("span");fill.style.width=percent(s.anomaly_score);track.append(fill);}
    row.append(el("span",date(s.checked_at)),track,el("span",s.anomaly_score==null?"Сбой записи":percent(s.anomaly_score)));
    row.title=s.session_id+" · "+statuses[s.status]; rows.append(row);
  }
  box.append(el("p","Оценка отклонения по проверкам","context"),rows);
  if(!generation)return;
  const r=revision;api("receipts").then(data=>{if(r===revision&&data.length)box.append(el("h3","Заявки этой машины"),...data.map(item=>el("p",item.session_id+" · "+(item.ticket_id||item.state),"context")));}).catch(()=>{});
}
function viewFleet(active) {
  $("work").hidden=active;$("fleetview").hidden=!active;
  for(const [id,flag] of [["worktab",!active],["fleettab",active]]) {
    if(flag)$(id).setAttribute("aria-current","page");else $(id).removeAttribute("aria-current");
  }
  if(active)renderFleet("Все");
}
function renderFleet(filter){
  const latest=v=>[...v.sessions].sort((a,b)=>b.checked_at.localeCompare(a.checked_at))[0];
  const order={"Карантин":0,"Требует внимания":1,"Норма":2};
  const vlist=fleet.map(v=>({v,s:latest(v)})).sort((a,b)=>order[a.v.band]-order[b.v.band]||(b.s.anomaly_score??0)-(a.s.anomaly_score??0));
  $("fleetstats").replaceChildren(...["Все","Карантин","Требует внимания","Норма"].map(g=>{
    const count=vlist.filter(x=>g==="Все"||x.v.band===g).length;
    const b=button(g+" · "+count,()=>renderFleet(g)); b.setAttribute("aria-pressed",String(g===filter));return b;
  }));
  $("fleetlist").replaceChildren(...vlist.filter(x=>filter==="Все"||x.v.band===filter).map(({v,s})=>{
    const b=button("",async()=>{viewFleet(false);$("vehicle").value=v.vehicle_id;await setVehicle();document.querySelector(".history").open=true;},"fleetrow");
    b.append(el("strong",v.vehicle_id),el("small",v.name+" · "+v.engine),el("span",v.band));return b;
  }));
}
$("worktab").onclick=()=>viewFleet(false);$("fleettab").onclick=()=>viewFleet(true);
(async()=>{
  try{fleet=await api("fleet");$("vehicle").replaceChildren(...fleet.map(v=>option(v.vehicle_id+" · "+v.name,v.vehicle_id)));
    const preferred=fleet.find(v=>v.vehicle_id==="M333YK47");if(preferred)$("vehicle").value=preferred.vehicle_id;
    await setVehicle();
    if(preferred?.sessions.some(s=>s.session_id==="S-0005")){$("session").value="S-0005";await changePair();}
  }catch(e){message(e.message,true);}
})();
