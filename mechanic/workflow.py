"""Guarded ML and ТОиР workflow for a single mechanic workspace.

Each browser workspace owns a Workflow instance and SQLite file. Draft contents,
the selected generation, and every ticket attempt live in SQLite so a restart or
a repeated confirmation cannot silently create another request.
"""
from __future__ import annotations

import json
import hashlib
import logging
import math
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
                    payload_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    inspection_kind TEXT,
                    context_ready INTEGER NOT NULL DEFAULT 0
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
                    inspection_kind TEXT,
                    inspection_finding TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS inspections (
                    vehicle_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('timing_marks','spark_insulator')),
                    finding TEXT NOT NULL,
                    measured_angle REAL,
                    diagnosis_fingerprint TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    PRIMARY KEY(vehicle_id, session_id)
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
                if "inspection_kind" not in draft_columns:
                    db.execute("ALTER TABLE drafts ADD COLUMN inspection_kind TEXT")
                if "inspection_finding" not in draft_columns:
                    db.execute("ALTER TABLE drafts ADD COLUMN inspection_finding TEXT")
                diagnosis_columns = {row["name"] for row in db.execute("PRAGMA table_info(diagnoses)")}
                if "evidence_json" not in diagnosis_columns:
                    db.execute("ALTER TABLE diagnoses ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '[]'")
                if "inspection_kind" not in diagnosis_columns:
                    db.execute("ALTER TABLE diagnoses ADD COLUMN inspection_kind TEXT")
                if "context_ready" not in diagnosis_columns:
                    db.execute("ALTER TABLE diagnoses ADD COLUMN context_ready INTEGER NOT NULL DEFAULT 0")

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

    @staticmethod
    def _inspection_fingerprint(diagnostic: dict, evidence: list[dict], kind: str | None) -> str:
        encoded = json.dumps(
            {"diagnostic": diagnostic, "evidence": evidence, "kind": kind},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def set_diagnosis_context(self, generation: int, evidence: list[dict], inspection_kind: str | None) -> None:
        """Persist the app's source-verified evidence and first-inspection capability."""
        if not isinstance(evidence, list):
            raise ValueError("Источники диагностики имеют неверный формат.")
        if inspection_kind not in {None, "timing_marks", "spark_insulator"}:
            raise ValueError("Для этой проверки не поддерживается такой вид осмотра.")
        from .inspections import inspection_kind as verified_inspection_kind

        with self._lock, self._connection() as db:
            with self._transaction(db):
                vehicle_id, session_id = self._assert_generation(db, generation)
                row = db.execute(
                    "SELECT payload_json FROM diagnoses WHERE generation=? AND vehicle_id=? AND session_id=?",
                    (generation, vehicle_id, session_id),
                ).fetchone()
                if row is None:
                    raise ValueError("Сначала получите диагностику для выбранной проверки.")
                diagnostic = json.loads(row["payload_json"])
                engine = self._by_id[vehicle_id].get("engine_model")
                derived = verified_inspection_kind(engine, diagnostic, evidence)
                if derived != inspection_kind:
                    raise ValueError("Вид осмотра не подтверждён результатом и страницами руководства.")
                evidence_json = json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))
                fingerprint = self._inspection_fingerprint(diagnostic, evidence, inspection_kind)
                prior = db.execute(
                    "SELECT diagnosis_fingerprint FROM inspections WHERE vehicle_id=? AND session_id=?",
                    (vehicle_id, session_id),
                ).fetchone()
                if prior and prior["diagnosis_fingerprint"] != fingerprint:
                    db.execute("DELETE FROM inspections WHERE vehicle_id=? AND session_id=?", (vehicle_id, session_id))
                    db.execute(
                        "UPDATE drafts SET state='revoked',updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                        "WHERE vehicle_id=? AND session_id=? AND state='draft'",
                        (vehicle_id, session_id),
                    )
                db.execute(
                    "UPDATE diagnoses SET evidence_json=?,inspection_kind=?,context_ready=1 WHERE generation=? AND vehicle_id=? AND session_id=?",
                    (evidence_json, inspection_kind, generation, vehicle_id, session_id),
                )

    @staticmethod
    def _finding_allows_draft(kind: str | None, finding: str | None) -> bool:
        return (kind == "timing_marks" and finding == "abnormal") or (
            kind == "spark_insulator" and finding == "insulator_damaged"
        )

    def inspection_state(self, generation: int | None = None) -> dict:
        """Return the current pair's persisted finding and resumable priority."""
        with self._lock, self._connection() as db:
            state = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM workflow_state")}
            if not state.get("vehicle_id") or not state.get("session_id"):
                return {
                    "inspection": None, "draft_available": False,
                    "resume_urgency": None, "next_step": None,
                }
            active_generation = int(state["generation"])
            if generation is not None:
                if isinstance(generation, bool) or not isinstance(generation, int):
                    raise ValueError("Выбор изменился. Получите диагностику для текущей проверки.")
                vehicle_id, session_id = self._assert_generation(db, generation)
                active_generation = generation
            else:
                vehicle_id, session_id = state["vehicle_id"], state["session_id"]

            inspection_row = db.execute(
                "SELECT kind,finding,measured_angle,diagnosis_fingerprint,updated_at FROM inspections "
                "WHERE vehicle_id=? AND session_id=?",
                (vehicle_id, session_id),
            ).fetchone()
            inspection = None
            inspection_kind = None
            if inspection_row is not None:
                current = db.execute(
                    "SELECT payload_json,evidence_json,inspection_kind,context_ready FROM diagnoses "
                    "WHERE generation=? AND vehicle_id=? AND session_id=?",
                    (active_generation, vehicle_id, session_id),
                ).fetchone()
                context_matches = True
                if current is not None and current["context_ready"]:
                    diagnostic = json.loads(current["payload_json"])
                    evidence = json.loads(current["evidence_json"])
                    fingerprint = self._inspection_fingerprint(
                        diagnostic, evidence, current["inspection_kind"],
                    )
                    context_matches = (
                        current["inspection_kind"] == inspection_row["kind"]
                        and fingerprint == inspection_row["diagnosis_fingerprint"]
                    )
                if context_matches:
                    inspection = {
                        "finding": inspection_row["finding"],
                        "measured_angle": inspection_row["measured_angle"],
                        "kind": inspection_row["kind"],
                        "updated_at": inspection_row["updated_at"],
                    }
                    inspection_kind = inspection_row["kind"]
            if inspection_kind is None:
                context = db.execute(
                    "SELECT inspection_kind,context_ready FROM diagnoses "
                    "WHERE generation=? AND vehicle_id=? AND session_id=?",
                    (active_generation, vehicle_id, session_id),
                ).fetchone()
                if context is not None and context["context_ready"]:
                    inspection_kind = context["inspection_kind"]

            latest = db.execute(
                "SELECT state,urgency_choice,payload_json FROM drafts WHERE vehicle_id=? AND session_id=? "
                "ORDER BY rowid DESC LIMIT 1",
                (vehicle_id, session_id),
            ).fetchone()
            resume_urgency = None
            terminal = latest is not None and latest["state"] in {"sent", "sending", "uncertain", "rejected"}
            if latest is not None and latest["state"] in {"draft", "revoked"}:
                try:
                    payload_urgency = json.loads(latest["payload_json"]).get("urgency")
                except (TypeError, json.JSONDecodeError):
                    payload_urgency = None
                choice = latest["urgency_choice"] or payload_urgency
                if choice in _URGENCIES:
                    resume_urgency = choice
            if inspection is None:
                next_step = {
                    "timing_marks": "Сверьте метки привода топливного насоса и сохраните результат осмотра.",
                    "spark_insulator": "Осмотрите изоляторы свечей и сохраните результат осмотра.",
                }.get(inspection_kind)
            elif inspection["finding"] == "normal":
                next_step = "Проверка завершена. Заявка не требуется."
            elif self._finding_allows_draft(inspection["kind"], inspection["finding"]):
                next_step = "Проверьте состав заявки по подтверждённой операции."
            else:
                next_step = "Передайте результат осмотра специалисту для проверки."
            return {
                "inspection": inspection,
                "draft_available": bool(
                    inspection and self._finding_allows_draft(inspection["kind"], inspection["finding"])
                    and not terminal
                ),
                "resume_urgency": resume_urgency,
                "next_step": next_step,
            }

    def save_inspection(self, generation: int, finding: str, measured_angle=None) -> dict:
        """Persist a validated on-site finding for the active diagnosed pair."""
        if not isinstance(finding, str):
            raise ValueError("Выберите результат осмотра.")
        if measured_angle is not None:
            if isinstance(measured_angle, bool) or not isinstance(measured_angle, (int, float)) or not math.isfinite(measured_angle):
                raise ValueError("Измеренный угол должен быть конечным числом.")
            measured_angle = float(measured_angle)

        from .inspections import inspection_kind as verified_inspection_kind

        with self._lock, self._connection() as db:
            with self._transaction(db):
                vehicle_id, session_id = self._assert_generation(db, generation)
                context = db.execute(
                    "SELECT payload_json,evidence_json,inspection_kind,context_ready FROM diagnoses "
                    "WHERE generation=? AND vehicle_id=? AND session_id=?",
                    (generation, vehicle_id, session_id),
                ).fetchone()
                if context is None or not context["context_ready"]:
                    raise ValueError("Сначала получите проверенную диагностику для выбранной проверки.")
                if context["inspection_kind"] not in {"timing_marks", "spark_insulator"}:
                    raise ValueError("Для выбранной проверки нет подтверждённого результата осмотра.")
                diagnostic = json.loads(context["payload_json"])
                evidence = json.loads(context["evidence_json"])
                engine = self._by_id[vehicle_id].get("engine_model")
                kind = verified_inspection_kind(engine, diagnostic, evidence)
                if kind != context["inspection_kind"]:
                    raise ValueError("Источник осмотра больше не подтверждает выбранную проверку.")
                allowed = {"normal", "abnormal"} if kind == "timing_marks" else {"normal", "insulator_damaged"}
                if finding not in allowed:
                    raise ValueError("Результат осмотра не соответствует типу проверки.")
                if measured_angle is not None and kind != "timing_marks":
                    raise ValueError("Измеренный угол можно сохранить только для сверки меток.")
                if db.execute(
                    "SELECT 1 FROM drafts WHERE vehicle_id=? AND session_id=? "
                    "AND state IN ('sending','sent','uncertain','rejected') LIMIT 1",
                    (vehicle_id, session_id),
                ).fetchone():
                    raise ValueError("По этому замеру уже была отправка в ТОиР. Сохранённый осмотр зафиксирован.")
                fingerprint = self._inspection_fingerprint(diagnostic, evidence, kind)
                old = db.execute(
                    "SELECT finding,measured_angle,kind,diagnosis_fingerprint FROM inspections "
                    "WHERE vehicle_id=? AND session_id=?",
                    (vehicle_id, session_id),
                ).fetchone()
                changed = old is None or (
                    old["finding"], old["measured_angle"], old["kind"], old["diagnosis_fingerprint"]
                ) != (finding, measured_angle, kind, fingerprint)
                if changed:
                    db.execute(
                        "INSERT INTO inspections(vehicle_id,session_id,kind,finding,measured_angle,diagnosis_fingerprint,updated_at) "
                        "VALUES(?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now')) "
                        "ON CONFLICT(vehicle_id,session_id) DO UPDATE SET kind=excluded.kind,finding=excluded.finding,"
                        "measured_angle=excluded.measured_angle,diagnosis_fingerprint=excluded.diagnosis_fingerprint,updated_at=excluded.updated_at",
                        (vehicle_id, session_id, kind, finding, measured_angle, fingerprint),
                    )
                    db.execute(
                        "UPDATE drafts SET state='revoked',updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                        "WHERE vehicle_id=? AND session_id=? AND state='draft'",
                        (vehicle_id, session_id),
                    )
                    self.record_event(generation, vehicle_id, session_id, "inspection.saved", {
                        "kind": kind, "finding": finding, "measured_angle": measured_angle,
                        "citations": evidence,
                    }, connection=db)
        return self.inspection_state(generation)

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
        *,
        inspection_kind: str | None = None,
        inspection_finding: str | None = None,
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
        from .inspections import has_actionable_operation
        inspection_authorized = self._finding_allows_draft(inspection_kind, inspection_finding)
        if not has_actionable_operation(scoped) and not inspection_authorized:
            raise ValueError("Источник содержит только условную или осмотровую операцию; сохраните подтверждённый результат осмотра.")
        if inspection_kind == "timing_marks":
            manual = "236.01.01 РК (2014, 287 стр.)"
            operations = [row["operation"] for row in scoped
                if row["manual"] == manual and row["pdf_page"] == 255
                and row.get("operation", "").startswith("Отрегулировать угол опережения впрыска топлива по п. 5.12.1")
                and "5.12.1" in row.get("quote", "")]
            if not operations:
                raise ValueError("Для регулировки меток нужна подтверждённая страница п. 5.12.1.")
        elif inspection_kind == "spark_insulator":
            manual = "Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)"
            part = "Свеча зажигания А11Р с резистором"
            if not (
                any(row["manual"] == manual and row["pdf_page"] == 9 and row.get("part") == part for row in scoped)
                and any(row["manual"] == manual and row["pdf_page"] == 65
                        and row.get("operation", "").startswith("Заменить свечу только при подтвержденном повреждении изолятора")
                        for row in scoped)
                and any(row["manual"] == manual and row["pdf_page"] == 64 for row in scoped)
            ):
                raise ValueError("Замена свечи требует подтверждения по страницам 9, 64 и 65 руководства.")
        summary = describe(diagnostic, scoped)
        title = diagnostic["anomaly_title"].strip()
        hypothesis = summary["hypothesis"]
        conclusion = f"По акустической диагностике выявлено отклонение: {title} ({kind}). Причина требует дефектовки."
        if hypothesis != title:
            conclusion = f"{summary['observation']} Гипотеза: {hypothesis}. Подтвердить при дефектовке."
        if inspection_authorized:
            if inspection_kind == "timing_marks":
                conclusion = f"{summary['observation']} Акустическая гипотеза: {hypothesis}. При сверке на машине метки не совпали."
            else:
                conclusion = f"{summary['observation']} При осмотре механик подтвердил повреждение изолятора свечи."
                operations = ["Заменить свечу с подтверждённым повреждением изолятора."]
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
                    "SELECT payload_json,evidence_json,inspection_kind,context_ready FROM diagnoses WHERE generation=? AND vehicle_id=? AND session_id=?",
                    (generation, vehicle_id, session_id),
                ).fetchone()
                if row is None or not row["context_ready"]:
                    raise ValueError("Сначала получите диагностику для выбранной проверки.")
                authoritative = json.loads(row["payload_json"])
                if diagnostic != authoritative:
                    raise ValueError("Результат диагностики изменился. Получите его заново.")
                stored_evidence = json.loads(row["evidence_json"])
                inspection_kind = row["inspection_kind"]
                inspection_finding = None
                if inspection_kind is not None:
                    inspection_row = db.execute(
                        "SELECT kind,finding,diagnosis_fingerprint FROM inspections WHERE vehicle_id=? AND session_id=?",
                        (vehicle_id, session_id),
                    ).fetchone()
                    expected_fingerprint = self._inspection_fingerprint(authoritative, stored_evidence, inspection_kind)
                    if (
                        inspection_row is None
                        or inspection_row["kind"] != inspection_kind
                        or inspection_row["diagnosis_fingerprint"] != expected_fingerprint
                    ):
                        raise ValueError("Сохраните результат осмотра перед подготовкой заявки.")
                    inspection_finding = inspection_row["finding"]
                    if not self._finding_allows_draft(inspection_kind, inspection_finding):
                        raise ValueError("Сохранённый результат осмотра не требует ремонта.")
                payload = self._build_payload(
                    authoritative, evidence, vehicle_id, session_id, urgency=urgency,
                    inspection_kind=inspection_kind, inspection_finding=inspection_finding,
                )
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
                        if (old["state"] == "draft" and old["generation"] == generation
                            and old["inspection_kind"] == inspection_kind
                            and old["inspection_finding"] == inspection_finding):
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
                    "UPDATE drafts SET state='revoked', updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                    "WHERE vehicle_id=? AND session_id=? AND generation=? AND state='draft'",
                    (vehicle_id, session_id, generation),
                )
                draft_id = uuid.uuid4().hex
                diagnostic_json = json.dumps(authoritative, ensure_ascii=False, separators=(",", ":"))
                evidence_json = json.dumps(trusted, ensure_ascii=False, separators=(",", ":"))
                db.execute(
                    "INSERT INTO drafts(draft_id,generation,vehicle_id,session_id,diagnosis_json,evidence_json,"
                    "payload_json,state,urgency_choice,inspection_kind,inspection_finding) VALUES(?,?,?,?,?,?,?,'draft',?,?,?)",
                    (draft_id, generation, vehicle_id, session_id, diagnostic_json, evidence_json, payload_json,
                     urgency, inspection_kind, inspection_finding),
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
            rebuilt = self._build_payload(
                checked, evidence, row["vehicle_id"], row["session_id"], urgency=urgency_choice,
                inspection_kind=row["inspection_kind"], inspection_finding=row["inspection_finding"],
            )
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Состав черновика повреждён. Подготовьте заявку заново.") from exc
        if payload != rebuilt:
            raise ValueError("Состав черновика изменился. Подготовьте заявку и подтвердите её заново.")
        authoritative = db.execute(
            "SELECT payload_json,evidence_json,inspection_kind,context_ready FROM diagnoses WHERE generation=? AND vehicle_id=? AND session_id=?",
            (generation, row["vehicle_id"], row["session_id"]),
        ).fetchone()
        if authoritative is None or json.loads(authoritative["payload_json"]) != checked or not authoritative["context_ready"]:
            raise ValueError("Диагностика изменилась. Подготовьте и подтвердите заявку заново.")
        current_kind = authoritative["inspection_kind"]
        if current_kind is not None:
            if row["inspection_kind"] != current_kind:
                raise ValueError("Черновик создан до сохранения осмотра. Подготовьте новую заявку.")
            evidence = json.loads(authoritative["evidence_json"])
            inspection = db.execute(
                "SELECT kind,finding,diagnosis_fingerprint FROM inspections WHERE vehicle_id=? AND session_id=?",
                (row["vehicle_id"], row["session_id"]),
            ).fetchone()
            fingerprint = self._inspection_fingerprint(checked, evidence, current_kind)
            if (
                current_kind != row["inspection_kind"] or inspection is None
                or inspection["kind"] != row["inspection_kind"]
                or inspection["finding"] != row["inspection_finding"]
                or inspection["diagnosis_fingerprint"] != fingerprint
                or not self._finding_allows_draft(row["inspection_kind"], row["inspection_finding"])
            ):
                raise ValueError("Результат осмотра изменился. Подготовьте заявку заново.")
        elif row["inspection_kind"] is not None:
            raise ValueError("Вид осмотра больше не подтверждён. Подготовьте заявку заново.")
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
