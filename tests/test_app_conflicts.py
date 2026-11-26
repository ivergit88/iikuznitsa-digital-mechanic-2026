from threading import RLock
import os
from types import SimpleNamespace

from mechanic import app as app_module
from mechanic.manuals import Manuals

from test_manuals import YAMZ236_RE, YAMZ236_RK, make_pdf


def test_ask_returns_verified_yamz236_conflict_before_model_choice(tmp_path, monkeypatch):
    from mechanic import valve_conflict

    re_path = tmp_path / YAMZ236_RE
    rk_path = tmp_path / YAMZ236_RK
    make_pdf(re_path, {31: "Тепловой зазор в клапанном механизме. Тепловые зазоры регулировать на холодном двигателе или менее чем через 15 минут после его остановки.", 172: "Конец РЭ."})
    make_pdf(rk_path, {
        269: "6.4.1 Проверить и подрегулировать тепловые зазоры клапанного механизма, но не ранее, чем через 15 мин после остановки двигателя.",
        276: "6.5.4 Проверить угол опережения впрыска топлива и зазоры в клапанном механизме. Проверку регулировки зазоров производить на холодном двигателе или не ранее, чем через 15 минут после его остановки.",
        287: "Конец РК.",
    })
    for path in (re_path, rk_path):
        monkeypatch.setitem(valve_conflict._HASHES, path.name, __import__("hashlib").sha256(path.read_bytes()).hexdigest())
    manuals = Manuals(tmp_path, tmp_path / "manuals.sqlite3")
    current = SimpleNamespace(
        lock=RLock(), generation=1, vehicle={"engine_model": "ЯМЗ-236М2"},
        diagnostic=None, evidence=[], last_manual=None, check=lambda generation: None,
    )
    monkeypatch.setattr(app_module, "library", lambda: manuals)
    monkeypatch.setattr(app_module, "plan_turn", lambda *args: (_ for _ in ()).throw(AssertionError("model must not arbitrate a verified conflict")))

    reply = app_module.answer_question(SimpleNamespace(question="В руководствах ЯМЗ-236 противоречие: РЭ стр. 31 - на холодном двигателе или менее чем через 15 минут после остановки, РК стр. 269 и 276 - не ранее чем через 15 минут. Какой формулировкой руководствоваться при регулировке клапанов?", generation=1), current)

    assert reply["source_conflict"] is True
    assert reply["mode"] == "source_conflict"
    assert [(row["pdf_page"], row["manual"]) for row in reply["evidence"]] == [
        (31, "236-3902150-Б РЭ (2010, 172 стр.)"),
        (269, "236.01.01 РК (2014, 287 стр.)"),
        (276, "236.01.01 РК (2014, 287 стр.)"),
    ]
    assert "только на холодном двигателе" in reply["text"].casefold()
    assert "15 минут двигатель может оставаться горячим" in reply["text"]


def test_ask_abstains_without_citing_a_winner_on_unrecognized_conflict(tmp_path, monkeypatch):
    current = SimpleNamespace(
        lock=RLock(), generation=1, vehicle={"engine_model": "ЯМЗ-536", "vehicle_id": "test"},
        session_id="test",
        diagnostic=None, evidence=[], last_manual=None, check=lambda generation: None,
    )
    monkeypatch.setattr(app_module, "library", lambda: (_ for _ in ()).throw(AssertionError("no retrieval")))

    reply = app_module.answer_question(SimpleNamespace(
        question="В руководствах есть противоречие по регулировке клапанных зазоров, какое правило соблюдать?",
        generation=1,
    ), current)

    assert reply["mode"] == "unresolved_conflict"
    assert reply["evidence"] == []
    assert "специалист" in reply["text"].casefold()


@__import__("pytest").mark.skipif(not os.environ.get("MATERIALS_DIR"), reason="Нужны оригинальные PDF заказчика")
def test_ask_handles_published_yamz236_conflict_query_with_original_pdfs(tmp_path, monkeypatch):
    materials = __import__("pathlib").Path(os.environ["MATERIALS_DIR"])
    manuals = Manuals(materials, tmp_path / "manuals.sqlite3")
    current = SimpleNamespace(
        lock=RLock(), generation=1, vehicle={"engine_model":"ЯМЗ-236М2", "vehicle_id":"test"},
        session_id="test", diagnostic=None, evidence=[], last_manual=None,
        check=lambda generation: None,
    )
    monkeypatch.setattr(app_module, "library", lambda: manuals)

    reply = app_module.answer_question(SimpleNamespace(
        question="В руководствах ЯМЗ-236 противоречие: РЭ стр. 31 - на холодном двигателе или менее чем через 15 минут после остановки, РК стр. 269 и 276 - не ранее чем через 15 минут. Какой формулировкой руководствоваться при регулировке клапанов?",
        generation=1,
    ), current)

    assert reply["source_conflict"] is True
    assert [row["pdf_page"] for row in reply["evidence"]] == [31, 269, 276]
    assert "только на холодном двигателе" in reply["text"].casefold()
    assert "15 минут двигатель может оставаться горячим" in reply["text"]


@__import__("pytest").mark.skipif(not os.environ.get("MATERIALS_DIR"), reason="Нужны оригинальные PDF заказчика")
def test_diagnosis_exposes_verified_conflict_note_and_sources(tmp_path, monkeypatch):
    materials = __import__("pathlib").Path(os.environ["MATERIALS_DIR"])
    manuals = Manuals(materials, tmp_path / "manuals.sqlite3")
    diagnostic = {
        "vehicle_id":"test", "session_id":"test", "status":"anomaly", "signal_quality":"good",
        "anomaly_type":"F01", "anomaly_title":"Шум клапанного механизма", "confidence":0.8,
        "anomaly_score":0.8, "description":"Стук клапанов",
    }
    current = SimpleNamespace(
        lock=RLock(), generation=1, vehicle={"engine_model":"ЯМЗ-236М2", "vehicle_id":"test"},
        session_id="test", diagnostic=None, evidence=[], check=lambda generation: None,
        flow=SimpleNamespace(diagnose=lambda generation: diagnostic),
    )
    monkeypatch.setattr(app_module, "library", lambda: manuals)

    reply = app_module.diagnose(current, 1)

    evidence = reply["summary"]["evidence"]
    assert [row["pdf_page"] for row in evidence] == [31, 269, 276]
    assert "противоречат друг другу" in evidence[0]["conflict_note"]
    assert len([row for row in evidence if row.get("operation")]) == 1
    assert "только на холодном двигателе" in reply["summary"]["next_step"].casefold()
