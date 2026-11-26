"""Fingerprint- and page-verified YaMZ-236 valve-timing source conflict."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pymupdf


_HASHES = json.loads((Path(__file__).resolve().parents[1] / "tools/materials.json").read_text(encoding="utf-8"))
ENGINE = "ЯМЗ-236М2"
RE_MANUAL = "236-3902150-Б РЭ (2010, 172 стр.)"
RK_MANUAL = "236.01.01 РК (2014, 287 стр.)"
_RE_FILE = "ЯМЗ_236_руководство по эксплуатации.pdf"
_RK_FILE = "ЯМЗ_236_руководство по РЕМОНТУ.pdf"
DEMO_OPERATION = (
    "Консервативное правило этой демонстрации: тепловые зазоры проверять и регулировать только "
    "на холодном двигателе; ожидание 15 минут само по себе недостаточно. Формулировки РЭ и РК "
    "расходятся. Для точной модификации уточнить порядок у специалиста или изготовителя."
)
CONFLICT_ANSWER = (
    "Для демонстрации регулируйте тепловые зазоры только на холодном двигателе. "
    "Даже спустя 15 минут двигатель может оставаться горячим.\n\n"
    "РЭ, стр. 31: регулировать на холодном двигателе или менее чем через 15 минут после остановки. "
    "В РК, стр. 269 (§6.4.1, обкатка): не ранее чем через 15 минут. "
    "РК, стр. 276 (§6.5.4, проверка): на холодном двигателе или не ранее чем через 15 минут. "
    "Формулировки по времени противоречат друг другу.\n\n"
    "Порядок для вашей модификации уточните у специалиста или изготовителя."
)
UNRESOLVED_ANSWER = (
    "Вы сообщили о расхождении между руководствами. Без проверки точной модификации и "
    "оригинальных страниц я не могу выбрать одно правило. Уточните точную модификацию "
    "двигателя и страницы у специалиста или изготовителя."
)
_SOURCE_WORD = re.compile(r"руковод|книг|документ|источник|источн|мануал|\bр[эк]\b", re.I)
_CONFLICT_WORD = re.compile(
    r"противореч|расхожд|расход(?:ятся|ится|а)|разночтен|конфликт|разн\w{0,12}\s+(?:указан|правил|формулиров)|"
    r"говор\w{0,8}\s+(?:иначе|друг)|одно\w{0,8}\s+говор\w{0,8}.*друг\w{0,8}\s+говор",
    re.I,
)


def _fold(text: str) -> str:
    folded = text.casefold().replace("ё", "е").replace("\u00ad", "")
    folded = re.sub(r"(?<=[а-я])[-‐‑‒–—]\s+(?=[а-я])", "", folded)
    return re.sub(r"\s+", " ", folded).strip()


def unresolved_source_conflict(question: str) -> dict | None:
    """Abstain when a user alleges a general manual conflict we did not verify."""
    if isinstance(question, str) and _SOURCE_WORD.search(question) and _CONFLICT_WORD.search(question):
        return {"text": UNRESOLVED_ANSWER, "evidence": [], "mode": "unresolved_conflict"}
    return None


def is_yamz236_valve_timing_question(engine: str, question: str) -> bool:
    if engine != ENGINE or not isinstance(question, str):
        return False
    folded = question.casefold()
    if re.search(r"поршн|цилиндр|масл\w{0,12}\s+насос|давлен|гидротолкател|толкател|\bpressure\b|piston|cylinder|hydraulic lifter", folded):
        return False
    thermal = re.search(r"теплов\w{0,12}\s+(?:зазор|зазор\w+)|thermal\s+clearance", folded)
    valve = re.search(r"клапан\w*|valve", folded)
    adjustment = re.search(r"регулир|провер|установ|adjust|check", folded)
    timing = re.search(r"15\s*(?:мин|minute|min)|после\s+останов|остановк|холодн|cold|hot|warm", folded)
    engine_clearance = re.search(
        r"(?:зазор\w*).{0,35}(?:клапан\w*|valve|привод\w*|механизм\w*)|"
        r"(?:клапан\w*|valve).{0,35}(?:зазор\w*|clearance)|"
        r"клапан\w*\s+(?:регулир|провер|adjust)|valve\s+(?:adjust|clearance)",
        folded,
    )
    valve_adjustment = re.search(r"клапан\w*.{0,35}(?:регулир|провер|adjust)|(?:регулир|провер).{0,35}клапан\w*|valve\s+(?:adjust|check)", folded)
    return bool((thermal and (adjustment or timing)) or
                (valve and (engine_clearance or valve_adjustment) and (adjustment or timing)))


def _verified_pdf_pages(paths: dict[str, Path]) -> tuple[str, str, str] | None:
    re_path = paths.get(RE_MANUAL)
    rk_path = paths.get(RK_MANUAL)
    if re_path is None or rk_path is None or re_path.name != _RE_FILE or rk_path.name != _RK_FILE:
        return None
    try:
        digests = {}
        for path in (re_path, rk_path):
            with path.open("rb") as source:
                digests[path.name] = hashlib.file_digest(source, "sha256").hexdigest()
        if any(digests.get(filename) != _HASHES.get(filename) for filename in (_RE_FILE, _RK_FILE)):
            return None
        with pymupdf.open(re_path) as pdf:
            if len(pdf) != 172:
                return None
            re_text = pdf[30].get_text("text") or ""
        with pymupdf.open(rk_path) as pdf:
            if len(pdf) != 287:
                return None
            rk_269 = pdf[268].get_text("text") or ""
            rk_276 = pdf[275].get_text("text") or ""
    except (OSError, RuntimeError, ValueError):
        return None

    re_folded, rk_269_folded, rk_276_folded = map(_fold, (re_text, rk_269, rk_276))
    if not all(term in re_folded for term in (
        "тепловые зазоры регулировать на холодном двигателе",
        "менее чем через 15 минут после его остановки",
    )):
        return None
    if not all(term in rk_269_folded for term in (
        "6.4.1", "тепловые зазоры клапанного механизма", "не ранее", "15 мин",
    )):
        return None
    if not all(term in rk_276_folded for term in (
        "6.5.4", "зазоры в клапанном механизме", "на холодном двигателе", "не ранее", "15 минут",
    )):
        return None
    return re_text, rk_269, rk_276


def _quote(manual: str, page: int, text: str, markers: tuple[str, ...]) -> dict:
    normalized = _fold(text)
    folded = normalized
    point = min((folded.find(_fold(marker)) for marker in markers if folded.find(_fold(marker)) >= 0), default=0)
    start = max(0, point - 90)
    end = min(len(normalized), start + 420)
    return {
        "manual": manual,
        "pdf_page": page,
        "quote": ("…" if start else "") + normalized[start:end].strip() + ("…" if end < len(normalized) else ""),
        "engines": [ENGINE],
        "source_type": "pdf_text",
        "source_conflict": True,
    }


def verified_yamz236_conflict(paths: dict[str, Path]) -> list[dict]:
    pages = _verified_pdf_pages(paths)
    if pages is None:
        return []
    re_text, rk_269, rk_276 = pages
    re_row = _quote(RE_MANUAL, 31, re_text, ("тепловые зазоры регулировать", "менее чем"))
    re_row["operation"] = DEMO_OPERATION
    re_row["conflict_note"] = (
        "РЭ, стр. 31: холодный двигатель или менее чем через 15 минут после остановки. "
        "РК, стр. 269: не ранее 15 минут, а стр. 276: холодный двигатель или не ранее 15 минут. "
        "Формулировки противоречат друг другу."
    )
    return [
        re_row,
        _quote(RK_MANUAL, 269, rk_269, ("не ранее",)),
        _quote(RK_MANUAL, 276, rk_276, ("не ранее",)),
    ]
