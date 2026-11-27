import hashlib
import json
import os
from pathlib import Path

import pytest
import pymupdf

from mechanic.manuals import Manuals
YAMZ236_RE = "ЯМЗ_236_руководство по эксплуатации.pdf"
MANUAL = "236-3902150-Б РЭ (2010, 172 стр.)"
ENGINE = "ЯМЗ-236М2"


def _sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _record(source: Path, *, page: int = 1, engine: str = ENGINE, text: str = "") -> dict:
    return {
        "schema": "manual-ocr-page-v1",
        "manual": MANUAL,
        "pdf_file": YAMZ236_RE,
        "pdf_sha256": _sha256(source),
        "pdf_page": page,
        "engines": [engine],
        "text": text,
        "ocr_engine": "Tesseract",
        "ocr_version": "5.3.4",
        "ocr_language": "rus+eng",
    }


def _write_sidecar(state_dir: Path, records: list[dict]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    sidecar = state_dir / "manual-ocr.jsonl"
    sidecar.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf-8")


@pytest.fixture
def manual_sources(tmp_path):
    document = pymupdf.open()
    document.new_page()
    document.new_page()
    document.save(tmp_path / YAMZ236_RE)
    document.close()
    return tmp_path


def test_ocr_search_is_page_scoped_navigation_only_and_never_answers(manual_sources, tmp_path):
    source = manual_sources / YAMZ236_RE
    text = "Уникальная подпись отсканированной таблицы привода масляного насоса"
    _write_sidecar(tmp_path, [_record(source, page=1, text=text)])
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search_ocr_pages(ENGINE, "отсканированной таблицы привода")

    assert len(hits) == 1
    hit = hits[0]
    assert hit["manual"] == MANUAL
    assert hit["pdf_page"] == 1
    assert hit["engines"] == [ENGINE]
    assert hit["source_type"] == "ocr_navigation"
    assert hit["navigation_only"] is True
    assert hit["verified"] is False
    assert text in hit["quote"]
    assert "answer" not in hit and "operation" not in hit
    assert manuals.path_for(hit["manual"]) == source
    assert manuals.search(ENGINE, "Уникальная подпись отсканированной таблицы") == []
    assert manuals.diagnostic_evidence(ENGINE, {
        "status": "anomaly", "anomaly_type": "F08", "description": "стук двигателя",
    }) == []


def test_materials_directory_supplies_ocr_for_a_fresh_workplace(manual_sources, tmp_path):
    state = tmp_path / "new-workplace"
    state.mkdir()
    source = manual_sources / YAMZ236_RE
    _write_sidecar(manual_sources, [_record(source, text="Чертёж контрольного привода насоса")])
    manuals = Manuals(manual_sources, state / "manuals.sqlite3")
    assert manuals.search_ocr_pages(ENGINE, "контрольного привода насоса")[0]["pdf_page"] == 1


def test_ocr_search_is_engine_scoped_and_handles_unknown_queries(manual_sources, tmp_path):
    source = manual_sources / YAMZ236_RE
    _write_sidecar(tmp_path, [_record(source, page=1, text="Отдельный текст для индекса OCR")])
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    assert manuals.search_ocr_pages("ЯМЗ-536", "Отдельный текст") == []
    assert manuals.search_ocr_pages(ENGINE, "фразы которой нет в индексе") == []
    assert manuals.search_ocr_pages(ENGINE, "Отдельный текст", limit=0) == []


@pytest.mark.parametrize("mutate", ["hash", "page", "engine", "manual", "schema"])
def test_ocr_sidecar_rejects_mismatched_source_and_invalid_provenance(
        manual_sources, tmp_path, mutate):
    source = manual_sources / YAMZ236_RE
    row = _record(source, page=1, text="Запрещенная OCR запись")
    if mutate == "hash":
        row["pdf_sha256"] = "0" * 64
    elif mutate == "page":
        row["pdf_page"] = 54
    elif mutate == "engine":
        row["engines"] = ["ЯМЗ-536"]
    elif mutate == "manual":
        row["manual"] = "Руководство, не входящее в каталог"
    elif mutate == "schema":
        row["schema"] = "unknown"
    _write_sidecar(tmp_path, [row])
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    assert manuals.search_ocr_pages(ENGINE, "Запрещенная OCR запись") == []


@pytest.mark.skipif(not os.environ.get("MATERIALS_DIR"), reason="Нужны оригинальные PDF заказчика")
def test_private_ocr_navigation_points_to_actual_scan_without_trusting_it(tmp_path):
    materials = Path(os.environ["MATERIALS_DIR"])
    if not (materials / "manual-ocr.jsonl").is_file():
        pytest.skip("Для проверки распознанных страниц подготовьте OCR-выдержки по README")
    manuals = Manuals(materials, tmp_path / "manuals.sqlite3")

    bearing_page, = manuals.search_ocr_pages(ENGINE, "шестерня промежуточная привода масляного насоса")
    assert bearing_page["pdf_page"] == 144
    assert "Шестерня промежуточная привода" in bearing_page["quote"]
    assert "масляного насоса" in bearing_page["quote"]

    hits = manuals.search_ocr_pages(ENGINE, "клапанные зазоры цилиндров двигателя")

    page, = [hit for hit in hits if hit["pdf_page"] == 271]
    assert page["manual"] == "236.01.01 РК (2014, 287 стр.)"
    assert page["source_type"] == "ocr_navigation"
    assert page["verified"] is False and page["navigation_only"] is True
    assert page["page_scope"] == "cross_variant_page"
    assert "Регулировка топливной аппаратуры" not in page.get("answer", "")
    assert "operation" not in page and "answer" not in page
    assert manuals.path_for(page["manual"]).is_file()

    other_variant = manuals.search_ocr_pages(ENGINE, "таблица 6.9 ЯМЗ-238КМ2 ЯМЗ-238ГМ2")
    assert all(hit["pdf_page"] != 278 for hit in other_variant)
    assert all(hit["pdf_page"] != 280 for hit in other_variant)
    assert manuals.search_ocr_pages(ENGINE, "ЯМЗ-238ГМ2") == []
    family_table, = manuals.search_ocr_pages(ENGINE, "ЯМЗ-238КМ2")
    assert family_table["pdf_page"] == 280
    assert family_table["page_scope"] == "cross_variant_family_table"
