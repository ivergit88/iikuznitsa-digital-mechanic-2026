"""Shared, read-only shift handoffs built from authoritative work actions."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from .operational_log import _citations


_PAIR_ID = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
_ANOMALY = re.compile(r"^F(?:0[1-9]|1[0-4])$")
_STAGES = {"diagnosis", "inspection_saved", "sent"}
_STAGE_ORDER = {"diagnosis": 1, "inspection_saved": 2, "sent": 3}
_QUALITIES = {"good": "хорошее", "warning": "с помехами", "bad": "низкое", None: "не указано"}
_INSPECTIONS = {
    "damaged_insulator": "повреждение изолятора свечи подтверждено",
    "no_damage": "повреждение изолятора свечи не обнаружено",
}
_RECORDED_INSPECTIONS = {
    ("timing_marks", "normal"): ("Сверка меток сохранена: метки совпали.",
                                   "Сверьте результат с регламентом; решение о выпуске принимает ОТК."),
    ("timing_marks", "abnormal"): ("Сверка меток сохранена: метки не совпали.",
                                     "Передайте расхождение меток специалисту для проверки момента впрыска."),
    ("spark_insulator", "normal"): ("Осмотр сохранён: изолятор свечи цел.",
                                      "Продолжите диагностику по подтверждённому отклонению."),
    ("spark_insulator", "insulator_damaged"): ("Осмотр сохранён: повреждение изолятора свечи подтверждено.",
                                                "Проверьте состав заявки; отправка требует отдельного подтверждения."),
}
_DEFAULT_NEXT = {
    "normal": "Продолжать эксплуатацию по регламенту парка; выпуск определяет ОТК.",
    "check_failed": "Повторить акустический замер.",
    "classification_conflict": "Сверить двигатель и передать расхождение специалисту.",
    "anomaly": "Передать результат специалисту ОТК для определения дальнейшего шага.",
}
_SECRET_MARKER = re.compile(r"draft[ _-]?id|ticket[ _-]?id|generation|cookie|session\.key", re.I)


def _ensure_schema(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS handoffs (
            vehicle_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            stage TEXT NOT NULL DEFAULT 'diagnosis',
            step TEXT NOT NULL,
            next_action TEXT NOT NULL,
            sources_json TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            PRIMARY KEY(vehicle_id, session_id)
        )"""
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(handoffs)")}
    if "stage" not in columns:
        db.execute("ALTER TABLE handoffs ADD COLUMN stage TEXT NOT NULL DEFAULT 'diagnosis'")
        db.execute(
            "UPDATE handoffs SET stage=CASE "
            "WHEN step LIKE 'Заявка отправлена%' THEN 'sent' "
            "WHEN step LIKE 'Осмотр сохранён%' THEN 'inspection_saved' "
            "ELSE 'diagnosis' END"
        )


def _valid_pair(vehicle_id: object, session_id: object) -> bool:
    return (isinstance(vehicle_id, str) and isinstance(session_id, str)
            and bool(_PAIR_ID.fullmatch(vehicle_id)) and bool(_PAIR_ID.fullmatch(session_id)))


def _clean_next_action(value: object, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    value = " ".join(value.split())[:400]
    if not value or _SECRET_MARKER.search(value):
        return fallback
    return value


def _summary(vehicle_id: str, session_id: str, step: str, next_action: str,
             sources: list[dict], updated_at: str | None = None) -> dict:
    result = {
        "vehicle_id": vehicle_id,
        "session_id": session_id,
        "step": step,
        "next_action": next_action,
        "sources": sources,
    }
    if updated_at is not None:
        result["updated_at"] = updated_at
    return result


def save_handoff(
    state_dir: Path,
    vehicle_id: str,
    session_id: str,
    stage: str,
    *,
    status: str | None = None,
    anomaly_code: str | None = None,
    signal_quality: str | None = None,
    finding: str | None = None,
    inspection_kind: str | None = None,
    next_action: str | None = None,
    citations: object = None,
    ticket_id: str | None = None,
) -> dict | None:
    """Save a server-generated summary without private chat or action IDs.

    The only shared content comes from known workflow stages, structured
    diagnosis labels, validated manual citations, and a backend-selected next
    action. ``ticket_id`` is accepted only to make call sites convenient, then
    intentionally discarded; neither it nor draft identifiers are persisted.
    """
    if not _valid_pair(vehicle_id, session_id) or stage not in _STAGES:
        return None
    sources = _citations(citations)
    if stage == "diagnosis":
        if status not in _DEFAULT_NEXT:
            return None
        if status == "anomaly":
            code = anomaly_code if isinstance(anomaly_code, str) and _ANOMALY.fullmatch(anomaly_code) else None
            quality = signal_quality if signal_quality in _QUALITIES else None
            code_text = f" {code}" if code else ""
            step = f"Диагностика сохранена: выявлено отклонение{code_text}; качество сигнала {_QUALITIES[quality]}."
        elif status == "normal":
            step = "Диагностика сохранена: отклонений не обнаружено."
        elif status == "check_failed":
            step = "Диагностика сохранена: запись непригодна."
        else:
            step = "Диагностика сохранена: класс двигателя требует проверки."
        action = _clean_next_action(next_action, _DEFAULT_NEXT[status])
    elif stage == "inspection_saved":
        recorded = _RECORDED_INSPECTIONS.get((inspection_kind, finding))
        if recorded:
            step, action = recorded
        else:
            description = _INSPECTIONS.get(finding) if isinstance(finding, str) else None
            step = "Осмотр сохранён" + (f": {description}." if description else ".")
            action = "Проверьте состав заявки; отправка требует отдельного подтверждения."
    else:
        step = "Заявка отправлена в ТОиР."
        action = "Дождаться результата ТОиР."

    path = Path(state_dir) / "handoffs.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=1.0)
    try:
        db.execute("PRAGMA busy_timeout=1000")
        db.execute("PRAGMA journal_mode=WAL")
        _ensure_schema(db)
        db.commit()
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT vehicle_id,session_id,stage,step,next_action,sources_json,updated_at FROM handoffs "
            "WHERE vehicle_id=? AND session_id=?", (vehicle_id, session_id),
        ).fetchone()
        if previous and _STAGE_ORDER[stage] < _STAGE_ORDER.get(previous["stage"], 1):
            db.rollback()
            return _row_summary(previous)
        if previous and stage != "diagnosis" and citations is None:
            sources = _row_summary(previous)["sources"]
        db.execute(
            "INSERT INTO handoffs(vehicle_id,session_id,stage,step,next_action,sources_json,updated_at) "
            "VALUES(?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now')) "
            "ON CONFLICT(vehicle_id,session_id) DO UPDATE SET stage=excluded.stage,step=excluded.step,"
            "next_action=excluded.next_action,"
            "sources_json=excluded.sources_json,updated_at=excluded.updated_at",
            (vehicle_id, session_id, stage, step, action,
             json.dumps(sources, ensure_ascii=False, separators=(",", ":"))),
        )
        db.commit()
        row = db.execute(
            "SELECT updated_at FROM handoffs WHERE vehicle_id=? AND session_id=?",
            (vehicle_id, session_id),
        ).fetchone()
        return _summary(vehicle_id, session_id, step, action, sources, row[0] if row else None)
    except sqlite3.Error:
        db.rollback()
        return None
    finally:
        db.close()


def _row_summary(row) -> dict:
    try:
        sources = _citations(json.loads(row["sources_json"]))
    except (TypeError, ValueError):
        sources = []
    return _summary(row["vehicle_id"], row["session_id"], row["step"], row["next_action"],
                     sources, row["updated_at"])


def get_handoff(state_dir: Path, vehicle_id: str, session_id: str) -> dict | None:
    if not _valid_pair(vehicle_id, session_id):
        return None
    path = Path(state_dir) / "handoffs.sqlite"
    if not path.is_file():
        return None
    db = sqlite3.connect(path, timeout=1.0)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoffs'").fetchone():
            return None
        row = db.execute(
            "SELECT vehicle_id,session_id,step,next_action,sources_json,updated_at FROM handoffs "
            "WHERE vehicle_id=? AND session_id=?",
            (vehicle_id, session_id),
        ).fetchone()
        return _row_summary(row) if row else None
    except sqlite3.Error:
        return None
    finally:
        db.close()


def list_handoffs(state_dir: Path) -> list[dict]:
    path = Path(state_dir) / "handoffs.sqlite"
    if not path.is_file():
        return []
    db = sqlite3.connect(path, timeout=1.0)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoffs'").fetchone():
            return []
        rows = db.execute(
            "SELECT vehicle_id,session_id,step,next_action,sources_json,updated_at FROM handoffs "
            "ORDER BY updated_at DESC,vehicle_id,session_id"
        ).fetchall()
        return [_row_summary(row) for row in rows if _valid_pair(row["vehicle_id"], row["session_id"])]
    except sqlite3.Error:
        return []
    finally:
        db.close()
