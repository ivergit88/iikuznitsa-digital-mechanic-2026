from threading import RLock
from types import SimpleNamespace

from fastapi.testclient import TestClient

from mechanic import app as app_module
from mechanic.compatibility import incompatibility
from mechanic.history import build_history_answer


def fuel_conflict(engine="ЗМЗ-5234.10"):
    return {
        "vehicle_id": "Y652CK98",
        "session_id": "S-0132",
        "status": "anomaly",
        "signal_quality": "good",
        "anomaly_type": "F08",
        "anomaly_title": "Дизельная топливоподача",
        "description": "Проверить дизельную топливоподачу",
        "anomaly_score": 0.76,
        "confidence": 0.73,
        "model_version": "mock-v1",
    }


def make_current(diagnostic=None, engine="ЗМЗ-5234.10", sessions=None, flow=None):
    vehicle = {
        "vehicle_id": "Y652CK98",
        "engine_model": engine,
        "make": "ПАЗ",
        "model": "ПАЗ-3205",
        "garage_no": "0132",
        "sessions": sessions or [{
            "session_id": "S-0132",
            "checked_at": "2026-11-26T10:00:00Z",
            "status": "anomaly",
            "signal_quality": "good",
            "anomaly_type": "F08",
            "anomaly_title": "Дизельная топливоподача",
            "description": "Проверить дизельную топливоподачу",
            "anomaly_score": 0.76,
            "confidence": 0.73,
        }],
    }
    return SimpleNamespace(
        lock=RLock(), generation=1, vehicle=vehicle, fleet={vehicle["vehicle_id"]: vehicle},
        session_id="S-0132", diagnostic=diagnostic, evidence=[], last_manual=None,
        check=lambda generation: None, flow=flow or SimpleNamespace(
            diagnose=lambda generation: diagnostic,
            receipts=lambda vehicle_id: [],
        ),
    )


def test_organizer_case_flags_zmz5234_f08_diesel_classification():
    reason = incompatibility("ЗМЗ-5234.10", fuel_conflict())

    assert reason is not None
    assert "бензинов" in reason.casefold()
    assert "f08" in reason.casefold()
    assert "повтор" in reason.casefold()
    assert "специалист" in reason.casefold()
    assert "ошибка классификации" in reason.casefold()


def test_only_authoritatively_known_petrol_engines_get_diesel_f08_guard():
    for engine in ("ЗМЗ-5234.10", "ЗМЗ-40904.10", "ЗМЗ-40905.10"):
        assert incompatibility(engine, fuel_conflict()) is not None

    assert incompatibility("ЗМЗ-unknown", fuel_conflict()) is None


def test_same_f08_class_remains_eligible_for_known_diesel_engines():
    diagnostic = {**fuel_conflict(), "description": "Жесткая работа дизельной топливоподачи"}

    assert incompatibility("ЯМЗ-236М2", diagnostic) is None
    assert incompatibility("ЯМЗ-536", diagnostic) is None


def test_other_class_needs_a_concrete_diesel_system_claim():
    diagnostic = {
        **fuel_conflict(),
        "anomaly_type": "F13",
        "anomaly_title": "Неровный холостой ход",
        "description": "Стук звучит как у дизеля",
    }
    assert incompatibility("ЗМЗ-5234.10", diagnostic) is None

    diagnostic["description"] = "Проверить дизельную систему подачи топлива"
    assert incompatibility("ЗМЗ-5234.10", diagnostic) is not None


def test_diagnosis_masks_conflicting_ml_class_and_never_retrieves_manuals(monkeypatch):
    diagnostic = fuel_conflict()
    current = make_current(flow=SimpleNamespace(diagnose=lambda generation: diagnostic))
    monkeypatch.setattr(app_module, "library", lambda: (_ for _ in ()).throw(
        AssertionError("conflicting ML output must not retrieve a procedure")))

    reply = app_module.diagnose(current, 1)

    assert reply["diagnostic"]["status"] == "classification_conflict"
    assert reply["diagnostic"]["anomaly_type"] is None
    assert reply["diagnostic"]["anomaly_title"] is None
    assert reply["diagnostic"]["classification_conflict"] is True
    assert reply["summary"]["classification_conflict"] is True
    assert reply["summary"]["evidence"] == []
    assert reply["summary"]["hypothesis"] == ""
    assert reply["summary"]["procedure"] is None
    assert reply["summary"]["can_draft"] is False


def test_followup_is_blocked_before_manual_search_for_active_conflict(monkeypatch):
    current = make_current(diagnostic=fuel_conflict())
    monkeypatch.setattr(app_module, "library", lambda: (_ for _ in ()).throw(
        AssertionError("follow-up must not retrieve diesel procedures")))
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: (_ for _ in ()).throw(
        AssertionError("follow-up must not be delegated to the model")))

    reply = app_module.answer_question(SimpleNamespace(
        generation=1, question="Как проверить топливоподачу после F08?",
    ), current)

    assert reply["mode"] == "classification_conflict"
    assert reply["evidence"] == []
    assert "ошибка классификации" in reply["text"].casefold()
    assert "повтор" in reply["text"].casefold()


def test_selected_fleet_session_blocks_manual_before_diagnosis_is_clicked(monkeypatch):
    current = make_current(diagnostic=None)
    monkeypatch.setattr(app_module, "library", lambda: (_ for _ in ()).throw(
        AssertionError("selected conflict must block before retrieval")))

    reply = app_module.answer_question(SimpleNamespace(
        generation=1, question="Что проверить по этой ошибке?",
    ), current)

    assert reply["mode"] == "classification_conflict"
    assert "F08" in reply["text"]
    assert "Дизельная топливоподача" in reply["text"]
    assert "Повторите замер" in reply["text"]


def test_multilingual_ask_keeps_the_conflict_guard_for_manual_followup(monkeypatch):
    current = make_current(diagnostic=fuel_conflict())
    monkeypatch.setattr(app_module, "room", lambda request, response: current)
    monkeypatch.setattr(app_module, "library", lambda: (_ for _ in ()).throw(
        AssertionError("multilingual follow-up must not retrieve a procedure")))
    client = TestClient(app_module.app)

    response = client.post("/api/ask", json={
        "generation": 1,
        "language": "uz",
        "question": "Yoqilg'i purkashning ilgarilash burchagini qanday tekshirish kerak?",
    })

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "classification_conflict"
    assert body["evidence"] == []
    assert "takrorlang" in body["text"].casefold()
    assert body["classification_conflict"] is True


def test_draft_route_rejects_conflict_before_workflow_or_ticket_call(monkeypatch):
    calls = []
    current = make_current(diagnostic=fuel_conflict(), flow=SimpleNamespace(
        draft=lambda *args, **kwargs: calls.append("draft"),
        confirm=lambda *args, **kwargs: calls.append("ticket"),
    ))
    monkeypatch.setattr(app_module, "room", lambda request, response: current)
    client = TestClient(app_module.app)

    response = client.post("/api/draft", json={
        "generation": 1,
        "damaged_insulator": False,
        "urgency": "medium",
    })

    assert response.status_code == 409
    assert calls == []


def test_fleet_and_history_expose_conflict_without_counting_it_as_a_repeat(monkeypatch):
    current = make_current()
    monkeypatch.setattr(app_module, "room", lambda request, response: current)
    client = TestClient(app_module.app)

    fleet = client.get("/api/fleet").json()
    row = next(vehicle for vehicle in fleet if vehicle["vehicle_id"] == "Y652CK98")
    assert row["band"] == "Требует внимания"
    assert "повтор" in row["next_action"].casefold()
    assert row["sessions"][0]["classification_conflict"] is True

    history = app_module.history_answer(current)
    assert "класс ml не подтверждён" in history["text"].casefold()
    assert "дизельная топливоподача" not in history["text"].casefold()
    assert "F08" not in history["text"]
    assert "Повторные отклонения" not in history["text"]


def test_history_does_not_count_explicitly_flagged_classification_conflict():
    vehicle = {
        "vehicle_id": "Y652CK98",
        "sessions": [{
            "session_id": "S-0132", "checked_at": "2026-11-26T10:00:00Z",
            "status": "anomaly", "signal_quality": "good", "anomaly_type": "F08",
            "anomaly_title": "Дизельная топливоподача", "anomaly_score": 0.76,
            "confidence": 0.73, "classification_conflict": True,
        }],
    }

    reply = build_history_answer(vehicle, "S-0132", [])

    assert "F08" not in reply["text"]
    assert "Дизельная топливоподача" not in reply["text"]
    assert "Повторные отклонения" not in reply["text"]
    assert "Класс ML не подтверждён" in reply["text"]
