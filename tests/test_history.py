import pytest

from mechanic.history import build_history_answer


@pytest.fixture
def vehicle():
    return {
        "vehicle_id": "B418HK98",
        "sessions": [
            {"session_id": "S-0010", "checked_at": "2026-11-25T12:00:00+03:00",
             "status": "anomaly", "anomaly_type": "F01", "anomaly_title": "Клапанный механизм",
             "anomaly_score": 0.99, "confidence": 0.9, "signal_quality": "good"},
            {"session_id": "S-0009", "checked_at": "2026-11-17T16:20:00+03:00",
             "status": "anomaly", "anomaly_type": "F01", "anomaly_title": "Клапанный механизм",
             "anomaly_score": 0.9, "confidence": 0.85, "signal_quality": "good"},
            {"session_id": "S-0007", "checked_at": "2026-10-15T15:30:00+03:00",
             "status": "normal", "anomaly_type": None, "anomaly_title": None,
             "anomaly_score": 0.33, "confidence": 0.89, "signal_quality": "good"},
            {"session_id": "S-0008", "checked_at": "2026-10-30T09:30:00+03:00",
             "status": "anomaly", "anomaly_type": "F01", "anomaly_title": "Клапанный механизм",
             "anomaly_score": 0.67, "confidence": 0.82, "signal_quality": "good"},
        ],
    }


def test_history_stops_at_selected_measurement_and_reports_repeat_and_latest_comparison(vehicle):
    result = build_history_answer(vehicle, "S-0009", [])

    assert result["mode"] == "history"
    assert result["evidence"] == []
    assert "2026-10-15" in result["text"]
    assert "2026-10-30" in result["text"]
    assert "2026-11-17" in result["text"]
    assert "2026-11-25" not in result["text"]
    assert "Последнее сравнение" in result["text"]
    assert "S-0008" in result["text"] and "0,67" in result["text"]
    assert "S-0009" in result["text"] and "0,90" in result["text"]
    assert "F01" in result["text"] and "Клапанный механизм" in result["text"]
    assert "повтор" in result["text"].casefold()
    assert "S-0010" not in result["text"]


def test_history_includes_only_relevant_receipts_and_names_each_outcome(vehicle):
    receipts = [
        {"vehicle_id": "B418HK98", "session_id": "S-0008", "ticket_id": "TKT-0008", "state": "sent"},
        {"vehicle_id": "B418HK98", "session_id": "S-0009", "ticket_id": None, "state": "uncertain"},
        {"vehicle_id": "B418HK98", "session_id": "S-0007", "ticket_id": None, "state": "rejected"},
        {"vehicle_id": "B418HK98", "session_id": "S-0010", "ticket_id": "TKT-0010", "state": "sent"},
        {"vehicle_id": "OTHER", "session_id": "S-0009", "ticket_id": "TKT-OTHER", "state": "sent"},
    ]

    result = build_history_answer(vehicle, "S-0009", receipts)

    assert "TKT-0008" in result["text"]
    assert "неизвест" in result["text"].casefold()
    assert "отклон" in result["text"].casefold()
    assert "TKT-0010" not in result["text"]
    assert "TKT-OTHER" not in result["text"]


def test_repeated_anomalies_ignore_unusable_checks_and_single_occurrences(vehicle):
    vehicle["sessions"].extend([
        {"session_id": "S-0006", "checked_at": "2026-10-01T09:00:00+03:00",
         "status": "anomaly", "anomaly_type": "F01", "anomaly_title": "Клапанный механизм",
         "anomaly_score": 0.8, "confidence": 0.91, "signal_quality": "bad"},
        {"session_id": "S-0005", "checked_at": "2026-09-20T09:00:00+03:00",
         "status": "anomaly", "anomaly_type": "F02", "anomaly_title": "Масляная система",
         "anomaly_score": 0.8, "confidence": 0.4, "signal_quality": "good"},
        {"session_id": "S-0004", "checked_at": "2026-09-10T09:00:00+03:00",
         "status": "check_failed", "anomaly_type": "F01", "anomaly_title": "Клапанный механизм",
         "anomaly_score": None, "confidence": None, "signal_quality": "bad"},
    ])

    result = build_history_answer(vehicle, "S-0009", [])

    repeats = next(line for line in result["text"].splitlines() if line.startswith("Повторные отклонения"))
    assert "S-0006" not in repeats
    assert "F02" not in repeats
    assert "S-0005" not in repeats
    assert "S-0004" not in repeats
    assert "F01" in repeats and "S-0008" in repeats


@pytest.mark.parametrize("locale,expected", [
    ("ru", "Последнее сравнение"),
    ("uz", "So'nggi taqqoslash"),
    ("hi", "सबसे हाल की तुलना"),
])
def test_history_localizes_summary_but_keeps_vehicle_session_identifiers(vehicle, locale, expected):
    result = build_history_answer(vehicle, "S-0009", [], locale)

    assert result["mode"] == "history"
    assert result["evidence"] == []
    assert expected in result["text"]
    assert "S-0008" in result["text"] and "S-0009" in result["text"]


def test_history_rejects_session_not_belonging_to_vehicle(vehicle):
    with pytest.raises(ValueError) as error:
        build_history_answer(vehicle, "S-9999", [])
    assert "S-9999" not in str(error.value)


def test_history_rejects_unsupported_locale(vehicle):
    with pytest.raises(ValueError, match="locale"):
        build_history_answer(vehicle, "S-0009", [], "en")
