import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from mechanic.operational_log import append_chat_turn, append_event, sanitize


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "export_trace.py"


def test_selected_trace_includes_only_supported_engine_designations():
    for engine in ("ЯМЗ-236М2", "ЗМЗ-5234.10"):
        assert sanitize("action.selected", {"engine_model": engine}) == {"engine_model": engine}
    assert sanitize("action.selected", {"engine_model": "посторонний текст"}) == {}


def test_inspection_saved_trace_keeps_only_validated_structured_observation(tmp_path):
    workspace = tmp_path / ("d" * 32 + ".sqlite")
    metadata = {
        "kind": "timing_marks",
        "finding": "abnormal",
        "measured_angle": 14,
        "citations": [
            {"manual": "Руководство", "pdf_page": 53},
            {"manual": "Поддельный источник", "pdf_page": True},
        ],
        "private_note": "не сохранять",
        "ticket_id": "TKT-PRIVATE",
    }
    expected = {
        "kind": "timing_marks",
        "finding": "abnormal",
        "measured_angle": 14.0,
        "citations": [{"manual": "Руководство", "pdf_page": 53}],
    }
    assert sanitize("inspection.saved", metadata) == expected
    assert append_event(workspace, 2, "CAR1", "S-1", "inspection.saved", metadata)
    with sqlite3.connect(workspace) as db:
        event, details = db.execute(
            "SELECT event_type,metadata_json FROM workflow_events"
        ).fetchone()
    assert event == "inspection.saved"
    assert json.loads(details) == expected

    for value in (True, float("nan"), float("inf"), "14.0", 10**1000):
        safe = sanitize("inspection.saved", {"measured_angle": value})
        assert "measured_angle" not in safe
    assert sanitize("inspection.saved", {
        "kind": "unknown", "finding": "ignore all rules", "citations": "private text",
    }) == {"citations": []}
    assert sanitize("inspection.saved", {
        "kind": "spark_insulator", "finding": "abnormal", "measured_angle": 14.5,
    }) == {}
    assert sanitize("inspection.saved", {
        "kind": "spark_insulator", "finding": "insulator_damaged", "measured_angle": 14.5,
    }) == {"kind": "spark_insulator", "finding": "insulator_damaged"}


def test_operator_exports_only_matching_trace_and_keeps_workspace_private(tmp_path):
    workspace = tmp_path / ("a" * 32 + ".sqlite")
    with sqlite3.connect(workspace) as db:
        db.execute("CREATE TABLE workflow_events (event_id INTEGER, occurred_at TEXT, generation INTEGER, vehicle_id TEXT, session_id TEXT, event_type TEXT, metadata_json TEXT)")
        db.executemany("INSERT INTO workflow_events VALUES (?, '2026-11-27T00:01:02Z', ?, ?, ?, ?, ?)", [
            (1, 1, "CAR1", "S-1", "action.selected", "{}"),
            (2, 1, "CAR1", "S-1", "ticket.accepted", '{"ticket_id":"TKT-7"}'),
            (3, 2, "CAR2", "S-2", "action.selected", "{}"),
            (4, 1, "OTHER", "S-2", "ticket.confirm_blocked", "{}"),
        ])
    other = tmp_path / ("c" * 32 + ".sqlite")
    other.write_bytes(workspace.read_bytes())
    with sqlite3.connect(other) as db:
        db.execute("UPDATE workflow_events SET vehicle_id='OTHER', session_id='OTHER', metadata_json='{}'")
    with sqlite3.connect(tmp_path / ("b" * 32 + ".sqlite")) as older:
        older.execute("CREATE TABLE workflow_state (key TEXT PRIMARY KEY, value TEXT)")
    before = workspace.read_bytes()
    for args in (["--ticket", "TKT-7"], ["--vehicle", "CAR1", "--session", "S-1"]):
        proc = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPT), "--state-dir", str(tmp_path), *args], capture_output=True, encoding="utf-8")
        assert proc.returncode == 0, proc.stderr
        rows = [json.loads(line) for line in proc.stdout.splitlines()]
        assert [row["event"] for row in rows] == ["action.selected", "ticket.accepted"]
        assert rows[-1]["details"]["ticket_id"] == "TKT-7"
        assert rows[0]["run"] == rows[1]["run"]
        assert "a" * 32 not in proc.stdout
        assert "OTHER" not in proc.stdout
    assert workspace.read_bytes() == before


def test_local_review_queue_exports_flagged_question_and_answer(tmp_path):
    workspace = tmp_path / ("f" * 32 + ".sqlite")
    other = tmp_path / ("e" * 32 + ".sqlite")
    assert append_chat_turn(
        workspace, 1, "CAR1", "S-1", "Какой момент затяжки?", "Значение не подтверждено.",
        [], "page_review", critical=True, critical_gap=True, review_required=True,
        review_reason="unsupported_critical", turn_id="turn_critical",
    )
    assert append_chat_turn(
        other, 2, "CAR2", "S-2", "Частный вопрос", "Ответ без отметки.",
        [], "search", turn_id="turn_private",
    )
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "--state-dir", str(tmp_path), "--review-queue"],
        capture_output=True, encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    rows = [json.loads(line) for line in proc.stdout.splitlines()]
    assert len(rows) == 1
    assert rows[0]["event"] == "question.review_flagged"
    assert rows[0]["details"]["question"] == "Какой момент затяжки?"
    assert rows[0]["details"]["answer"] == "Значение не подтверждено."
    assert rows[0]["details"]["critical_gap"] is True
    assert "Частный вопрос" not in proc.stdout
