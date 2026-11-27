"""Conservative checks for claims incompatible with supplied engine data."""
from __future__ import annotations

import re


# These are the diesel engine models identified as diesel in the issued fleet
# data. Keep this list explicit: the checker must not infer fuel type from an
# F-code or guess for an engine it does not know.
_DIESEL_ENGINES = frozenset({"ЯМЗ-236М2", "ЯМЗ-536"})
# The supplied fleet materials identify these ZMZ variants as petrol. Keep the
# set limited to models in those materials; unknown engines are not guessed.
_PETROL_ENGINES = frozenset({"ЗМЗ-5234.10", "ЗМЗ-40904.10", "ЗМЗ-40905.10"})
FLEET_ENGINES = _DIESEL_ENGINES | _PETROL_ENGINES

# F08 is the only ML class explicitly described by the supplied data as diesel
# fuel delivery. Other codes need a concrete diesel-specific claim in the
# returned title or description before they can be treated as a conflict.
_DIESEL_FAULT_CODES = frozenset({"F08"})
_DIESEL_CLAIM = re.compile(
    r"(?:дизел\w*.{0,35}(?:топлив\w*|впрыск\w*|подач\w*|аппаратур\w*|систем\w*|тнвд)"
    r"|(?:топлив\w*|впрыск\w*|подач\w*|аппаратур\w*|систем\w*|тнвд).{0,35}дизел\w*"
    r"|\bdiesel\w*.{0,35}(?:fuel|injection|supply|system|pump)"
    r"|\b(?:fuel|injection|supply|system|pump).{0,35}diesel\w*"
    r"|\bdizel\w*.{0,35}(?:yoqilg|purkash|tizim|ta['’]?minot)"
    r"|\b(?:yoqilg|purkash|tizim|ta['’]?minot).{0,35}dizel\w*"
    r"|डीज़ल.{0,20}(?:ईंधन|इंजेक्शन|पंप|प्रणाली)|(?:ईंधन|इंजेक्शन|पंप|प्रणाली).{0,20}डीज़ल)",
    re.IGNORECASE,
)

_SPARK_IGNITION_HARDWARE = re.compile(
    r"(?:свеч\w*\s+зажигания|катушк\w*\s+зажигания|"
    r"искр\w*\s+зажигания|spark\s+plugs?|ignition\s+coils?)",
    re.IGNORECASE,
)


def incompatibility(engine: str, diagnostic: dict) -> str | None:
    """Return a Russian warning for an explicit engine/symptom mismatch.

    A warning applies only to engine models identified in the supplied fleet
    data. F08 is the known diesel-specific class; all other fuel conflicts need
    an explicit diesel claim in the diagnostic title or description.
    """
    if not isinstance(engine, str) or not isinstance(diagnostic, dict):
        return None
    if diagnostic.get("status") != "anomaly":
        return None

    title = diagnostic.get("anomaly_title")
    description = diagnostic.get("description")
    if not isinstance(title, str):
        title = ""
    if not isinstance(description, str):
        description = ""
    text = f"{title} {description}".casefold()

    if engine == "ЯМЗ-236М2":
        # The repair-manual characteristics table identifies the camshaft's
        # gear drive (physical page 12); assembly instructions also describe
        # alignment marks on gears (page 245). Do not infer this mismatch from
        # F14 alone or from generic front-engine noise.
        chain_claim = "цеп" in text and (
            "грм" in text or "гидронатяжител" in text
        )
        if chain_claim:
            return (
                "Для ЯМЗ-236М2 руководство описывает привод распределительного "
                "вала через шестерни (физ. стр. 12, 245). Указание на цепь ГРМ или "
                "гидронатяжитель не подтверждено для этого двигателя. Проверьте "
                "идентификатор машины и класс диагностики до назначения работ."
            )

    if engine in _DIESEL_ENGINES:
        gasoline_claim = any(
            marker in text
            for marker in ("бензин", "бензонасос", "карбюратор")
        )
        spark_hardware_claim = bool(_SPARK_IGNITION_HARDWARE.search(text))
        if gasoline_claim or spark_hardware_claim:
            return (
                f"{engine} указан в выданных данных автопарка как дизельный "
                "двигатель, но описание прямо называет бензин, карбюратор или "
                "компонент искрового зажигания. Проверьте двигатель и класс "
                "диагностики; не назначайте эти работы только по такой метке."
            )

    return fuel_classification_conflict(engine, diagnostic, text=text)


def fuel_classification_conflict(engine: str, diagnostic: dict, *, text: str | None = None) -> str | None:
    """Flag a diesel-specific ML class or claim on a known petrol engine."""
    if (engine not in _PETROL_ENGINES or not isinstance(diagnostic, dict)
            or diagnostic.get("status") != "anomaly"):
        return None
    if text is None:
        title = diagnostic.get("anomaly_title")
        description = diagnostic.get("description")
        if not isinstance(title, str):
            title = ""
        if not isinstance(description, str):
            description = ""
        text = f"{title} {description}".casefold()
    code = diagnostic.get("anomaly_type")
    diesel_claim = bool(_DIESEL_CLAIM.search(text))
    if code not in _DIESEL_FAULT_CODES and not diesel_claim:
        return None
    code = diagnostic.get("anomaly_type")
    title = diagnostic.get("anomaly_title")
    code = code.strip() if isinstance(code, str) else ""
    title = title.strip() if isinstance(title, str) else ""
    if code and title:
        reported = f'Модель вернула {code} "{title}". '
    elif code or title:
        reported = f"Модель вернула {code or title}. "
    else:
        reported = "Модель вернула дизельный класс. "
    return (
        f"В карточке машины бензиновый двигатель {engine}. {reported}"
        "Это ошибка классификации. Повторите замер или передайте машину "
        "специалисту на дефектовку. Не назначайте процедуры и не создавайте "
        "заявку до уточнения."
    )
