"""Verified first inspections for symptoms present in the supplied garage."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

import pymupdf


_HASHES = json.loads((Path(__file__).resolve().parents[1] / "tools/materials.json").read_text(encoding="utf-8"))
_RE236 = "ЯМЗ_236_руководство по эксплуатации.pdf"
_RE536 = "yamz-536_re_2016.pdf"
_RK5234 = "zmz-5234_rk_2025.pdf"
_RK409 = "zmz-40904-40905_rk_2025.pdf"

# Each rule links the reported symptom to an inspection, without inferring that
# a part has failed. Markers are checked against the physical page at runtime.
_CHECKS = {
    ("ЯМЗ-236М2","F04"): (_RE236,28,"свист|ремн","контролировать их натяжение",
        "Проверить натяжение ремней привода агрегатов."),
    ("ЯМЗ-236М2","F03"): (_RE236,54,"температур|вентилятор","слабое натяжение или обрыв ремня водяного насоса",
        "Проверить ремень водяного насоса на обрыв и слабое натяжение."),
    ("ЯМЗ-236М2","F05"): (_RE236,57,"генератор|разряд","чрезмерное натяжение ремней",
        "Проверить натяжение ремней привода генератора и контакты цепи возбуждения."),
    ("ЯМЗ-536","F01"): (_RE536,173,"стук|цокот|клапан","появляется стук клапанов",
        "Проверить тепловые зазоры на холодном двигателе или не ранее чем через час после остановки."),
    ("ЯМЗ-536","F03"): (_RE536,220,"вентилятор","проверить состояние муфты вентилятора",
        "При росте температуры и отказе включения вентилятора проверить состояние его муфты."),
    ("ЯМЗ-536","F04"): (_RE536,215,"свист|ремн","слышен свист ремней привода вентилятора или генератора",
        "Осмотреть ремни привода вентилятора и генератора, проверить положение на шкивах и наличие перекоса."),
    ("ЯМЗ-536","F05"): (_RE536,215,"генератор","снять ремень привода агрегата",
        "Проверить исправность и правильность установки генератора по п. 11.5 таблицы 3."),
    ("ЯМЗ-536","F10"): (_RE536,236,"компрессор","проверить наличие нагара",
        "При шуме компрессора пневмотормозов проверить наличие нагара согласно п. 41.2 таблицы 3."),
    ("ЗМЗ-5234.10","F01"): (_RK5234,20,"клапан|цокот","проверять зазоры надо на холодном двигателе",
        "На холодном двигателе проверить зазоры клапанов в порядке, приведенном в руководстве."),
    ("ЗМЗ-5234.10","F03"): (_RK5234,54,"температур|перегрев","двигатель перегревается",
        "Проверить уровень охлаждающей жидкости и осмотреть соединения шлангов на течь."),
    ("ЗМЗ-5234.10","F04"): (_RK5234,54,"свист|ремн","пробуксовка ремня вентилятора",
        "Проверить натяжение ремня вентилятора при подозрении на пробуксовку."),
    ("ЗМЗ-5234.10","F13"): (_RK5234,54,"карбюратор","проверить состояние клапанов ускорительного насоса",
        "При хлопках в карбюраторе и плохой приемистости проверить состояние клапанов ускорительного насоса."),
    ("ЗМЗ-40904.10","F02"): (_RK409,105,"масл|давлен","долить масло до рекомендуемого уровня по указателю",
        "Проверить уровень масла в картере по указателю перед дальнейшей дефектовкой."),
    ("ЗМЗ-40904.10","F13"): (_RK409,102,"электробензонасос|бензонасос","не работает электробензонасос",
        "При отсутствии звука электробензонасоса проверить предохранитель и разъемы насоса и реле."),
    ("ЗМЗ-40905.10","F04"): (_RK409,98,"свист|ремн","состояние ремней проверять визуально",
        "Визуально проверить ремни привода агрегатов на трещины, расслоение и обнажение корда."),
    ("ЗМЗ-40905.10","F03"): (_RK409,98,"ремн","состояние ремней проверять визуально",
        "При свисте ремня визуально проверить его состояние. Причину роста температуры установить отдельно."),
    ("ЗМЗ-40905.10","F01"): (_RK409,91,"стук.*верхней части.*не пропадает после прогрева",
        "необходимо проверить подачу масла к гидротолкателям и гидронатяжителям",
        "Если после прогрева до 80-90 °C стук не исчезает в течение 30 минут, проверить подачу масла к гидротолкателям и гидронатяжителям."),
    ("ЗМЗ-40905.10","F14"): (_RK409,107,"равномерный шум","проверить увеличение длины цепей",
        "При равномерном шуме спереди проверить удлинение цепей привода распределительных валов."),
}


@lru_cache(maxsize=48)
def _verified_page(path, page, size, modified):
    with path.open("rb") as source:
        if hashlib.file_digest(source,"sha256").hexdigest() != _HASHES.get(path.name):
            return ""
    with pymupdf.open(path) as pdf:
        return " ".join(pdf[page - 1].get_text().split())


def inspection_evidence(engine, diagnostic, paths):
    if (engine == "ЯМЗ-236М2" and diagnostic.get("anomaly_type") == "F01"
            and diagnostic.get("status") == "anomaly" and diagnostic.get("signal_quality") != "bad"
            and re.search(r"цокот|клапан|стук", diagnostic.get("description", ""), flags=re.I)):
        from .valve_conflict import verified_yamz236_conflict
        # F01 is deliberately conflict-scoped: if either original is not
        # verified, do not fall through to the older single-page instruction.
        return verified_yamz236_conflict(paths)
    entry = _CHECKS.get((engine, diagnostic.get("anomaly_type")))
    if not entry or diagnostic.get("status") != "anomaly" or diagnostic.get("signal_quality") == "bad":
        return []
    filename, page, symptom, marker, work = entry
    if not re.search(symptom, diagnostic.get("description", ""), flags=re.I):
        return []
    for manual, path in paths.items():
        if path.name == filename and path.is_file():
            stat = path.stat()
            text = _verified_page(path, page, stat.st_size, stat.st_mtime_ns)
            start = text.casefold().find(marker)
            if start >= 0:
                return [{"manual":manual,"pdf_page":page,"engines":[engine],"operation":work,
                         "quote":text[max(0,start-35):start+len(marker)+115],
                         "source_type":"pdf_text"}]
    return []
