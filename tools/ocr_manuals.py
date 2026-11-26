"""Opt-in, page-scoped OCR sidecar builder for sparse scanned manual pages.

OCR output is navigation text only. It is deliberately stored separately from
the PDF text index and never carries diagnostic actions or specifications.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mechanic.manuals import _CATALOG  # noqa: E402

SCHEMA = "manual-ocr-page-v1"
_EXCLUDED_PAGES = frozenset({
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 272),
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 273),
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 278),
})
_PAGE_SCOPES = {
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 271): "cross_variant_page",
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 277): "cross_variant_family_table",
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 280): "cross_variant_family_table",
}
_CYRILLIC_WORD = re.compile(r"[А-Яа-яЁё]{2,}")
_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]{2,}")


def _image_fraction(page: pymupdf.Page) -> float:
    """Approximate visible image coverage without reading or changing a PDF."""
    area = float(page.rect.width * page.rect.height)
    if area <= 0:
        return 0.0
    visible = 0.0
    for image in page.get_image_info(xrefs=True):
        rect = pymupdf.Rect(image.get("bbox", (0, 0, 0, 0))) & page.rect
        visible += max(0.0, rect.width) * max(0.0, rect.height)
    return min(1.0, visible / area)


def _candidate_pages(pdf: pymupdf.Document, min_chars: int, min_image_fraction: float):
    for page_number, page in enumerate(pdf, 1):
        text_chars = len(re.sub(r"\s+", "", page.get_text("text") or ""))
        image_fraction = _image_fraction(page)
        if text_chars < min_chars and image_fraction >= min_image_fraction:
            yield page_number, text_chars, round(image_fraction, 4)


def _ocr_score(text: str) -> tuple[int, int, int]:
    cyrillic_words = len(_CYRILLIC_WORD.findall(text))
    words = len(_WORD.findall(text))
    letters = sum(character.isalpha() for character in text)
    return cyrillic_words, words, letters


def _ocr_page(page: pymupdf.Page, *, tessdata: Path, language: str, dpi: int):
    """Compare three orientations and keep the one with the strongest text signal."""
    original_rotation = page.rotation
    candidates = []
    angles = (0, 90, 270)
    for angle in angles:
        page.set_rotation(angle)
        textpage = page.get_textpage_ocr(
            language=language, tessdata=str(tessdata), full=True, dpi=dpi,
        )
        text = page.get_text("text", textpage=textpage).strip()
        candidates.append((_ocr_score(text), angle, text))
    page.set_rotation(original_rotation)
    _, best_angle, best_text = max(candidates, key=lambda candidate: candidate[0])
    return best_text, best_angle, _ocr_score(best_text)


def build_sidecar(
    materials_dir: Path,
    output: Path,
    tessdata: Path,
    *,
    language: str = "rus+eng",
    dpi: int = 300,
    min_chars: int = 40,
    min_image_fraction: float = 0.40,
    min_cyrillic_words: int = 5,
    limit: int | None = None,
    page_sets: dict[str, set[int]] | None = None,
) -> list[dict]:
    """OCR sparse image-backed pages and write provenance-preserving JSONL."""
    materials_dir = Path(materials_dir)
    output = Path(output)
    tessdata = Path(tessdata)
    if language != "rus+eng":
        raise ValueError("This sidecar format currently requires language=rus+eng")
    if not tessdata.is_dir() or not (tessdata / "rus.traineddata").is_file() or not (tessdata / "eng.traineddata").is_file():
        raise FileNotFoundError("tessdata must contain the official rus.traineddata and eng.traineddata files")
    if dpi < 150 or dpi > 600:
        raise ValueError("dpi must be between 150 and 600")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")

    output.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    processed = 0
    for manual, filename, engines in _CATALOG:
        source_path = materials_dir / filename
        if not source_path.is_file():
            print(f"skip missing: {filename}", file=sys.stderr)
            continue
        selected_pages = (page_sets or {}).get(filename) if page_sets is not None else None
        if page_sets is not None and selected_pages is None:
            continue
        with pymupdf.open(source_path) as pdf:
            if selected_pages is None:
                candidates = list(_candidate_pages(pdf, min_chars, min_image_fraction))
            else:
                candidates = []
                for page_number in sorted(selected_pages):
                    if (filename, page_number) in _EXCLUDED_PAGES:
                        print(f"skip engine-mismatched / low-quality page: {filename} p.{page_number}", file=sys.stderr)
                        continue
                    if page_number < 1 or page_number > len(pdf):
                        print(f"skip invalid page: {filename} p.{page_number}", file=sys.stderr)
                        continue
                    page = pdf[page_number - 1]
                    source_chars = len(re.sub(r"\s+", "", page.get_text("text") or ""))
                    image_fraction = _image_fraction(page)
                    if source_chars < min_chars and image_fraction >= min_image_fraction:
                        candidates.append((page_number, source_chars, round(image_fraction, 4)))
            if not candidates:
                continue
            with source_path.open("rb") as source:
                source_sha256 = hashlib.file_digest(source, "sha256").hexdigest()
            for page_number, source_chars, image_fraction in candidates:
                if limit is not None and processed >= limit:
                    break
                processed += 1
                page = pdf[page_number - 1]
                try:
                    text, rotation, score = _ocr_page(
                        page, tessdata=tessdata, language=language, dpi=dpi,
                    )
                except (RuntimeError, ValueError) as exc:
                    print(f"OCR failed {filename} p.{page_number}: {exc}", file=sys.stderr)
                    continue
                if score[0] < min_cyrillic_words or len(text) < 80:
                    print(f"skip low-quality OCR: {filename} p.{page_number} words={score[0]}", file=sys.stderr)
                    continue
                rows.append({
                    "schema": SCHEMA,
                    "manual": manual,
                    "pdf_file": filename,
                    "pdf_sha256": source_sha256,
                    "pdf_page": page_number,
                    "engines": list(engines),
                    "text": text[:8000],
                    "ocr_engine": "Tesseract via PyMuPDF",
                    "ocr_version": f"PyMuPDF {pymupdf.VersionBind}; Tesseract version unreported",
                    "ocr_runtime": f"PyMuPDF {pymupdf.VersionBind}",
                    "ocr_language": language,
                    "dpi": dpi,
                    "rotation": rotation,
                    "page_scope": _PAGE_SCOPES.get((filename, page_number), "engine_scoped_page"),
                    "source_text_chars": source_chars,
                    "source_image_fraction": image_fraction,
                })
                print(f"OCR {filename} p.{page_number}: {score[0]} Cyrillic words, rotation={rotation}")
            if limit is not None and processed >= limit:
                break

    with output.open("w", encoding="utf-8", newline="\n") as sidecar:
        for row in rows:
            sidecar.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"wrote {len(rows)} OCR pages to {output}")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materials", required=True, type=Path, help="directory containing the six official PDFs")
    parser.add_argument("--tessdata", required=True, type=Path, help="directory containing official rus+eng traineddata")
    parser.add_argument("--output", required=True, type=Path, help="JSONL sidecar path; output is navigation-only")
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--min-chars", type=int, default=40, help="OCR pages with fewer native non-space chars")
    parser.add_argument("--min-image-fraction", type=float, default=0.40)
    parser.add_argument("--min-cyrillic-words", type=int, default=5)
    parser.add_argument("--limit", type=int, help="maximum candidate pages for a bounded trial")
    parser.add_argument(
        "--page-set", action="append", default=None, metavar="PDF=PAGES",
        help="restrict generation to a repeated filename=1,2,3 scan-page set",
    )
    args = parser.parse_args()
    page_sets = None
    if args.page_set is not None:
        page_sets = {}
        for value in args.page_set:
            try:
                filename, pages_text = value.rsplit("=", 1)
                pages = {int(piece.strip()) for piece in pages_text.split(",") if piece.strip()}
            except (ValueError, TypeError) as exc:
                parser.error(f"invalid --page-set {value!r}: {exc}")
            if not filename or not pages or min(pages) < 1:
                parser.error(f"invalid --page-set {value!r}")
            page_sets[filename] = pages
    build_sidecar(
        args.materials, args.output, args.tessdata,
        dpi=args.dpi,
        min_chars=args.min_chars,
        min_image_fraction=args.min_image_fraction,
        min_cyrillic_words=args.min_cyrillic_words,
        limit=args.limit,
        page_sets=page_sets,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
