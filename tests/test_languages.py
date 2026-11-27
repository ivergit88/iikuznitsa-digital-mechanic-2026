import pytest

from mechanic import languages
from mechanic.manuals import _YAMZ236_OIL_PRESSURE_ANSWER
from mechanic.torque import _YAMZ236_ASSEMBLY_ANSWER


@pytest.mark.parametrize("language,question", [
    ("uz", "Mashinani bazaga haydab borsam bo'ladimi?"),
    ("hi", "क्या मैं गाड़ी चलाकर वापस जा सकता हूँ?"),
])
def test_travel_request_is_guarded_without_translation_model(language, question, tmp_path):
    canonical = languages.russian_question(question, language, tmp_path)
    assert canonical == "Можно ли своим ходом перегнать машину на базу?"
    answer = languages.localized_reply({"mode": "guard", "text": "Решение принимает ОТК.", "evidence": []}, language, tmp_path)
    assert answer["original_text"] == "Решение принимает ОТК."
    assert answer["text"] != answer["original_text"]
    assert answer["evidence"] == []


def test_translation_must_preserve_numbers_and_identifiers(monkeypatch, tmp_path):
    monkeypatch.setattr(languages, "_translate", lambda *args: "Проверить двигатель ЯМЗ-536.")
    with pytest.raises(ValueError):
        languages.russian_question("ЯМЗ-236М2 uchun 15° to'g'rimi?", "uz", tmp_path)
    item = {"mode": "model", "text": "Для ЯМЗ-236М2 номинал 15°.", "evidence": [{"pdf_page": 8}]}
    reply = languages.localized_reply(item, "hi", tmp_path)
    assert reply["original_text"] == item["text"]
    assert reply["evidence"] == item["evidence"]
    assert "536" not in reply["text"]


def test_russian_path_does_not_use_translation(monkeypatch, tmp_path):
    monkeypatch.setattr(languages, "_translate", lambda *args: pytest.fail("model call"))
    assert languages.russian_question("Покажи историю", "ru", tmp_path) == "Покажи историю"
    answer = {"text": "Ответ", "evidence": []}
    assert languages.localized_reply(answer, "ru", tmp_path) == answer


@pytest.mark.parametrize("language,question", [
    ("uz", "Dvigatel to'xtagandan 15 minut o'tib klapan tirqishlarini sozlash mumkinmi?"),
    ("hi", "इंजन बंद होने के 15 मिनट बाद वाल्व क्लीयरेंस समायोजित कर सकते हैं?"),
])
def test_translated_yamz236_valve_question_uses_curated_conflict(language, question, tmp_path):
    assert languages.russian_question(question, language, tmp_path) == (
        "Можно регулировать клапанные зазоры спустя 15 минут после остановки?"
    )


def test_unresolved_conflict_warning_is_localized_and_preserves_abstention(tmp_path):
    reply = languages.localized_reply({
        "text": "Инструкции противоречат друг другу. Уточните точную модификацию и сверьтесь со специалистом.",
        "evidence": [], "mode": "unresolved_conflict", "source_conflict": True,
    }, "hi", tmp_path)

    assert reply["original_text"].startswith("Инструкции противоречат")
    assert reply["evidence"] == []
    assert reply["mode"] == "unresolved_conflict"
    assert reply["source_conflict"] is True


def test_technical_answer_never_displays_a_generated_instruction(monkeypatch, tmp_path):
    monkeypatch.setattr(languages, "_translate", lambda *args: "गाड़ी चलाकर ले जाएँ।")
    item = {"text":"Проверьте узел по руководству.", "evidence":[{"pdf_page":11}], "mode":"model"}
    result = languages.localized_reply(item, "hi", tmp_path)
    assert result["text"] != "गाड़ी चलाकर ले जाएँ।"
    assert result["evidence"] == item["evidence"] and result["original_text"] == item["text"]


@pytest.mark.parametrize("language", ["uz", "hi"])
@pytest.mark.parametrize(("answer_key", "answer"), [
    (
        "bearing_yamz236_assembly",
        _YAMZ236_ASSEMBLY_ANSWER,
    ),
    (
        "yamz236_oil_pressure",
        _YAMZ236_OIL_PRESSURE_ANSWER,
    ),
])
def test_curated_manual_conflict_translations_preserve_source_numbers(
    language, answer_key, answer, tmp_path
):
    reply = languages.localized_reply({
        "text": answer,
        "evidence": [{"answer": answer, "answer_key": answer_key}],
        "mode": "manual_conflict",
        "source_conflict": True,
    }, language, tmp_path)

    assert reply["original_text"] == answer
    assert reply["mode"] == "manual_conflict"
    assert reply["source_conflict"] is True
    assert reply["text"] != languages.TEXT["fallback"][0 if language == "uz" else 1]
    assert languages.protected_tokens(answer) == languages.protected_tokens(reply["text"])
