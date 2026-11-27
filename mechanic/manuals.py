"""Engine-scoped retrieval from the six official, page-addressable PDF manuals."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from contextlib import closing
import sqlite3
from pathlib import Path

import pymupdf


LOG = logging.getLogger(__name__)

# Manual values are the identifiers/titles used in section 3 of the official
# specification. Source filenames are those in the verified materials folder.
_CATALOG = (
    ("236-3902150-Б РЭ (2010, 172 стр.)", "ЯМЗ_236_руководство по эксплуатации.pdf", ("ЯМЗ-236М2",)),
    ("236.01.01 РК (2014, 287 стр.)", "ЯМЗ_236_руководство по РЕМОНТУ.pdf", ("ЯМЗ-236М2",)),
    ("536.3902150 РЭ (2016, 285 стр.)", "yamz-536_re_2016.pdf", ("ЯМЗ-536",)),
    ("536.01.02 РК (2013, 603 стр.)", "yamz-536_rk_2013.pdf", ("ЯМЗ-536",)),
    ("Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)",
     "zmz-5234_rk_2025.pdf", ("ЗМЗ-5234.10",)),
    ("Руководство по эксплуатации, техническому обслуживанию и ремонту (2025, 238 стр.)",
     "zmz-40904-40905_rk_2025.pdf", ("ЗМЗ-40904.10", "ЗМЗ-40905.10")),
)
_ENGINE_SET = frozenset(engine for _, _, engines in _CATALOG for engine in engines)
_MANUAL_BY_ID = {manual: (filename, engines) for manual, filename, engines in _CATALOG}
_SCHEMA_VERSION = "1"
_OCR_SCHEMA_VERSION = "2"
_OCR_SIDECAR_SCHEMA = "manual-ocr-page-v1"
_OCR_MAX_TEXT_CHARS = 8000
_OCR_EXCLUDED_PAGES = frozenset({
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 272),  # OCR text is not reliable enough for navigation.
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 273),  # Table applies to ЯМЗ-238М2 / ЯМЗ-238ВМ only.
    ("ЯМЗ_236_руководство по РЕМОНТУ.pdf", 278),  # Table applies to ЯМЗ-238КМ2 / ЯМЗ-238ГМ2 only.
})
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_SPACE = re.compile(r"\s+")
_STOPWORDS = frozenset(("как", "ли", "в", "во", "на", "по", "при", "для", "с", "со", "и", "или", "а", "к", "из", "о", "об", "это", "что"))
_OCR_TABLE_ID = re.compile(r"таблиц[аы]?\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE)
_OCR_MODEL_SUFFIXES = frozenset((
    "236м2", "236гм2", "238м2", "238ам2", "238вм", "238гм2", "238км2",
    "536", "5361", "5362", "5363", "5364", "523410", "4090410", "4090510",
))
_OCR_ENGINE_MODELS = {
    "ЯМЗ-236М2": frozenset(("236м2",)),
    "ЯМЗ-536": frozenset(("536", "5361", "5362", "5363", "5364")),
    "ЗМЗ-5234.10": frozenset(("523410",)),
    "ЗМЗ-40904.10": frozenset(("4090410",)),
    "ЗМЗ-40905.10": frozenset(("4090510",)),
}
_RU_SUFFIXES = tuple(sorted((
    "иями", "ями", "ами", "иях", "ах", "ях", "ого", "его", "ому", "ему",
    "ыми", "ими", "ее", "ие", "ые", "ая", "яя", "ое", "ей", "ий", "ый",
    "ой", "ую", "юю", "ам", "ям", "ов", "ев", "ом", "ем", "ах", "ях",
    "а", "я", "ы", "и", "е", "о", "у", "ю", "ь", "ть", "ить", "ать",
    "ять", "овать", "евать", "ывать", "ивать", "ание", "ение", "ивание", "ивании",
), key=len, reverse=True))
_CYRILLIC_ONLY = re.compile(r"^[а-яё]+$", re.IGNORECASE)
_DOUBLE_FINAL = frozenset("нтслрм")

# This is a narrowly scoped, verified transcription of Fig. 9. Physical PDF
# page 17 has a drawing and caption, but its text layer does not contain the
# numbered sequence. Keep the provenance explicit in returned search results.
_ZMZ5234_FIG9_QUOTE = (
    "Рис. 9 (физическая стр. 17): верхний ряд слева направо: 11, 8, 1, 3, 6, 9; "
    "нижний ряд слева направо: 10, 5, 4, 2, 7, 12. "
    "Порядок затяжки: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12."
)
_ZMZ5234_FIG9_OPERATION = (
    "Затянуть гайки впускной трубы по порядку 1-12; расположение на рис. 9: "
    "верхний ряд слева направо - 11, 8, 1, 3, 6, 9; "
    "нижний ряд слева направо - 10, 5, 4, 2, 7, 12."
)
_YAMZ236_FIG54_QUOTE = (
    "Рисунок 5.4 - Установка топливного насоса высокого давления; "
    "на схеме обозначены муфта опережения впрыска топлива и метки Д и Е."
)
_YAMZ236_ANGLE_ANSWER = (
    "Проворачивая коленчатый вал по часовой стрелке со стороны привода вентилятора, "
    "совместить метку на шкиве с меткой указателя, соответствующей установочному углу "
    "для этой модели двигателя; также можно совместить метки на картере маховика. "
    "Руководство не задает на этих страницах численную допустимую погрешность угла."
)
_ZMZ5234_F12_ANSWER = (
    "Для проверки пропусков начните со свечей: осмотрите изоляторы, измерьте "
    "зазор круглым щупом. Для ЗМЗ-5234.10 руководство указывает зазор 0,85-1,0 мм."
)
_ZMZ5234_F12_PAGES = (
    (54, ("зазор между электродами свечи", "проверить зазор круглым щупом"), None),
    (65, ("0,85…1,0 мм", "зазор измеряется круглым щупом"),
     "Осмотреть свечи зажигания и измерить зазор круглым щупом; для ЗМЗ-5234.10 руководство указывает 0,85-1,0 мм."),
)
_ZMZ409_F12_MANUAL = "Руководство по эксплуатации, техническому обслуживанию и ремонту (2025, 238 стр.)"
_ZMZ409_F12_PAGES = (
    (_ZMZ409_F12_MANUAL, 103,
     ("перебои или отказ в работе одного из цилиндров", "системе зажигания"),
     "При перебоях в одном цилиндре проверить контакты системы зажигания и осмотреть свечу; неисправную свечу заменить."),
)
_YAMZ536_MANUAL = "536.3902150 РЭ (2016, 285 стр.)"
_YAMZ536_F08_PAGES = (
    (_YAMZ536_MANUAL, 198,
     ("открыт аварийный", "затрудненный слив топлива", "жесткой работе двигателя"), None),
    (_YAMZ536_MANUAL, 199,
     ("сработал защитный алгоритм", "аварийный клапан в рампе", "подключить диагностический прибор"),
     "Только если подтверждено открытие аварийного клапана в рампе: подключить диагностический прибор и проверить ошибки ЭСУ и счетчик открытия клапана."),
)

# Only these four pages are used for the F08 / ЯМЗ-236М2 demonstration path.
# Each expected phrase is checked against the indexed PDF text before returning
# a result; a changed or missing page therefore fails closed.
_F08_236_PAGES = (
    ("236-3902150-Б РЭ (2010, 172 стр.)", 53,
     ("ранний впрыск топлива",), None),
    ("236.01.01 РК (2014, 287 стр.)", 255,
     ("5.12 установка топливного насоса",), None),
    ("236.01.01 РК (2014, 287 стр.)", 256,
     ("рисуно", "5.4", "топливно"), None),
    ("236.01.01 РК (2014, 287 стр.)", 257,
     ("совместить метку", "углу опережения впрыска топлива"), None),
    ("236.01.01 РК (2014, 287 стр.)", 276,
     ("6.5.4 проверить угол опережения впрыска топлива",),
     "Проверить угол опережения впрыска топлива по п. 6.5.4; регулировка описана в п. 5.12.1."),
)
_F02_236_PAGES = (
    ("236-3902150-Б РЭ (2010, 172 стр.)", 19,
     ("давление масла на прогретом двигателе", "при 2100 об/мин"), None),
    ("236-3902150-Б РЭ (2010, 172 стр.)", 53,
     ("пониженное давление масла в системе смазки", "неисправен манометр"),
     "Проверить показание исправным манометром; при неисправности заменить манометр исправным."),
)
_F02_536_PAGES = (
    (_YAMZ536_MANUAL, 218,
     ("14 давление масла ниже допустимого", "проверить давление масла эталонным манометром"),
     "При низком давлении масла проверить его эталонным манометром или диагностическим прибором; при необходимости заменить датчик или указатель."),
)
_YAMZ236_RE_MANUAL = "236-3902150-Б РЭ (2010, 172 стр.)"
_YAMZ236_RK_MANUAL = "236.01.01 РК (2014, 287 стр.)"
_YAMZ236_RE_ENGINE = "ЯМЗ-236М2"
_YAMZ236_RE_SHA256 = "4268a9519e02a668a826fe6d154de0360f6767015868ca2de7410ba570d73dd1"
_YAMZ236_ANGLE_SPECIFICATION = {
    "parameter": "Установочный угол опережения впрыска",
    "unit": "градусы",
    "value": 15,
    "qualifier": "номинальный",
    "engine": _YAMZ236_RE_ENGINE,
}
_YAMZ236_ANGLE_SPEC_QUOTE = (
    "Установочный угол опережения впрыска для ЯМЗ-236М2 - 15° "
    "(первый столбец таблицы на физической стр. 8)."
)
_YAMZ236_ANGLE_TOLERANCE_ANSWER = (
    "Руководство указывает номинальный установочный угол 15° для ЯМЗ-236М2. "
    "Допустимое отклонение от этого значения в таблице не указано."
)
_YAMZ236_OIL_PRESSURE_ANSWER = (
    "Для ЯМЗ-236М2 техническая таблица ремонтного руководства на стр. 12 указывает "
    "400-730 кПа при номинальных оборотах; температуру масла на этой странице не "
    "уточняет. Руководство по эксплуатации на стр. 19: для прогретого двигателя при "
    "2100 об/мин - 400-700 кПа; при минимальном холостом ходе - не менее 100 кПа. "
    "После длительной эксплуатации допускается не ниже 300 кПа при номинальной частоте "
    "и не ниже 50 кПа при минимальной. Раздел испытаний ремонтного руководства §6.3.6 "
    "на стр. 267 задает для масла 80-100 °C диапазон 400-700 кПа при номинальной "
    "частоте и не менее 100 кПа при минимальной; при холодной обкатке масло должно "
    "быть не ниже 60 °C. Это разные условия; руководство не объясняет разницу верхней "
    "границы 700/730. Для проверки прогретого двигателя при 2100 об/мин используйте "
    "условие стр. 19 и не переносите его на другой режим или вариант двигателя."
)
_YAMZ236_OIL_SOURCES = (
    {
        "manual": _YAMZ236_RE_MANUAL,
        "filename": "ЯМЗ_236_руководство по эксплуатации.pdf",
        "pdf_page": 19,
        "page_count": 172,
        "markers": (
            "давлениемасланапрогретомдвигателе", "400700", "2100обмин",
            "100кпа", "последлительнойэксплуатации", "300кпа", "50кпа",
        ),
        "quote": (
            "Давление масла на прогретом двигателе: 400-700 кПа (4-7 кгс/см2) "
            "при 2100 об/мин; при минимальной частоте холостого хода не менее "
            "100 кПа. После длительной эксплуатации допускается не ниже 300 кПа "
            "при номинальной частоте и не ниже 50 кПа при минимальной."
        ),
        "source_type": "manual_operating_limit",
    },
    {
        "manual": _YAMZ236_RK_MANUAL,
        "filename": "ЯМЗ_236_руководство по РЕМОНТУ.pdf",
        "pdf_page": 12,
        "page_count": 287,
        "markers": (
            "показателимоделидвигателей", "ямз236м2", "давлениевмаслянойсистеме",
            "номинальныхоборотах", "400730", "10010",
        ),
        "quote": (
            "Таблица показателей включает ЯМЗ-236М2; давление в масляной системе "
            "при номинальных оборотах - 400-730 кПа (4-7,3 кгс/см2), при минимальных "
            "оборотах холостого хода не менее 100 кПа. Температура масла на странице "
            "не указана."
        ),
        "source_type": "manual_spec_table",
    },
    {
        "manual": _YAMZ236_RK_MANUAL,
        "filename": "ЯМЗ_236_руководство по РЕМОНТУ.pdf",
        "pdf_page": 267,
        "page_count": 287,
        "markers": (
            "6.3.6", "давлениемаславмагистрали", "температуремасла80100",
            "400700", "номинальнойчастоте2вращения", "100кпа", "холоднойобкатки", "нениже60",
        ),
        "quote": (
            "Пункт 6.3.6: давление масла при температуре масла 80-100 °C должно "
            "быть 400-700 кПа при номинальной частоте вращения и не менее 100 кПа "
            "при минимальной; в начале холодной обкатки температура масла не ниже 60 °C."
        ),
        "source_type": "manual_test_procedure",
    },
)


def is_yamz236_oil_pressure_question(question: str) -> bool:
    """Recognize only norm/comparison questions about oil pressure, not diagnosis."""
    if not isinstance(question, str):
        return False
    folded = question.casefold().replace("ё", "е")
    compact = "".join(character for character in folded if character.isalnum())
    if "давлен" not in folded or not any(term in folded for term in ("масл", "смазк")):
        return False
    if re.search(r"(?:ямз|змз)[-\s]*\d{3,5}[а-я0-9.]*", folded):
        mentioned = re.findall(r"(?:ямз|змз)[-\s]*\d{3,5}[а-я0-9.]*", folded)
        if any("236м2" not in "".join(character for character in model if character.isalnum())
               for model in mentioned):
            return False
    if any(alias in compact for alias in (
        "238м2", "238ам2", "238вм", "238гм2", "238км2", "236гм2", "536",
        "змз523410", "змз40904", "змз40905",
    )):
        return False
    if any(term in folded for term in (
        "клапан", "открытия", "низк", "понижен", "падает", "причин", "провер",
        "измер", "диагност", "манометр", "неисправ", "замен", "устран", "стуч",
    )):
        return False
    return (
        any(term in folded for term in (
            "норм", "диапаз", "предел", "должн", "значен", "сравн", "разниц",
            "номинальн", "прогрет", "сколько", "какое", "какие", "руковод",
        ))
        or any(number in compact for number in ("400", "700", "730"))
    )


def _verified_yamz236_oil_pressure(paths: dict[str, Path]) -> list[dict]:
    by_manual = {}
    for source in _YAMZ236_OIL_SOURCES:
        by_manual.setdefault(source["manual"], []).append(source)
    for manual, sources in by_manual.items():
        path = paths.get(manual)
        if path is None or not path.is_file():
            return []
        expected_count = sources[0]["page_count"]
        if any(source["page_count"] != expected_count for source in sources):
            return []
        try:
            with pymupdf.open(path) as pdf:
                if len(pdf) != expected_count:
                    return []
                for source in sources:
                    page_text = pdf[source["pdf_page"] - 1].get_text("text") or ""
                    compact = "".join(character for character in page_text.casefold().replace("ё", "е") if character.isalnum())
                    markers = (
                        "".join(character for character in marker.casefold().replace("ё", "е") if character.isalnum())
                        for marker in source["markers"]
                    )
                    if not compact or not all(marker in compact for marker in markers):
                        return []
        except (OSError, RuntimeError, ValueError):
            return []

    rows = []
    for source in _YAMZ236_OIL_SOURCES:
        row = {
            "manual": source["manual"],
            "pdf_page": source["pdf_page"],
            "engines": ["ЯМЗ-236М2"],
            "quote": source["quote"],
            "source_type": source["source_type"],
        }
        rows.append(row)
    # The repair-manual specification leads the comparison; the user can open
    # its page and the operating/test pages that state the different conditions.
    rows.sort(key=lambda row: {12: 0, 19: 1, 267: 2}[row["pdf_page"]])
    rows[0].update({
        "answer": _YAMZ236_OIL_PRESSURE_ANSWER,
        "answer_key": "yamz236_oil_pressure",
        "verified_conflict": "oil_pressure",
        "source_conflict": True,
    })
    return rows


class Manuals:
    """Build/reuse a local SQLite FTS index and return physical-page evidence."""

    def __init__(self, materials_dir: Path, db_path: Path):
        self.materials_dir = Path(materials_dir)
        self.db_path = Path(db_path)
        if not self.materials_dir.is_dir():
            raise FileNotFoundError(f"Каталог руководств не найден: {self.materials_dir}")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        state_sidecar = self.db_path.parent / "manual-ocr.jsonl"
        bundled_sidecar = Path(__file__).resolve().parent / "data" / "manual-ocr.jsonl"
        self.ocr_sidecar_path = state_sidecar if state_sidecar.is_file() else bundled_sidecar
        self._paths = self._resolve_sources()
        self._ensure_index()

    def _resolve_sources(self) -> dict[str, Path]:
        available = {path.name.casefold(): path for path in self.materials_dir.glob("*.pdf")}
        return {
            manual: available[filename.casefold()]
            for manual, filename, _ in _CATALOG
            if filename.casefold() in available
        }

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _manifest(self) -> str:
        files = []
        for manual, filename, engines in _CATALOG:
            path = self._paths.get(manual)
            if path is None:
                continue
            stat = path.stat()
            files.append({
                "manual": manual,
                "filename": filename,
                "engines": engines,
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            })
        return json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def _ensure_index(self) -> None:
        manifest = self._manifest()
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS manual_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS manual_pages USING "
                "fts5(manual UNINDEXED, engine UNINDEXED, pdf_page UNINDEXED, text, "
                "tokenize='unicode61 remove_diacritics 0')"
            )
            connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS manual_ocr_pages USING "
                "fts5(manual UNINDEXED, engine UNINDEXED, pdf_page UNINDEXED, text, "
                "ocr_engine UNINDEXED, ocr_version UNINDEXED, ocr_language UNINDEXED, page_scope UNINDEXED, "
                "tokenize='unicode61 remove_diacritics 0')"
            )
            values = dict(connection.execute("SELECT key, value FROM manual_state"))
            if values.get("schema") == _SCHEMA_VERSION and values.get("manifest") == manifest:
                self._ensure_ocr_index(connection)
                connection.commit()
                return

            connection.execute("DELETE FROM manual_pages")
            for manual, _, engines in _CATALOG:
                path = self._paths.get(manual)
                if path is None:
                    LOG.warning("Руководство отсутствует, оно пропущено: %s", manual)
                    continue
                LOG.info("Индексирование руководства: %s", path.name)
                rows = []
                with pymupdf.open(path) as pdf:
                    for page_number, page in enumerate(pdf, 1):
                        text = page.get_text("text") or ""
                        for engine in engines:
                            rows.append((manual, engine, page_number, text))
                connection.executemany(
                    "INSERT INTO manual_pages(manual, engine, pdf_page, text) VALUES (?, ?, ?, ?)",
                    rows,
                )
            connection.execute(
                "INSERT INTO manual_state(key, value) VALUES('schema', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_SCHEMA_VERSION,),
            )
            connection.execute(
                "INSERT INTO manual_state(key, value) VALUES('manifest', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (manifest,),
            )
            self._ensure_ocr_index(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _ensure_ocr_index(self, connection: sqlite3.Connection) -> None:
        """Index OCR only in an isolated, explicitly unverified navigation table."""
        path = self.ocr_sidecar_path
        if path.is_file():
            stat = path.stat()
            with path.open("rb") as source:
                sidecar_hash = hashlib.file_digest(source, "sha256").hexdigest()
            manifest = json.dumps({
                "schema": _OCR_SCHEMA_VERSION,
                "path": str(path.resolve()),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": sidecar_hash,
                "manuals": self._manifest(),
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        else:
            manifest = json.dumps({
                "schema": _OCR_SCHEMA_VERSION,
                "path": str(path.resolve()),
                "absent": True,
                "manuals": self._manifest(),
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

        previous = connection.execute(
            "SELECT value FROM manual_state WHERE key='ocr_manifest'"
        ).fetchone()
        if previous is not None and previous[0] == manifest:
            return

        previous_schema = None
        if previous is not None:
            try:
                previous_schema = json.loads(previous[0]).get("schema")
            except (json.JSONDecodeError, AttributeError):
                pass
        if previous_schema != _OCR_SCHEMA_VERSION:
            connection.execute("DROP TABLE IF EXISTS manual_ocr_pages")
            connection.execute(
                "CREATE VIRTUAL TABLE manual_ocr_pages USING "
                "fts5(manual UNINDEXED, engine UNINDEXED, pdf_page UNINDEXED, text, "
                "ocr_engine UNINDEXED, ocr_version UNINDEXED, ocr_language UNINDEXED, page_scope UNINDEXED, "
                "tokenize='unicode61 remove_diacritics 0')"
            )

        connection.execute("DELETE FROM manual_ocr_pages")
        if path.is_file():
            source_hashes: dict[str, str] = {}
            page_counts = {
                row[0]: int(row[1]) for row in connection.execute(
                    "SELECT manual, MAX(CAST(pdf_page AS INTEGER)) FROM manual_pages GROUP BY manual"
                )
            }
            accepted: list[tuple[str, str, int, str, str, str, str, str]] = []
            seen_pages: set[tuple[str, int]] = set()
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeError) as exc:
                LOG.warning("OCR sidecar cannot be read; OCR navigation is disabled: %s", exc)
                lines = []
            for line_number, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    LOG.warning("Malformed OCR sidecar row %s is ignored", line_number)
                    continue
                if not isinstance(record, dict) or record.get("schema") != _OCR_SIDECAR_SCHEMA:
                    continue
                manual = record.get("manual")
                catalog = _MANUAL_BY_ID.get(manual)
                if catalog is None:
                    continue
                expected_file, expected_engines = catalog
                pdf_file = record.get("pdf_file")
                if (not isinstance(pdf_file, str) or pdf_file.casefold() != expected_file.casefold()
                        or record.get("engines") != list(expected_engines)):
                    continue
                digest = record.get("pdf_sha256")
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    continue
                source_path = self._paths.get(manual)
                if source_path is None or not source_path.is_file():
                    continue
                source_key = str(source_path.resolve())
                actual_digest = source_hashes.get(source_key)
                if actual_digest is None:
                    try:
                        with source_path.open("rb") as source:
                            actual_digest = hashlib.file_digest(source, "sha256").hexdigest()
                    except OSError:
                        continue
                    source_hashes[source_key] = actual_digest
                if digest != actual_digest:
                    LOG.warning("OCR row %s does not match current source PDF and is ignored", line_number)
                    continue
                try:
                    pdf_page = int(record.get("pdf_page"))
                except (TypeError, ValueError, OverflowError):
                    continue
                if pdf_page < 1 or pdf_page > page_counts.get(manual, 0):
                    continue
                if (expected_file, pdf_page) in _OCR_EXCLUDED_PAGES:
                    continue
                page_scope = record.get("page_scope", "engine_scoped_page")
                if page_scope not in ("engine_scoped_page", "cross_variant_page", "cross_variant_family_table"):
                    continue
                text = record.get("text")
                if not isinstance(text, str):
                    continue
                text = text.strip()[:_OCR_MAX_TEXT_CHARS]
                if not text:
                    continue
                ocr_engine = record.get("ocr_engine")
                ocr_version = record.get("ocr_version")
                ocr_language = record.get("ocr_language")
                if (not isinstance(ocr_engine, str) or not ocr_engine.strip() or len(ocr_engine) > 80
                        or not isinstance(ocr_version, str) or not ocr_version.strip() or len(ocr_version) > 80
                        or ocr_language != "rus+eng"):
                    continue
                page_key = (manual, pdf_page)
                if page_key in seen_pages:
                    continue
                seen_pages.add(page_key)
                for engine in expected_engines:
                    accepted.append((manual, engine, pdf_page, text, ocr_engine, ocr_version, ocr_language, page_scope))
            connection.executemany(
                "INSERT INTO manual_ocr_pages"
                "(manual, engine, pdf_page, text, ocr_engine, ocr_version, ocr_language, page_scope) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                accepted,
            )
            if accepted:
                LOG.info("Indexed %s unverified OCR pages for navigation", len(accepted))
        connection.execute(
            "INSERT INTO manual_state(key, value) VALUES('ocr_manifest', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (manifest,),
        )

    def ignition_parts(self, engine, diagnostic):
        from .parts import confirmed_ignition_part_evidence
        return confirmed_ignition_part_evidence(engine, diagnostic, self._paths, replacement_justified=True)

    def path_for(self, manual: str) -> Path:
        """Return the source PDF path for an exact section 3 manual identifier."""
        if manual not in _MANUAL_BY_ID:
            raise KeyError(f"Неизвестное руководство: {manual}")
        filename, _ = _MANUAL_BY_ID[manual]
        return self._paths.get(manual, self.materials_dir / filename)

    def search(self, engine: str, query: str, limit: int = 5) -> list[dict]:
        """Search only the exact engine's manuals and preserve PDF page numbers."""
        if engine not in _ENGINE_SET or not isinstance(query, str):
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            return []
        if limit <= 0:
            return []
        limit = min(limit, 20)
        from .valve_conflict import is_yamz236_valve_timing_question, verified_yamz236_conflict
        if is_yamz236_valve_timing_question(engine, query):
            # Do not fall through to a single FTS hit if the two known originals
            # are missing, altered, or no longer contain both wordings.
            return verified_yamz236_conflict(self._paths)[:limit]
        if engine == "ЯМЗ-236М2" and is_yamz236_oil_pressure_question(query):
            evidence = _verified_yamz236_oil_pressure(self._paths)
            return evidence if len(evidence) <= limit else []
        from .torque import bearing_cap_evidence, is_bearing_cap_torque_question
        if is_bearing_cap_torque_question(query):
            evidence = bearing_cap_evidence(engine, query, self.materials_dir)
            return evidence if len(evidence) <= limit else []
        terms = [term for term in _TOKEN.findall(query) if term.casefold() not in _STOPWORDS]
        if not terms:
            return []

        # Quote every token to keep SQLite FTS operators and punctuation in the
        # user's query from becoming executable MATCH syntax.
        match_query = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT manual, pdf_page, text FROM manual_pages "
                "WHERE manual_pages MATCH ? AND engine = ? "
                "ORDER BY bm25(manual_pages), CAST(pdf_page AS INTEGER) LIMIT ?",
                (match_query, engine, limit + 1),
            ).fetchall()

        result = []
        minimum_coverage = 1 if len(terms) == 1 else max(2, (len(terms) + 1) // 2)
        for row in rows:
            manual = row["manual"]
            page_text = row["text"] or ""
            present_terms = {term.casefold() for term in _TOKEN.findall(page_text)}
            if len(present_terms.intersection(term.casefold() for term in terms)) < minimum_coverage:
                continue
            quote = self._excerpt(page_text, terms)
            result.append({
                "manual": manual,
                "pdf_page": int(row["pdf_page"]),
                "quote": quote,
                "engines": list(_MANUAL_BY_ID[manual][1]),
                "source_type": "pdf_text",
            })

        # The native text pass remains authoritative and first-ranked. If it
        # yields too few pages, try conservative Russian word-form prefixes;
        # this only affects page discovery and never creates new operations.
        if len(result) < limit:
            prefixes = []
            for term in terms:
                stem = self._russian_prefix(term)
                if len(stem) >= 3 and stem.casefold() not in {value.casefold() for value in prefixes}:
                    prefixes.append(stem)
            if prefixes:
                prefix_query = " OR ".join('"' + stem.replace('"', '""') + '"*' for stem in prefixes)
                existing = {(row["manual"], row["pdf_page"]) for row in result}
                with closing(self._connect()) as connection:
                    prefix_rows = connection.execute(
                        "SELECT manual, pdf_page, text FROM manual_pages "
                        "WHERE manual_pages MATCH ? AND engine = ? "
                        "ORDER BY bm25(manual_pages), CAST(pdf_page AS INTEGER) LIMIT ?",
                        (prefix_query, engine, limit * 5),
                    ).fetchall()
                query_stems = {self._russian_prefix(term) for term in terms if len(self._russian_prefix(term)) >= 3}
                minimum_prefix_coverage = 1 if len(query_stems) == 1 else max(2, (len(query_stems) + 1) // 2)
                for row in prefix_rows:
                    key = (row["manual"], int(row["pdf_page"]))
                    if key in existing:
                        continue
                    page_text = row["text"] or ""
                    page_stems = {self._russian_prefix(token) for token in _TOKEN.findall(page_text)}
                    if len(page_stems.intersection(query_stems)) < minimum_prefix_coverage:
                        continue
                    manual = row["manual"]
                    result.append({
                        "manual": manual,
                        "pdf_page": key[1],
                        "quote": self._excerpt(page_text, terms),
                        "engines": list(_MANUAL_BY_ID[manual][1]),
                        "source_type": "pdf_text",
                    })
                    existing.add(key)
                    if len(result) >= limit:
                        break

        if self._is_yamz236_angle_tolerance_query(engine, query):
            specification = self._yamz236_visual_angle_specification()
            if specification is None:
                return []
            specification["answer"] = _YAMZ236_ANGLE_TOLERANCE_ANSWER
            specification["answer_key"] = "angle_tolerance"
            return [specification][:limit]
        if self._is_yamz236_nominal_angle_query(engine, query):
            specification = self._yamz236_visual_angle_specification()
            if specification is None:
                return []
            specification["answer"] = "Установочный угол опережения впрыска для ЯМЗ-236М2 по таблице - 15° (номинальное значение)."
            specification["answer_key"] = "angle_nominal"
            return [specification][:limit]

        if self._is_zmz5234_intake_order_query(engine, query):
            visual = self._visual_transcription()
            if visual is not None:
                result = [visual] + [
                    row for row in result
                    if not (row["manual"] == visual["manual"] and row["pdf_page"] == 17)
                ]
        if self._is_yamz236_angle_check_query(engine, query):
            angle = self._yamz236_angle_answer()
            if angle is not None:
                result = [angle] + [
                    row for row in result
                    if not (row["manual"] == angle["manual"] and row["pdf_page"] == 257)
                ]
        if self._is_zmz5234_spark_query(engine, query):
            spark = self._zmz5234_spark_answer()
            if spark is not None:
                result = [spark] + [
                    row for row in result
                    if not (row["manual"] == spark["manual"] and row["pdf_page"] == 65)
                ]
        if self._is_zmz409_spark_query(engine, query):
            spark = self._zmz409_spark_answer(engine)
            if spark is not None:
                result = [spark] + [
                    row for row in result
                    if not (row["manual"] == spark["manual"] and row["pdf_page"] == 103)
                ]
        if self._is_yamz536_knock_query(engine, query):
            conditional = self.diagnostic_evidence(engine, {
                "status": "anomaly", "anomaly_type": "F08", "description": query,
            })
            result = conditional + [
                row for row in result
                if not (row["manual"] == _YAMZ536_MANUAL and row["pdf_page"] in (198, 199))
            ]
        return result[:limit]

    @staticmethod
    def _russian_prefix(token: str) -> str:
        """Reduce common Russian inflections to a short page-search prefix."""
        folded = token.casefold()
        if not _CYRILLIC_ONLY.fullmatch(folded):
            return folded
        stem = folded
        for suffix in _RU_SUFFIXES:
            if stem.endswith(suffix) and len(stem) - len(suffix) >= 3:
                stem = stem[:-len(suffix)]
                break
        if len(stem) >= 4 and stem[-1] == stem[-2] and stem[-1] in _DOUBLE_FINAL:
            stem = stem[:-1]
        return stem

    def search_ocr_pages(self, engine: str, query: str, limit: int = 5) -> list[dict]:
        """Find scanned pages for navigation; OCR text is never trusted as a procedure."""
        if engine not in _ENGINE_SET or not isinstance(query, str):
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            return []
        if limit <= 0:
            return []
        limit = min(limit, 20)
        terms = [term for term in _TOKEN.findall(query) if term.casefold() not in _STOPWORDS]
        if not terms:
            return []
        match_query = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT manual, pdf_page, text, ocr_engine, ocr_version, ocr_language, page_scope "
                "FROM manual_ocr_pages WHERE manual_ocr_pages MATCH ? AND engine = ? "
                "ORDER BY bm25(manual_ocr_pages), CAST(pdf_page AS INTEGER) LIMIT ?",
                (match_query, engine, limit + 1),
            ).fetchall()
        minimum_coverage = 1 if len(terms) == 1 else max(2, (len(terms) + 1) // 2)
        result = []
        for row in rows:
            text = row["text"] or ""
            present_terms = {term.casefold() for term in _TOKEN.findall(text)}
            if len(present_terms.intersection(term.casefold() for term in terms)) < minimum_coverage:
                continue
            compact_query = self._compact_model_text(query)
            compact_page = self._compact_model_text(text)
            requested_models = {model for model in _OCR_MODEL_SUFFIXES if model in compact_query}
            foreign_models = requested_models - _OCR_ENGINE_MODELS.get(engine, frozenset())
            if any(model not in compact_page for model in foreign_models):
                continue
            requested_tables = set(_OCR_TABLE_ID.findall(query.casefold().replace("ё", "е")))
            page_tables = set(_OCR_TABLE_ID.findall(text.casefold().replace("ё", "е")))
            if requested_tables and page_tables and requested_tables.isdisjoint(page_tables):
                continue
            manual = row["manual"]
            result.append({
                "manual": manual,
                "pdf_page": int(row["pdf_page"]),
                "quote": self._excerpt(text, terms, max_chars=260),
                "engines": list(_MANUAL_BY_ID[manual][1]),
                "source_type": "ocr_navigation",
                "navigation_only": True,
                "verified": False,
                "ocr_engine": row["ocr_engine"],
                "ocr_version": row["ocr_version"],
                "ocr_language": row["ocr_language"],
                "page_scope": row["page_scope"],
            })
        return result[:limit]

    @staticmethod
    def _compact_model_text(value: str) -> str:
        return "".join(character for character in value.casefold().replace("ё", "е") if character.isalnum())

    def diagnostic_evidence(self, engine: str, diagnostic: dict) -> list[dict]:
        """Return a small, symptom-scoped evidence set for verified engine/fault pairs."""
        if not isinstance(diagnostic, dict) or diagnostic.get("status") != "anomaly":
            return []
        if engine == "ЯМЗ-236М2" and diagnostic.get("anomaly_type") == "F08" and self._is_yamz236_knock_diagnostic(diagnostic):
            curated_pages = _F08_236_PAGES
        elif engine == "ЯМЗ-236М2" and diagnostic.get("anomaly_type") == "F02":
            curated_pages = _F02_236_PAGES
        elif engine == "ЗМЗ-5234.10" and diagnostic.get("anomaly_type") == "F12":
            curated_pages = tuple(
                ("Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)",
                 page, markers, operation)
                for page, markers, operation in _ZMZ5234_F12_PAGES
            )
        elif engine == "ЯМЗ-536" and diagnostic.get("anomaly_type") == "F08" and any(
                term in (diagnostic.get("description") or "").casefold()
                for term in ("стук", "жестк")):
            curated_pages = _YAMZ536_F08_PAGES
        elif engine == "ЯМЗ-536" and diagnostic.get("anomaly_type") == "F02":
            curated_pages = _F02_536_PAGES
        elif engine in ("ЗМЗ-40904.10", "ЗМЗ-40905.10") and diagnostic.get("anomaly_type") == "F12":
            curated_pages = _ZMZ409_F12_PAGES
        else:
            from .inspections import inspection_evidence
            return inspection_evidence(engine, diagnostic, self._paths)
        evidence = []
        with closing(self._connect()) as connection:
            for manual, page, markers, operation in curated_pages:
                if engine not in _MANUAL_BY_ID[manual][1]:
                    continue
                row = connection.execute(
                    "SELECT text FROM manual_pages WHERE manual=? AND engine=? AND pdf_page=? LIMIT 1",
                    (manual, engine, page),
                ).fetchone()
                if row is None:
                    continue
                text = _SPACE.sub(" ", row["text"]).strip()
                folded = text.casefold()
                if not all(marker.casefold() in folded for marker in markers):
                    continue
                result = {
                    "manual": manual,
                    "pdf_page": page,
                    "quote": self._curated_page_excerpt(text, markers),
                    "engines": [engine],
                    "source_type": "pdf_text",
                }
                if page == 256:
                    result["quote"] = _YAMZ236_FIG54_QUOTE
                    result["source_type"] = "manual_visual_transcription"
                if page == 257:
                    angle = self._yamz236_angle_answer()
                    if angle is not None:
                        result["answer"] = angle["answer"]
                if engine == "ЗМЗ-5234.10" and page == 65:
                    spark = self._zmz5234_spark_answer()
                    if spark is not None:
                        result["answer"] = spark["answer"]
                if page == 103 and engine in ("ЗМЗ-40904.10", "ЗМЗ-40905.10"):
                    spark = self._zmz409_spark_answer(engine)
                    if spark is not None:
                        result["answer"] = spark["answer"]
                if operation:
                    result["operation"] = operation
                evidence.append(result)
        if engine == _YAMZ236_RE_ENGINE and diagnostic.get("anomaly_type") == "F08" and self._is_yamz236_knock_diagnostic(diagnostic):
            specification = self._yamz236_visual_angle_specification()
            if specification is not None:
                evidence.insert(1, specification)
        return evidence

    @staticmethod
    def _excerpt(text: str, terms: list[str], max_chars: int = 520) -> str:
        normalized = _SPACE.sub(" ", text or "").strip()
        if len(normalized) <= max_chars:
            return normalized
        folded = normalized.casefold()
        positions = [folded.find(term.casefold()) for term in terms]
        positions = [position for position in positions if position >= 0]
        center = min(positions) if positions else 0
        start = max(0, center - max_chars // 4)
        end = min(len(normalized), start + max_chars)
        if start:
            next_space = normalized.find(" ", start)
            if next_space >= 0:
                start = next_space + 1
        if end < len(normalized):
            prev_space = normalized.rfind(" ", start, end)
            if prev_space > start:
                end = prev_space
        return ("…" if start else "") + normalized[start:end] + ("…" if end < len(normalized) else "")

    @classmethod
    def _curated_page_excerpt(cls, text: str, markers: tuple[str, ...]) -> str:
        return cls._excerpt(text, list(markers), max_chars=520)

    @staticmethod
    def _is_zmz5234_intake_order_query(engine: str, query: str) -> bool:
        folded = query.casefold()
        return (
            engine == "ЗМЗ-5234.10"
            and ("гайк" in folded or "гаек" in folded)
            and ("впуск" in folded or "впускной" in folded)
            and any(term in folded for term in ("поряд", "последователь", "очеред"))
        )

    @staticmethod
    def _is_yamz236_angle_check_query(engine: str, query: str) -> bool:
        folded = query.casefold()
        return (
            Manuals._has_yamz236_angle_subject(engine, query)
            and "опереж" in folded
            and "впрыск" in folded
            and any(term in folded for term in ("провер", "свер", "check"))
            and not any(term in folded for term in (
                "допуст", "погреш", "точност", "точно", "сколько", "значен",
                "градус", "град.", "кпа", "кгс", "н·м", "нм", "момент",
                "затяж", "болт", "зазор", "мм",
            ))
            and not any(character.isdigit() for character in query)
        )

    @staticmethod
    def _has_yamz236_angle_subject(engine: str, query: str) -> bool:
        folded = query.casefold()
        return (
            engine == _YAMZ236_RE_ENGINE
            and any(term in folded for term in ("угол", "угла", "угле", "углу", "углы", "углов"))
            and "опереж" in folded
            and "впрыск" in folded
        )

    @classmethod
    def _is_yamz236_angle_tolerance_query(cls, engine: str, query: str) -> bool:
        folded = query.casefold()
        return cls._has_yamz236_angle_subject(engine, query) and any(term in folded for term in (
            "допуск", "допуст", "погреш", "отклон", "точност", "±", "tolerance", "deviation",
        ))

    @classmethod
    def _is_yamz236_nominal_angle_query(cls, engine: str, query: str) -> bool:
        folded = query.casefold()
        if not cls._has_yamz236_angle_subject(engine, query):
            return False
        if cls._is_yamz236_angle_tolerance_query(engine, query):
            return False
        if cls._is_yamz236_angle_check_query(engine, query):
            return False
        if any(term in folded for term in ("провер", "свер", "check")) and not any(
                term in folded for term in ("номинальн", "значен", "сколько")):
            return False
        return any(term in folded for term in (
            "установочн", "номинальн", "значен", "сколько", "градус", "величин", "указан",
            "какой угол", "какова величина", "какое значение", "сколько составляет",
        ))

    @staticmethod
    def _is_yamz236_knock_diagnostic(diagnostic: dict) -> bool:
        description = (diagnostic.get("description") or "").casefold()
        return any(term in description for term in ("стук", "жестк"))

    def _yamz236_visual_angle_specification(self) -> dict | None:
        manual = _YAMZ236_RE_MANUAL
        if _MANUAL_BY_ID.get(manual) != ("ЯМЗ_236_руководство по эксплуатации.pdf", (_YAMZ236_RE_ENGINE,)):
            return None
        path = self._paths.get(manual)
        if path is None or path.name.casefold() != "ЯМЗ_236_руководство по эксплуатации.pdf".casefold():
            return None
        try:
            with path.open("rb") as source:
                fingerprint = hashlib.file_digest(source, "sha256").hexdigest()
            if fingerprint != _YAMZ236_RE_SHA256:
                return None
            with pymupdf.open(path) as pdf:
                if len(pdf) != 172:
                    return None
                title = (pdf.metadata or {}).get("title", "")
                if "236-3902150-Б РЭ" not in title or "ЯМЗ-236М2" not in title:
                    return None
                page_text = _SPACE.sub(" ", pdf[7].get_text("text") or "")
        except (OSError, RuntimeError, ValueError):
            return None

        normalized = page_text.casefold().replace("\u00ad", "-")
        normalized = normalized.translate(str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-"}))
        normalized = re.sub(r"(?<=[а-яё])[‐‑–—-]\s+(?=[а-яё])", "", normalized)
        engines = (
            "ямз-236м2", "ямз-238м2", "ямз-238ам2", "ямз-238вм", "ямз-238гм2", "ямз-238км2",
        )
        header_positions = [normalized.find(engine) for engine in engines]
        if any(position < 0 for position in header_positions) or header_positions != sorted(header_positions):
            return None
        row_start = normalized.find("установочный угол опережения впрыска, градусы")
        row_end = normalized.find("муфта опережения впрыска", row_start + 1)
        if row_start < 0 or row_end < 0:
            return None
        row_values = re.findall(r"(?<!\w)\d+(?!\w)", normalized[row_start:row_end])
        if row_values != ["15", "15", "15", "15", "15", "10"]:
            return None

        return {
            "manual": manual,
            "pdf_page": 8,
            "quote": _YAMZ236_ANGLE_SPEC_QUOTE,
            "engines": [_YAMZ236_RE_ENGINE],
            "source_type": "manual_visual_table",
            "source_fingerprint": fingerprint,
            "specification": _YAMZ236_ANGLE_SPEC_QUOTE,
            "specification_data": dict(_YAMZ236_ANGLE_SPECIFICATION),
        }

    def _yamz236_angle_answer(self) -> dict | None:
        manual = "236.01.01 РК (2014, 287 стр.)"
        engine = "ЯМЗ-236М2"
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT text FROM manual_pages WHERE manual=? AND engine=? AND pdf_page=257 LIMIT 1",
                (manual, engine),
            ).fetchone()
        if row is None:
            return None
        text = _SPACE.sub(" ", row["text"]).casefold()
        if not all(marker in text for marker in (
                "проворачивая коленчатый вал двигателя по ходу часовой стрелки",
                "метку (риску) на шкиве коленчатого вала",
                "углу опережения впрыска топлива")):
            return None
        return {
            "manual": manual,
            "pdf_page": 257,
            "quote": self._curated_page_excerpt(row["text"], (
                "проворачивая коленчатый вал", "совместить метку",
            )),
            "engines": [engine],
            "source_type": "pdf_text",
            "answer": _YAMZ236_ANGLE_ANSWER,
            "answer_key": "injection_marks",
        }

    @staticmethod
    def _is_zmz5234_spark_query(engine: str, query: str) -> bool:
        folded = query.casefold()
        return (
            engine == "ЗМЗ-5234.10"
            and any(term in folded for term in ("пропуск", "свеч", "неравномер"))
            and any(term in folded for term in ("провер", "как", "осмотр"))
        )

    def _zmz5234_spark_answer(self) -> dict | None:
        manual = "Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)"
        engine = "ЗМЗ-5234.10"
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT text FROM manual_pages WHERE manual=? AND engine=? AND pdf_page=65 LIMIT 1",
                (manual, engine),
            ).fetchone()
        if row is None:
            return None
        text = _SPACE.sub(" ", row["text"]).casefold()
        if not all(marker in text for marker in (
                "0,85…1,0 мм", "зазор измеряется круглым щупом")):
            return None
        return {
            "manual": manual,
            "pdf_page": 65,
            "quote": self._curated_page_excerpt(row["text"], (
                "зазор между электродами свечи", "0,85…1,0 мм",
            )),
            "engines": [engine],
            "source_type": "pdf_text",
            "answer": _ZMZ5234_F12_ANSWER,
            "answer_key": "spark_gap",
            "operation": _ZMZ5234_F12_PAGES[1][2],
        }

    @staticmethod
    def _is_zmz409_spark_query(engine: str, query: str) -> bool:
        folded = query.casefold()
        return (
            engine in ("ЗМЗ-40904.10", "ЗМЗ-40905.10")
            and any(term in folded for term in ("пропуск", "свеч", "цилиндр", "неравномер"))
            and any(term in folded for term in ("провер", "как", "осмотр", "проверь"))
        )

    def _zmz409_spark_answer(self, engine: str) -> dict | None:
        manual, page, markers, operation = _ZMZ409_F12_PAGES[0]
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT text FROM manual_pages WHERE manual=? AND engine=? AND pdf_page=? LIMIT 1",
                (manual, engine, page),
            ).fetchone()
        if row is None:
            return None
        text = _SPACE.sub(" ", row["text"]).casefold()
        if not all(marker in text for marker in markers):
            return None
        return {
            "manual": manual,
            "pdf_page": page,
            "quote": self._curated_page_excerpt(row["text"], markers),
            "engines": list(_MANUAL_BY_ID[manual][1]),
            "source_type": "pdf_text",
            "answer": "При перебоях в одном цилиндре руководство предписывает проверить контакты системы зажигания; далее проверить свечу, катушку и разъём форсунки. См. физическую страницу 103.",
            "operation": operation,
        }

    @staticmethod
    def _is_yamz536_knock_query(engine: str, query: str) -> bool:
        folded = query.casefold()
        return (
            engine == "ЯМЗ-536"
            and any(term in folded for term in ("стук", "жестк"))
            and any(term in folded for term in ("провер", "диагност", "что делать", "что проверить"))
        )

    def _visual_transcription(self) -> dict | None:
        manual = "Двигатели ЗМЗ-5234.10 со сцеплением. Руководство по ремонту, издание пятое (2025, 158 стр.)"
        if manual not in self._paths:
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT text FROM manual_pages WHERE manual=? AND engine=? AND pdf_page=17 LIMIT 1",
                (manual, "ЗМЗ-5234.10"),
            ).fetchone()
        # The sequence is manually transcribed from Fig. 9 and is returned only
        # if the source page's text layer independently identifies that figure.
        if row is None or "рис.9" not in _SPACE.sub("", row["text"]).casefold():
            return None
        return {
            "manual": manual,
            "pdf_page": 17,
            "quote": _ZMZ5234_FIG9_QUOTE,
            "engines": ["ЗМЗ-5234.10"],
            "source_type": "manual_visual_transcription",
            "operation": _ZMZ5234_FIG9_OPERATION,
        }
