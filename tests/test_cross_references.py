import os
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

import pytest

from mechanic import app


@pytest.mark.skipif(not os.environ.get("MATERIALS_DIR"), reason="Требуются исходные руководства")
@pytest.mark.parametrize(("question", "pages"), [
    ("Какой момент затяжки болтов крышек коренных подшипников? На стр. 41 и 248 разные значения.", {40, 41, 248, 286}),
    ("В руководствах разное давление масла: 400-730 и 400-700 кПа. Какова норма для прогретого двигателя?", {12, 19, 267}),
], ids=["bearing-cap-assembly", "oil-pressure"])
def test_workbench_returns_cross_references_even_if_model_is_offline(tmp_path, monkeypatch, question, pages):
    manuals = app.Manuals(Path(os.environ["MATERIALS_DIR"]), tmp_path / "index.sqlite")
    monkeypatch.setattr(app, "library", lambda: manuals)
    monkeypatch.setattr(app, "plan_turn", lambda *args: pytest.fail("The verified comparison must work offline"))
    current = SimpleNamespace(
        vehicle={"engine_model": "ЯМЗ-236М2", "vehicle_id": "TEST"},
        session_id="S-1", evidence=[], diagnostic=None, last_manual=None,
        lock=RLock(), check=lambda generation: None,
    )
    result = app.answer_question(app.Question(generation=1, question=question), current)
    assert result["mode"] == "manual_conflict"
    assert {r["pdf_page"] for r in result["evidence"]} == pages
    assert result["text"] == result["evidence"][0]["answer"]
