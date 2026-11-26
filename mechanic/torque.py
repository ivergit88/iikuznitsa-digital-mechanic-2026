"""Verified main-bearing-cap torque references for the five task engines."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

import pymupdf


@dataclass(frozen=True)
class _TorqueSource:
    manual: str
    filename: str
    pdf_page: int
    page_count: int
    engines: tuple[str, ...]
    page_markers: tuple[str, ...]
    answer: str
    quote: str
    source_type: str


_YAMZ236 = _TorqueSource(
    manual="236.01.01 РК (2014, 287 стр.)",
    filename="ЯМЗ_236_руководство по РЕМОНТУ.pdf",
    pdf_page=286,
    page_count=287,
    engines=("ЯМЗ-236М2",),
    page_markers=(
        "приложениеb",
        "моментызатяжкиосновныхрезьбовыхсоединений",
        "болтыкреплениякрышеккоренныхподшипников",
        "430470",
        "100120",
    ),
    answer=(
        "Для ЯМЗ-236М2 момент зависит от расположения болтов крышки: "
        "вертикальные болты - 430-470 Н·м (43-47 кгс·м), горизонтальные - "
        "100-120 Н·м (10-12 кгс·м)."
    ),
    quote=(
        "Болты крепления крышек коренных подшипников: вертикальные "
        "430-470 (43-47); горизонтальные 100-120 (10-12). Единицы в заголовке "
        "таблицы: Н·м (кгс·м)."
    ),
    source_type="manual_table",
)

_YAMZ536 = _TorqueSource(
    manual="536.01.02 РК (2013, 603 стр.)",
    filename="yamz-536_rk_2013.pdf",
    pdf_page=320,
    page_count=603,
    engines=("ЯМЗ-536",),
    page_markers=(
        "установкаколенчатоговалаикрышеккоренныхподшипников",
        "13515",
        "1202",
        "53620050020050",
    ),
    answer=(
        "Для болтов крышек коренных подшипников ЯМЗ-536 затяжка двухэтапная: "
        "предварительный момент 135±15 Н·м, затем доворот на угол 120±2° "
        "в очередности, показанной на странице. Это не один итоговый момент "
        "затяжки в Н·м."
    ),
    quote=(
        "Установка коленчатого вала и крышек коренных подшипников: "
        "предварительный момент Мкр=135±15 Н·м; довернуть болты на угол "
        "120±2°. Рисунок на странице задаёт очередность болтов."
    ),
    source_type="manual_procedure",
)

_ZMZ5234 = _TorqueSource(
    manual=(
        "Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, "
        "издание пятое (2025, 158 стр.)"
    ),
    filename="zmz-5234_rk_2025.pdf",
    pdf_page=137,
    page_count=158,
    engines=("ЗМЗ-5234.10",),
    page_markers=(
        "таблица23",
        "гайкикреплениякрышеккоренныхподшипников",
        "981078",
    ),
    answer=(
        "Для ЗМЗ-5234.10 таблица задаёт момент для гаек крепления крышек "
        "коренных подшипников 98…107,8 Н·м (10…11 кгс·м). В этом узле "
        "указаны именно гайки."
    ),
    quote=(
        "Таблица 23: гайки крепления крышек коренных подшипников - "
        "98…107,8 Н·м (10…11 кгс·м)."
    ),
    source_type="manual_table",
)

_ZMZ409 = _TorqueSource(
    manual=(
        "Руководство по эксплуатации, техническому обслуживанию и ремонту "
        "(2025, 238 стр.)"
    ),
    filename="zmz-40904-40905_rk_2025.pdf",
    pdf_page=230,
    page_count=238,
    engines=("ЗМЗ-40904.10", "ЗМЗ-40905.10"),
    page_markers=(
        "таблица39",
        "болтыкреплениякрышеккоренныхподшипников",
        "981079",
    ),
    answer=(
        "В общем руководстве по ЗМЗ-40904.10 и ЗМЗ-40905.10 для болтов "
        "крепления крышек коренных подшипников указан момент "
        "98…107,9 Н·м (10…11 кгс·м)."
    ),
    quote=(
        "Таблица 39 общего руководства для ЗМЗ-40904.10 и ЗМЗ-40905.10: "
        "болты крепления крышек коренных подшипников - "
        "98…107,9 Н·м (10…11 кгс·м)."
    ),
    source_type="manual_table",
)

_SOURCES = {
    "ЯМЗ-236М2": _YAMZ236,
    "ЯМЗ-536": _YAMZ536,
    "ЗМЗ-5234.10": _ZMZ5234,
    "ЗМЗ-40904.10": _ZMZ409,
    "ЗМЗ-40905.10": _ZMZ409,
}

_ENGINE_ALIASES = {
    "ЯМЗ-236М2": ("ямз236м2", "236м2"),
    "ЯМЗ-536": ("ямз536",),
    "ЗМЗ-5234.10": ("змз523410", "523410"),
    "ЗМЗ-40904.10": ("змз40904", "40904"),
    "ЗМЗ-40905.10": ("змз40905", "40905"),
}


def _compact(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def is_bearing_cap_torque_question(question: str) -> bool:
    """Identify the exact F4 main-bearing-cap tightening question family."""
    if not isinstance(question, str):
        return False
    folded = question.casefold().replace("ё", "е")
    torque = "момент" in folded and any(term in folded for term in ("затяж", "затян"))
    bearing_caps = "коренн" in folded and "подшип" in folded and "крыш" in folded
    return torque and bearing_caps


def _mentions_other_engine(question: str, selected_engine: str) -> bool:
    compact = _compact(question)
    mentioned = {
        engine
        for engine, aliases in _ENGINE_ALIASES.items()
        if any(alias in compact for alias in aliases)
    }
    return bool(mentioned - {selected_engine})


def _page_matches(page_text: str, source: _TorqueSource) -> bool:
    compact = _compact(page_text)
    return bool(compact) and all(marker in compact for marker in source.page_markers)


def bearing_translation_key(evidence):
    for source in _SOURCES.values():
        if (evidence.get("answer") == source.answer and evidence.get("manual") == source.manual
                and evidence.get("pdf_page") == source.pdf_page):
            return "bearing_" + source.engines[0]
    return None


def bearing_cap_answer(engine: str, question: str, materials_dir: Path | str) -> dict | None:
    """Return a cited, engine-scoped bearing-cap torque answer or abstain.

    Page numbers refer to physical PDF pages. The exact page markers and page
    count are checked before returning any curated value.
    """
    if not isinstance(engine, str) or not isinstance(question, str):
        return None
    source = _SOURCES.get(engine)
    if source is None or not is_bearing_cap_torque_question(question):
        return None
    if _mentions_other_engine(question, engine):
        return None

    path = Path(materials_dir) / source.filename
    if not path.is_file():
        return None
    try:
        with pymupdf.open(path) as pdf:
            if len(pdf) != source.page_count or source.pdf_page > len(pdf):
                return None
            page_text = pdf[source.pdf_page - 1].get_text("text") or ""
    except (OSError, RuntimeError, ValueError):
        return None
    if not _page_matches(page_text, source):
        return None

    return {
        "answer": source.answer,
        "quote": source.quote,
        "engines": list(source.engines),
        "manual": source.manual,
        "pdf_page": source.pdf_page,
        "source_type": source.source_type,
    }
