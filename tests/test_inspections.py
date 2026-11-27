import os
from pathlib import Path

import pytest

from mechanic.inspections import inspection_evidence, inspection_kind
from mechanic.manuals import _CATALOG


def test_an_unverified_pdf_or_an_unrelated_symptom_cannot_authorize_work(tmp_path):
    manual, filename, _ = _CATALOG[0]
    source = tmp_path / filename
    source.write_bytes(b"a substituted document")
    diagnostic = {"status":"anomaly","anomaly_type":"F04","description":"Свист ремня"}
    assert inspection_evidence("ЯМЗ-236М2", diagnostic, {manual:source}) == []
    assert inspection_evidence("ЗМЗ-40905.10", diagnostic, {manual:source}) == []


def test_yamz236_f01_returns_conflicting_rules_and_cold_only_demo_operation(tmp_path, monkeypatch):
    import hashlib

    import pymupdf
    from mechanic import inspections
    from mechanic import valve_conflict

    re_manual = next(row for row in _CATALOG if row[1] == "ЯМЗ_236_руководство по эксплуатации.pdf")[0]
    rk_manual = next(row for row in _CATALOG if row[1] == "ЯМЗ_236_руководство по РЕМОНТУ.pdf")[0]
    sources = {}
    font = next((candidate for candidate in (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
    ) if candidate.is_file()), None)
    if font is None:
        pytest.skip("A Unicode TrueType font is needed to generate the Russian PDF fixture.")
    for filename, pages in [
        ("ЯМЗ_236_руководство по эксплуатации.pdf", {31: "Тепловой зазор в клапанном механизме. Тепловые зазоры регулировать на холодном двигателе или менее чем через 15 минут после его остановки.", 172: "Конец РЭ."}),
        ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", {
            269: "6.4.1 Проверить и подрегулировать тепловые зазоры клапанного механизма, но не ранее, чем через 15 мин после остановки двигателя.",
            276: "6.5.4 Проверить угол опережения впрыска топлива и зазоры в клапанном механизме. Проверку регулировки зазоров производить на холодном двигателе или не ранее, чем через 15 минут после его остановки.",
            287: "Конец РК.",
        }),
    ]:
        doc = pymupdf.open()
        for number in range(1, max(pages) + 1):
            page = doc.new_page()
            if number in pages:
                page.insert_textbox(pymupdf.Rect(30, 30, 560, 790), pages[number], fontname="Fixture", fontfile=str(font), fontsize=9)
        path = tmp_path / filename
        doc.save(path)
        doc.close()
        sources[next(row for row in _CATALOG if row[1] == filename)[0]] = path
        monkeypatch.setitem(valve_conflict._HASHES, filename, hashlib.sha256(path.read_bytes()).hexdigest())

    rows = inspection_evidence("ЯМЗ-236М2", {
        "status": "anomaly", "anomaly_type": "F01", "description": "Стук клапанного механизма",
    }, sources)

    assert [(row["manual"], row["pdf_page"]) for row in rows] == [
        (re_manual, 31), (rk_manual, 269), (rk_manual, 276),
    ]
    operation, = [row["operation"] for row in rows if row.get("operation")]
    assert "только на холодном двигателе" in operation.casefold()
    assert "15 минут само по себе недостаточно" in operation
    assert "не ранее 15 минут" in rows[0]["conflict_note"]


@pytest.mark.skipif(not os.environ.get("MATERIALS_DIR"), reason="Нужны оригинальные PDF заказчика")
@pytest.mark.parametrize("engine,code,symptom,page", [
    ("ЗМЗ-5234.10","F01","Стук клапанов",20),
    ("ЯМЗ-536","F10","Стук компрессора. Давление падает",236),
    ("ЗМЗ-40904.10","F13","Не слышно электробензонасоса",102),
    ("ЗМЗ-40905.10","F14","Равномерный шум в передней части двигателя",107),
    ("ЗМЗ-40905.10","F01","Частый стук в верхней части двигателя, не пропадает после прогрева",91),
    ("ЯМЗ-236М2","F04","Свист ремня",28),
])
def test_symptom_leads_to_check_with_original_physical_page(engine, code, symptom, page):
    sources = {m:Path(os.environ["MATERIALS_DIR"])/name for m,name,_ in _CATALOG}
    diagnostic = {"status":"anomaly","anomaly_type":code,"description":symptom}
    item, = inspection_evidence(engine, diagnostic, sources)
    assert item["engines"] == [engine] and item["pdf_page"] == page and item["operation"]
    assert inspection_evidence(engine, dict(diagnostic, description="Другой признак"), sources) == []


@pytest.mark.skipif(not os.environ.get("MATERIALS_DIR"), reason="Нужны оригинальные PDF заказчика")
def test_yamz236_conflict_is_verified_against_both_original_manuals():
    sources = {manual:Path(os.environ["MATERIALS_DIR"])/filename
               for manual, filename, _ in _CATALOG
               if (Path(os.environ["MATERIALS_DIR"])/filename).is_file()}

    rows = inspection_evidence("ЯМЗ-236М2", {
        "status":"anomaly", "anomaly_type":"F01", "signal_quality":"good",
        "description":"Стук клапанного механизма",
    }, sources)

    assert [(row["pdf_page"], row["manual"]) for row in rows] == [
        (31, "236-3902150-Б РЭ (2010, 172 стр.)"),
        (269, "236.01.01 РК (2014, 287 стр.)"),
        (276, "236.01.01 РК (2014, 287 стр.)"),
    ]
    assert "менее чем через 15 минут" in rows[0]["quote"].casefold()
    assert "не ранее" in rows[1]["quote"].casefold() and "15 мин" in rows[1]["quote"].casefold()
    assert "не ранее" in rows[2]["quote"].casefold() and "15 минут" in rows[2]["quote"].casefold()
    assert "механизма перед началом и по окончании обкатки, но не ранее" in rows[1]["quote"].casefold()
    assert "холодном двигателе или не ранее" in rows[2]["quote"].casefold()


def test_inspection_kind_requires_verified_pair_symptom_and_source():
    timing_manual = "236.01.01 РК (2014, 287 стр.)"
    plug_manual = "Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)"
    timing_diag = {
        "status": "anomaly", "signal_quality": "good", "confidence": 0.73,
        "anomaly_type": "F08", "description": "Стук и жесткая работа двигателя",
    }
    timing_evidence = [
        {"manual": timing_manual, "pdf_page": 255, "engines": ["ЯМЗ-236М2"],
         "operation": "Отрегулировать угол опережения впрыска топлива по п. 5.12.1; совместить метку Е.",
         "quote": "5.12.1 Установка топливного насоса на двигатель и регулирование угла опережения впрыскивания топлива.",
         "source_type": "pdf_text"},
        {"manual": timing_manual, "pdf_page": 276, "engines": ["ЯМЗ-236М2"],
         "quote": "6.5.4 Проверить угол опережения впрыска топлива.",
         "source_type": "pdf_text"},
    ]
    assert inspection_kind("ЯМЗ-236М2", timing_diag, timing_evidence) == "timing_marks"
    assert inspection_kind("ЯМЗ-536", timing_diag, timing_evidence) is None
    assert inspection_kind("ЯМЗ-236М2", {**timing_diag, "description": "Свист ремня"}, timing_evidence) is None
    assert inspection_kind("ЯМЗ-236М2", timing_diag, timing_evidence[:1]) is None

    plug_diag = {
        "status": "anomaly", "signal_quality": "warning", "confidence": 0.56,
        "anomaly_type": "F12", "description": "Пропуски воспламенения в цилиндре",
    }
    plug_evidence = [{
        "manual": plug_manual, "pdf_page": 65, "engines": ["ЗМЗ-5234.10"],
        "quote": "Зазор между электродами свечи - 0,85…1,0 мм. Зазор измеряется круглым щупом.",
        "source_type": "pdf_text",
    }]
    assert inspection_kind("ЗМЗ-5234.10", plug_diag, plug_evidence) == "spark_insulator"
    assert inspection_kind("ЗМЗ-5234.10", {**plug_diag, "description": "Рост температуры"}, plug_evidence) is None
    assert inspection_kind("ЗМЗ-40905.10", plug_diag, plug_evidence) is None
