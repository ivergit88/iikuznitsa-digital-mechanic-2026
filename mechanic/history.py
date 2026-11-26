"""Build a bounded history answer for one vehicle's selected measurement."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from .compatibility import fuel_classification_conflict


_CODE = re.compile(r"^F(?:0[1-9]|1[0-4])$")
_CONFIDENCE_FLOOR = 0.50

_COPY = {
    "ru": {
        "comparison": "Предыдущая оценка",
        "current": "текущая",
        "latest": "Последнее сравнение",
        "first": "Это первая проверка в истории машины.",
        "no_scores": "Сравнение оценок недоступно: у одной из двух записей нет оценки.",
        "normal": "норма",
        "anomaly": "отклонение",
        "failed": "сбой записи",
        "classification_conflict": "Класс ML не подтверждён карточкой двигателя; повторите замер или передайте машину на осмотр",
        "quality_warning": "помехи",
        "quality_bad": "непригодная запись",
        "repeat": "Повторные отклонения",
        "selected": "выбрана",
        "receipts": "Заявки этого рабочего места",
        "no_receipts": "Заявок этого рабочего места по этим проверкам нет.",
        "sent": "заявка {ticket} создана",
        "sent_missing": "заявка отправлена, номер не сохранён",
        "rejected": "ТОиР отклонила заявку",
        "uncertain": "результат отправки неизвестен; не отправляйте повторно",
        "missing_session": "Выбранная проверка не найдена у этой машины.",
    },
    "uz": {
        "comparison": "Oldingi baho",
        "current": "hozirgi",
        "latest": "So'nggi taqqoslash",
        "first": "Bu mashinaning birinchi tekshiruvi.",
        "no_scores": "Baholarni taqqoslab bo'lmadi: ikki yozuvdan birida baho yo'q.",
        "normal": "me'yor",
        "anomaly": "og'ish",
        "failed": "yozuv xatosi",
        "classification_conflict": "ML tasnifi dvigatel kartasida tasdiqlanmadi; o'lchovni takrorlang yoki mutaxassisga ko'rsating",
        "quality_warning": "shovqin bor",
        "quality_bad": "yaroqsiz yozuv",
        "repeat": "Takrorlangan og'ishlar",
        "selected": "tanlangan",
        "receipts": "Ushbu ish joyidagi arizalar",
        "no_receipts": "Bu tekshiruvlar bo'yicha ushbu ish joyida arizalar yo'q.",
        "sent": "ariza {ticket} yaratildi",
        "sent_missing": "ariza yuborildi, raqami saqlanmagan",
        "rejected": "TOiR arizani rad etdi",
        "uncertain": "yuborish natijasi noma'lum; qayta yubormang",
        "missing_session": "Tanlangan tekshiruv bu mashinada topilmadi.",
    },
    "hi": {
        "comparison": "पिछला स्कोर",
        "current": "वर्तमान",
        "latest": "सबसे हाल की तुलना",
        "first": "यह इस वाहन की पहली जाँच है।",
        "no_scores": "स्कोर की तुलना उपलब्ध नहीं है: दो में से एक रिकॉर्ड में स्कोर नहीं है।",
        "normal": "सामान्य",
        "anomaly": "विचलन",
        "failed": "रिकॉर्डिंग विफल",
        "classification_conflict": "इंजन कार्ड ML वर्गीकरण की पुष्टि नहीं करता; माप दोहराएँ या विशेषज्ञ से निरीक्षण कराएँ",
        "quality_warning": "रिकॉर्डिंग में शोर",
        "quality_bad": "अमान्य रिकॉर्डिंग",
        "repeat": "दोहराए गए विचलन",
        "selected": "चयनित",
        "receipts": "इस कार्यस्थल के अनुरोध",
        "no_receipts": "इन जाँचों के लिए इस कार्यस्थल का कोई अनुरोध नहीं है।",
        "sent": "अनुरोध {ticket} बनाया गया",
        "sent_missing": "अनुरोध भेजा गया, नंबर सहेजा नहीं गया",
        "rejected": "ТОиР ने अनुरोध अस्वीकार किया",
        "uncertain": "भेजने का परिणाम अज्ञात है; दोबारा न भेजें",
        "missing_session": "चयनित जाँच इस वाहन में नहीं मिली।",
    },
}


def _date_key(row: dict[str, Any]) -> datetime:
    value = row.get("checked_at")
    if not isinstance(value, str) or not value:
        raise ValueError("У проверки нет корректной даты.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("У проверки нет корректной даты.") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _score(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return f"{value:.2f}".replace(".", ",")


def _usable_anomaly(row: dict[str, Any]) -> bool:
    confidence = row.get("confidence")
    return (
        not row.get("classification_conflict")
        and row.get("status") == "anomaly"
        and row.get("signal_quality") in {"good", "warning"}
        and isinstance(row.get("anomaly_type"), str)
        and bool(_CODE.fullmatch(row["anomaly_type"]))
        and not isinstance(confidence, bool)
        and isinstance(confidence, (int, float))
        and confidence >= _CONFIDENCE_FLOOR
    )


def _session_label(row: dict[str, Any], words: dict[str, str]) -> str:
    if row.get("classification_conflict"):
        return words["classification_conflict"]
    status = row.get("status")
    if status == "anomaly":
        code = row.get("anomaly_type")
        title = row.get("anomaly_title")
        detail = f" {code}" if isinstance(code, str) and code else ""
        if isinstance(title, str) and title.strip():
            detail += f" ({title.strip()})"
        label = words["anomaly"] + detail
    elif status == "normal":
        label = words["normal"]
    else:
        label = words["failed"]
    score = _score(row.get("anomaly_score"))
    if score is not None:
        label += f", {score}"
    quality = row.get("signal_quality")
    if quality == "warning":
        label += f" ({words['quality_warning']})"
    elif quality == "bad":
        label += f" ({words['quality_bad']})"
    return label


def _repeat_summary(sessions: list[dict[str, Any]], selected_id: str, words: dict[str, str]) -> str | None:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in sessions:
        if _usable_anomaly(row):
            groups.setdefault(row["anomaly_type"], []).append(row)
    repeated = []
    for code, rows in groups.items():
        if len(rows) < 2:
            continue
        title_row = next((row for row in reversed(rows) if isinstance(row.get("anomaly_title"), str)
                          and row["anomaly_title"].strip()), None)
        title = f" ({title_row['anomaly_title'].strip()})" if title_row else ""
        ids = [str(row["session_id"]) for row in rows]
        if selected_id in ids:
            ids[-1] += f" ({words['selected']})"
        repeated.append(f"{code}{title}: " + " → ".join(ids))
    return f"{words['repeat']}: " + "; ".join(repeated) + "." if repeated else None


def _receipt_lines(
    receipts: list[dict[str, Any]], visible_ids: set[str], vehicle_id: Any, words: dict[str, str]
) -> list[str]:
    lines = []
    for receipt in receipts:
        if (not isinstance(receipt, dict) or receipt.get("session_id") not in visible_ids
                or (receipt.get("vehicle_id") is not None and receipt.get("vehicle_id") != vehicle_id)):
            continue
        state = receipt.get("state")
        session_id = receipt["session_id"]
        if state == "sent":
            ticket_id = receipt.get("ticket_id")
            message = words["sent"].format(ticket=ticket_id) if isinstance(ticket_id, str) and ticket_id else words["sent_missing"]
        elif state == "rejected":
            message = words["rejected"]
        elif state in {"uncertain", "sending"}:
            message = words["uncertain"]
        else:
            continue
        lines.append(f"{session_id} - {message}")
    return lines


def build_history_answer(
    vehicle: dict[str, Any],
    selected_session_id: str,
    receipts: list[dict[str, Any]],
    locale: str = "ru",
) -> dict[str, Any]:
    """Return a localized history chat answer limited to the selected measurement.

    A repeated code only counts when each occurrence is an anomaly with a known
    F01-F14 code, non-bad recording quality, and confidence at or above the
    same 0.50 threshold used to allow a defectation draft.
    """
    if locale not in _COPY:
        raise ValueError("Unsupported locale.")
    sessions = vehicle.get("sessions") if isinstance(vehicle, dict) else None
    if not isinstance(sessions, list):
        raise ValueError("У выбранной машины нет истории проверок.")
    engine = vehicle.get("engine_model")
    sessions = [
        {**row, "classification_conflict": bool(
            row.get("classification_conflict") or fuel_classification_conflict(engine, row)
        )}
        for row in sessions
    ]
    ordered = sorted(sessions, key=_date_key)
    end = next((index for index, row in enumerate(ordered)
                if row.get("session_id") == selected_session_id), None)
    if end is None:
        raise ValueError(_COPY[locale]["missing_session"])
    visible = ordered[:end + 1]
    words = _COPY[locale]

    lines = []
    if end == 0:
        lines.append(words["first"])
    else:
        previous, selected = visible[-2:]
        previous_score, selected_score = _score(previous.get("anomaly_score")), _score(selected.get("anomaly_score"))
        if previous_score is None or selected_score is None:
            lines.append(words["no_scores"])
        else:
            lines.append(f"{words['latest']}: {previous['session_id']} - {previous_score}; "
                         f"{words['current']} {selected['session_id']} - {selected_score}.")

    lines.append("Проверки до выбранного замера включительно:" if locale == "ru" else
                 "Tanlangan o'lchovgacha bo'lgan tekshiruvlar:" if locale == "uz" else
                 "चयनित माप तक की जाँचें:")
    for row in visible:
        date = row["checked_at"][:10]
        lines.append(f"{date} · {row['session_id']} - {_session_label(row, words)}.")

    repeated = _repeat_summary(visible, selected_session_id, words)
    if repeated:
        lines.append(repeated)

    receipts = receipts if isinstance(receipts, list) else []
    visible_ids = {row.get("session_id") for row in visible}
    receipt_lines = _receipt_lines(receipts, visible_ids, vehicle.get("vehicle_id"), words)
    lines.append(words["receipts"] + ":")
    lines.extend(receipt_lines or [words["no_receipts"]])
    return {"text": "\n".join(lines), "evidence": [], "mode": "history"}
