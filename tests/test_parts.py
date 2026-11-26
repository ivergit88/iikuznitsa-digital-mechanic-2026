import hashlib

import pytest

from mechanic import parts


MANUAL = "Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)"
ENGINE = "ЗМЗ-5234.10"


@pytest.fixture
def manual_pdf(tmp_path, monkeypatch):
    path = tmp_path / "zmz-5234_rk_2025.pdf"
    path.write_bytes(b"unit-test PDF fixture")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(parts, "EXPECTED_SHA256", digest)
    pages = {
        9: "Свечи зажигания А11Р с резистором, искровые, зазор между электродами 0,85...1,00 мм",
        64: "Свечи зажигания. Одной из причин появления перебоев в работе двигателя может быть неудовлетворительное состояние свечей. Проверить, нет ли сколов и трещин на изоляторе. Свечи с повре-",
        65: "Свечи с поврежденными изоляторами подлежат обязательной замене. Величина зазора между электродами свечи - 0,85...1,0 мм.",
    }

    class Page:
        def __init__(self, number):
            self.number = number

        def get_text(self):
            return pages.get(self.number, "")

    class Document:
        def __len__(self):
            return 65

        def __getitem__(self, index):
            return Page(index + 1)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(parts.pymupdf, "open", lambda _: Document())
    return path


def diagnostic(**updates):
    value = {
        "vehicle_id": "C991PH47",
        "session_id": "S-0148",
        "status": "anomaly",
        "anomaly_type": "F12",
        "anomaly_title": "Зажигание",
        "signal_quality": "warning",
        "confidence": 0.56,
    }
    value.update(updates)
    return value


def test_does_not_offer_a_part_before_inspection_justifies_replacement(manual_pdf):
    result = parts.confirmed_ignition_part_evidence(
        ENGINE, diagnostic(), {MANUAL: manual_pdf}, replacement_justified=False
    )

    assert result == []


def test_confirms_a11r_only_after_inspection_and_returns_original_page_evidence(manual_pdf):
    result = parts.confirmed_ignition_part_evidence(
        ENGINE, diagnostic(), {MANUAL: manual_pdf}, replacement_justified=True
    )

    assert len(result) == 3
    by_page = {item["pdf_page"]: item for item in result}
    assert set(by_page) == {9, 64, 65}
    assert by_page[9]["part"] == "Свеча зажигания А11Р с резистором"
    assert by_page[9]["label"] == "Свечи зажигания"
    assert "А11Р с резистором" in by_page[9]["marker"]
    assert "А11Р" in by_page[9]["quote"]
    assert by_page[64]["marker"].casefold() in by_page[64]["quote"].casefold()
    assert "может быть" in by_page[64]["quote"]
    assert by_page[65]["operation"] == "Заменить свечу только при подтвержденном повреждении изолятора."
    assert by_page[65]["marker"] in by_page[65]["quote"]
    assert all(item["manual"] == MANUAL for item in result)
    assert all(item["engines"] == [ENGINE] for item in result)
    assert all(item["source_type"] == "pdf_verified_part" for item in result)
    assert all(item["manual_sha256"] == hashlib.sha256(manual_pdf.read_bytes()).hexdigest()
               for item in result)


@pytest.mark.parametrize("overrides", [
    {"status": "normal"},
    {"status": "check_failed"},
    {"signal_quality": "bad"},
    {"confidence": 0.49},
    {"anomaly_type": "F08"},
])
def test_refuses_ineligible_diagnostic_even_if_replacement_flag_is_set(manual_pdf, overrides):
    result = parts.confirmed_ignition_part_evidence(
        ENGINE, diagnostic(**overrides), {MANUAL: manual_pdf}, replacement_justified=True
    )

    assert result == []


def test_refuses_other_engine_and_unverified_or_missing_manual(manual_pdf, tmp_path):
    assert parts.confirmed_ignition_part_evidence(
        "ЗМЗ-40905.10", diagnostic(), {MANUAL: manual_pdf}, replacement_justified=True
    ) == []
    assert parts.confirmed_ignition_part_evidence(
        ENGINE, diagnostic(), {"other manual": manual_pdf}, replacement_justified=True
    ) == []
    wrong_name = tmp_path / "other.pdf"
    manual_pdf.replace(wrong_name)
    assert parts.confirmed_ignition_part_evidence(
        ENGINE, diagnostic(), {MANUAL: wrong_name}, replacement_justified=True
    ) == []


def test_refuses_changed_manual_checksum(manual_pdf, monkeypatch):
    monkeypatch.setattr(parts, "EXPECTED_SHA256", "0" * 64)

    assert parts.confirmed_ignition_part_evidence(
        ENGINE, diagnostic(), {MANUAL: manual_pdf}, replacement_justified=True
    ) == []


def test_refuses_if_required_original_markers_are_missing(manual_pdf, monkeypatch):
    monkeypatch.setattr(parts, "_verified_pages", lambda _: {
        9: "Свечи зажигания другой модели",
        64: "Свечи зажигания",
        65: "Зазор между электродами",
    })
    assert parts.confirmed_ignition_part_evidence(
        ENGINE, diagnostic(), {MANUAL: manual_pdf}, replacement_justified=True
    ) == []
