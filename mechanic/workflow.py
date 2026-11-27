"""Guarded ML and ТОиР workflow for a single mechanic workspace.

Each browser workspace owns a Workflow instance and SQLite file. Draft contents,
the selected generation, and every ticket attempt live in SQLite so a restart or
a repeated confirmation cannot silently create another request.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
import time

import httpx
from .dialogue import describe
from .compatibility import incompatibility
from . import operational_log

LOG = logging.getLogger(__name__)
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_ANOMALY_TYPE = re.compile(r"^F(?:0[1-9]|1[0-4])$")
_URGENCIES = {"low", "medium", "high"}


def _lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


class Workflow:
    """A durable single-mechanic workflow bound to one selected pair at a time."""

    def __init__(self, vehicles_path: Path, db_path: Path, ml_url: str, toir_url: str):
        self.vehicles_path = Path(vehicles_path)
        self.db_path = Path(db_path)
        self.ml_url = ml_url.rstrip("/")
        self.toir_url = toir_url.rstrip("/")
        self._lock = _lock_for(self.db_path)
        try:
            with self.vehicles_path.open("r", encoding="utf-8") as stream:
                data = json.load(stream)
            self._vehicles = data["vehicles"]
            if not isinstance(self._vehicles, list):
                raise ValueError("список машин должен быть массивом")
            self._by_id = {row["vehicle_id"]: row for row in self._vehicles}
            if len(self._by_id) != len(self._vehicles):
                raise ValueError("идентификаторы машин повторяются")
        except (OSError, KeyError, TypeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("Не удалось прочитать список машин.") from exc
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflow_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                INSERT OR IGNORE INTO workflow_state(key, value) VALUES ('generation', '0');
                INSERT OR IGNORE INTO workflow_state(key, value) VALUES ('vehicle_id', '');
                INSERT OR IGNORE INTO workflow_state(key, value) VALUES ('session_id', '');
                CREATE TABLE IF NOT EXISTS diagnoses (
                    generation INTEGER PRIMARY KEY,
                    vehicle_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS drafts (
                    draft_id TEXT PRIMARY KEY,
                    generation INTEGER NOT NULL,
                    vehicle_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    diagnosis_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('draft','revoked','sending','sent','uncertain','rejected')),
                    ticket_id TEXT,
                    error TEXT,
                    urgency_choice TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE INDEX IF NOT EXISTS drafts_vehicle_created
                    ON drafts(vehicle_id, created_at);
                """
            )
            operational_log.ensure_schema(db)
            # Existing local workspaces may have drafts made before mechanic
            # urgency choices were persisted. Preserve those drafts as policy
            # recommendations by adding a nullable source field.
            with self._transaction(db):
                draft_columns = {row["name"] for row in db.execute("PRAGMA table_info(drafts)")}
                if "urgency_choice" not in draft_columns:
                    db.execute("ALTER TABLE drafts ADD COLUMN urgency_choice TEXT")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=12, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=12000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _connection(self):
        db = self._connect()
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _transaction(self, db: sqlite3.Connection, immediate: bool = True):
        db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise

    @staticmethod
    def _state(db: sqlite3.Connection, key: str) -> str:
        row = db.execute("SELECT value FROM workflow_state WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise RuntimeError("Состояние рабочего места недоступно.")
        return row["value"]

    def record_event(
        self,
        generation: int | None,
        vehicle_id: str | None,
        session_id: str | None,
        event_type: str,
        metadata: dict | None = None,
        *,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        """Write a sanitized observational event without changing workflow results."""
        try:
            operational_log.append_event(
                self.db_path, generation, vehicle_id, session_id, event_type, metadata,
                connection=connection,
            )
        except Exception:
            # Observability must not change a diagnosis, draft, or committed ticket.
            pass

    def _assert_generation(self, db: sqlite3.Connection, generation: int) -> tuple[str, str]:
        if isinstance(generation, bool) or not isinstance(generation, int):
            raise ValueError("Выбор изменился. Получите диагностику для текущей проверки.")
        active_generation = int(self._state(db, "generation"))
        vehicle_id = self._state(db, "vehicle_id")
        session_id = self._state(db, "session_id")
        if generation != active_generation or not vehicle_id or not session_id:
            raise ValueError("Выбор изменился. Получите диагностику для текущей проверки.")
        return vehicle_id, session_id

    def _assert_diagnostic(self, payload: object, vehicle_id: str, session_id: str) -> dict:
        if not isinstance(payload, dict):
            raise RuntimeError("Сервис диагностики вернул недопустимый результат.")
        required = {
            "vehicle_id", "session_id", "status", "anomaly_type", "anomaly_title",
            "anomaly_score", "confidence", "signal_quality", "description", "model_version",
        }
        if not required.issubset(payload):
            raise RuntimeError("Сервис диагностики вернул неполный результат.")
        if payload["vehicle_id"] != vehicle_id or payload["session_id"] != session_id:
            raise RuntimeError("Ответ диагностики относится к другой машине или проверке.")
        if payload["status"] not in {"normal", "anomaly", "check_failed"}:
            raise RuntimeError("Сервис диагностики вернул неизвестный статус.")
        if payload["signal_quality"] not in {"good", "warning", "bad"}:
            raise RuntimeError("Сервис диагностики вернул неизвестное качество записи.")
        if not isinstance(payload["description"], str) or not isinstance(payload["model_version"], str):
            raise RuntimeError("Сервис диагностики вернул недопустимые поля.")
        for field in ("anomaly_score", "confidence"):
            value = payload[field]
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1
            ):
                raise RuntimeError("Сервис диагностики вернул недопустимую оценку.")
        kind = payload["anomaly_type"]
        title = payload["anomaly_title"]
        if payload["status"] == "anomaly":
            if not isinstance(kind, str) or not _ANOMALY_TYPE.fullmatch(kind) or not isinstance(title, str) or not title.strip():
                raise RuntimeError("В результате отклонения нет корректного типа неисправности.")
        elif kind is not None or title is not None:
            raise RuntimeError("В результате без отклонения указан тип неисправности.")
        return payload

    def vehicles(self) -> list[dict]:
        """Return the raw vehicle cards loaded from the supplied mock data."""
        return self._vehicles

    def current_selection(self) -> dict | None:
        with self._connection() as db:
            state = dict(db.execute("SELECT key, value FROM workflow_state"))
        vehicle = self._by_id.get(state["vehicle_id"])
        if vehicle is None or not any(s["session_id"] == state["session_id"] for s in vehicle["sessions"]):
            return None
        return {"vehicle_id": state["vehicle_id"], "session_id": state["session_id"],
                "generation": int(state["generation"])}

    def select(self, vehicle_id: str, session_id: str) -> int:
        card = self._by_id.get(vehicle_id)
        if card is None or not any(row.get("session_id") == session_id for row in card.get("sessions", ())):
            raise ValueError("Машина и диагностическая проверка не найдены в выданном наборе.")
        with self._lock, self._connection() as db:
            with self._transaction(db):
                generation = int(self._state(db, "generation")) + 1
                db.execute("UPDATE workflow_state SET value=? WHERE key='generation'", (str(generation),))
                db.execute("UPDATE workflow_state SET value=? WHERE key='vehicle_id'", (vehicle_id,))
                db.execute("UPDATE workflow_state SET value=? WHERE key='session_id'", (session_id,))
                db.execute("UPDATE drafts SET state='revoked', updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE state='draft'")
                db.execute("DELETE FROM diagnoses")
            self.record_event(
                generation, vehicle_id, session_id, "action.selected",
                {"engine_model": card.get("engine_model")},
            )
            return generation

    def diagnose(self, generation: int) -> dict:
        started = time.monotonic()
        with self._lock, self._connection() as db:
            with self._transaction(db):
                vehicle_id, session_id = self._assert_generation(db, generation)
            self.record_event(generation, vehicle_id, session_id, "diagnosis.requested", {"service": "ml"})
            try:
                response = httpx.post(
                    self.ml_url + "/diagnose",
                    json={"vehicle_id": vehicle_id, "session_id": session_id},
                    timeout=httpx.Timeout(8.0, connect=2.0),
                )
            except httpx.TimeoutException as exc:
                self.record_event(generation, vehicle_id, session_id, "diagnosis.failed", {
                    "reason": "timeout", "error_type": type(exc).__name__,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                })
                raise RuntimeError("Сервис диагностики не ответил вовремя. Повторите запрос.") from exc
            except httpx.RequestError as exc:
                self.record_event(generation, vehicle_id, session_id, "diagnosis.failed", {
                    "reason": "transport_error", "error_type": type(exc).__name__,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                })
                raise RuntimeError("Сервис диагностики недоступен. Повторите запрос позже.") from exc
            if response.status_code != 200:
                self.record_event(generation, vehicle_id, session_id, "diagnosis.failed", {
                    "reason": "http_error", "http_status": response.status_code,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                })
                raise RuntimeError("Сервис диагностики отклонил запрос.")
            try:
                payload = self._assert_diagnostic(response.json(), vehicle_id, session_id)
            except (RuntimeError, ValueError, TypeError, json.JSONDecodeError) as exc:
                self.record_event(generation, vehicle_id, session_id, "diagnosis.failed", {
                    "reason": "invalid_response", "error_type": type(exc).__name__,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                })
                if isinstance(exc, RuntimeError):
                    raise
                raise RuntimeError("Сервис диагностики вернул некорректный ответ.") from exc
            with self._transaction(db):
                current_pair = self._assert_generation(db, generation)
                if current_pair != (vehicle_id, session_id):
                    raise ValueError("Выбор изменился во время диагностики. Запустите её заново.")
                db.execute(
                    "INSERT OR REPLACE INTO diagnoses(generation, vehicle_id, session_id, payload_json) VALUES(?,?,?,?)",
                    (generation, vehicle_id, session_id, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
                )
            self.record_event(generation, vehicle_id, session_id, "diagnosis.completed", {
                "status": payload["status"], "anomaly_type": payload["anomaly_type"],
                "signal_quality": payload["signal_quality"], "anomaly_score": payload["anomaly_score"],
                "confidence": payload["confidence"], "model_version": payload["model_version"],
                "duration_ms": int((time.monotonic() - started) * 1000),
            })
            return payload

    def _trusted_evidence(self, evidence: object, engine: str | None) -> list[dict]:
        if not isinstance(evidence, list) or not engine:
            return []
        trusted = []
        for row in evidence:
            if not isinstance(row, dict):
                continue
            if row.get("navigation_only") or row.get("source_type") == "ocr_navigation":
                continue
            engines = row.get("engines")
            if not isinstance(engines, (list, tuple, set)) or engine not in engines:
                continue
            manual = row.get("manual")
            page = row.get("pdf_page")
            quote = row.get("quote")
            operation = row.get("operation")
            if (
                not isinstance(manual, str) or not manual.strip()
                or isinstance(page, bool) or not isinstance(page, int) or page < 1
                or not isinstance(quote, str) or not quote.strip()
            ):
                continue
            item = {
                "manual": manual.strip(),
                "pdf_page": page,
                "quote": quote.strip(),
                "engines": [engine],
            }
            if isinstance(operation, str) and operation.strip():
                item["operation"] = operation.strip()
            if isinstance(row.get("part"), str) and row["part"].strip():
                item["part"] = row["part"].strip()
            trusted.append(item)
        return trusted

    def _build_payload(
        self,
        diagnostic: dict,
        evidence: list[dict],
        vehicle_id: str,
        session_id: str,
        urgency: str | None = None,
    ) -> dict:
        if diagnostic["status"] != "anomaly" or diagnostic["signal_quality"] == "bad":
            raise ValueError("Для заявки нужна пригодная проверка с отклонением.")
        confidence = diagnostic["confidence"]
        if confidence is None or confidence < 0.50:
            raise ValueError("Уверенность диагностики ниже рабочего порога. Повторите замер.")
        kind = diagnostic["anomaly_type"]
        if not isinstance(kind, str) or not _ANOMALY_TYPE.fullmatch(kind):
            raise ValueError("В диагностике нет подтверждённого типа отклонения.")
        card = self._by_id[vehicle_id]
        engine = card.get("engine_model")
        mismatch = incompatibility(engine, diagnostic)
        if mismatch:
            raise ValueError(mismatch)
        scoped = self._trusted_evidence(evidence, engine)
        if not scoped:
            raise ValueError("Для этого двигателя не найден источник с применимой операцией.")
        operations = list(dict.fromkeys(row["operation"] for row in scoped if row.get("operation")))
        references = list(dict.fromkeys(
            (row["manual"], row["pdf_page"]) for row in scoped
        ))
        if not operations or not references:
            raise ValueError("Для заявки нужны подтверждённые операция и страница руководства.")
        summary = describe(diagnostic, scoped)
        title = diagnostic["anomaly_title"].strip()
        hypothesis = summary["hypothesis"]
        conclusion = f"По акустической диагностике выявлено отклонение: {title} ({kind}). Причина требует дефектовки."
        if hypothesis != title:
            conclusion = f"{summary['observation']} Гипотеза: {hypothesis}. Подтвердить при дефектовке."
        recommended_urgency = self._recommended_urgency(diagnostic)
        if urgency is not None and (not isinstance(urgency, str) or urgency not in _URGENCIES):
            raise ValueError("Недопустимый приоритет механика. Выберите низкий, средний или высокий.")
        return {
            "vehicle_id": vehicle_id,
            "session_id": session_id,
            "anomaly_type": kind,
            "conclusion": conclusion,
            # High is restricted to structured high-risk classes with strong, good-quality evidence.
            "urgency": recommended_urgency if urgency is None else urgency,
            "operations": operations,
            "spare_parts": list(dict.fromkeys(row["part"] for row in scoped if row.get("part"))),
            "references": [{"manual": manual, "pdf_page": page} for manual, page in references],
        }

    @staticmethod
    def _recommended_urgency(diagnostic: dict) -> str:
        kind = diagnostic["anomaly_type"]
        if (
            kind in {"F02", "F03", "F10"}
            and diagnostic["signal_quality"] == "good"
            and diagnostic["anomaly_score"] is not None and diagnostic["anomaly_score"] >= 0.85
            and diagnostic["confidence"] is not None and diagnostic["confidence"] >= 0.60
        ):
            return "high"
        return "medium"

    @classmethod
    def _urgency_reason(cls, diagnostic: dict, urgency_choice: str | None = None) -> str:
        recommended = cls._recommended_urgency(diagnostic)
        labels = {"low": "низкий", "medium": "средний", "high": "высокий"}
        genitive_labels = {"low": "низкого", "medium": "среднего", "high": "высокого"}
        if recommended == "high":
            detail = "Тип неисправности относится к высокому риску, запись хорошего качества, оценка отклонения не ниже 0,85 и уверенность не ниже 0,60."
        else:
            detail = "Для заявки нужна дефектовка, а основания для высокого приоритета по правилам помощника не подтверждены."
        if urgency_choice is None:
            return f"Рекомендация помощника - {labels[recommended]} приоритет. {detail}"
        if urgency_choice == recommended:
            return f"Механик выбрал {labels[urgency_choice]} приоритет. Это совпадает с рекомендацией помощника. {detail}"
        return f"Механик изменил рекомендацию помощника с {genitive_labels[recommended]} на {labels[urgency_choice]} приоритет. {detail}"

    def _record_draft_event(
        self, event_type: str, generation: int, vehicle_id: str, session_id: str,
        draft_id: str, payload: dict, recommended: str, choice: str | None,
        *, state: str | None = None, ticket_id: str | None = None,
        connection: sqlite3.Connection,
    ) -> None:
        references = payload.get("references", [])
        self.record_event(generation, vehicle_id, session_id, event_type, {
            "draft_id": draft_id,
            "state": state,
            "ticket_id": ticket_id,
            "recommended_urgency": recommended,
            "selected_urgency": payload.get("urgency"),
            "mechanic_choice": choice is not None,
            "operations_count": len(payload.get("operations", [])),
            "spare_parts_count": len(payload.get("spare_parts", [])),
            "citations": references,
        }, connection=connection)

    def draft(self, generation: int, diagnostic: dict, evidence: list[dict], *, urgency: str | None = None) -> dict:
        if urgency is not None and (not isinstance(urgency, str) or urgency not in _URGENCIES):
            raise ValueError("Недопустимый приоритет механика. Выберите низкий, средний или высокий.")
        with self._lock, self._connection() as db:
            with self._transaction(db):
                vehicle_id, session_id = self._assert_generation(db, generation)
                row = db.execute(
                    "SELECT payload_json FROM diagnoses WHERE generation=? AND vehicle_id=? AND session_id=?",
                    (generation, vehicle_id, session_id),
                ).fetchone()
                if row is None:
                    raise ValueError("Сначала получите диагностику для выбранной проверки.")
                authoritative = json.loads(row["payload_json"])
                if diagnostic != authoritative:
                    raise ValueError("Результат диагностики изменился. Получите его заново.")
                payload = self._build_payload(authoritative, evidence, vehicle_id, session_id, urgency=urgency)
                recommended_urgency = self._recommended_urgency(authoritative)
                trusted = self._trusted_evidence(evidence, self._by_id[vehicle_id].get("engine_model"))
                payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                previous = db.execute(
                    "SELECT * FROM drafts WHERE vehicle_id=? AND session_id=? ORDER BY rowid DESC",
                    (vehicle_id, session_id),
                ).fetchall()
                for old in previous:
                    if old["state"] in {"sending", "uncertain"}:
                        raise RuntimeError("По этой проверке есть отправка с неизвестным результатом. Новая отправка заблокирована.")
                    if old["state"] == "sent":
                        old_choice = old["urgency_choice"]
                        old_payload = json.loads(old["payload_json"])
                        self._record_draft_event(
                            "ticket.draft_reused", generation, vehicle_id, session_id,
                            old["draft_id"], old_payload, recommended_urgency, old_choice,
                            state="sent", ticket_id=old["ticket_id"], connection=db,
                        )
                        return {"draft_id":old["draft_id"], "payload":json.loads(old["payload_json"]),
                                "state":"sent", "ticket_id":old["ticket_id"],
                                "recommended_urgency":recommended_urgency,
                                "urgency_reason":self._urgency_reason(authoritative, old_choice)}
                    if old["payload_json"] == payload_json:
                        if old["state"] == "rejected":
                            raise RuntimeError("ТОиР уже отклонила такую заявку. Повторная отправка заблокирована.")
                        if old["state"] == "draft" and old["generation"] == generation:
                            stored_choice = old["urgency_choice"]
                            if urgency is not None and stored_choice is None:
                                db.execute("UPDATE drafts SET urgency_choice=? WHERE draft_id=?", (urgency, old["draft_id"]))
                                stored_choice = urgency
                            elif urgency is not None:
                                stored_choice = urgency
                            self._record_draft_event(
                                "ticket.draft_reused", generation, vehicle_id, session_id,
                                old["draft_id"], payload, recommended_urgency, stored_choice,
                                state="draft", connection=db,
                            )
                            return {
                                "draft_id": old["draft_id"],
                                "payload": payload,
                                "recommended_urgency": recommended_urgency,
                                "urgency_reason": self._urgency_reason(authoritative, stored_choice),
                            }
                # A changed payload creates a newly confirmable immutable version;
                # any still-actionable prior version must become unusable first.
                db.execute(
                    "UPDATE drafts SET state='revoked', updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE vehicle_id=? AND session_id=? AND generation=? AND state='draft' AND payload_json<>?",
                    (vehicle_id, session_id, generation, payload_json),
                )
                draft_id = uuid.uuid4().hex
                diagnostic_json = json.dumps(authoritative, ensure_ascii=False, separators=(",", ":"))
                evidence_json = json.dumps(trusted, ensure_ascii=False, separators=(",", ":"))
                db.execute(
                    "INSERT INTO drafts(draft_id,generation,vehicle_id,session_id,diagnosis_json,evidence_json,payload_json,state,urgency_choice) VALUES(?,?,?,?,?,?,?,'draft',?)",
                    (draft_id, generation, vehicle_id, session_id, diagnostic_json, evidence_json, payload_json, urgency),
                )
                self._record_draft_event(
                    "ticket.draft_revised" if previous else "ticket.draft_created",
                    generation, vehicle_id, session_id, draft_id, payload,
                    recommended_urgency, urgency, connection=db,
                )
                return {
                    "draft_id": draft_id,
                    "payload": payload,
                    "recommended_urgency": recommended_urgency,
                    "urgency_reason": self._urgency_reason(authoritative, urgency),
                }

    def _validated_stored_draft(self, db: sqlite3.Connection, draft_id: str, generation: int) -> sqlite3.Row:
        row = db.execute("SELECT * FROM drafts WHERE draft_id=?", (draft_id,)).fetchone()
        if row is None:
            raise ValueError("Черновик не найден. Подготовьте и подтвердите заявку заново.")
        if row["generation"] != generation:
            raise ValueError("Выбор изменился. Черновик нужно подготовить заново.")
        active_pair = self._assert_generation(db, generation)
        if active_pair != (row["vehicle_id"], row["session_id"]):
            raise ValueError("Черновик относится к другой машине или проверке.")
        try:
            diagnostic = json.loads(row["diagnosis_json"])
            evidence = json.loads(row["evidence_json"])
            payload = json.loads(row["payload_json"])
            checked = self._assert_diagnostic(diagnostic, row["vehicle_id"], row["session_id"])
            urgency_choice = row["urgency_choice"]
            rebuilt = self._build_payload(checked, evidence, row["vehicle_id"], row["session_id"], urgency=urgency_choice)
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Состав черновика повреждён. Подготовьте заявку заново.") from exc
        if payload != rebuilt:
            raise ValueError("Состав черновика изменился. Подготовьте заявку и подтвердите её заново.")
        authoritative = db.execute(
            "SELECT payload_json FROM diagnoses WHERE generation=? AND vehicle_id=? AND session_id=?",
            (generation, row["vehicle_id"], row["session_id"]),
        ).fetchone()
        if authoritative is None or json.loads(authoritative["payload_json"]) != checked:
            raise ValueError("Диагностика изменилась. Подготовьте и подтвердите заявку заново.")
        return row

    @staticmethod
    def _ticket_result(ticket_id: str, duplicate: bool = False) -> dict:
        result = {"ticket_id": ticket_id, "status": "created"}
        if duplicate:
            result["duplicate"] = True
        return result

    def confirm(self, generation: int, draft_id: str) -> dict:
        """Confirm one immutable draft and make at most one POST attempt.

        State `sending` is committed before the HTTP request. If the process dies
        after the service may have accepted it, that durable marker is treated as
        uncertain and is never sent again.
        """
        with self._lock, self._connection() as db:
            existing = None
            try:
                with self._transaction(db):
                    existing = db.execute("SELECT * FROM drafts WHERE draft_id=?", (draft_id,)).fetchone()
                    if existing is None:
                        raise ValueError("Черновик не найден. Подготовьте и подтвердите заявку заново.")
                    active_pair = self._assert_generation(db, generation)
                    draft_pair = (existing["vehicle_id"], existing["session_id"])
                    if active_pair != draft_pair:
                        raise ValueError("Выбор изменился. Черновик относится к другой машине или проверке.")
                    if existing["state"] == "sent":
                        payload = json.loads(existing["payload_json"])
                        self.record_event(generation, *draft_pair, "ticket.replayed", {
                            "draft_id": draft_id, "ticket_id": existing["ticket_id"], "state": "sent",
                            "selected_urgency": payload.get("urgency"), "outbound_post": False,
                        }, connection=db)
                        return self._ticket_result(existing["ticket_id"], duplicate=True)
                    if existing["state"] in {"sending", "uncertain"}:
                        raise RuntimeError("Результат отправки неизвестен. Повторная отправка заблокирована.")
                    row = self._validated_stored_draft(db, draft_id, generation)
                    if row["state"] == "revoked":
                        raise ValueError("Черновик устарел после смены выбора. Подготовьте новый.")
                    if row["state"] == "rejected":
                        raise RuntimeError("ТОиР отклонила эту попытку. Автоматический повтор заблокирован.")
                    if row["state"] != "draft":
                        raise ValueError("Черновик нельзя подтвердить в текущем состоянии.")
                    db.execute(
                        "UPDATE drafts SET state='sending', updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE draft_id=? AND state='draft'",
                        (draft_id,),
                    )
            except (ValueError, RuntimeError) as exc:
                pair = ((existing["vehicle_id"], existing["session_id"]) if existing else
                        (self._state(db, "vehicle_id") or None, self._state(db, "session_id") or None))
                error_text = str(exc).casefold()
                reason = (
                    "uncertain_prior" if "неизвест" in error_text or "повторная отправка" in error_text else
                    "rejected_prior" if "отклонила" in error_text else
                    "missing_draft" if "не найден" in error_text else
                    "pair_mismatch" if "другой машине" in error_text else
                    "revoked_draft" if "устарел" in error_text else
                    "invalid_state" if "текущем состоянии" in error_text else
                    "validation"
                )
                trusted_generation = existing["generation"] if existing else int(self._state(db, "generation"))
                self.record_event(trusted_generation, pair[0], pair[1], "ticket.confirm_blocked", {
                    "draft_id": existing["draft_id"] if existing else None, "reason": reason,
                    "state": existing["state"] if existing is not None else None,
                    "outbound_post": False,
                })
                raise

            # Hold a SQLite write reservation while the external request is in flight.
            # A crash releases the reservation but leaves the committed `sending` marker.
            db.execute("BEGIN IMMEDIATE")
            post_attempted = False
            outcome_event_saved = False
            row = None
            try:
                row = self._validated_stored_draft(db, draft_id, generation)
                if row["state"] != "sending":
                    db.commit()
                    raise RuntimeError("Попытка отправки уже обработана. Повтор заблокирован.")
                payload = json.loads(row["payload_json"])
                self.record_event(generation, row["vehicle_id"], row["session_id"], "ticket.post_attempted", {
                    "draft_id": draft_id, "selected_urgency": payload.get("urgency"),
                    "operations_count": len(payload.get("operations", [])),
                    "citations": payload.get("references", []), "outbound_post": True,
                }, connection=db)
                post_attempted = True
                try:
                    response = httpx.post(
                        self.toir_url + "/tickets",
                        json=payload,
                        timeout=httpx.Timeout(8.0, connect=2.0),
                    )
                except httpx.TimeoutException as exc:
                    db.execute(
                        "UPDATE drafts SET state='uncertain', error=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE draft_id=?",
                        (type(exc).__name__, draft_id),
                    )
                    self.record_event(generation, row["vehicle_id"], row["session_id"], "ticket.outcome_uncertain", {
                        "draft_id": draft_id, "reason": "timeout", "error_type": type(exc).__name__,
                        "outbound_post": True,
                    }, connection=db)
                    db.commit()
                    outcome_event_saved = True
                    raise RuntimeError("Ответ ТОиР не получен. Результат отправки неизвестен; повтор заблокирован.") from exc
                except httpx.RequestError as exc:
                    db.execute(
                        "UPDATE drafts SET state='uncertain', error=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE draft_id=?",
                        (type(exc).__name__, draft_id),
                    )
                    self.record_event(generation, row["vehicle_id"], row["session_id"], "ticket.outcome_uncertain", {
                        "draft_id": draft_id, "reason": "transport_error", "error_type": type(exc).__name__,
                        "outbound_post": True,
                    }, connection=db)
                    db.commit()
                    outcome_event_saved = True
                    raise RuntimeError("Соединение с ТОиР прервано. Результат отправки неизвестен; повтор заблокирован.") from exc
                if response.status_code == 201:
                    try:
                        result = response.json()
                    except (ValueError, json.JSONDecodeError):
                        result = None
                    ticket_id = result.get("ticket_id") if isinstance(result, dict) else None
                    if isinstance(ticket_id, str) and ticket_id.strip() and result.get("status") == "created":
                        db.execute(
                            "UPDATE drafts SET state='sent', ticket_id=?, error=NULL, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE draft_id=?",
                            (ticket_id, draft_id),
                        )
                        self.record_event(generation, row["vehicle_id"], row["session_id"], "ticket.accepted", {
                            "draft_id": draft_id, "ticket_id": ticket_id,
                            "selected_urgency": payload.get("urgency"), "outbound_post": True,
                        }, connection=db)
                        db.commit()
                        outcome_event_saved = True
                        return self._ticket_result(ticket_id)
                    state, error = "uncertain", "invalid_success_response"
                    message = "ТОиР приняла запрос без корректного номера. Результат неизвестен; повтор заблокирован."
                elif 400 <= response.status_code < 500:
                    state, error = "rejected", f"http_{response.status_code}"
                    message = "ТОиР отклонила заявку. Проверьте состав и подготовьте новый черновик."
                else:
                    state, error = "uncertain", f"http_{response.status_code}"
                    message = "ТОиР не подтвердила результат. Повторная отправка заблокирована."
                db.execute(
                    "UPDATE drafts SET state=?, error=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE draft_id=?",
                    (state, error, draft_id),
                )
                if state == "rejected":
                    self.record_event(generation, row["vehicle_id"], row["session_id"], "ticket.rejected", {
                        "draft_id": draft_id, "reason": "http_rejected", "http_status": response.status_code,
                        "outbound_post": True,
                    }, connection=db)
                else:
                    reason = "invalid_success_response" if error == "invalid_success_response" else "http_server_error"
                    self.record_event(generation, row["vehicle_id"], row["session_id"], "ticket.outcome_uncertain", {
                        "draft_id": draft_id, "reason": reason, "http_status": response.status_code,
                        "outbound_post": True,
                    }, connection=db)
                db.commit()
                outcome_event_saved = True
                raise RuntimeError(message)
            except BaseException as exc:
                if db.in_transaction:
                    db.rollback()
                if post_attempted and not outcome_event_saved:
                    self.record_event(generation, row["vehicle_id"] if row else None,
                                      row["session_id"] if row else None, "ticket.outcome_uncertain", {
                                          "draft_id": draft_id, "reason": "transport_error",
                                          "error_type": type(exc).__name__, "outbound_post": True,
                                      })
                elif not post_attempted and isinstance(exc, (ValueError, RuntimeError)):
                    self.record_event(generation, row["vehicle_id"] if row else None,
                                      row["session_id"] if row else None, "ticket.confirm_blocked", {
                                          "draft_id": draft_id, "reason": "preflight_validation_failed",
                                          "state": row["state"] if row else "sending", "outbound_post": False,
                                      })
                raise

    def receipts(self, vehicle_id: str) -> list[dict]:
        """Return this workspace's durable ticket attempts for one vehicle."""
        if vehicle_id not in self._by_id:
            return []
        with self._lock, self._connection() as db:
            rows = db.execute(
                "SELECT vehicle_id,session_id,ticket_id,state FROM drafts WHERE vehicle_id=? AND state IN ('sending','sent','uncertain','rejected') ORDER BY rowid",
                (vehicle_id,),
            ).fetchall()
            return [
                {
                    "vehicle_id": row["vehicle_id"],
                    "session_id": row["session_id"],
                    "ticket_id": row["ticket_id"],
                    "state": "uncertain" if row["state"] == "sending" else row["state"],
                }
                for row in rows
            ]
