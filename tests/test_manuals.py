import hashlib
from pathlib import Path

import pymupdf
import pytest

from mechanic import manuals as manuals_module
from mechanic.manuals import Manuals


YAMZ236_RE = "ЯМЗ_236_руководство по эксплуатации.pdf"
YAMZ236_RK = "ЯМЗ_236_руководство по РЕМОНТУ.pdf"
ZMZ409 = "zmz-40904-40905_rk_2025.pdf"
ZMZ5234 = "zmz-5234_rk_2025.pdf"
YAMZ536_RE = "yamz-536_re_2016.pdf"
YAMZ536_RK = "yamz-536_rk_2013.pdf"

_UNICODE_FONTS = (
    Path("C:/Windows/Fonts/arial.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
)


def make_pdf(path, pages, metadata=None):
    font = next((candidate for candidate in _UNICODE_FONTS if candidate.is_file()), None)
    if font is None:
        pytest.skip("A Unicode TrueType font is needed to generate the Russian PDF fixture.")
    document = pymupdf.open()
    for page_number in range(1, max(pages, default=1) + 1):
        page = document.new_page()
        if page_number in pages:
            page.insert_textbox(
                pymupdf.Rect(50, 40, 540, 800), pages[page_number],
                fontname="Fixture", fontfile=str(font), fontsize=10,
            )
    if metadata:
        document.set_metadata(metadata)
    document.save(path)
    document.close()


@pytest.fixture
def manual_sources(tmp_path):
    make_pdf(tmp_path / YAMZ236_RE, {
        19: "Давление масла на прогретом двигателе должно быть 400-700 кПа "
            "при 2100 об/мин и не менее 100 кПа при минимальной частоте холостого хода.",
        53: "Двигатель стучит. Ранний впрыск топлива в цилиндры. "
            "Отрегулировать угол опережения впрыскивания топлива. "
            "Пониженное давление масла в системе смазки. Неисправен манометр - заменить исправным.",
    })
    make_pdf(tmp_path / YAMZ236_RK, {
        10: "ТЕСТОВЫЙ НЕВЕРИФИЦИРОВАННЫЙ ФРАГМЕНТ: момент затяжки крышек коренных подшипников 999 Нм.",
        255: "5.12 Установка топливного насоса высокого давления и "
             "регулирование угла опережения впрыска топлива.",
        256: "Рисунок 5.4 - Установка топливного насоса высокого давления.",
        257: "Проворачивая коленчатый вал двигателя по ходу часовой стрелки,\n"
             "если смотреть со стороны привода вентилятора, совместить метку (риску)\n"
             "на шкиве коленчатого вала с меткой указателя на крышке шестерен\n"
             "распределения, соответствующей установочному углу опережения впрыска\n"
             "топлива для данной модели двигателя или совместить метки на картере\n"
             "маховика.",
        276: "6.5.4 Проверить угол опережения впрыска топлива и клапанные зазоры.",
    })
    make_pdf(tmp_path / ZMZ5234, {
        17: "Рис.9. Порядок затяжки гаек впускной трубы",
        54: "Зазор между электродами свечи не соответствует норме. "
            "Проверить зазор круглым щупом и при необходимости отрегулировать.",
        65: "Зазор между электродами свечи - 0,85…1,0 мм. "
            "Зазор измеряется круглым щупом. Свеча с поврежденным изолятором подлежит замене.",
    })
    make_pdf(tmp_path / ZMZ409, {
        1: "ЗМЗ-40905.10: Проверить давление масла.",
        103: "2.1 Перебои или отказ в работе одного из цилиндров двигателя: "
             "нарушение контактов в системе зажигания устранить; нагар на свече заменить; "
             "неисправную свечу заменить; проверить катушку зажигания и разъем форсунки.",
    })
    (tmp_path / "manual-ocr.jsonl").write_text("", encoding="utf-8")
    return tmp_path


def test_search_returns_exact_source_and_physical_pdf_page(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", "ранний впрыск", limit=5)

    assert hits
    assert hits[0]["manual"] == "236-3902150-Б РЭ (2010, 172 стр.)"
    assert hits[0]["pdf_page"] == 53
    assert "Ранний впрыск топлива в цилиндры" in hits[0]["quote"]
    assert hits[0]["engines"] == ["ЯМЗ-236М2"]
    assert manuals.path_for(hits[0]["manual"]) == manual_sources / YAMZ236_RE


def test_search_is_scoped_to_exact_engine_and_abstains_on_no_match(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    assert manuals.search("ЯМЗ-536", "ранний впрыск") == []
    assert manuals.search("ЯМЗ-236М2", "unrelated absent phrase") == []
    assert manuals.search("unknown engine", "масло") == []
    assert manuals.search("ЯМЗ-236М2", "впрыск", limit=0) == []


def test_yamz236_valve_timing_returns_both_verified_manual_wordings(manual_sources, tmp_path, monkeypatch):
    from mechanic import inspections

    re_path = manual_sources / YAMZ236_RE
    rk_path = manual_sources / YAMZ236_RK
    make_pdf(re_path, {
        31: "Регулировка клапанного механизма. Тепловой зазор в клапанном механизме. Тепловые зазоры регулировать на холодном двигателе "
            "или менее чем через 15 минут после его остановки.",
        172: "Конец руководства",
    })
    make_pdf(rk_path, {
        269: "6.4.1 Проверить и подрегулировать тепловые зазоры клапанного механизма, "
             "но не ранее, чем через 15 мин после остановки двигателя.",
        276: "6.5.4 Проверить угол опережения впрыска топлива и зазоры в клапанном механизме. "
             "Проверку регулировки зазоров производить на холодном двигателе или не ранее, "
             "чем через 15 минут после его остановки.",
        287: "Конец руководства по ремонту",
    })
    from mechanic import valve_conflict
    monkeypatch.setitem(valve_conflict._HASHES, YAMZ236_RE, hashlib.sha256(re_path.read_bytes()).hexdigest())
    monkeypatch.setitem(valve_conflict._HASHES, YAMZ236_RK, hashlib.sha256(rk_path.read_bytes()).hexdigest())
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", "Можно регулировать клапанные зазоры спустя 15 минут после остановки?")

    assert [(row["manual"], row["pdf_page"]) for row in hits] == [
        ("236-3902150-Б РЭ (2010, 172 стр.)", 31),
        ("236.01.01 РК (2014, 287 стр.)", 269),
        ("236.01.01 РК (2014, 287 стр.)", 276),
    ]
    assert "менее чем через 15 минут" in hits[0]["quote"]
    assert "не ранее" in hits[1]["quote"] and "15 мин" in hits[1]["quote"]
    assert "не ранее" in hits[2]["quote"] and "15 минут" in hits[2]["quote"]
    assert all(row.get("source_conflict") for row in hits)
    assert "только на холодном двигателе" in hits[0]["operation"].casefold()
    assert "15 минут само по себе недостаточно" in hits[0]["operation"]
    assert "противоречат" in hits[0]["conflict_note"]


def test_yamz236_valve_conflict_fails_closed_for_unverified_manuals(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", "Как проверить регулировку теплового зазора клапанов?")

    assert hits == []


@pytest.mark.parametrize("query", [
    "Как проверить зазор между поршнем и цилиндром?",
    "Как проверить редукционный клапан масляного насоса?",
    "Какое давление открытия клапана?",
    "Какой размер зазора клапанов ЯМЗ-236М2?",
])
def test_yamz236_valve_conflict_does_not_capture_other_components(manual_sources, tmp_path, query):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", query)

    assert all(row.get("source_conflict") is not True for row in hits)


def test_unrecognized_engine_conflict_claim_abstains_without_citing_a_winner():
    from mechanic.dialogue import unresolved_source_conflict

    reply = unresolved_source_conflict("В руководствах ЯМЗ-536 противоречие по клапанным зазорам, какое соблюдать?")

    assert reply["evidence"] == []
    assert reply["mode"] == "unresolved_conflict"
    assert "уточните точную модификацию" in reply["text"].casefold()
    assert "специалист" in reply["text"].casefold()


@pytest.mark.parametrize("query", [
    "В гараже при стуке двигателя ищу причину раннего впрыска топлива",
    "Где проверить подачу топлива при раннем впрыскивании двигателя?",
])
def test_search_handles_russian_inflections_in_garage_paraphrase(manual_sources, tmp_path, query):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", query)

    assert hits
    assert hits[0]["manual"] == "236-3902150-Б РЭ (2010, 172 стр.)"
    assert hits[0]["pdf_page"] == 53
    assert "ранний впрыск топлива" in hits[0]["quote"].casefold()
    assert "operation" not in hits[0]
    assert manuals.search("ЯМЗ-236М2", "В гараже слышал совсем другой звук") == []


def test_bearing_cap_torque_requires_dedicated_verified_page_and_never_falls_back(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    # The synthetic text index deliberately contains a numeric decoy, but the
    # dedicated verifier rejects this short/non-original manual by page count.
    assert manuals.search("ЯМЗ-236М2", "Какой момент затяжки крышек коренных подшипников?") == []
    assert manuals.search("ЯМЗ-236М2", "Какой момент затяжки крышек коренных подшипников?", limit=0) == []


def test_bearing_cap_answer_is_returned_from_dedicated_handler(manual_sources, tmp_path, monkeypatch):
    from mechanic import torque

    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")
    expected = {
        "manual": "236.01.01 РК (2014, 287 стр.)", "pdf_page": 286,
        "engines": ["ЯМЗ-236М2"], "quote": "проверенная таблица",
        "answer": "проверенное значение", "source_type": "manual_table",
    }
    monkeypatch.setattr(torque, "bearing_cap_evidence", lambda engine, question, materials: [expected])

    result = manuals.search("ЯМЗ-236М2", "Какой момент затяжки крышек коренных подшипников?")

    assert result == [expected]


def test_yamz236_bearing_conflict_returns_all_physical_pages_in_search(manual_sources, tmp_path):
    make_pdf(manual_sources / YAMZ236_RK, {
        40: "2.8.17 При установке коленчатого вала и крышек коренных подшипников.",
        41: "В соответствии с моментом, указанным в разделе Сборка двигателя: болты крепления крышек 421-461 Н*м (43-47 кгс*м), в два приема; стяжных болтов 89-118 Н*м.",
        248: "5.2.9 Болты крепления крышек коренных подшипников 421 до 461 Нм; не менее чем в три приема; вторая опора, третья, первая и четвертая опоры для шестицилиндровых двигателей; стяжные болты 90 до 120 Нм.",
        286: "Приложение B. Болты крепления крышек коренных подшипников: вертикальные 430-470 Н·м (43-47); горизонтальные 100-120 Н·м (10-12).",
        287: "Конец руководства.",
    })
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search(
        "ЯМЗ-236М2",
        "Болты крышек коренных подшипников: стр. 41 и 248 расходятся. Сколько приёмов?",
    )

    assert [row["pdf_page"] for row in hits] == [40, 41, 248, 286]
    assert hits[0]["verified_conflict"] == "bearing_assembly"
    assert hits[0]["source_conflict"] is True
    assert "используйте" in hits[0]["answer"].casefold()
    assert "421-461 Н·м" in hits[0]["answer"]
    assert "2-3-1-4" in hits[0]["answer"]
    assert manuals.search(
        "ЯМЗ-236М2",
        "Болты крышек коренных подшипников: стр. 41 и 248 расходятся. Сколько приёмов?",
        limit=3,
    ) == []


def test_yamz236_oil_pressure_conflict_returns_each_context_and_page(manual_sources, tmp_path):
    make_pdf(manual_sources / YAMZ236_RK, {
        12: "Показатели. Модели двигателей ЯМЗ-236М2 ЯМЗ-238М2. Давление в масляной системе, кПа при номинальных оборотах: 400-730; при минимальных оборотах холостого хода не менее 100 (1,0).",
        287: "Конец руководства.",
        # The source PDF's extracted text contains a superscript footnote 2
        # between "частоте" and "вращения".
        267: "6.3.6 Давление масла в магистрали при температуре масла 80-100°C должно быть 400-700 кПа при номинальной частоте 2 вращения и не менее 100 кПа при минимальной частоте холостого хода. В начале холодной обкатки температура масла не ниже 60°C.",
    })
    make_pdf(manual_sources / YAMZ236_RE, {
        19: "Давление масла на прогретом двигателе должно быть 400-700 кПа при 2100 об/мин и не менее 100 кПа при минимальной частоте вращения холостого хода. После длительной эксплуатации допускается не ниже 300 кПа на номинальной частоте и не ниже 50 кПа на минимальной частоте.",
        172: "Конец руководства.",
    })
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search(
        "ЯМЗ-236М2",
        "Сравни нормы давления масла 400-730 и 400-700 кПа для ЯМЗ-236М2.",
    )

    assert [(row["manual"], row["pdf_page"]) for row in hits] == [
        ("236.01.01 РК (2014, 287 стр.)", 12),
        ("236-3902150-Б РЭ (2010, 172 стр.)", 19),
        ("236.01.01 РК (2014, 287 стр.)", 267),
    ]
    assert hits[0]["verified_conflict"] == "oil_pressure"
    assert hits[0]["source_conflict"] is True
    answer = hits[0]["answer"]
    for phrase in ("400-730", "400-700", "2100 об/мин", "80-100 °C", "300 кПа", "50 кПа", "температуру масла на этой странице не уточняет"):
        assert phrase in answer
    assert manuals.search(
        "ЯМЗ-236М2",
        "Сравни нормы давления масла 400-730 и 400-700 кПа для ЯМЗ-236М2.",
        limit=2,
    ) == []


@pytest.mark.parametrize("query", [
    "Какое давление масла в норме?",
    "Сравни давление масла ЯМЗ-236М2 по страницам 12 и 19.",
])
def test_yamz236_oil_pressure_recognizer_accepts_norm_and_comparison_queries(query):
    assert manuals_module.is_yamz236_oil_pressure_question(query)


@pytest.mark.parametrize("query", [
    "Низкое давление масла, как проверить манометр?",
    "Сравни давление масла ЯМЗ-238М2.",
    "Какое давление открытия редукционного клапана масляного насоса?",
])
def test_yamz236_oil_pressure_recognizer_rejects_troubleshooting_variants_and_valves(query):
    assert not manuals_module.is_yamz236_oil_pressure_question(query)


def test_diagnostic_evidence_has_curated_f08_pages_and_operations(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")
    diagnostic = {
        "status": "anomaly", "anomaly_type": "F08",
        "description": "Жёсткая работа с резким стуком в цилиндрах, дымный выхлоп",
    }

    evidence = manuals.diagnostic_evidence("ЯМЗ-236М2", diagnostic)

    assert [(row["manual"], row["pdf_page"]) for row in evidence] == [
        ("236-3902150-Б РЭ (2010, 172 стр.)", 53),
        ("236.01.01 РК (2014, 287 стр.)", 255),
        ("236.01.01 РК (2014, 287 стр.)", 256),
        ("236.01.01 РК (2014, 287 стр.)", 257),
        ("236.01.01 РК (2014, 287 стр.)", 276),
    ]
    assert "Ранний впрыск топлива в цилиндры" in evidence[0]["quote"]
    assert "operation" not in evidence[0]
    assert "operation" not in evidence[1]
    assert "operation" not in evidence[2]
    assert "operation" not in evidence[3]
    assert evidence[4]["operation"]
    assert "answer" in evidence[3]
    assert evidence[2]["source_type"] == "manual_visual_transcription"
    assert all(row["engines"] == ["ЯМЗ-236М2"] for row in evidence)


def test_s1_adds_visual_nominal_angle_from_fingerprinted_manual_page8(manual_sources, tmp_path, monkeypatch):
    manual_pdf = manual_sources / YAMZ236_RE
    make_pdf(manual_pdf, {
        8: "Модели двигателей Показатели ЯМЗ-236М2 ЯМЗ-238М2 ЯМЗ-238АМ2 ЯМЗ-238ВМ "
           "ЯМЗ-238ГМ2 ЯМЗ-238КМ2 Установочный угол опереже-\nния впрыска, градусы. "
           "15 15 15 15 15 10 Муфта опережения впрыска",
        53: "Двигатель стучит. Ранний впрыск топлива в цилиндры.",
        172: "Конец руководства.",
    }, metadata={"title": "Двигатели ЯМЗ-236М2,ЯМЗ-238М2, руководство по эксплуатации 236-3902150-Б РЭ"})
    fingerprint = hashlib.sha256(manual_pdf.read_bytes()).hexdigest()
    monkeypatch.setattr(manuals_module, "_YAMZ236_RE_SHA256", fingerprint)
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")
    diagnostic = {
        "status": "anomaly", "anomaly_type": "F08",
        "description": "Жёсткая работа с резким стуком в цилиндрах, дымный выхлоп",
    }

    evidence = manuals.diagnostic_evidence("ЯМЗ-236М2", diagnostic)
    nominal = manuals.search("ЯМЗ-236М2", "Сколько градусов установочный угол опережения впрыска?")
    tolerance = manuals.search("ЯМЗ-236М2", "Какое допустимое отклонение установочного угла опережения впрыска?")

    row = next(item for item in evidence if item["pdf_page"] == 8)
    assert row["manual"] == "236-3902150-Б РЭ (2010, 172 стр.)"
    assert row["source_type"] == "manual_visual_table"
    assert row["source_fingerprint"] == fingerprint
    assert "15°" in row["specification"]
    assert row["specification_data"] == {
        "parameter": "Установочный угол опережения впрыска",
        "unit": "градусы", "value": 15, "qualifier": "номинальный", "engine": "ЯМЗ-236М2",
    }
    assert [(item["pdf_page"], item["specification_data"]["value"]) for item in nominal] == [(8, 15)]
    assert tolerance[0]["pdf_page"] == 8
    assert "номинальный установочный угол 15°" in tolerance[0]["answer"]
    assert "Допустимое отклонение" in tolerance[0]["answer"]
    assert "не указано" in tolerance[0]["answer"]


def test_nominal_angle_query_fails_closed_for_unfingerprinted_manual(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", "Какое значение установочного угла опережения впрыска?")
    assert all("specification" not in row for row in hits)


@pytest.mark.parametrize("engine,diagnostic", [
    ("ЯМЗ-536", {"status": "anomaly", "anomaly_type": "F08"}),
    ("ЯМЗ-236М2", {"status": "normal", "anomaly_type": None}),
    ("ЯМЗ-236М2", {"status": "anomaly", "anomaly_type": "F03"}),
    ("ЗМЗ-40905.10", {"status": "anomaly", "anomaly_type": "F08"}),
    ("ЯМЗ-236М2", {"status": "anomaly", "anomaly_type": "F12"}),
])
def test_curated_f08_evidence_does_not_escape_its_case(manual_sources, tmp_path, engine, diagnostic):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    assert manuals.diagnostic_evidence(engine, diagnostic) == []


def test_yamz236_f08_requires_the_knock_symptom_from_s1(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    assert manuals.diagnostic_evidence("ЯМЗ-236М2", {
        "status": "anomaly", "anomaly_type": "F08", "description": "Двигатель дымит, мощности мало",
    }) == []
    assert manuals.diagnostic_evidence("ЯМЗ-236М2", {
        "status": "anomaly", "anomaly_type": "F08", "description": "Неравномерная подача топлива",
    }) == []


def test_yamz236_f02_low_pressure_cites_operating_limits_and_gauge_check(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    evidence = manuals.diagnostic_evidence("ЯМЗ-236М2", {
        "status": "anomaly", "anomaly_type": "F02",
        "description": "Глухой стук в нижней части блока, низкое давление масла",
    })

    assert [(row["pdf_page"]) for row in evidence] == [19, 53]
    assert "400" in evidence[0]["quote"] and "700 кПа" in evidence[0]["quote"]
    assert "Давление масла на прогретом двигателе" in evidence[0]["quote"]
    assert "манометр" in evidence[1]["operation"]


def test_yamz536_f02_uses_its_own_pressure_measurement_procedure(manual_sources, tmp_path):
    make_pdf(manual_sources / YAMZ536_RE, {
        218: "14 Давление масла ниже допустимого. Неисправен датчик или указатель давления. "
             "Проверить давление масла эталонным манометром или диагностическим прибором; "
             "при необходимости заменить датчик или указатель давления.",
    })
    make_pdf(manual_sources / YAMZ536_RK, {1: "Руководство по ремонту ЯМЗ-536."})
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    evidence = manuals.diagnostic_evidence("ЯМЗ-536", {
        "status": "anomaly", "anomaly_type": "F02",
        "description": "Низкий гул, сигнал датчика давления масла ниже нормы",
    })

    assert len(evidence) == 1
    assert evidence[0]["pdf_page"] == 218
    assert "эталонным манометром" in evidence[0]["operation"]


def test_search_indexes_each_engine_of_shared_manual(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЗМЗ-40905.10", "давление масла")

    assert hits
    assert hits[0]["manual"] == (
        "Руководство по эксплуатации, техническому обслуживанию и ремонту "
        "(2025, 238 стр.)"
    )
    assert hits[0]["engines"] == ["ЗМЗ-40904.10", "ЗМЗ-40905.10"]
    assert manuals.search("ЗМЗ-5234.10", "давление масла") == []


def test_visual_order_query_is_labeled_and_cites_figure_page(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЗМЗ-5234.10", "порядок затяжки гаек впускной трубы")

    assert hits[0]["pdf_page"] == 17
    assert hits[0]["source_type"] == "manual_visual_transcription"
    assert "11, 8, 1, 3, 6, 9" in hits[0]["quote"]
    assert "10, 5, 4, 2, 7, 12" in hits[0]["quote"]
    assert "1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12" in hits[0]["quote"]
    assert hits[0]["operation"]


def test_inflected_russian_order_question_prioritizes_figure_page(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЗМЗ-5234.10", "В каком порядке затягивать гайки впускной трубы?")

    assert hits[0]["pdf_page"] == 17
    assert hits[0]["source_type"] == "manual_visual_transcription"


def test_unrelated_question_does_not_receive_curated_angle_answer(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", "Что означает угол опережения впрыска топлива?")

    assert hits
    assert all("answer" not in row for row in hits)


def test_yamz_angle_question_prioritizes_verified_p257_answer(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", "Как проверить угол опережения впрыска топлива?")

    assert hits[0]["manual"] == "236.01.01 РК (2014, 287 стр.)"
    assert hits[0]["pdf_page"] == 257
    assert "по часовой стрелке" in hits[0]["answer"]
    assert "со стороны привода вентилятора" in hits[0]["answer"]
    assert "метки" in hits[0]["answer"]
    assert "32-40" not in hits[0]["answer"]


@pytest.mark.parametrize("query", [
    "Как проверить допустимую погрешность угла опережения впрыска в градусах?",
    "Какой момент затяжки болтов при установке угла опережения впрыска?",
    "Какое значение угла опережения впрыска указано в градусах?",
])
def test_yamz_angle_procedure_answer_does_not_claim_numeric_or_torque(query, manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")

    hits = manuals.search("ЯМЗ-236М2", query)

    assert all("answer" not in row for row in hits)


def test_zmz5234_f12_evidence_is_engine_scoped_and_uses_verified_gap(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")
    diagnostic = {"status": "anomaly", "anomaly_type": "F12"}

    evidence = manuals.diagnostic_evidence("ЗМЗ-5234.10", diagnostic)
    hits = manuals.search("ЗМЗ-5234.10", "Как проверить свечи при пропусках в цилиндре?")

    assert [(row["pdf_page"]) for row in evidence] == [54, 65]
    assert evidence[1]["operation"]
    assert "0,85-1,0 мм" in evidence[1]["answer"]
    assert hits[0]["pdf_page"] == 65
    assert "0,85-1,0 мм" in hits[0]["answer"]
    assert manuals.diagnostic_evidence("ЯМЗ-236М2", diagnostic) == []
    assert manuals.search("ЯМЗ-236М2", "как проверить свечи при пропусках") == []


def test_uaz_zmz40905_f12_uses_actual_single_cylinder_inspection(manual_sources, tmp_path):
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")
    diagnostic = {"status": "anomaly", "anomaly_type": "F12"}

    evidence = manuals.diagnostic_evidence("ЗМЗ-40905.10", diagnostic)
    hits = manuals.search("ЗМЗ-40905.10", "Как проверить пропуски в одном цилиндре?")

    assert len(evidence) == 1 and evidence[0]["pdf_page"] == 103
    assert "operation" in evidence[0]
    assert hits[0]["pdf_page"] == 103 and hits[0]["answer"]
    assert [row["pdf_page"] for row in manuals.diagnostic_evidence("ЗМЗ-5234.10", diagnostic)] == [54, 65]


def test_yamz536_f08_hard_knock_gets_conditional_ecu_diagnostic(manual_sources, tmp_path):
    make_pdf(manual_sources / YAMZ536_RE, {
        198: "3.8 Открыт аварийный клапан в рампе. Затрудненный слив топлива в бак "
             "ухудшает регулирование топливоподачи и может привести к жесткой работе двигателя.",
        199: "3.8 Сработал защитный алгоритм: открылся аварийный клапан в рампе. "
             "Подключить диагностический прибор и проверить наличие ошибок в ЭСУ. "
             "Проверить показания счетчика открытия аварийного клапана.",
    })
    make_pdf(manual_sources / YAMZ536_RK, {1: "Руководство по ремонту ЯМЗ-536."})
    manuals = Manuals(manual_sources, tmp_path / "manuals.sqlite3")
    diagnostic = {
        "status": "anomaly", "anomaly_type": "F08",
        "description": "Неравномерная работа с жестким стуком в одном цилиндре",
    }

    evidence = manuals.diagnostic_evidence("ЯМЗ-536", diagnostic)
    hits = manuals.search("ЯМЗ-536", "Стук в цилиндре. Что проверить?")

    assert [row["pdf_page"] for row in evidence] == [198, 199]
    assert "operation" not in evidence[0]
    assert "Только если подтверждено" in evidence[1]["operation"]
    assert [row["pdf_page"] for row in hits[:2]] == [198, 199]
    assert manuals.diagnostic_evidence("ЯМЗ-536", {**diagnostic, "description": "Низкая мощность"}) == []
    assert manuals.diagnostic_evidence("ЗМЗ-40905.10", diagnostic) == []
