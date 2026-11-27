from dataclasses import replace

import pytest

from mechanic import torque


QUESTION = "Какой момент затяжки крышек коренных подшипников?"


EXPECTED_BY_ENGINE = {
    "ЯМЗ-536": {
        "answer": ("135±15", "120±2°", "предварительный", "доворот"),
        "quote": ("135±15", "120±2°", "предварительный", "довернуть"),
    },
    "ЗМЗ-5234.10": {
        "answer": ("98…107,8", "гаек", "крышек коренных подшипников"),
        "quote": ("98…107,8", "гайки", "крышек коренных подшипников"),
    },
    "ЗМЗ-40904.10": {
        "answer": ("98…107,9", "болтов", "крышек коренных подшипников"),
        "quote": ("98…107,9", "болты", "крышек коренных подшипников"),
    },
    "ЗМЗ-40905.10": {
        "answer": ("98…107,9", "болтов", "крышек коренных подшипников"),
        "quote": ("98…107,9", "болты", "крышек коренных подшипников"),
    },
}


class FakePage:
    def __init__(self, text):
        self.text = text

    def get_text(self, _kind):
        return self.text


class FakePdf:
    def __init__(self, text, pages):
        self.pages = [FakePage(text) for _ in range(pages)]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def __len__(self):
        return len(self.pages)

    def __getitem__(self, index):
        return self.pages[index]


def install_fake_pdf(monkeypatch, tmp_path, source, text=None, pages=1):
    path = tmp_path / source.filename
    path.write_bytes(b"synthetic pdf placeholder")
    page_text = text if text is not None else " ".join(source.page_markers)
    monkeypatch.setattr(torque.pymupdf, "open", lambda _path: FakePdf(page_text, pages))
    return path


@pytest.mark.parametrize("engine,expected", EXPECTED_BY_ENGINE.items())
def test_bearing_cap_torque_is_engine_scoped_and_preserves_fastener_details(
    engine, expected, tmp_path, monkeypatch
):
    source = torque._SOURCES[engine]
    source = replace(source, pdf_page=1, page_count=1)
    monkeypatch.setattr(torque, "_SOURCES", {engine: source})
    install_fake_pdf(monkeypatch, tmp_path, source)

    result = torque.bearing_cap_answer(engine, QUESTION, tmp_path)

    assert result is not None
    assert set(result) == {"answer", "quote", "engines", "manual", "pdf_page", "source_type"}
    assert result["engines"] == list(source.engines)
    assert result["manual"] == source.manual
    assert result["pdf_page"] == 1
    for item in expected["answer"]:
        assert item.casefold() in result["answer"].casefold()
    for item in expected["quote"]:
        assert item.casefold() in result["quote"].casefold()


def test_both_uaz_variants_share_only_the_verified_manual_and_result(tmp_path, monkeypatch):
    source = torque._SOURCES["ЗМЗ-40904.10"]
    source = replace(source, pdf_page=1, page_count=1)
    monkeypatch.setattr(
        torque,
        "_SOURCES",
        {"ЗМЗ-40904.10": source, "ЗМЗ-40905.10": source},
    )
    install_fake_pdf(monkeypatch, tmp_path, source)

    for engine in ("ЗМЗ-40904.10", "ЗМЗ-40905.10"):
        result = torque.bearing_cap_answer(engine, QUESTION, tmp_path)
        assert result is not None
        assert result["engines"] == ["ЗМЗ-40904.10", "ЗМЗ-40905.10"]
        assert "98…107,9 Н·м" in result["answer"]


@pytest.mark.parametrize(
    "engine,question",
    [
        ("unknown", QUESTION),
        ("ЯМЗ-236М2", "Какой момент затяжки шатунных гаек?"),
        ("ЯМЗ-236М2", "Как проверить коренные подшипники?"),
        ("ЗМЗ-40904.10", "Какой момент затяжки крышек коренных подшипников ЗМЗ-40905.10?"),
    ],
)
def test_unknown_scope_or_non_torque_question_abstains(engine, question, tmp_path):
    assert torque.bearing_cap_answer(engine, question, tmp_path) is None


def test_bearing_cap_question_recognizes_pass_count_conflict_without_torque_terms():
    question = "За сколько приёмов затягивают болты крышек коренных подшипников?"

    assert torque.is_bearing_cap_torque_question(question)


def test_bearing_cap_question_does_not_capture_other_assembly_questions():
    assert not torque.is_bearing_cap_torque_question("Как установить вкладыши коренных подшипников?")


class PageMappedPdf(FakePdf):
    def __init__(self, pages, page_texts):
        self.pages = [FakePage(page_texts.get(index + 1, "")) for index in range(pages)]


def install_mapped_pdf(monkeypatch, tmp_path, source, page_texts, pages):
    path = tmp_path / source.filename
    path.write_bytes(b"synthetic pdf placeholder")
    monkeypatch.setattr(
        torque.pymupdf,
        "open",
        lambda _path: PageMappedPdf(pages, page_texts),
    )
    return path


def test_yamz236_bearing_reply_cites_procedure_cross_reference_and_appendix(tmp_path, monkeypatch):
    source = torque._SOURCES["ЯМЗ-236М2"]
    install_mapped_pdf(
        monkeypatch,
        tmp_path,
        source,
        {
            40: "2.8.17 При установке коленчатого вала и крышек коренных подшипников.",
            41: "В разделе Сборка двигателя; 421-461 Н*м (43-47 кгс*м); два приема; стяжных болтов 89-118 Н*м.",
            248: "5.2.9 Болты крышек коренных подшипников 421 до 461 Нм; не менее чем в три приема; вторая опора третья первая четвертая для шестицилиндровых двигателей; стяжные болты 90 до 120 Нм.",
            286: "Приложение B моменты затяжки основных резьбовых соединений; вертикальные 430-470; горизонтальные 100-120.",
        },
        pages=287,
    )

    evidence = torque.bearing_cap_evidence("ЯМЗ-236М2", QUESTION, tmp_path)

    assert [row["pdf_page"] for row in evidence] == [40, 41, 248, 286]
    assert evidence[0]["verified_conflict"] == "bearing_assembly"
    assert evidence[0]["source_conflict"] is True
    answer = evidence[0]["answer"]
    for phrase in ("2.8.17", "5.2.9", "421-461 Н·м", "не менее 3 приемов", "2-3-1-4", "42-46 на стр. 248", "43-47 на стр. 41", "430-470 Н·м", "100-120 Н·м"):
        assert phrase in answer
    assert "приема" in evidence[1]["quote"].casefold()
    assert evidence[2]["source_type"] == "manual_procedure"
    assert evidence[3]["source_type"] == "manual_table"


def test_yamz236_bearing_reply_fails_closed_if_cross_referenced_section_is_unverified(tmp_path, monkeypatch):
    source = torque._SOURCES["ЯМЗ-236М2"]
    install_mapped_pdf(
        monkeypatch,
        tmp_path,
        source,
        {
            41: "В разделе Сборка двигателя; 421-461 Н*м; два приема; стяжных болтов 89-118 Н*м.",
            248: "5.2.9 Болты крышек коренных подшипников; неверный диапазон 421-460 Нм.",
            286: "Приложение B; вертикальные 430-470; горизонтальные 100-120.",
        },
        pages=287,
    )

    assert torque.bearing_cap_evidence("ЯМЗ-236М2", QUESTION, tmp_path) == []


def test_missing_or_inconsistent_manual_page_abstains(tmp_path, monkeypatch):
    source = torque._SOURCES["ЗМЗ-5234.10"]
    source = replace(source, pdf_page=1, page_count=1)
    monkeypatch.setattr(torque, "_SOURCES", {"ЗМЗ-5234.10": source})
    assert torque.bearing_cap_answer("ЗМЗ-5234.10", QUESTION, tmp_path) is None

    install_fake_pdf(
        monkeypatch,
        tmp_path,
        source,
        text="гайки крепления крышек коренных подшипников 98…107,7 Н·м",
    )
    assert torque.bearing_cap_answer("ЗМЗ-5234.10", QUESTION, tmp_path) is None


def test_wrong_page_count_abstains(tmp_path, monkeypatch):
    source = torque._SOURCES["ЯМЗ-236М2"]
    source = replace(source, pdf_page=2, page_count=2)
    monkeypatch.setattr(torque, "_SOURCES", {"ЯМЗ-236М2": source})
    install_fake_pdf(monkeypatch, tmp_path, source, pages=1)

    assert torque.bearing_cap_answer("ЯМЗ-236М2", QUESTION, tmp_path) is None
