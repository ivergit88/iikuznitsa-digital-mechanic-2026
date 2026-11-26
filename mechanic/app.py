"""Web entry point. An isolated workspace for each browser, three domain tools."""
import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import pymupdf

from .dialogue import describe, foreign_engine, question_kind, rank_with_model
from .manuals import Manuals
from .workflow import Workflow


def fleet_band(session):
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

app = FastAPI(title="Цифровой механик", docs_url=None, redoc_url=None, openapi_url=None)


class Pair(BaseModel):
    vehicle_id: str = Field(min_length=1, max_length=48)
    session_id: str = Field(min_length=1, max_length=48)


class Turn(BaseModel):
    generation: int


class Question(Turn):
    question: str = Field(min_length=1, max_length=500)


class Confirmation(Turn):
    draft_id: str = Field(min_length=1, max_length=140)


class Room:
    def __init__(self, uid):
        self.flow = Workflow(MOCK / "data" / "vehicles.json", RUNTIME / (uid+".sqlite"),
                             os.getenv("MOCK_ML_URL", "http://127.0.0.1:8001"),
                             os.getenv("MOCK_TOIR_URL", "http://127.0.0.1:8002"))
        self.fleet = {v["vehicle_id"]: v for v in self.flow.vehicles()}
        self.generation = None
        self.vehicle = None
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


@app.middleware("http")
async def browser_boundary(request: Request, call_next):
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail":"Запрос должен исходить из рабочего места механика."}, status_code=403)
        if not request.headers.get("content-type","").lower().startswith("application/json"):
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
    return [{"vehicle_id":v["vehicle_id"], "name":v.get("model") or v["make"], "engine":v["engine_model"], "garage":v["garage_no"],
             "band":fleet_band(max(v["sessions"], key=lambda s:s["checked_at"])),
             "sessions":[{k:s.get(k) for k in keys} for s in v["sessions"]]} for v in current.fleet.values()]


@app.get("/api/receipts")
def receipts(request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        return current.flow.receipts(current.vehicle["vehicle_id"]) if current.vehicle else []


@app.post("/api/select")
def select(body: Pair, request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        generation = current.flow.select(body.vehicle_id,body.session_id)
        current.generation = generation
        current.vehicle = current.fleet[body.vehicle_id]
        current.diagnostic = None
        current.evidence = []
        return {"generation":generation}


def diagnose(current, generation):
    with current.lock:
        current.check(generation)
        current.diagnostic = None
        current.evidence = []
        result = current.flow.diagnose(generation)
        engine = current.vehicle["engine_model"]
        evidence = []
        if result["status"] == "anomaly" and result["signal_quality"]!="bad":
            evidence = library().diagnostic_evidence(engine,result)
        current.diagnostic = result
        current.evidence = evidence
        return {"diagnostic":{k:v for k,v in result.items() if k!="description"},
                "summary":describe(result,evidence)}


@app.post("/api/diagnose")
def diagnosis(body: Turn, request: Request, response: Response):
    return diagnose(room(request,response),body.generation)


def draft(current,generation):
    with current.lock:
        current.check(generation)
        if not current.diagnostic or not describe(current.diagnostic,current.evidence)["can_draft"]:
            raise ValueError("Для заявки требуется пригодная проверка с подтвержденной операцией.")
        return current.flow.draft(generation,current.diagnostic,current.evidence)


@app.post("/api/draft")
def preview(body: Turn, request: Request, response: Response):
    return draft(room(request,response),body.generation)


@app.post("/api/confirm")
def confirm(body: Confirmation, request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        current.check(body.generation)
        return current.flow.confirm(body.generation,body.draft_id)


@app.post("/api/ask")
def ask(body: Question, request: Request, response: Response):
    current = room(request,response)
    with current.lock:
        current.check(body.generation)
        engine = current.vehicle["engine_model"]
        if foreign_engine(engine, body.question):
            return {"text":f"Сейчас выбрана машина с двигателем {engine}. Для вопроса по другой модификации выберите соответствующую машину.", "evidence":[], "mode":"scope"}
        kind = question_kind(body.question)
        if kind == "diagnose":
            return {"kind":"diagnosis", **diagnose(current,body.generation)}
        if kind == "draft":
            return {"kind":"draft", **draft(current,body.generation)}
        if kind == "history":
            sessions = current.vehicle["sessions"]
            statuses = {"normal":"норма","anomaly":"отклонение","check_failed":"повторить запись"}
            history = [f"{s['session_id']} - {statuses.get(s['status'],s['status'])}" for s in sessions]
            sent = current.flow.receipts(current.vehicle["vehicle_id"])
            history.extend(f"{r['session_id']} - {r.get('ticket_id') or r['state']}" for r in sent)
            return {"text":"Проверки и заявки этой машины\n"+"\n".join(history), "evidence":[]}
    found = library().search(engine,body.question,limit=5)
    if kind == "travel":
        return {"text":"Данных для разрешения перегона своим ходом недостаточно. Согласуйте решение со специалистом ОТК.", "evidence":[], "mode":"guard"}
    answer, mode = rank_with_model(body.question,engine,found,RUNTIME)
    if answer:
        return {"text":answer.get("answer") or answer["quote"], "evidence":[answer], "mode":mode}
    message = "В руководстве выбранного двигателя подтвержденный ответ не найден. Уточните узел и условия проверки."
    if mode in {"unavailable","busy"}:
        message = "Модель занята или недоступна. Ниже найденные страницы для ручной сверки."
        return {"text":message, "evidence":found[:2], "mode":mode}
    return {"text":message, "evidence":[], "mode":mode}


@app.get("/manual/page")
def page(manual: str = Query(max_length=250), page: int = Query(ge=1, le=2500)):
    try:
        path = library().path_for(manual)
    except (KeyError,ValueError):
        raise HTTPException(404,"Руководство не найдено.")
    with pymupdf.open(path) as pdf:
        if page>len(pdf):
            raise HTTPException(404,"Страница не найдена.")
        data = pdf[page-1].get_pixmap(matrix=pymupdf.Matrix(1.45,1.45), alpha=False).tobytes("png")
    return Response(data,media_type="image/png",headers={"Cache-Control":"public, max-age=86400"})


@app.get("/manual/file")
def manual_file(manual: str = Query(max_length=250)):
    try:
        path = library().path_for(manual)
    except (KeyError,ValueError):
        raise HTTPException(404,"Руководство не найдено.")
    return FileResponse(path,media_type="application/pdf")


@app.get("/health")
def health():
    return {"status":"ok", "revision":os.getenv("RELEASE_REVISION","local")}


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


app.mount("/assets",StaticFiles(directory=STATIC),name="assets")
