import os
from pathlib import Path

import pytest

from mechanic.inspections import inspection_evidence
from mechanic.manuals import _CATALOG


def test_an_unverified_pdf_or_an_unrelated_symptom_cannot_authorize_work(tmp_path):
    manual, filename, _ = _CATALOG[0]
    source = tmp_path / filename
    source.write_bytes(b"a substituted document")
    diagnostic = {"status":"anomaly","anomaly_type":"F04","description":"Свист ремня"}
    assert inspection_evidence("ЯМЗ-236М2", diagnostic, {manual:source}) == []
    assert inspection_evidence("ЗМЗ-40905.10", diagnostic, {manual:source}) == []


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
