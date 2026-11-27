from threading import RLock
from types import SimpleNamespace

import httpx
import pytest

from mechanic import app as app_module
from mechanic import dialogue


class SearchResults:
    def search(self, engine, question, limit=5):
        return [{
            "manual": "Unverified candidate manual",
            "pdf_page": 17,
            "quote": "Unverified candidate text",
            "engines": [engine],
        }]

    def search_ocr_pages(self, *args, **kwargs):
        pytest.fail("fallback must not emit OCR navigation candidates")


class EmptySearchResults(SearchResults):
    def search(self, engine, question, limit=5):
        return []


def make_current(events=None):
    recorder = lambda *args: events.append(args) if events is not None else None
    return SimpleNamespace(
        lock=RLock(), generation=1,
        vehicle={"engine_model": "ЯМЗ-536", "vehicle_id": "test"},
        session_id="session-1", diagnostic=None, evidence=[], last_manual=None,
        check=lambda generation: None,
        flow=SimpleNamespace(record_event=recorder),
    )


def install_search(monkeypatch):
    monkeypatch.setattr(app_module, "library", lambda: SearchResults())
    monkeypatch.setattr(app_module, "context_passages", lambda *args: [])


@pytest.mark.parametrize("selection_mode,expected_mode", [
    ("busy", "busy"),
    ("unavailable", "unavailable"),
    ("model", "unavailable"),  # model returned an invalid candidate id
    ("search", "search"),  # model explicitly returned no matching passage
])
def test_failed_or_invalid_model_selection_returns_no_retrieval_candidates(
    monkeypatch, selection_mode, expected_mode
):
    install_search(monkeypatch)
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: ("manual", None, selection_mode))
    current = make_current()

    reply = app_module.answer_question(
        app_module.Question(generation=1, question="Как проверить узел?"), current
    )

    assert reply["mode"] == expected_mode
    assert reply["evidence"] == []
    assert "Unverified candidate" not in reply["text"]
    assert "уточните" in reply["text"].casefold() or "повторите" in reply["text"].casefold()


def test_unavailable_tyre_answer_asks_for_marking_and_vehicle_source(monkeypatch):
    install_search(monkeypatch)
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: ("manual", None, "unavailable"))

    reply = app_module.answer_question(
        app_module.Question(generation=1, question="Какое давление в шинах?"), make_current()
    )

    assert reply["evidence"] == []
    assert "маркиров" in reply["text"].casefold()
    assert "руководств" in reply["text"].casefold() or "таблич" in reply["text"].casefold()


def test_tyre_fallback_recognizes_genitive_plural_shin(monkeypatch):
    install_search(monkeypatch)
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: ("manual", None, "unavailable"))

    reply = app_module.answer_question(
        app_module.Question(generation=1, question="Какое давление шин?"), make_current()
    )

    assert "маркиров" in reply["text"].casefold()


def test_invalid_selection_without_candidates_does_not_fall_through_to_ocr(monkeypatch):
    monkeypatch.setattr(app_module, "library", lambda: EmptySearchResults())
    monkeypatch.setattr(app_module, "context_passages", lambda *args: [])
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: ("manual", None, "model"))

    reply = app_module.answer_question(
        app_module.Question(generation=1, question="Что проверить по этому узлу?"), make_current()
    )

    assert reply["mode"] == "search"
    assert reply["evidence"] == []
    assert "дефектов" not in reply["text"].casefold()


def test_machine_and_retired_do_not_trigger_tyre_fallback():
    machine = app_module._model_fallback("Как подготовить машину к работе?", "unavailable")
    retired = app_module._model_fallback("retired engine question", "unavailable")

    assert "маркиров" not in machine["text"].casefold()
    assert "маркиров" not in retired["text"].casefold()


@pytest.mark.parametrize(("language", "question", "localized_marker"), [
    ("uz", "Shina bosimi qancha?", "shinaning"),
    ("hi", "टायर का दबाव कितना है?", "टायर"),
])
def test_multilingual_tyre_fallback_keeps_busy_mode_and_logs_zero_citations(
    monkeypatch, language, question, localized_marker
):
    events = []
    install_search(monkeypatch)
    monkeypatch.setattr(app_module, "russian_question", lambda question, language, runtime: "Какое давление в шинах?")
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: ("manual", None, "busy"))
    current = make_current(events)

    reply = app_module._answer_in_room(
        app_module.Question(generation=1, language=language, question=question), current
    )

    assert reply["mode"] == "busy"
    assert reply["evidence"] == []
    assert localized_marker in reply["text"].casefold()
    returned = next(args for args in events if args[3] == "answer.returned")
    assert returned[4] == {"result_mode": "busy", "count": 0, "citations": []}


def test_model_timeout_logs_fallback_and_returns_no_candidate_citations(monkeypatch):
    events = []
    install_search(monkeypatch)

    def timeout(url, **kwargs):
        raise httpx.TimeoutException("model timed out", request=httpx.Request("POST", url))

    monkeypatch.setattr(dialogue.httpx, "post", timeout)
    current = make_current(events)

    observer = app_module._event_observer(current, 1, "test", "session-1")
    with dialogue.observe_model(observer):
        reply = app_module._answer_in_room(
            app_module.Question(generation=1, question="Как проверить узел?"), current
        )

    assert reply["mode"] == "unavailable"
    assert reply["evidence"] == []
    fallback = next(args for args in events if args[3] == "model.fallback")
    assert fallback[4]["reason"] == "unavailable"
    returned = next(args for args in events if args[3] == "answer.returned")
    assert returned[4] == {"result_mode": "unavailable", "count": 0, "citations": []}


def test_explicit_travel_guard_does_not_depend_on_model_fallback(monkeypatch):
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: pytest.fail("explicit travel rule must run first"))

    reply = app_module.answer_question(
        app_module.Question(generation=1, question="Можно ли ехать на базу?"), make_current()
    )

    assert reply == app_module.TRAVEL_ANSWER
