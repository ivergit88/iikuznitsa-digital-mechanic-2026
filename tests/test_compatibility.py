from mechanic.compatibility import incompatibility


def test_yamz236_chain_label_conflicts_with_geared_camshaft_drive():
    diagnostic = {
        "status": "anomaly",
        "anomaly_type": "F14",
        "anomaly_title": "Цепь ГРМ, гидронатяжитель",
        "description": "Равномерный шум в передней части двигателя",
    }

    reason = incompatibility("ЯМЗ-236М2", diagnostic)

    assert reason is not None
    assert "шестер" in reason.casefold()
    assert "стр. 12" in reason
    assert "245" in reason


def test_ambiguous_f14_without_explicit_chain_claim_is_not_blocked():
    diagnostic = {
        "status": "anomaly",
        "anomaly_type": "F14",
        "description": "Равномерный шум в передней части двигателя",
    }

    assert incompatibility("ЯМЗ-236М2", diagnostic) is None


def test_diesel_gasoline_or_carburetor_claim_is_flagged():
    diagnostic = {
        "status": "anomaly",
        "anomaly_type": "F13",
        "anomaly_title": "Подача бензина",
        "description": "Двигатель чихает в карбюратор при открытии дросселя",
    }

    reason = incompatibility("ЯМЗ-536", diagnostic)

    assert reason is not None
    assert "дизел" in reason.casefold()
    assert "бензин" in reason.casefold() or "карбюратор" in reason.casefold()


def test_spark_ignition_hardware_is_flagged_on_supported_diesel_engines():
    diagnostic = {
        "status": "anomaly",
        "anomaly_type": "F12",
        "anomaly_title": "Неисправность свечи зажигания",
        "description": "Проверить катушку зажигания",
    }

    reason = incompatibility("ЯМЗ-536", diagnostic)

    assert reason is not None
    assert "дизел" in reason.casefold()


def test_generic_misfire_and_f12_code_are_not_enough_to_flag_diesel():
    diagnostic = {
        "status": "anomaly",
        "anomaly_type": "F12",
        "anomaly_title": "Зажигание",
        "description": "Пропуски воспламенения в одном цилиндре, неровный холостой ход",
    }

    assert incompatibility("ЯМЗ-536", diagnostic) is None


def test_gasoline_engine_chain_diagnosis_is_not_flagged():
    diagnostic = {
        "status": "anomaly",
        "anomaly_type": "F14",
        "anomaly_title": "Цепь ГРМ, гидронатяжитель",
        "description": "Равномерный шум спереди; проверить удлинение цепей",
    }

    assert incompatibility("ЗМЗ-40905.10", diagnostic) is None


def test_non_anomaly_status_is_not_flagged():
    diagnostic = {
        "status": "normal",
        "anomaly_title": "Цепь ГРМ, гидронатяжитель",
    }

    assert incompatibility("ЯМЗ-236М2", diagnostic) is None
