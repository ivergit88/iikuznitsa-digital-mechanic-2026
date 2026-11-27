"""Best-effort, sanitized action events stored beside workflow state."""
from __future__ import annotations

import json
import math
import re
import sqlite3
from pathlib import Path
import uuid

from .compatibility import FLEET_ENGINES

EVENT_FIELDS = {
    "conversation.turn": {"turn_id", "question", "answer", "result_mode", "citations", "critical", "critical_gap", "review_required", "review_reason"},
    "question.review_flagged": {"turn_id", "reason", "result_mode"},
    "answer.returned": {"result_mode", "count", "citations"},
    "action.selected": {"engine_model"},
    "diagnosis.requested": {"service"},
    "diagnosis.completed": {"status", "anomaly_type", "signal_quality", "anomaly_score", "confidence", "model_version", "duration_ms"},
    "diagnosis.failed": {"reason", "http_status", "error_type", "duration_ms"},
    "classification.mismatch_guarded": {"guard", "anomaly_type", "outbound_post"},
    "evidence.retrieved": {"source", "count", "citations"},
    "inspection.saved": {"kind", "finding", "measured_angle", "citations"},
    "model.call_started": {"step", "model"},
    "model.call_completed": {"step", "model", "input_tokens", "output_tokens", "duration_ms", "response_valid"},
    "model.fallback": {"step", "model", "reason", "attempted"},
    "ticket.draft_created": {"draft_id", "recommended_urgency", "selected_urgency", "mechanic_choice", "operations_count", "spare_parts_count", "citations"},
    "ticket.draft_revised": {"draft_id", "recommended_urgency", "selected_urgency", "mechanic_choice", "operations_count", "spare_parts_count", "citations"},
    "ticket.draft_reused": {"draft_id", "state", "ticket_id", "recommended_urgency", "selected_urgency", "mechanic_choice", "citations"},
    "ticket.draft_blocked": {"reason", "outbound_post"},
    "ticket.confirm_blocked": {"draft_id", "reason", "state", "outbound_post"},
    "ticket.post_attempted": {"draft_id", "selected_urgency", "operations_count", "citations", "outbound_post"},
    "ticket.accepted": {"draft_id", "ticket_id", "selected_urgency", "outbound_post"},
    "ticket.rejected": {"draft_id", "reason", "http_status", "outbound_post"},
    "ticket.outcome_uncertain": {"draft_id", "reason", "http_status", "error_type", "outbound_post"},
    "ticket.replayed": {"draft_id", "ticket_id", "state", "selected_urgency", "outbound_post"},
}

_STRING_FIELDS = {
    "result_mode", "service", "status", "anomaly_type", "signal_quality", "model_version", "reason", "error_type",
    "guard", "source", "step", "model", "draft_id", "recommended_urgency", "selected_urgency",
    "state", "ticket_id", "engine_model", "turn_id", "review_reason", "kind", "finding",
}
_ENUM_VALUES = {
    "engine_model": FLEET_ENGINES,
    "result_mode": {"model", "manual_conflict", "scope", "guard", "diagnosis", "draft", "history", "source_conflict", "classification_conflict", "unresolved_conflict", "search", "page_review", "busy", "unavailable", "ocr_navigation"},
    "service": {"ml"},
    "status": {"normal", "anomaly", "check_failed", "classification_conflict"},
    "signal_quality": {"good", "warning", "bad"},
    "reason": {
        "timeout", "transport_error", "invalid_response", "http_error", "http_rejected",
        "http_server_error", "invalid_success_response", "preflight_validation_failed",
        "stale_generation", "missing_draft", "pair_mismatch", "uncertain_prior", "rejected_prior",
        "revoked_draft", "invalid_state", "ineligible_diagnosis", "missing_evidence",
        "invalid_urgency", "engine_mismatch", "validation", "busy", "unavailable",
        "unsupported_critical", "source_conflict",
    },
    "review_reason": {"unsupported_critical", "source_conflict"},
    "guard": {"fuel_classification", "engine_symptom"},
    "source": {"diagnosis", "chat_search", "ocr_navigation", "source_conflict"},
    "step": {"chat_tool", "translate_ru", "translate_uz", "translate_hi"},
    "kind": {"timing_marks", "spark_insulator"},
    "finding": {"normal", "abnormal", "insulator_damaged"},
    "recommended_urgency": {"low", "medium", "high"},
    "selected_urgency": {"low", "medium", "high"},
    "state": {"draft", "sent", "sending", "uncertain", "rejected", "revoked"},
}
_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
_MODEL_PATTERN = re.compile(r"^[\w.:-]{1,100}$", re.UNICODE)


def ensure_schema(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS workflow_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            generation INTEGER,
            vehicle_id TEXT,
            session_id TEXT,
            event_type TEXT NOT NULL,
            metadata_json TEXT NOT NULL
        )"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS workflow_events_session "
        "ON workflow_events(vehicle_id, session_id, event_id)"
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS chat_turns (
            chat_id INTEGER PRIMARY KEY AUTOINCREMENT,
            generation INTEGER,
            vehicle_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            turn_id TEXT NOT NULL UNIQUE,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            result_mode TEXT,
            citations_json TEXT NOT NULL,
            occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        )"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS chat_turns_pair "
        "ON chat_turns(vehicle_id, session_id, chat_id)"
    )


def _citations(value):
    if not isinstance(value, (list, tuple)):
        return []
    result = []
    seen = set()
    for item in value[:40]:
        if not isinstance(item, dict):
            continue
        manual, page = item.get("manual"), item.get("pdf_page")
        if not isinstance(manual, str) or not manual.strip():
            continue
        if isinstance(page, bool) or not isinstance(page, int) or page < 1 or page > 2500:
            continue
        citation = {"manual": manual.strip()[:250], "pdf_page": page}
        marker = (citation["manual"], page)
        if marker not in seen:
            seen.add(marker)
            result.append(citation)
    return result


def sanitize(event_type: str, metadata: object) -> dict:
    allowed = EVENT_FIELDS.get(event_type)
    if not allowed or not isinstance(metadata, dict):
        return {}
    result = {}
    for key in allowed:
        value = metadata.get(key)
        if value is None:
            continue
        if key == "citations":
            result[key] = _citations(value)
        elif key in {"outbound_post", "mechanic_choice", "attempted", "response_valid"}:
            if isinstance(value, bool):
                result[key] = value
        elif key in {"critical", "critical_gap", "review_required"}:
            if isinstance(value, bool):
                result[key] = value
        elif key in {"count", "operations_count", "spare_parts_count", "input_tokens", "output_tokens", "duration_ms", "http_status"}:
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[key] = min(value, 10_000_000)
        elif key in {"anomaly_score", "confidence"}:
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
                result[key] = float(value)
        elif key == "measured_angle":
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    measured_angle = float(value)
                except (OverflowError, ValueError):
                    continue
                if math.isfinite(measured_angle):
                    result[key] = measured_angle
        elif key in {"question", "answer"} and isinstance(value, str):
            value = "".join(character for character in value if character in "\n\t" or (ord(character) >= 32 and ord(character) != 127))
            result[key] = value[:500 if key == "question" else 5000]
        elif key in _STRING_FIELDS and isinstance(value, str):
            value = value.strip()
            if key in _ENUM_VALUES and value not in _ENUM_VALUES[key]:
                continue
            if key == "anomaly_type" and not re.fullmatch(r"F(?:0[1-9]|1[0-4])", value):
                continue
            if key in {"draft_id", "ticket_id", "turn_id"} and not _ID_PATTERN.fullmatch(value):
                continue
            if key == "model" and not _MODEL_PATTERN.fullmatch(value):
                continue
            if key == "model_version" and not _ID_PATTERN.fullmatch(value):
                continue
            result[key] = value[:500 if key == "question" else 250]
    if event_type == "inspection.saved":
        valid_pairs = {
            ("timing_marks", "normal"), ("timing_marks", "abnormal"),
            ("spark_insulator", "normal"), ("spark_insulator", "insulator_damaged"),
        }
        if (result.get("kind"), result.get("finding")) not in valid_pairs:
            result.pop("kind", None)
            result.pop("finding", None)
            result.pop("measured_angle", None)
        elif result["kind"] != "timing_marks":
            result.pop("measured_angle", None)
    return result


def _safe_chat_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(character for character in value if character in "\n\t" or (ord(character) >= 32 and ord(character) != 127))
    return cleaned[:limit]


def _safe_result_mode(value: object) -> str | None:
    allowed = _ENUM_VALUES["result_mode"]
    return value if isinstance(value, str) and value in allowed else None


def append_chat_turn(
    db_path: Path,
    generation: int | None,
    vehicle_id: str,
    session_id: str,
    question: str,
    answer: str,
    citations: object = None,
    result_mode: str | None = None,
    *,
    critical: bool = False,
    critical_gap: bool = False,
    review_required: bool = False,
    review_reason: str | None = None,
    turn_id: str | None = None,
) -> bool:
    """Persist a private chat exchange and its audit row in the workspace DB."""
    try:
        safe_question = _safe_chat_text(question, 500)
        safe_answer = _safe_chat_text(answer, 5000)
        if (safe_question is None or safe_answer is None or not isinstance(vehicle_id, str)
                or not isinstance(session_id, str) or not vehicle_id or not session_id):
            return False
        turn_id = turn_id or uuid.uuid4().hex
        if not isinstance(turn_id, str) or not _ID_PATTERN.fullmatch(turn_id):
            return False
        safe_citations = _citations(citations)
        safe_mode = _safe_result_mode(result_mode)
        if (not isinstance(critical, bool) or not isinstance(critical_gap, bool)
                or not isinstance(review_required, bool)):
            return False
        if review_reason not in {None, "unsupported_critical", "source_conflict"}:
            review_reason = None
        if not review_required:
            review_reason = None
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=0.2)
        try:
            db.execute("PRAGMA busy_timeout=200")
            ensure_schema(db)
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO chat_turns(generation,vehicle_id,session_id,turn_id,question,answer,result_mode,citations_json) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (generation if isinstance(generation, int) and not isinstance(generation, bool) else None,
                 vehicle_id[:48], session_id[:48], turn_id, safe_question, safe_answer, safe_mode,
                 json.dumps(safe_citations, ensure_ascii=False, separators=(",", ":"))),
            )
            event_saved = append_event(
                path, generation, vehicle_id, session_id, "conversation.turn",
                {"turn_id": turn_id, "question": safe_question, "answer": safe_answer,
                 "result_mode": safe_mode, "citations": safe_citations, "critical": critical,
                 "critical_gap": critical_gap, "review_required": review_required,
                 "review_reason": review_reason},
                connection=db,
            )
            if not event_saved:
                raise sqlite3.DatabaseError("chat audit event was not saved")
            if review_required:
                flagged = append_event(
                    path, generation, vehicle_id, session_id, "question.review_flagged",
                    {"turn_id": turn_id, "reason": review_reason or "unsupported_critical",
                     "result_mode": safe_mode},
                    connection=db,
                )
                if not flagged:
                    raise sqlite3.DatabaseError("review flag was not saved")
            db.commit()
            return True
        except Exception:
            db.rollback()
            return False
        finally:
            db.close()
    except Exception:
        return False


def chat_messages(db_path: Path, vehicle_id: str, session_id: str) -> list[dict]:
    """Return only the selected pair's private chat messages from one workspace."""
    try:
        path = Path(db_path)
        if not path.is_file():
            return []
        db = sqlite3.connect(path, timeout=0.2)
        db.row_factory = sqlite3.Row
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_turns'").fetchone():
                return []
            rows = db.execute(
                "SELECT question,answer,result_mode,citations_json,occurred_at FROM chat_turns "
                "WHERE vehicle_id=? AND session_id=? ORDER BY chat_id",
                (vehicle_id[:48], session_id[:48]),
            ).fetchall()
            messages = []
            for row in rows:
                try:
                    citations = _citations(json.loads(row["citations_json"]))
                except (TypeError, ValueError):
                    citations = []
                if row["question"]:
                    messages.append({"role": "user", "text": row["question"], "evidence": [], "mode": None,
                                     "created_at": row["occurred_at"]})
                messages.append({"role": "assistant", "text": row["answer"], "evidence": citations,
                                 "mode": row["result_mode"], "created_at": row["occurred_at"]})
            return messages
        finally:
            db.close()
    except Exception:
        return []


def append_event(
    db_path: Path,
    generation: int | None,
    vehicle_id: str | None,
    session_id: str | None,
    event_type: str,
    metadata: object = None,
    *,
    connection: sqlite3.Connection | None = None,
) -> bool:
    """Append one allowlisted event; return False on any observational failure."""
    try:
        if event_type not in EVENT_FIELDS:
            return False
        safe = sanitize(event_type, metadata)
        values = (
            generation if isinstance(generation, int) and not isinstance(generation, bool) else None,
            vehicle_id[:48] if isinstance(vehicle_id, str) else None,
            session_id[:48] if isinstance(session_id, str) else None,
            event_type,
            json.dumps(safe, ensure_ascii=False, separators=(",", ":")),
        )
        if connection is not None:
            savepoint = "operational_event"
            connection.execute(f"SAVEPOINT {savepoint}")
            try:
                connection.execute(
                    "INSERT INTO workflow_events(generation,vehicle_id,session_id,event_type,metadata_json) "
                    "VALUES(?,?,?,?,?)", values,
                )
                connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                return True
            except Exception:
                try:
                    connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                except Exception:
                    pass
                return False
        db = sqlite3.connect(Path(db_path), timeout=0.1)
        try:
            db.execute("PRAGMA busy_timeout=100")
            ensure_schema(db)
            db.execute(
                "INSERT INTO workflow_events(generation,vehicle_id,session_id,event_type,metadata_json) "
                "VALUES(?,?,?,?,?)", values,
            )
            db.commit()
            return True
        finally:
            db.close()
    except Exception:
        return False
