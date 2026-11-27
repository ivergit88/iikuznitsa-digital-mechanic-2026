"""Best-effort, sanitized action events stored beside workflow state."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from .compatibility import FLEET_ENGINES

EVENT_FIELDS = {
    "answer.returned": {"result_mode", "count", "citations"},
    "action.selected": {"engine_model"},
    "diagnosis.requested": {"service"},
    "diagnosis.completed": {"status", "anomaly_type", "signal_quality", "anomaly_score", "confidence", "model_version", "duration_ms"},
    "diagnosis.failed": {"reason", "http_status", "error_type", "duration_ms"},
    "classification.mismatch_guarded": {"guard", "anomaly_type", "outbound_post"},
    "evidence.retrieved": {"source", "count", "citations"},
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
    "state", "ticket_id", "engine_model",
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
    },
    "guard": {"fuel_classification", "engine_symptom"},
    "source": {"diagnosis", "chat_search", "ocr_navigation", "source_conflict"},
    "step": {"chat_tool", "translate_ru", "translate_uz", "translate_hi"},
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
        elif key in {"count", "operations_count", "spare_parts_count", "input_tokens", "output_tokens", "duration_ms", "http_status"}:
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[key] = min(value, 10_000_000)
        elif key in {"anomaly_score", "confidence"}:
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
                result[key] = float(value)
        elif key in _STRING_FIELDS and isinstance(value, str):
            value = value.strip()
            if key in _ENUM_VALUES and value not in _ENUM_VALUES[key]:
                continue
            if key == "anomaly_type" and not re.fullmatch(r"F(?:0[1-9]|1[0-4])", value):
                continue
            if key in {"draft_id", "ticket_id"} and not _ID_PATTERN.fullmatch(value):
                continue
            if key == "model" and not _MODEL_PATTERN.fullmatch(value):
                continue
            if key == "model_version" and not _ID_PATTERN.fullmatch(value):
                continue
            result[key] = value[:250]
    return result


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
