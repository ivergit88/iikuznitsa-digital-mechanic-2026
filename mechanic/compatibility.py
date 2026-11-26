"""Conservative checks for claims incompatible with supplied engine data."""
from __future__ import annotations

import re


# These are the diesel engine models identified as diesel in the issued fleet
# data. Keep this list explicit: the checker must not infer fuel type from an
# F-code or guess for an engine it does not know.
_DIESEL_ENGINES = frozenset({"ЯМЗ-236М2", "ЯМЗ-536"})

_SPARK_IGNITION_HARDWARE = re.compile(
    r"(?:свеч\w*\s+зажигания|катушк\w*\s+зажигания|"
    r"искр\w*\s+зажигания|spark\s+plugs?|ignition\s+coils?)",
    re.IGNORECASE,
)


def incompatibility(engine: str, diagnostic: dict) -> str | None:
    """Return a Russian warning for an explicit engine/symptom mismatch.

    F-codes alone are deliberately ignored. A warning requires a concrete
    claim in the diagnostic title or description, and applies only to engine
    models whose architecture is identified in the issued materials.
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

    return None
