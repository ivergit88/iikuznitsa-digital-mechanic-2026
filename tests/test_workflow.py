import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from mechanic.workflow import Workflow


class MockHandler(BaseHTTPRequestHandler):
    records = []
    ticket_number = 0
    drop_ticket_response = False

    def log_message(self, *_args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).records.append((self.path, body))
        if self.path == "/diagnose":
            pair = (body["vehicle_id"], body["session_id"])
            status, quality, kind, score, confidence = {
                ("M333YK47", "S-0005"): ("anomaly", "good", "F08", 0.76, 0.73),
                ("M333YK47", "S-0001"): ("normal", "good", None, 0.05, 0.81),
                ("P456AT178", "S-0003"): ("check_failed", "bad", None, None, None),
                ("HIGH", "S-0001"): ("anomaly", "good", "F02", 0.85, 0.60),
                ("WARN", "S-0001"): ("anomaly", "warning", "F02", 0.95, 0.70),
                ("LOW", "S-0001"): ("anomaly", "warning", "F13", 0.63, 0.48),
            }[pair]
            result = {
                **body,
                "status": status,
                "anomaly_type": kind,
                "anomaly_title": {"F02": "Низкое давление масла", "F08": "Дизельная топливоподача", "F13": "Подача бензина"}.get(kind),
                "anomaly_score": score,
                "confidence": confidence,
                "signal_quality": quality,
                "description": "Стук и дымление" if kind else "Проверка без отклонения",
                "model_version": "mock-v1",
            }
            status_code = 200
        elif self.path == "/tickets":
            if type(self).drop_ticket_response:
                self.close_connection = True
                return
            type(self).ticket_number += 1
            result = {"ticket_id": f"TKT-{type(self).ticket_number:04d}", "status": "created"}
            status_code = 201
        else:
            status_code, result = 404, {"detail": "not found"}
        payload = json.dumps(result).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def flow_env(tmp_path):
    MockHandler.records = []
    MockHandler.ticket_number = 0
    MockHandler.drop_ticket_response = False
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    vehicles = {
        "vehicles": [
            {
                "vehicle_id": "M333YK47",
                "engine_model": "ЯМЗ-236М2",
                "sessions": [
                    {"session_id": "S-0005", "status": "anomaly"},
                    {"session_id": "S-0001", "status": "normal"},
                ],
            },
            {
                "vehicle_id": "P456AT178",
                "engine_model": "ЯМЗ-236М2",
                "sessions": [{"session_id": "S-0003", "status": "check_failed"}],
            },
            {"vehicle_id": "HIGH", "engine_model": "ЯМЗ-236М2", "sessions": [{"session_id": "S-0001", "status": "anomaly"}]},
            {"vehicle_id": "WARN", "engine_model": "ЯМЗ-236М2", "sessions": [{"session_id": "S-0001", "status": "anomaly"}]},
            {"vehicle_id": "LOW", "engine_model": "ЯМЗ-236М2", "sessions": [{"session_id": "S-0001", "status": "anomaly"}]},
        ]
    }
    path = tmp_path / "vehicles.json"
    path.write_text(json.dumps(vehicles, ensure_ascii=False), encoding="utf-8")
    db_path = tmp_path / "state.sqlite"
    try:
        yield path, db_path, url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_selection_survives_restart_and_rejects_a_removed_session(flow_env):
    path, db_path, url = flow_env
    flow = Workflow(path, db_path, url, url)
    assert flow.current_selection() is None
    generation = flow.select("P456AT178", "S-0003")
    reopened = Workflow(path, db_path, url, url)
    assert reopened.current_selection() == {
        "vehicle_id": "P456AT178", "session_id": "S-0003", "generation": generation,
    }
    vehicles = json.loads(path.read_text(encoding="utf-8"))
    vehicles["vehicles"][1]["sessions"] = [{"session_id": "NEW"}]
    path.write_text(json.dumps(vehicles), encoding="utf-8")
    assert Workflow(path, db_path, url, url).current_selection() is None


def evidence(engine="ЯМЗ-236М2", operation="Отрегулировать угол опережения впрыска топлива по п. 5.12.1; совместить метку Е."):
    return [{
        "manual": "236.01.01 РК (2014, 287 стр.)",
        "pdf_page": 255,
        "operation": operation,
        "quote": "5.12.1 Установка топливного насоса на двигатель и регулирование угла опережения впрыскивания топлива.",
        "engines": [engine],
        "source_type": "pdf_text",
    }]


def set_repair_context(flow, generation):
    flow.set_diagnosis_context(generation, evidence(), None)


def anomalous_flow(flow_env):
    path, db_path, url = flow_env
    flow = Workflow(path, db_path, url, url)
    generation = flow.select("M333YK47", "S-0005")
    diagnostic = flow.diagnose(generation)
    set_repair_context(flow, generation)
    return flow, generation, diagnostic


def test_ticket_keeps_hypothesis_and_page_for_the_observation(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    proof = {"engines":["ЯМЗ-236М2"], "manual":"РЭ", "pdf_page":53,
             "source_type":"pdf_text", "quote":"Ранний впрыск топлива"}
    preview = flow.draft(generation, diagnostic, [proof, *evidence()])
    assert "ранний впрыск" in preview["payload"]["conclusion"].lower()
    assert {"manual":"РЭ", "pdf_page":53} in preview["payload"]["references"]
    assert flow.confirm(generation, preview["draft_id"])["ticket_id"].startswith("TKT-")


def test_conflict_work_order_keeps_both_manual_references_and_cold_only_operation(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    evidence = [
        {"manual":"236-3902150-Б РЭ (2010, 172 стр.)", "pdf_page":31,
         "quote":"Тепловые зазоры регулировать на холодном двигателе или менее чем через 15 минут после остановки.",
         "operation":"Для демонстрации регулируйте тепловые зазоры только на холодном двигателе. Даже спустя 15 минут двигатель может оставаться горячим.",
         "engines":["ЯМЗ-236М2"]},
        {"manual":"236.01.01 РК (2014, 287 стр.)", "pdf_page":269,
         "quote":"Не ранее чем через 15 мин после остановки двигателя.", "engines":["ЯМЗ-236М2"]},
        {"manual":"236.01.01 РК (2014, 287 стр.)", "pdf_page":276,
         "quote":"На холодном двигателе или не ранее чем через 15 минут после его остановки.", "engines":["ЯМЗ-236М2"]},
        {"manual":"236.01.01 РК (2014, 287 стр.)", "pdf_page":255,
         "operation":"Отрегулировать угол опережения впрыска топлива по п. 5.12.1; совместить метку Е.",
         "quote":"5.12.1 Установка топливного насоса на двигатель и регулирование угла опережения впрыскивания топлива.",
         "engines":["ЯМЗ-236М2"], "source_type":"pdf_text"},
    ]

    payload = flow._build_payload(diagnostic, evidence, "M333YK47", "S-0005")

    assert payload["references"] == [
        {"manual":"236-3902150-Б РЭ (2010, 172 стр.)", "pdf_page":31},
        {"manual":"236.01.01 РК (2014, 287 стр.)", "pdf_page":269},
        {"manual":"236.01.01 РК (2014, 287 стр.)", "pdf_page":276},
        {"manual":"236.01.01 РК (2014, 287 стр.)", "pdf_page":255},
    ]
    assert payload["operations"] == [evidence[0]["operation"], evidence[3]["operation"]]


def test_vehicles_and_successful_ticket_use_server_diagnosis_and_manual_evidence(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)

    assert flow.vehicles()[0]["vehicle_id"] == "M333YK47"
    assert diagnostic["anomaly_type"] == "F08"
    preview = flow.draft(generation, diagnostic, evidence())
    assert preview["payload"]["references"] == [{"manual": "236.01.01 РК (2014, 287 стр.)", "pdf_page": 255}]
    assert preview["payload"]["operations"] == [evidence()[0]["operation"]]
    result = flow.confirm(generation, preview["draft_id"])

    assert result["ticket_id"] == "TKT-0001"
    assert sum(path == "/tickets" for path, _ in MockHandler.records) == 1
    assert flow.receipts("M333YK47") == [
        {"vehicle_id": "M333YK47", "session_id": "S-0005", "ticket_id": "TKT-0001", "state": "sent"}
    ]


@pytest.mark.parametrize("vehicle,session", [("M333YK47", "S-0001"), ("P456AT178", "S-0003")])
def test_normal_or_failed_record_cannot_create_draft_or_ticket(flow_env, vehicle, session):
    path, db_path, url = flow_env
    flow = Workflow(path, db_path, url, url)
    generation = flow.select(vehicle, session)
    diagnostic = flow.diagnose(generation)
    flow.set_diagnosis_context(generation, [], None)

    with pytest.raises(ValueError, match="пригод"):
        flow.draft(generation, diagnostic, evidence())
    assert not [body for path, body in MockHandler.records if path == "/tickets"]


def test_unconfirmed_draft_sends_nothing_and_bad_engine_or_empty_operation_is_rejected(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    draft = flow.draft(generation, diagnostic, evidence())
    with pytest.raises(ValueError, match="подтверд"):
        flow.confirm(generation, "missing-draft")
    with pytest.raises(ValueError, match="двигател"):
        flow.draft(generation, diagnostic, evidence("ЯМЗ-536"))
    with pytest.raises(ValueError, match="операц"):
        flow.draft(generation, diagnostic, evidence(operation=""))
    assert not [body for path, body in MockHandler.records if path == "/tickets"]
    assert draft["draft_id"]


def test_reselect_revokes_draft_and_stale_generation_cannot_diagnose_or_confirm(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    draft = flow.draft(generation, diagnostic, evidence())
    next_generation = flow.select("M333YK47", "S-0001")

    assert next_generation > generation
    with pytest.raises(ValueError, match="измен"):
        flow.confirm(generation, draft["draft_id"])
    with pytest.raises(ValueError, match="измен"):
        flow.diagnose(generation)
    assert not [body for path, body in MockHandler.records if path == "/tickets"]


def test_successful_confirmation_is_idempotent_even_after_workflow_restarts(flow_env):
    path, db_path, url = flow_env
    flow, generation, diagnostic = anomalous_flow(flow_env)
    draft = flow.draft(generation, diagnostic, evidence())
    first = flow.confirm(generation, draft["draft_id"])

    restarted = Workflow(path, db_path, url, url)
    repeated = restarted.confirm(generation, draft["draft_id"])
    assert first["ticket_id"] == repeated["ticket_id"] == "TKT-0001"
    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1


def test_duplicate_draft_reuses_id_and_changed_payload_revokes_old_confirmation(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    first = flow.draft(generation, diagnostic, evidence())
    repeated = flow.draft(generation, diagnostic, evidence())
    assert repeated["draft_id"] == first["draft_id"]

    changed = flow.draft(generation, diagnostic, evidence(operation="Отрегулировать установку топливного насоса по метке Е."))
    assert changed["draft_id"] != first["draft_id"]
    assert changed["payload"]["operations"] == ["Отрегулировать установку топливного насоса по метке Е."]
    with pytest.raises(ValueError, match="Черновик устарел"):
        flow.confirm(generation, first["draft_id"])
    result = flow.confirm(generation, changed["draft_id"])
    assert result["ticket_id"] == "TKT-0001"
    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1


def test_sent_payload_reuse_after_reselection_returns_old_receipt_without_post(flow_env):
    path, db_path, url = flow_env
    flow, generation, diagnostic = anomalous_flow(flow_env)
    first = flow.draft(generation, diagnostic, evidence())
    sent = flow.confirm(generation, first["draft_id"])

    next_generation = flow.select("M333YK47", "S-0005")
    next_diagnosis = flow.diagnose(next_generation)
    set_repair_context(flow, next_generation)
    repeated = flow.draft(next_generation, next_diagnosis, evidence())
    result = Workflow(path, db_path, url, url).confirm(next_generation, repeated["draft_id"])
    assert repeated["draft_id"] == first["draft_id"]
    assert result["ticket_id"] == sent["ticket_id"] == "TKT-0001"
    assert result["duplicate"] is True
    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1


def test_confirmed_inspection_cannot_create_a_second_ticket_for_same_check(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    initial = flow.draft(generation, diagnostic, evidence())
    receipt = flow.confirm(generation, initial["draft_id"])
    repeated = flow.draft(generation, diagnostic, evidence(operation="Отрегулировать уточнённое положение насоса."))
    assert repeated["ticket_id"] == receipt["ticket_id"]
    assert repeated["state"] == "sent" and repeated["payload"] == initial["payload"]


def test_lost_ticket_response_is_durable_uncertain_and_never_retried(flow_env):
    path, db_path, url = flow_env
    flow, generation, diagnostic = anomalous_flow(flow_env)
    draft = flow.draft(generation, diagnostic, evidence())
    MockHandler.drop_ticket_response = True

    with pytest.raises(RuntimeError, match="неизвест"):
        flow.confirm(generation, draft["draft_id"])
    restarted = Workflow(path, db_path, url, url)
    with pytest.raises((RuntimeError, ValueError), match="неизвест|повтор"):
        restarted.confirm(generation, draft["draft_id"])
    with pytest.raises(RuntimeError, match="неизвест"):
        restarted.draft(generation, diagnostic, evidence())

    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1
    assert flow.receipts("M333YK47")[0]["state"] == "uncertain"
    assert flow.receipts("M333YK47")[0]["ticket_id"] is None


def test_two_concurrent_confirmations_make_one_post_and_share_receipt(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    draft = flow.draft(generation, diagnostic, evidence(), urgency="low")
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(flow.confirm, generation, draft["draft_id"]) for _ in range(2)]
        results = [future.result(timeout=5) for future in futures]

    assert {result["ticket_id"] for result in results} == {"TKT-0001"}
    sent_payloads = [body for route, body in MockHandler.records if route == "/tickets"]
    assert len(sent_payloads) == 1
    assert sent_payloads[0] == draft["payload"]
    assert sent_payloads[0]["urgency"] == "low"


def test_client_cannot_replace_authoritative_diagnosis_or_invent_parts(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    forged = dict(diagnostic, anomaly_type="F12", vehicle_id="P456AT178")
    with pytest.raises(ValueError):
        flow.draft(generation, forged, evidence())

    preview = flow.draft(generation, diagnostic, evidence())
    assert preview["payload"]["spare_parts"] == []
    assert preview["payload"]["anomaly_type"] == "F08"


def test_priority_uses_conservative_quality_and_confidence_rule(flow_env):
    path, db_path, url = flow_env
    flow = Workflow(path, db_path, url, url)
    for vehicle_id, expected in [("HIGH", "high"), ("WARN", "medium")]:
        generation = flow.select(vehicle_id, "S-0001")
        diagnostic = flow.diagnose(generation)
        set_repair_context(flow, generation)
        preview = flow.draft(generation, diagnostic, evidence())
        assert preview["payload"]["urgency"] == expected
        assert preview["urgency_reason"]

    generation = flow.select("LOW", "S-0001")
    diagnostic = flow.diagnose(generation)
    set_repair_context(flow, generation)
    with pytest.raises(ValueError, match="порог"):
        flow.draft(generation, diagnostic, evidence())


def test_mechanic_can_lower_recommended_urgency_and_confirm_exact_preview(flow_env):
    path, db_path, url = flow_env
    flow = Workflow(path, db_path, url, url)
    generation = flow.select("HIGH", "S-0001")
    diagnostic = flow.diagnose(generation)
    set_repair_context(flow, generation)

    recommended = flow.draft(generation, diagnostic, evidence())
    assert recommended["recommended_urgency"] == "high"
    assert recommended["payload"]["urgency"] == "high"
    assert "рекомендац" in recommended["urgency_reason"].lower()

    revised = flow.draft(generation, diagnostic, evidence(), urgency="low")
    assert revised["recommended_urgency"] == "high"
    assert revised["payload"]["urgency"] == "low"
    assert "механик" in revised["urgency_reason"].lower()
    assert "с высокого" in revised["urgency_reason"]
    assert "на низкий" in revised["urgency_reason"]
    with pytest.raises(ValueError, match="устарел"):
        flow.confirm(generation, recommended["draft_id"])

    result = flow.confirm(generation, revised["draft_id"])
    ticket_payload = [body for route, body in MockHandler.records if route == "/tickets"]
    assert result["ticket_id"] == "TKT-0001"
    assert ticket_payload == [revised["payload"]]


def test_same_mechanic_urgency_choice_is_idempotent_and_different_choice_revises(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    first = flow.draft(generation, diagnostic, evidence(), urgency="medium")
    repeated = flow.draft(generation, diagnostic, evidence(), urgency="medium")
    assert repeated["draft_id"] == first["draft_id"]
    assert repeated["payload"] == first["payload"]
    assert repeated["recommended_urgency"] == "medium"
    assert "механик" in repeated["urgency_reason"].lower()
    assert "совпадает" in repeated["urgency_reason"].lower()

    revised = flow.draft(generation, diagnostic, evidence(), urgency="low")
    assert revised["draft_id"] != first["draft_id"]
    assert revised["payload"]["urgency"] == "low"
    with pytest.raises(ValueError, match="Черновик устарел"):
        flow.confirm(generation, first["draft_id"])


@pytest.mark.parametrize("urgency", ["urgent", "HIGH", "", 1, False])
def test_invalid_mechanic_urgency_is_rejected_without_replacing_valid_draft(flow_env, urgency):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    existing = flow.draft(generation, diagnostic, evidence())

    with pytest.raises(ValueError, match="приоритет"):
        flow.draft(generation, diagnostic, evidence(), urgency=urgency)

    assert flow.confirm(generation, existing["draft_id"])["ticket_id"] == "TKT-0001"
    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1


def test_mechanic_cannot_change_urgency_after_send_or_uncertain_attempt(flow_env):
    path, db_path, url = flow_env
    flow, generation, diagnostic = anomalous_flow(flow_env)
    initial = flow.draft(generation, diagnostic, evidence(), urgency="low")
    receipt = flow.confirm(generation, initial["draft_id"])

    frozen = flow.draft(generation, diagnostic, evidence(), urgency="high")
    assert frozen["state"] == "sent"
    assert frozen["ticket_id"] == receipt["ticket_id"]
    assert frozen["payload"] == initial["payload"]
    assert frozen["payload"]["urgency"] == "low"
    repeated = Workflow(path, db_path, url, url).confirm(generation, initial["draft_id"])
    assert repeated["ticket_id"] == receipt["ticket_id"]
    assert repeated["duplicate"] is True
    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1


def test_mechanic_cannot_change_urgency_after_uncertain_attempt(flow_env):
    uncertain_flow, generation, diagnostic = anomalous_flow(flow_env)
    pending = uncertain_flow.draft(generation, diagnostic, evidence())
    MockHandler.drop_ticket_response = True
    with pytest.raises(RuntimeError, match="неизвест"):
        uncertain_flow.confirm(generation, pending["draft_id"])
    with pytest.raises(RuntimeError, match="неизвест"):
        uncertain_flow.draft(generation, diagnostic, evidence(), urgency="low")


def test_legacy_draft_without_urgency_choice_migrates_and_stays_confirmable(flow_env):
    path, db_path, url = flow_env
    flow, generation, diagnostic = anomalous_flow(flow_env)
    draft = flow.draft(generation, diagnostic, evidence())
    reviewed_payload = draft["payload"]
    with sqlite3.connect(db_path) as db:
        db.execute("ALTER TABLE drafts DROP COLUMN urgency_choice")

    migrated = Workflow(path, db_path, url, url)
    repeated = migrated.draft(generation, diagnostic, evidence())
    assert repeated["draft_id"] == draft["draft_id"]
    assert repeated["payload"] == reviewed_payload
    result = migrated.confirm(generation, draft["draft_id"])
    ticket_payload = [body for route, body in MockHandler.records if route == "/tickets"]
    assert result["ticket_id"] == "TKT-0001"
    assert ticket_payload == [reviewed_payload]


def read_workflow_events(db_path):
    with sqlite3.connect(db_path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT event_id, occurred_at, generation, vehicle_id, session_id, event_type, metadata_json "
            "FROM workflow_events ORDER BY event_id"
        )]


def test_workflow_events_capture_one_action_priority_receipt_and_replay(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    proof = [{
        "manual": "236.01.01 РК",
        "pdf_page": 255,
        "operation": "Отрегулировать угол опережения впрыска топлива по п. 5.12.1; совместить метку Е.",
        "quote": "Секретный тестовый фрагмент не должен попасть в журнал.",
        "engines": ["ЯМЗ-236М2"],
        "source_type": "pdf_text",
    }]

    draft = flow.draft(generation, diagnostic, proof, urgency="low")
    receipt = flow.confirm(generation, draft["draft_id"])
    replay = flow.confirm(generation, draft["draft_id"])

    events = read_workflow_events(flow_env[1])
    event_types = [event["event_type"] for event in events]
    assert event_types == [
        "action.selected", "diagnosis.requested", "diagnosis.completed",
        "ticket.draft_created", "ticket.post_attempted", "ticket.accepted", "ticket.replayed",
    ]
    assert all(event["generation"] == generation for event in events)
    assert all(event["vehicle_id"] == "M333YK47" and event["session_id"] == "S-0005" for event in events)
    assert all(event["occurred_at"].endswith("Z") for event in events)
    details = {event["event_type"]: json.loads(event["metadata_json"]) for event in events}
    assert details["ticket.draft_created"]["recommended_urgency"] == "medium"
    assert details["ticket.draft_created"]["selected_urgency"] == "low"
    assert details["ticket.draft_created"]["citations"] == [{"manual": "236.01.01 РК", "pdf_page": 255}]
    assert "Секретный тестовый фрагмент" not in " ".join(event["metadata_json"] for event in events)
    assert details["ticket.post_attempted"]["outbound_post"] is True
    assert details["ticket.accepted"]["ticket_id"] == receipt["ticket_id"] == "TKT-0001"
    assert details["ticket.replayed"]["outbound_post"] is False
    assert replay["duplicate"] is True
    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1


def test_workflow_event_failure_does_not_change_confirmation_result(flow_env, monkeypatch):
    from mechanic import operational_log

    flow, generation, diagnostic = anomalous_flow(flow_env)
    draft = flow.draft(generation, diagnostic, evidence(), urgency="low")

    def fail(*_args, **_kwargs):
        raise OSError("simulated read-only or unavailable event store")

    monkeypatch.setattr(operational_log, "append_event", fail)
    receipt = flow.confirm(generation, draft["draft_id"])

    assert receipt["ticket_id"] == "TKT-0001"
    assert flow.receipts("M333YK47")[0]["state"] == "sent"
    assert sum(route == "/tickets" for route, _ in MockHandler.records) == 1


def _timing_context_evidence():
    return [
        {"manual": "236.01.01 РК (2014, 287 стр.)", "pdf_page": 255,
         "operation": "Отрегулировать угол опережения впрыска топлива по п. 5.12.1; совместить метку Е.",
         "quote": "5.12.1 Установка топливного насоса на двигатель и регулировка угла опережения впрыскивания топлива производится согласно метке Е.",
         "engines": ["ЯМЗ-236М2"], "source_type": "pdf_text"},
        {"manual": "236.01.01 РК (2014, 287 стр.)", "pdf_page": 276,
         "operation": "Проверить угол опережения впрыска топлива.",
         "quote": "6.5.4 Проверить угол опережения впрыска топлива.",
         "engines": ["ЯМЗ-236М2"], "source_type": "pdf_text"},
    ]


def _verified_timing_flow(flow_env):
    flow, generation, diagnostic = anomalous_flow(flow_env)
    context = _timing_context_evidence()
    flow.set_diagnosis_context(generation, context, "timing_marks")
    return flow, generation, diagnostic, context


def test_timing_marks_match_finishes_without_ticket_and_invalidates_draft(flow_env):
    flow, generation, diagnostic, context = _verified_timing_flow(flow_env)

    initial = flow.inspection_state(generation)
    assert initial["inspection"] is None
    assert initial["draft_available"] is False
    with pytest.raises(ValueError, match="осмотр"):
        flow.draft(generation, diagnostic, context)

    saved = flow.save_inspection(generation, "abnormal", measured_angle=14.5)
    assert saved["inspection"] == {
        "finding": "abnormal", "measured_angle": 14.5, "kind": "timing_marks",
        "updated_at": saved["inspection"]["updated_at"],
    }
    assert saved["draft_available"] is True
    draft = flow.draft(generation, diagnostic, context)
    assert any("5.12.1" in operation for operation in draft["payload"]["operations"])

    matched = flow.save_inspection(generation, "normal", measured_angle=15)
    assert matched["draft_available"] is False
    assert matched["inspection"]["finding"] == "normal"
    with pytest.raises(ValueError, match="осмотр"):
        flow.confirm(generation, draft["draft_id"])
    assert not [body for route, body in MockHandler.records if route == "/tickets"]


def test_inspection_is_per_pair_and_restores_the_mechanics_urgency_after_switch_and_restart(flow_env):
    path, db_path, url = flow_env
    flow, generation, diagnostic, context = _verified_timing_flow(flow_env)
    flow.save_inspection(generation, "abnormal")
    draft = flow.draft(generation, diagnostic, context, urgency="high")
    assert draft["payload"]["urgency"] == "high"

    flow.select("M333YK47", "S-0001")
    resumed_generation = flow.select("M333YK47", "S-0005")
    resumed = Workflow(path, db_path, url, url)
    resumed_diagnostic = resumed.diagnose(resumed_generation)
    resumed.set_diagnosis_context(resumed_generation, context, "timing_marks")
    state = resumed.inspection_state(resumed_generation)

    assert state["inspection"]["finding"] == "abnormal"
    assert state["draft_available"] is True
    assert state["resume_urgency"] == "high"
    assert state["inspection"]["measured_angle"] is None
    assert resumed_diagnostic == diagnostic


@pytest.mark.parametrize("finding,angle", [("unexpected", None), ("normal", float("inf")), ("normal", True)])
def test_inspection_rejects_unrecognized_finding_and_nonfinite_or_boolean_angle(flow_env, finding, angle):
    flow, generation, diagnostic, context = _verified_timing_flow(flow_env)

    with pytest.raises(ValueError):
        flow.save_inspection(generation, finding, measured_angle=angle)

    assert flow.inspection_state(generation)["inspection"] is None
    assert not [body for route, body in MockHandler.records if route == "/tickets"]
