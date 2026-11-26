"""Return an engine-scoped ignition part only after a justified inspection."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pymupdf


_ENGINE = "ЗМЗ-5234.10"
_MANUAL = "Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)"
_FILENAME = "zmz-5234_rk_2025.pdf"
EXPECTED_SHA256 = "1abd24d9c7f81167a895bec4372bc439e85995aa6207349d8b6e8edb4eac9c09"

_PART_PAGE = 9
_PART_LABEL = "Свечи зажигания"
_PART_MARKER = "А11Р с резистором, искровые"
_CAUSE_PAGE = 64
_CAUSE_MARKERS = (
    "одной из причин появления перебоев в работе двигателя",
    "нет ли сколов и трещин на изоляторе",
)
_REPLACEMENT_PAGE = 65
_REPLACEMENT_MARKERS = (
    "изоляторами подлежат обязательной замене",
)
_PART_NAME = "Свеча зажигания А11Р с резистором"
_REPLACEMENT_OPERATION = "Заменить свечу только при подтвержденном повреждении изолятора."


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _excerpt(text: str, marker: str, context: int = 180) -> str:
    position = text.casefold().find(marker.casefold())
    if position < 0:
        return ""
    start = max(0, position - context)
    end = min(len(text), position + len(marker) + context)
    return " ".join(text[start:end].split())


def _verified_pages(path: Path) -> dict[int, str] | None:
    if path.name != _FILENAME or not path.is_file() or _digest(path) != EXPECTED_SHA256:
        return None
    try:
        with pymupdf.open(path) as pdf:
            if len(pdf) < _REPLACEMENT_PAGE:
                return None
            return {
                page: " ".join(pdf[page - 1].get_text().split())
                for page in (_PART_PAGE, _CAUSE_PAGE, _REPLACEMENT_PAGE)
            }
    except (OSError, RuntimeError, ValueError):
        return None


def _contains(text: str, markers: tuple[str, ...] | str) -> bool:
    values = (markers,) if isinstance(markers, str) else markers
    folded = text.casefold()
    return all(marker.casefold() in folded for marker in values)


def confirmed_ignition_part_evidence(
    engine: str,
    diagnostic: dict[str, Any],
    paths: dict[str, Path],
    *,
    replacement_justified: bool = False,
) -> list[dict[str, Any]]:
    """Return citations for the model part only after inspection justifies replacement.

    An F12 result can prompt an inspection; it does not prove a defective plug.
    The caller must pass ``replacement_justified=True`` only after the mechanic
    confirms damaged plug insulation. This helper is deliberately scoped to the
    ZMZ-5234.10 PDF and verifies its known SHA-256 and page markers at runtime.
    """
    if replacement_justified is not True or engine != _ENGINE or not isinstance(diagnostic, dict):
        return []
    confidence = diagnostic.get("confidence")
    if (
        diagnostic.get("status") != "anomaly"
        or diagnostic.get("anomaly_type") != "F12"
        or diagnostic.get("signal_quality") not in {"good", "warning"}
        or isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or confidence < 0.50
    ):
        return []
    path = paths.get(_MANUAL) if isinstance(paths, dict) else None
    if path is None:
        return []
    path = Path(path)
    pages = _verified_pages(path)
    if pages is None:
        return []

    part_text = pages[_PART_PAGE]
    cause_text = pages[_CAUSE_PAGE]
    replacement_text = pages[_REPLACEMENT_PAGE]
    if not (_contains(part_text, (_PART_LABEL, _PART_MARKER))
            and _contains(cause_text, _CAUSE_MARKERS)
            and _contains(replacement_text, _REPLACEMENT_MARKERS)):
        return []

    evidence = []
    evidence.append({
        "manual": _MANUAL,
        "pdf_page": _PART_PAGE,
        "engines": [_ENGINE],
        "label": _PART_LABEL,
        "marker": _PART_MARKER,
        "quote": _excerpt(part_text, _PART_MARKER),
        "part": _PART_NAME,
        "source_type": "pdf_verified_part",
        "manual_sha256": EXPECTED_SHA256,
    })
    evidence.append({
        "manual": _MANUAL,
        "pdf_page": _CAUSE_PAGE,
        "engines": [_ENGINE],
        "label": _PART_LABEL,
        "marker": _CAUSE_MARKERS[0],
        "quote": _excerpt(cause_text, _CAUSE_MARKERS[0]),
        "source_type": "pdf_verified_part",
        "manual_sha256": EXPECTED_SHA256,
    })
    evidence.append({
        "manual": _MANUAL,
        "pdf_page": _REPLACEMENT_PAGE,
        "engines": [_ENGINE],
        "label": _PART_LABEL,
        "marker": _REPLACEMENT_MARKERS[0],
        "quote": _excerpt(replacement_text, _REPLACEMENT_MARKERS[0]),
        "operation": _REPLACEMENT_OPERATION,
        "source_type": "pdf_verified_part",
        "manual_sha256": EXPECTED_SHA256,
    })
    return evidence
