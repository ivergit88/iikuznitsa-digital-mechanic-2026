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
    return "".join(character for character in value.casefold().replace("ё", "е") if character.isalnum())


def is_bearing_cap_torque_question(question: str) -> bool:
    """Identify main-bearing-cap torque and pass-count questions."""
    if not isinstance(question, str):
        return False
    folded = question.casefold().replace("ё", "е")
    torque = "момент" in folded and any(term in folded for term in ("затяж", "затян"))
    bearing_caps = "коренн" in folded and "подшип" in folded and "крыш" in folded
    pass_count = (
        "болт" in folded
        and any(term in folded for term in ("прием", "проход", "этап"))
    )
    page_conflict = (
        "болт" in folded
        and any(term in folded for term in ("стр. 41", "страниц", "странице"))
        and any(term in folded for term in ("расход", "противореч", "разниц"))
    )
    return bearing_caps and (torque or pass_count or page_conflict)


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
    if evidence.get("answer_key") == "bearing_yamz236_assembly":
        return "bearing_yamz236_assembly"
    for source in _SOURCES.values():
        if (evidence.get("answer") == source.answer and evidence.get("manual") == source.manual
                and evidence.get("pdf_page") == source.pdf_page):
            return "bearing_" + source.engines[0]
    return None


_YAMZ236_ASSEMBLY_ANSWER = (
    'Для сборки коленвала ЯМЗ-236М2 п. 2.8.17 (стр. 40-41) прямо отсылает к разделу '
    '"Сборка двигателя"; п. 5.2.9 находится на стр. 248. Для 6-цилиндрового двигателя '
    'он задает очередность опор 2-3-1-4 и не менее 3 приемов. Пункт 2.8.17 на стр. 41 '
    'говорит о 2 приемах, поэтому для указанной сборки используйте процедуру раздела '
    '§5.2.9. Диапазон болтов крышек по Н·м совпадает на стр. 41 и 248: 421-461 Н·м. '
    'Напечатанные кгс·м расходятся: 43-47 на стр. 41 и 42-46 на стр. 248; используйте '
    'совпадающий диапазон Н·м. Стяжные болты: 89-118 Н·м на стр. 41 и 90-120 Н·м в '
    '§5.2.9; для сборки по явной отсылке используйте §5.2.9. Приложение B на стр. 286 '
    'отдельно приводит вертикальные болты крышек 430-470 Н·м (43-47 кгс·м) и '
    'горизонтальные 100-120 Н·м (10-12 кгс·м). Это отдельная таблица по ориентации '
    'крепежа; не переносите ее значения на конкретный стяжной болт без подтверждения '
    'типа крепежа. Сверьте маркировку крепежа и редакцию РК; при другой модификации '
    'запросите у изготовителя применимую карту сборки.'
)

_YAMZ236_ASSEMBLY_PAGES = {
    40: ("2.8.17", "приустановкеколенчатоговала", "крышеккоренныхподшипников"),
    41: ("вразделесборкадвигателя", "421461", "дваприема", "стяжныхболтов", "89118"),
    248: (
        "5.2.9", "421до461", "неменеечемвтриприема", "втораяопора", "четвертая",
        "шестицилиндровых", "90до120",
    ),
    286: ("приложениеb", "вертикальные", "430470", "горизонтальные", "100120"),
}


def _verified_yamz236_assembly_pages(path: Path) -> list[dict] | None:
    try:
        with pymupdf.open(path) as pdf:
            if len(pdf) != 287:
                return None
            pages = {
                number: pdf[number - 1].get_text("text") or ""
                for number in _YAMZ236_ASSEMBLY_PAGES
            }
    except (OSError, RuntimeError, ValueError):
        return None
    for number, markers in _YAMZ236_ASSEMBLY_PAGES.items():
        compact = _compact(pages[number])
        if not compact or not all(_compact(marker) in compact for marker in markers):
            return None

    manual = _YAMZ236.manual
    engine = ["ЯМЗ-236М2"]
    rows = [
        {
            "manual": manual, "pdf_page": 40,
            "quote": "Пункт 2.8.17: при установке коленчатого вала и крышек коренных подшипников.",
            "engines": engine, "source_type": "manual_procedure_conflict",
            "answer": _YAMZ236_ASSEMBLY_ANSWER,
            "answer_key": "bearing_yamz236_assembly",
            "verified_conflict": "bearing_assembly", "source_conflict": True,
        },
        {
            "manual": manual, "pdf_page": 41,
            "quote": (
                "Пункт 2.8.17: болты крышек коренных подшипников - 421-461 Н*м "
                "(43-47 кгс*м), последовательно в два приема; стяжные болты - "
                "89-118 Н*м (9-12 кгс*м). Пункт отсылает к разделу "
                "\"Сборка двигателя\"."
            ),
            "engines": engine, "source_type": "manual_procedure",
        },
        {
            "manual": manual, "pdf_page": 248,
            "quote": (
                "Пункт 5.2.9: болты крышек коренных подшипников затянуть не менее чем "
                "в три приема моментом 421-461 Н·м (42-46 кгс·м); стяжные болты - "
                "90-120 Н·м (9-12 кгс·м). Для шестицилиндровых двигателей порядок опор: "
                "вторая, третья, первая и четвертая."
            ),
            "engines": engine, "source_type": "manual_procedure",
        },
        {
            "manual": manual, "pdf_page": 286,
            "quote": (
                "Приложение B: болты крепления крышек коренных подшипников - "
                "вертикальные 430-470 Н·м (43-47 кгс·м), горизонтальные "
                "100-120 Н·м (10-12 кгс·м)."
            ),
            "engines": engine, "source_type": "manual_table",
        },
    ]
    return rows


def _single_bearing_cap_answer(engine: str, question: str, materials_dir: Path | str) -> dict | None:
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


def bearing_cap_evidence(engine: str, question: str, materials_dir: Path | str) -> list[dict]:
    """Return the verified source pages for a bearing-cap tightening answer."""
    if not isinstance(engine, str) or not isinstance(question, str):
        return []
    if not is_bearing_cap_torque_question(question) or _mentions_other_engine(question, engine):
        return []
    if engine == "ЯМЗ-236М2":
        path = Path(materials_dir) / _YAMZ236.filename
        if not path.is_file():
            return []
        rows = _verified_yamz236_assembly_pages(path)
        return rows or []
    answer = _single_bearing_cap_answer(engine, question, materials_dir)
    return [answer] if answer is not None else []


def bearing_cap_answer(engine: str, question: str, materials_dir: Path | str) -> dict | None:
    """Return the grounded answer row; use :func:`bearing_cap_evidence` for all citations."""
    rows = bearing_cap_evidence(engine, question, materials_dir)
    return rows[0] if rows else None
