import json

import httpx
import pytest

from mechanic import dialogue


def model_reply(monkeypatch, choice):
    def respond(url, **kwargs):
        messages = kwargs["json"]["messages"]
        assert url.endswith("/chat/completions")
        assert "контекст" in messages[-1]["content"]
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices":[{"message":{"content":json.dumps(choice)}}],
            "usage":{"prompt_tokens":15,"completion_tokens":5},
        })
    monkeypatch.setattr(httpx, "post", respond)


@pytest.mark.parametrize("tool", ["diagnose", "history", "draft"])
def test_chat_model_selects_domain_tool_without_matching_command_words(monkeypatch, tmp_path, tool):
    model_reply(monkeypatch, {"tool":tool, "id":0})
    decision = dialogue.plan_turn("Покажи, что с ней сейчас", "ЯМЗ-536", [], {"статус":"anomaly"}, tmp_path)
    assert decision == (tool, None, "model")
    assert json.loads((tmp_path / "usage.jsonl").read_text())["step"] == "chat_tool"


def test_model_cannot_send_or_choose_foreign_source(monkeypatch, tmp_path):
    model_reply(monkeypatch, {"tool":"confirm","id":0})
    assert dialogue.plan_turn("Отправь", "А", [], {}, tmp_path)[0] == "manual"
    model_reply(monkeypatch, {"tool":"manual","id":1})
    snippet = {"engines":["Б"], "quote":"Фрагмент"}
    assert dialogue.plan_turn("Угол?", "А", [snippet], {}, tmp_path)[1] is None


def test_model_abstention_is_reported_as_an_empty_search(monkeypatch, tmp_path):
    model_reply(monkeypatch, {"tool": "manual", "id": 0})
    unrelated = {"engines": ["А"], "quote": "Давление масла"}
    assert dialogue.plan_turn("Давление в шинах?", "А", [unrelated], {}, tmp_path) == (
        "manual", None, "search",
    )


def test_risk_followup_uses_current_diagnosis_only():
    evidence = [{"pdf_page":53,"engines":["ЯМЗ-236М2"],"quote":"Ранний впрыск топлива."}]
    current = {"status":"anomaly", "anomaly_type":"F08", "anomaly_title":"Топливоподача",
               "signal_quality":"good","confidence":0.73,"description":"Стук."}
    found = dialogue.context_passages("Почему это опасно?", current, evidence)
    assert found[0]["pdf_page"] == 53 and "стук" in found[0]["answer"].lower()
    risk = dialogue.describe(current, evidence)["risk"]
    assert "рейс" in risk and "ОТК" in risk
    assert not dialogue.context_passages("Момент затяжки крышек?", current, evidence)
    assert not dialogue.context_passages("Почему это опасно?", None, [])


def test_selected_integer_must_not_be_boolean():
    assert dialogue.select_answer("А", [{"engines":["А"]}], True) is None


def test_unverified_tabular_values_are_navigation_only():
    row = {"quote":"Момент 30 ... 90 Н·м", "pdf_page":17}
    assert dialogue.requires_table_check("Какой момент затяжки гайки?", row)
    assert not dialogue.requires_table_check("Какой момент затяжки гайки?",
                                               dict(row, answer="Ответ с проверенной страницы."))
    assert not dialogue.requires_table_check("Где находится насос?", row)
