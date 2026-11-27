"""Web entry point. An isolated workspace for each browser, three domain tools."""
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt
import pymupdf
from starlette.concurrency import run_in_threadpool

from .dialogue import observe_model, context_passages, describe, fleet_action, foreign_engine, plan_turn, question_kind, requires_table_check, unresolved_source_conflict
from .manuals import Manuals, is_yamz236_oil_pressure_question
from .torque import is_bearing_cap_torque_question
from .languages import localized_reply, russian_question
from .compatibility import fuel_classification_conflict, incompatibility
from .handoff import list_handoffs, save_handoff
from . import operational_log
from .plate import MAX_UPLOAD, read_plate
from .workflow import Workflow
from .inspections import has_actionable_operation, inspection_kind, timing_adjustment_evidence
from .valve_conflict import CONFLICT_ANSWER, is_yamz236_valve_timing_question


def fleet_band(session, engine=None):
    if session.get("classification_conflict") or fuel_classification_conflict(engine, session):
        return "Требует внимания"
    if session["status"] == "normal" and session["signal_quality"] != "bad":
        return "Норма"
    critical = (session["status"] == "anomaly" and session["signal_quality"] == "good"
                and session["anomaly_type"] in {"F02", "F03", "F10"}
                and (session.get("anomaly_score") or 0) >= 0.85
                and (session.get("confidence") or 0) >= 0.60)
    return "Карантин" if critical else "Требует внимания"

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "web"
MATERIALS = Path(os.getenv("MATERIALS_DIR", ROOT / "materials"))
MOCK = Path(os.getenv("MOCK_DIR", MATERIALS / "verified-mocks" / "neurodvs_hackathon_mock_2026-11-16"))
RUNTIME = Path(os.getenv("STATE_DIR", ROOT / "var"))
RUNTIME.mkdir(parents=True, exist_ok=True)
_index = None
_index_lock = threading.Lock()
_rooms = {}
_rooms_lock = threading.Lock()
_secret_path = RUNTIME / "session.key"
try:
    with _secret_path.open("xb") as _file:
        _file.write(secrets.token_bytes(32))
except FileExistsError:
    pass
_secret = _secret_path.read_bytes()

def page_key(manual, page):
    resource = f"manual-page\0{manual}\0{page}".encode()
    return hmac.new(_secret, resource, hashlib.sha256).hexdigest()


class CitedResponse(JSONResponse):
    def render(self, content):
        def add_keys(value):
            if isinstance(value, list):
                return [add_keys(item) for item in value]
            if isinstance(value, dict):
                fields = {key: add_keys(item) for key, item in value.items()}
                if isinstance(value.get("manual"), str) and type(value.get("pdf_page")) is int:
                    fields["page_key"] = page_key(value["manual"], value["pdf_page"])
                return fields
            return value
        return super().render(add_keys(content))


app = FastAPI(title="Цифровой механик", docs_url=None, redoc_url=None, openapi_url=None,
              default_response_class=CitedResponse)


class Pair(BaseModel):
    vehicle_id: str = Field(min_length=1, max_length=48)
    session_id: str = Field(min_length=1, max_length=48)


class Turn(BaseModel):
    generation: int


class LocalizedTurn(Turn):
    language: Literal["ru", "uz", "hi"] = "ru"


class Question(LocalizedTurn):
    question: str = Field(min_length=1, max_length=500)


class Confirmation(Turn):
    model_config = ConfigDict(extra="forbid")
    draft_id: str = Field(min_length=1, max_length=140)


class DraftRequest(Turn):
    model_config = ConfigDict(extra="forbid")
    urgency: Literal["low", "medium", "high"] | None = None


class InspectionSubmission(Turn):
    model_config = ConfigDict(extra="forbid")
    finding: str = Field(min_length=1, max_length=48)
    measured_angle: StrictFloat | StrictInt | None = None


class Room:
    def __init__(self, uid):
        self.flow = Workflow(MOCK / "data" / "vehicles.json", RUNTIME / (uid+".sqlite"),
                             os.getenv("MOCK_ML_URL", "http://127.0.0.1:8001"),
                             os.getenv("MOCK_TOIR_URL", "http://127.0.0.1:8002"))
        self.fleet = {v["vehicle_id"]: v for v in self.flow.vehicles()}
        saved = self.flow.current_selection()
        self.generation = saved["generation"] if saved else None
        self.vehicle = self.fleet[saved["vehicle_id"]] if saved else None
        self.session_id = saved["session_id"] if saved else None
        self.last_manual = None
        self.diagnostic = None
        self.evidence = []
        self.lock = threading.RLock()
        self.touched = time.monotonic()
        self.calls = deque()

    def check(self, generation):
        if self.generation != generation:
            raise ValueError("Выбор изменился. Получите диагностику для текущей проверки.")


def library():
    global _index
    with _index_lock:
        if _index is None:
            _index = Manuals(MATERIALS, RUNTIME / "manuals.sqlite")
    return _index


def _log_event(current, generation, event_type, metadata=None, *, vehicle_id=None, session_id=None):
    flow = getattr(current, "flow", None)
    recorder = getattr(flow, "record_event", None)
    if not callable(recorder):
        return
    if vehicle_id is None:
        vehicle_id = (getattr(current, "vehicle", None) or {}).get("vehicle_id")
    if session_id is None:
        session_id = getattr(current, "session_id", None)
    try:
        recorder(generation, vehicle_id, session_id, event_type, metadata or {})
    except Exception:
        pass


def _event_observer(current, generation, vehicle_id, session_id):
    def observe(event_type, metadata=None):
        _log_event(current, generation, event_type, metadata,
                   vehicle_id=vehicle_id, session_id=session_id)
    return observe


def _citations(rows):
    return [
        {"manual": row["manual"], "pdf_page": row["pdf_page"]}
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("manual"), str)
        and isinstance(row.get("pdf_page"), int) and not isinstance(row.get("pdf_page"), bool)
    ]


def _draft_block_reason(exc):
    message = str(exc).casefold()
    if "руковод" in message or "источник" in message or "операци" in message:
        return "missing_evidence"
    if "провер" in message or "диагност" in message or "замер" in message:
        return "ineligible_diagnosis"
    if "приоритет" in message:
        return "invalid_urgency"
    if "двигател" in message or "несовпад" in message or "класс" in message:
        return "engine_mismatch"
    if "неизвест" in message or "повторн" in message:
        return "uncertain_prior"
    return "validation"


@app.middleware("http")
async def browser_boundary(request: Request, call_next):
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail":"Запрос должен исходить из рабочего места механика."}, status_code=403)
        content_type = request.headers.get("content-type","").split(";",1)[0].lower()
        if request.url.path == "/api/plate-read" and content_type not in {"image/png","image/jpeg"}:
            return JSONResponse({"detail":"Выберите фотографию JPEG или PNG."}, status_code=415)
        if request.url.path not in {"/api/plate-read", "/api/transcribe"} and content_type != "application/json":
            return JSONResponse({"detail":"Ожидаются данные JSON."}, status_code=415)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def room(request, response):
    cookie = request.cookies.get("mechanic", "")
    uid, _, tag = cookie.partition(".")
    def sign(value):
        return hmac.new(_secret, value.encode(), hashlib.sha256).hexdigest()
    valid = len(uid)==32 and uid.isascii() and uid.isalnum() and hmac.compare_digest(sign(uid), tag.encode("ascii","ignore").decode())
    if not valid:
        if request.method != "GET":
            raise HTTPException(409, "Обновите страницу рабочего места.")
        uid = secrets.token_hex(16)
        response.set_cookie("mechanic", uid+"."+sign(uid), httponly=True, samesite="strict",
                            secure=request.url.scheme=="https", max_age=604800)
    with _rooms_lock:
        now = time.monotonic()
        for expired in [key for key, value in _rooms.items() if now-value.touched>7200]:
            del _rooms[expired]
        if uid not in _rooms:
            if len(_rooms)>=120:
                raise HTTPException(503, "Стенд занят. Попробуйте позднее.")
            _rooms[uid] = Room(uid)
        active = _rooms[uid]
        active.touched = now
        if request.method == "POST":
            while active.calls and now-active.calls[0]>60:
                active.calls.popleft()
            if len(active.calls)>=45:
                raise HTTPException(429, "Подождите минуту перед следующим действием.")
            active.calls.append(now)
        return active


@app.exception_handler(ValueError)
async def rejected(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(RuntimeError)
async def service_error(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.get("/api/fleet")
def fleet(request: Request, response: Response):
    current = room(request,response)
    keys = ("session_id","checked_at","status","signal_quality","anomaly_score")
    vehicles = []
    for v in current.fleet.values():
        latest = max(v["sessions"], key=lambda session: session["checked_at"])
        sessions = []
        for session in v["sessions"]:
            row = {k: session.get(k) for k in keys}
            row["classification_conflict"] = bool(fuel_classification_conflict(v["engine_model"], session))
            sessions.append(row)
        latest_conflict = fuel_classification_conflict(v["engine_model"], latest)
        latest_for_action = {**latest, "classification_conflict": bool(latest_conflict)}
        vehicles.append({
            "vehicle_id": v["vehicle_id"], "name": v.get("model") or v["make"],
            "engine": v["engine_model"], "garage": v["garage_no"],
            "band": fleet_band(latest, v["engine_model"]), "next_action": fleet_action(latest_for_action),
            "sessions": sessions,
        })
    return vehicles


@app.get("/api/selection")
def current_selection(request: Request, response: Response):
    current = room(request, response)
    with current.lock:
        if current.vehicle is None:
            return None
        return {"vehicle_id": current.vehicle["vehicle_id"], "session_id": current.session_id,
                "generation": current.generation}


@app.get("/api/receipts")
def receipts(request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        return current.flow.receipts(current.vehicle["vehicle_id"]) if current.vehicle else []


@app.get("/api/chat")
def get_chat(request: Request, response: Response, generation: int = Query(ge=0)):
    current = room(request, response)
    with current.lock:
        current.check(generation)
        vehicle_id = current.vehicle["vehicle_id"]
        session_id = current.session_id
        messages = operational_log.chat_messages(current.flow.db_path, vehicle_id, session_id)
    return {"vehicle_id": vehicle_id, "session_id": session_id, "messages": messages}


@app.get("/api/inspection")
def get_inspection(request: Request, response: Response, generation: int = Query(ge=0)):
    current = room(request, response)
    with current.lock:
        current.check(generation)
        return current.flow.inspection_state(generation)


@app.post("/api/inspection")
def save_inspection(body: InspectionSubmission, request: Request, response: Response):
    current = room(request, response)
    with current.lock:
        current.check(body.generation)
        result = current.flow.save_inspection(
            body.generation, body.finding, measured_angle=body.measured_angle,
        )
        vehicle_id = current.vehicle["vehicle_id"]
        session_id = current.session_id
        saved = result["inspection"]
        if saved is not None:
            save_handoff(
                RUNTIME, vehicle_id, session_id, "inspection_saved",
                finding=saved["finding"], inspection_kind=saved["kind"],
                citations=current.evidence,
            )
        return result


@app.get("/api/handoffs")
def handoffs(request: Request, response: Response):
    room(request, response)
    return {"items": list_handoffs(RUNTIME)}


@app.post("/api/plate-read")
async def plate_read(request: Request, response: Response):
    current = room(request, response)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_UPLOAD:
            raise HTTPException(413, "Уменьшите фотографию до 5 МБ.")
        data.extend(chunk)
    return await run_in_threadpool(read_plate, bytes(data), current.fleet.values())


@app.post("/api/select")
def select(body: Pair, request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        generation = current.flow.select(body.vehicle_id,body.session_id)
        current.generation = generation
        current.vehicle = current.fleet[body.vehicle_id]
        current.session_id = body.session_id
        current.last_manual = None
        current.diagnostic = None
        current.evidence = []
        return {"generation":generation}


@app.post("/api/transcribe")
async def transcribe(request: Request, response: Response, language: Literal["ru"]):
    from .speech import ALLOWED_MIME_TYPES, MAX_AUDIO_BYTES, transcribe_audio

    room(request, response)
    mime = request.headers.get("content-type", "").split(";")[0].lower()
    if mime not in ALLOWED_MIME_TYPES:
        raise HTTPException(415, "Формат аудио не поддерживается.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Запись слишком большая. Продиктуйте короткий вопрос.")
        data.extend(chunk)
    return {"text": await run_in_threadpool(transcribe_audio, bytes(data), language, mime)}


def diagnose(current, generation):
    with current.lock:
        try:
            current.check(generation)
        except ValueError:
            _log_event(current, getattr(current, "generation", None), "diagnosis.failed",
                       {"reason": "stale_generation", "duration_ms": 0})
            raise
        current.diagnostic = None
        current.evidence = []
        result = current.flow.diagnose(generation)
        engine = current.vehicle["engine_model"]
        evidence = []
        mismatch = incompatibility(engine, result) if result["signal_quality"] != "bad" else None
        fuel_conflict = fuel_classification_conflict(engine, result) if result["signal_quality"] != "bad" else None
        if result["status"] == "anomaly" and result["signal_quality"]!="bad" and not mismatch:
            evidence = library().diagnostic_evidence(engine,result)
            _log_event(current, generation, "evidence.retrieved", {
                "source": "diagnosis", "count": len(evidence), "citations": _citations(evidence),
            })
        if fuel_conflict:
            _log_event(current, generation, "classification.mismatch_guarded", {
                "guard": "fuel_classification", "anomaly_type": result.get("anomaly_type"),
                "outbound_post": False,
            })
            # Keep the raw ML response available for audit while the displayed
            # result carries no anomaly code, title, observation, or procedure.
            safe_result = {
                "vehicle_id": result.get("vehicle_id"), "session_id": result.get("session_id"),
                "status": "classification_conflict", "signal_quality": result.get("signal_quality"),
                "anomaly_type": None, "anomaly_title": None,
                "anomaly_score": result.get("anomaly_score"), "confidence": result.get("confidence"),
                "classification_conflict": True, "classification_conflict_reason": fuel_conflict,
            }
            current.diagnostic = safe_result
            summary = describe(safe_result, [])
            _set_diagnosis_context(current, generation, [], None)
            _save_diagnosis_handoff(current, generation, safe_result, summary, classification_conflict=True)
            return {"diagnostic": safe_result, "ml_result": result, "summary": summary}
        current.diagnostic = result
        current.evidence = evidence
        summary = describe(result,evidence)
        kind = None if mismatch else inspection_kind(engine, result, evidence)
        if kind:
            summary["inspection_kind"] = kind
            summary["can_draft"] = False
        else:
            summary["can_draft"] = bool(summary.get("can_draft") and has_actionable_operation(evidence))
        _set_diagnosis_context(current, generation, evidence if not mismatch else [], kind)
        if mismatch:
            _log_event(current, generation, "classification.mismatch_guarded", {
                "guard": "engine_symptom", "anomaly_type": result.get("anomaly_type"),
                "outbound_post": False,
            })
            summary.update(title="Класс ML требует проверки", hypothesis="", risk=mismatch,
                           next_step="Сверьте модель двигателя и передайте расхождение специалисту диагностики.",
                           quality_note="", can_draft=False)
            if engine=="ЯМЗ-236М2" and "шестерни" in mismatch:
                summary["context_sources"] = [{"manual":"236.01.01 РК (2014, 287 стр.)","pdf_page":p} for p in (12,245)]
        _save_diagnosis_handoff(
            current, generation, result, summary,
            classification_conflict=bool(mismatch),
        )
        return {"diagnostic":{k:v for k,v in result.items() if k!="description"},
                "summary":summary}


def _set_diagnosis_context(current, generation, evidence, kind):
    flow = getattr(current, "flow", None)
    setter = getattr(flow, "set_diagnosis_context", None)
    if callable(setter):
        setter(generation, evidence, kind)


def _save_diagnosis_handoff(current, generation, diagnostic, summary, *, classification_conflict=False):
    flow = getattr(current, "flow", None)
    if not getattr(flow, "db_path", None):
        return
    vehicle_id = diagnostic.get("vehicle_id")
    session_id = diagnostic.get("session_id")
    if not isinstance(vehicle_id, str) or not isinstance(session_id, str):
        return
    status = "classification_conflict" if classification_conflict else diagnostic.get("status")
    citations = [] if classification_conflict else summary.get("evidence", [])
    save_handoff(
        RUNTIME, vehicle_id, session_id, "diagnosis", status=status,
        anomaly_code=diagnostic.get("anomaly_type"),
        signal_quality=diagnostic.get("signal_quality"),
        next_action=summary.get("next_step"), citations=citations,
    )


def _diagnosis_message(result):
    summary = result.get("summary") or {}
    diagnostic = result.get("diagnostic") or {}
    text = result.get("text") or ". ".join(
        part for part in (summary.get("title"), summary.get("hypothesis"),
                          summary.get("quality_note"), summary.get("next_step")) if part
    ).replace("..", ".")
    prefix = " · ".join(value for value in (diagnostic.get("vehicle_id"), diagnostic.get("session_id")) if value)
    return (prefix + "\n" if prefix else "") + text


def _persist_button_diagnosis(current, generation, result):
    flow = getattr(current, "flow", None)
    db_path = getattr(flow, "db_path", None)
    if not db_path:
        return
    diagnostic = result.get("diagnostic") or {}
    vehicle_id, session_id = diagnostic.get("vehicle_id"), diagnostic.get("session_id")
    if not isinstance(vehicle_id, str) or not isinstance(session_id, str):
        return
    summary = result.get("summary") or {}
    evidence = summary.get("evidence") or []
    cited = _citations(evidence[:1])
    source_conflict = bool(summary.get("source_conflict") or any(
        isinstance(item, dict) and item.get("source_conflict") for item in evidence
    ))
    critical_gap = diagnostic.get("status") == "anomaly" and not any(
        isinstance(item, dict) and item.get("operation") for item in evidence
    )
    operational_log.append_chat_turn(
        db_path, generation, vehicle_id, session_id, "", _diagnosis_message(result), cited, "diagnosis",
        critical=diagnostic.get("status") == "anomaly" or diagnostic.get("status") == "classification_conflict",
        critical_gap=critical_gap,
        review_required=source_conflict or critical_gap,
        review_reason="source_conflict" if source_conflict else ("unsupported_critical" if critical_gap else None),
        turn_id=f"diagnosis-{generation}",
    )


@app.post("/api/diagnose")
def diagnosis(body: LocalizedTurn, request: Request, response: Response):
    current = room(request,response)
    result = localized_reply({"kind":"diagnosis", **diagnose(current,body.generation)}, body.language, RUNTIME)
    with current.lock:
        current.check(body.generation)
        _persist_button_diagnosis(current, body.generation, result)
    return result


def draft(current, generation, urgency=None):
    with current.lock:
        try:
            current.check(generation)
            if not current.diagnostic or not describe(current.diagnostic,current.evidence)["can_draft"]:
                if not inspection_kind(
                    current.vehicle["engine_model"], current.diagnostic, current.evidence,
                ):
                    raise ValueError("Для заявки требуется пригодная проверка с подтверждённой операцией.")
            state = current.flow.inspection_state(generation)
            inspection = state["inspection"]
            if inspection is not None and not state["draft_available"]:
                raise ValueError("Сохранённый результат осмотра не требует ремонта.")
            evidence = list(current.evidence)
            if inspection and inspection["kind"] == "timing_marks":
                candidate = timing_adjustment_evidence(
                    current.vehicle["engine_model"], current.diagnostic, library()._paths,
                )
                if not candidate:
                    raise ValueError("Руководство не подтверждает регулировку меток для этой проверки.")
                evidence.extend(candidate)
            elif inspection and inspection["kind"] == "spark_insulator":
                candidate = library().ignition_parts(current.vehicle["engine_model"], current.diagnostic)
                if not candidate:
                    raise ValueError("Руководство не подтверждает замену для сохранённого результата осмотра.")
                evidence.extend(candidate)
            result = current.flow.draft(generation, current.diagnostic, evidence, urgency=urgency)
        except (ValueError, RuntimeError) as exc:
            _log_event(current, getattr(current, "generation", generation), "ticket.draft_blocked", {
                "reason": "stale_generation" if "выбор изменился" in str(exc).casefold() else _draft_block_reason(exc),
                "outbound_post": False,
            })
            raise
        return result


@app.post("/api/draft")
def preview(body: DraftRequest, request: Request, response: Response):
    current = room(request, response)
    with current.lock:
        result = draft(current, body.generation, body.urgency)
        state = current.flow.inspection_state(body.generation)
        inspection = state["inspection"]
        if inspection is not None:
            citations = [
                *current.evidence,
                *result.get("payload", {}).get("references", []),
            ]
            save_handoff(
                RUNTIME, current.vehicle["vehicle_id"], current.session_id,
                "inspection_saved", finding=inspection["finding"],
                inspection_kind=inspection["kind"], citations=citations,
            )
        return result


@app.post("/api/confirm")
def confirm(body: Confirmation, request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        try:
            current.check(body.generation)
        except ValueError:
            _log_event(current, getattr(current, "generation", None), "ticket.confirm_blocked", {
                "reason": "stale_generation", "outbound_post": False,
            })
            raise
        receipt = current.flow.confirm(body.generation, body.draft_id)
        if isinstance(receipt.get("ticket_id"), str):
            save_handoff(
                RUNTIME, current.vehicle["vehicle_id"], current.session_id,
                "sent", ticket_id=receipt["ticket_id"],
            )
        return receipt


def history_answer(current, locale="ru"):
    from .history import build_history_answer

    return build_history_answer(current.vehicle, current.session_id,
                                current.flow.receipts(current.vehicle["vehicle_id"]), locale)


TRAVEL_ANSWER = {"text":"Данных для разрешения перегона своим ходом недостаточно. Согласуйте решение со специалистом ОТК.", "evidence":[], "mode":"guard"}


_TYRE_TERMS = re.compile(r"(?<!\w)(?:шин\w*|покрыш\w*|tyres?|tires?|shina\w*|टायर\w*)(?!\w)", re.I)
_MODEL_FALLBACK_TEXT = {
    "ru": "Не удалось подтвердить ответ для выбранного двигателя. Уточните узел и условия вопроса (для числового значения - режим измерения) и повторите запрос.",
    "uz": "Tanlangan dvigatel uchun javobni tasdiqlab bo'lmadi. Uzel va savol shartlarini (sonli qiymat so'ralganda - o'lchov rejimini) aniqlashtirib, savolni qayta yuboring.",
    "hi": "चुने गए इंजन के लिए उत्तर की पुष्टि नहीं हो सकी। पुर्जे और प्रश्न की परिस्थितियाँ स्पष्ट करें (संख्यात्मक मान के लिए मापन की स्थिति भी), फिर सवाल भेजें।",
}
_CRITICAL_QUESTION = re.compile(
    r"масл\w{0,12}\s+давлен|давлен\w{0,12}|момент\w{0,12}\s+(?:затяж|сопротив)|"
    r"затяж\w{0,12}|крутящ\w{0,12}|зазор\w{0,12}|допуск\w{0,12}|норматив\w{0,12}|"
    r"тормоз\w{0,12}|топлив\w{0,12}|впрыск\w{0,12}|угол\w{0,12}|регулиров\w{0,12}|"
    r"перегрев\w{0,12}|перегруз\w{0,12}|своим ходом|можно\s+ли\s+ехат|рейс|выпуск",
    re.I,
)
_CRITICAL_GAP_MODES = {
    "search", "unavailable", "busy", "page_review", "unresolved_conflict", "source_conflict",
    "scope", "guard", "classification_conflict", "ocr_navigation",
}
_TYRE_FALLBACK_TEXT = {
    "ru": "Уточните полную маркировку шины и что именно нужно найти. Сверьте значение по табличке автомобиля или руководству выбранной машины.",
    "uz": "Shinaning to'liq belgisi va aynan qaysi ma'lumot kerakligini yozing. Qiymatni tanlangan avtomobil yorlig'i yoki qo'llanmasidan tekshiring.",
    "hi": "टायर की पूरी मार्किंग और कौन-सी जानकारी चाहिए, यह बताएँ। चुने गए वाहन के लेबल या पुस्तिका से मान जाँचें।",
}


def _model_fallback(question, mode, language="ru"):
    text_by_language = _TYRE_FALLBACK_TEXT if _TYRE_TERMS.search(question) else _MODEL_FALLBACK_TEXT
    return {
        "text": text_by_language.get(language, text_by_language["ru"]),
        "evidence": [],
        "mode": mode,
    }


def scan_pages(engine, question):
    hits = library().search_ocr_pages(engine, question, limit=2)
    if hits:
        return {"text":"На сканах найдены похожие подписи. Сверьте обозначение и модификацию по оригиналу. "
                       "Распознанная подпись служит для поиска страницы.",
                "evidence":hits, "mode":"ocr_navigation"}
    return None


@app.post("/api/ask")
def ask(body: Question, request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        current.check(body.generation)
        observer = _event_observer(current, body.generation, current.vehicle["vehicle_id"], current.session_id)
    with observe_model(observer):
        return _answer_in_room(body, current)


def _answer_in_room(body, current):
    translated = russian_question(body.question, body.language, RUNTIME)
    russian = body.model_copy(update={"question": translated})
    reply = answer_question(russian, current)
    if reply.get("mode") == "history" and body.language != "ru":
        with current.lock:
            current.check(body.generation)
            result = dict(history_answer(current, body.language), original_text=reply["text"])
    elif body.language != "ru" and reply.get("mode") in {"unavailable", "busy", "search"} and not reply["evidence"]:
        result = dict(_model_fallback(translated, reply["mode"], body.language), original_text=reply["text"])
    else:
        result = localized_reply(reply, body.language, RUNTIME)
    with current.lock:
        current.check(body.generation)
        evidence = result.get("evidence") or result.get("summary", {}).get("evidence") or []
        mode = result.get("mode") or result.get("kind")
        _log_event(current, body.generation, "answer.returned", {
            "result_mode": mode,
            "count": len(evidence), "citations": _citations(evidence),
        })
        db_path = getattr(getattr(current, "flow", None), "db_path", None)
        if db_path:
            conflict = bool(result.get("source_conflict") or mode in {"source_conflict", "unresolved_conflict"})
            critical = (question_kind(translated) == "travel" or bool(_CRITICAL_QUESTION.search(translated))
                        or conflict or mode == "classification_conflict")
            critical_gap = critical and (mode in _CRITICAL_GAP_MODES or (conflict and not evidence))
            review_required = conflict or critical_gap
            review_reason = "source_conflict" if conflict else ("unsupported_critical" if critical_gap else None)
            operational_log.append_chat_turn(
                db_path, body.generation, current.vehicle["vehicle_id"], current.session_id,
                body.question, _chat_response_text(result), _citations(evidence), mode,
                critical=critical, critical_gap=critical_gap,
                review_required=review_required, review_reason=review_reason,
            )
    if body.language != "ru":
        result["russian_question"] = translated
    return result


def _chat_response_text(result):
    if result.get("kind") == "diagnosis":
        return _diagnosis_message(result)
    if result.get("kind") == "draft":
        return result.get("text") or "Проверьте состав заявки и подтвердите отправку."
    text = result.get("text")
    return text if isinstance(text, str) else ""


def answer_question(body, current):
    with current.lock:
        current.check(body.generation)
        engine = current.vehicle["engine_model"]
        if foreign_engine(engine, body.question):
            return {"text":f"Сейчас выбрана машина с двигателем {engine}. Для вопроса по другой модификации выберите соответствующую машину.", "evidence":[], "mode":"scope"}
        explicit = question_kind(body.question)
        if explicit == "history":
            return history_answer(current)
        if explicit == "diagnose":
            return {"kind":"diagnosis", **diagnose(current, body.generation)}
        if explicit == "travel":
            return TRAVEL_ANSWER
        diagnostic = current.diagnostic
        if not diagnostic:
            diagnostic = next((row for row in current.vehicle.get("sessions", ())
                               if row.get("session_id") == current.session_id), {})
        conflict_reason = (diagnostic.get("classification_conflict_reason")
                           if diagnostic.get("classification_conflict")
                           else fuel_classification_conflict(engine, diagnostic))
        if conflict_reason:
            return {"text": conflict_reason, "evidence": [], "mode": "classification_conflict",
                    "classification_conflict": True}
        if is_yamz236_valve_timing_question(engine, body.question):
            conflict_evidence = library().search(engine, body.question, limit=3)
            if conflict_evidence:
                current.last_manual = {"question":body.question}
                return {"text":CONFLICT_ANSWER, "evidence":conflict_evidence,
                        "mode":"source_conflict", "source_conflict":True}
            return unresolved_source_conflict(body.question) or {
                "text":"Страницы, подтверждающие обе формулировки, сейчас не прошли проверку. "
                       "Не применяйте правило по ожиданию 15 минут без уточнения у специалиста или изготовителя.",
                "evidence":[], "mode":"unresolved_conflict",
            }
        if engine == "ЯМЗ-236М2" and (
            is_bearing_cap_torque_question(body.question) or is_yamz236_oil_pressure_question(body.question)
        ):
            entries = library().search(engine, body.question, limit=4)
            if entries and entries[0].get("verified_conflict"):
                current.last_manual = {"question": body.question}
                return {
                    "text": entries[0]["answer"], "evidence": entries,
                    "mode": "manual_conflict", "source_conflict": True,
                }
            return {
                "text": "Не удалось подтвердить все страницы для этой операции. "
                        "Сверьте редакцию руководства и обозначение двигателя на табличке.",
                "evidence": [], "mode": "page_review",
            }
        reported_conflict = unresolved_source_conflict(body.question)
        if reported_conflict:
            return reported_conflict
        context = {"машина":current.vehicle["vehicle_id"], "замер":current.session_id,
                   "статус":diagnostic.get("status"), "признак":diagnostic.get("anomaly_title")}
        prior = current.last_manual
        found = context_passages(body.question, diagnostic, current.evidence)
    if not found:
        found = library().search(engine,body.question,limit=5)
    image_request = re.search(r"черт[её]ж|рисунок|схем[ауы]", body.question, flags=re.I)
    if image_request and not any(row.get("answer") or row.get("source_type") == "manual_visual_transcription" for row in found):
        # Search the part designation without conversational words when the
        # mechanic explicitly asks to locate its original drawing.
        designation = re.search(r"\b\d{3,5}[-.]\d{4,8}(?:-[А-ЯA-Z0-9]+)?\b", body.question, flags=re.I)
        navigation = scan_pages(engine, designation[0] if designation else body.question)
        if navigation and designation:
            wanted = designation[0].casefold()
            navigation["evidence"] = [item for item in navigation["evidence"] if wanted in item["quote"].casefold()]
        if navigation and navigation["evidence"]:
            return navigation
    if prior and len(body.question.split()) <= 6:
        context["прошлый_вопрос"] = prior["question"]
        if not found:
            found = library().search(engine, prior["question"] + " " + body.question, limit=5)
    kind, answer, mode = plan_turn(body.question, engine, found, context, RUNTIME)
    with current.lock:
        current.check(body.generation)
        if kind == "travel":
            return TRAVEL_ANSWER
        if kind == "diagnose":
            return {"kind":"diagnosis", **diagnose(current,body.generation)}
        if kind == "draft":
            return {"kind":"draft", **draft(current,body.generation)}
        if kind == "history":
            return history_answer(current)
        if answer:
            if requires_table_check(body.question, answer):
                return {"text":"Нашел страницу по этому узлу. Точное значение для выбранной модификации "
                               "требует сверки строки, единиц и условий в оригинале.",
                        "mode":"page_review","evidence":[answer]}
            current.last_manual = {"question":body.question}
            return {"text":answer.get("answer") or ("Фрагмент руководства: " + answer["quote"]),
                    "evidence":[answer], "mode":mode}
        if mode == "model":
            mode = "unavailable" if found else "search"
        return _model_fallback(body.question, mode)


@app.get("/manual/page")
def page(manual: str = Query(max_length=250), page: int = Query(ge=1, le=2500),
         key: str = Query(default="", max_length=64)):
    if not hmac.compare_digest(page_key(manual, page).encode(), key.encode()):
        raise HTTPException(404, "Страница не найдена.")
    try:
        path = library().path_for(manual)
    except (KeyError,ValueError):
        raise HTTPException(404,"Руководство не найдено.")
    with pymupdf.open(path) as pdf:
        if page>len(pdf):
            raise HTTPException(404,"Страница не найдена.")
        data = pdf[page-1].get_pixmap(matrix=pymupdf.Matrix(1.45,1.45), alpha=False).tobytes("png")
    return Response(data,media_type="image/png",headers={"Cache-Control":"private, max-age=86400"})


@app.get("/health")
def health():
    return {"status":"ok", "revision":os.getenv("RELEASE_REVISION","local")}


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


app.mount("/assets",StaticFiles(directory=STATIC),name="assets")
