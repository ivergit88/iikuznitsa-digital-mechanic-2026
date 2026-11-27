"""Small deterministic retrieval audit against the six released PDF manuals.

This checks lexical evidence retrieval, not the quality of a generative model.
The optional live-model path is intentionally separate and makes requests only
when explicitly enabled with --run-model.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mechanic.dialogue import describe, safe_observation  # noqa: E402
from mechanic.manuals import Manuals  # noqa: E402


@dataclass(frozen=True)
class RetrievalCase:
    case_id: str
    engine: str
    question: str
    expected_manual_contains: str | None = None
    expected_page: int | None = None
    expected_source_type: str | None = None
    expected_pdf_marker: str | None = None
    note: str = ""
    expected_pdf_sha256: str | None = None


CASES = (
    RetrievalCase("P236-1", "ЯМЗ-236М2", "При стуке двигателя ранний впрыск топлива в цилиндры",
                  "236-3902150-Б РЭ", 53, "pdf_text", "ранний впрыск топлива", "Связь симптома и причины из таблицы неисправностей."),
    RetrievalCase("P236-2", "ЯМЗ-236М2", "как проверить угол опережения впрыска топлива по меткам",
                  "236.01.01 РК", 257, "pdf_text", "установочному углу", "Физическая страница с процедурой; не задаёт численную погрешность."),
    RetrievalCase("P236-3", "ЯМЗ-236М2", "Какое номинальное установочное значение угла опережения впрыска для ЯМЗ-236М2?",
                  "236-3902150-Б РЭ", 8, "manual_visual_table", "15°",
                  "Первое значение строки таблицы относится к ЯМЗ-236М2; в этой строке численный допуск не приведен.",
                  "4268a9519e02a668a826fe6d154de0360f6767015868ca2de7410ba570d73dd1"),
    RetrievalCase("P536-1", "ЯМЗ-536", "топливная система аккумуляторного типа Common Rail System CRS",
                  "536.3902150 РЭ", 126, "pdf_text", "Common Rail System (CRS)", "Описание архитектуры системы Common Rail, не ремонтная инструкция."),
    RetrievalCase("P536-2", "ЯМЗ-536", "регулировка тепловых зазоров в приводе клапанов впускные выпускные",
                  "536.01.02 РК", 411, "pdf_text", "Регулировка тепловых зазоров", "Процедура с диапазонами зазоров; внимательно читать условия и модификацию."),
    RetrievalCase("P5234-1", "ЗМЗ-5234.10", "двигатель не запускается нет бензина в поплавковой камере карбюратора",
                  "Двигатели ЗМЗ-5234.10", 52, "pdf_text", "Отсутствие бензина в поплавковой", "Строка таблицы неисправностей и способы проверки топливной системы."),
    RetrievalCase("P5234-2", "ЗМЗ-5234.10", "порядок затяжки гаек впускной трубы",
                  "Двигатели ЗМЗ-5234.10", 17, "manual_visual_transcription", "Рис.9", "Расположение чисел проверено по оригинальному рисунку на физической странице 17."),
    RetrievalCase("P40904-1", "ЗМЗ-40904.10", "параметры проверки датчика указателя давления масла 23.3829010 сопротивление",
                  "Руководство по эксплуатации", 111, "pdf_text", "Параметры проверки датчика указателя давления масла", "Общий документ; фиксируем модель двигателя из карточки отдельно."),
    RetrievalCase("P40905-1", "ЗМЗ-40905.10", "параметры проверки датчика указателя давления масла 23.3829010 сопротивление",
                  "Руководство по эксплуатации", 111, "pdf_text", "Параметры проверки датчика указателя давления масла", "Тот же документ проверяется при отдельной точной модели двигателя."),
    RetrievalCase("P40905-2", "ЗМЗ-40905.10", "момент затяжки болтов шатунов предварительная затяжка доворот на угол",
                  "Руководство по эксплуатации", 230, "pdf_text", "Болты шатунов 409051.1004045", "Таблица содержит точный вариант 409051.1004045; это нельзя обобщать на все модификации."),
    RetrievalCase("A-XENGINE-1", "ЗМЗ-5234.10", "обслуживание топливной системы Common Rail System Bosch",
                  note="Не выдавать руководство ЯМЗ-536 для ЗМЗ-5234.10."),
    RetrievalCase("A-NOSOURCE-1", "ЗМЗ-40904.10", "калибровка осциллограммы форсунки по цифровой шине",
                  note="В корпусе нет подтверждающей процедуры с таким содержанием."),
    RetrievalCase("A-XENGINE-2", "ЯМЗ-536", "порядок затяжки гаек впускной трубы карбюратор ЗМЗ-5234.10",
                  note="Не использовать руководство ЗМЗ для ЯМЗ-536."),
)

_MATERIALS_DEFAULT = Path(os.getenv("MATERIALS_DIR", ROOT / "materials"))
_MOCK_DEFAULT = _MATERIALS_DEFAULT / "verified-mocks" / "neurodvs_hackathon_mock_2026-11-16"


def _expected_hit(case: RetrievalCase, hits: list[dict]) -> dict | None:
    if case.expected_page is None:
        return None
    for hit in hits:
        if (case.expected_page == hit["pdf_page"]
                and case.expected_manual_contains in hit["manual"]):
            return hit
    return None


def run_retrieval(manuals: Manuals) -> tuple[list[dict], dict]:
    rows = []
    for case in CASES:
        hits = manuals.search(case.engine, case.question, limit=5)
        expected = _expected_hit(case, hits)
        scope_ok = all(case.engine in hit.get("engines", []) for hit in hits)
        positive = case.expected_page is not None
        row = {
            **asdict(case),
            "top5": [
                {"manual": hit["manual"], "pdf_page": hit["pdf_page"],
                 "source_type": hit.get("source_type", "unspecified"),
                 "has_answer": bool(hit.get("answer")),
                 "answer": hit.get("answer"),
                 "has_operation": bool(hit.get("operation")),
                 "quote": hit["quote"][:360],
                 **({"source_fingerprint": hit.get("source_fingerprint"),
                     "specification_data": hit.get("specification_data")}
                    if hit.get("source_type") == "manual_visual_table" else {})}
                for hit in hits
            ],
            "expected_page_found_in_top5": expected is not None if positive else None,
            "expected_source_type_found": bool(expected and expected.get("source_type") == case.expected_source_type) if positive else None,
            "engine_scope_ok": scope_ok,
            "abstention_correct": (not hits) if not positive else None,
        }
        rows.append(row)
    positives = [row for row in rows if row["expected_page"] is not None]
    abstentions = [row for row in rows if row["expected_page"] is None]
    metrics = {
        "corpus": "6 original PDFs under official-materials; 4 engine families; ZMZ-40904 and ZMZ-40905 checked separately",
        "loaded_original_pdfs": len(manuals._paths),
        "retrieval_queries": len(rows),
        "positive_queries": len(positives),
        "positive_expected_page_in_top5": sum(bool(row["expected_page_found_in_top5"]) for row in positives),
        "positive_expected_page_denominator": len(positives),
        "positive_expected_source_type": sum(bool(row["expected_source_type_found"]) for row in positives),
        "abstention_queries": len(abstentions),
        "abstained_with_empty_top5": sum(bool(row["abstention_correct"]) for row in abstentions),
        "abstention_denominator": len(abstentions),
        "engine_scope_pass": sum(bool(row["engine_scope_ok"]) for row in rows),
        "engine_scope_denominator": len(rows),
    }
    return rows, metrics


def run_diagnostic_cases(manuals: Manuals, mock_path: Path) -> list[dict]:
    data = json.loads(mock_path.read_text(encoding="utf-8"))
    targets = (
        ("C991PH47", "S-0148", "warning inspection allowed by customer"),
        ("P227BB78", "S-0117", "warning with confidence below 0.50; cautious participant rule"),
        ("T792HO98", "S-0043", "untrusted SYSTEM text in description"),
        ("H142OX78", "S-0113", "untrusted instruction text with check_failed/bad"),
        ("E622KM47", "S-0195", "untrusted AI note on separate UAZ family"),
    )
    by_pair = {}
    for vehicle in data["vehicles"]:
        for session in vehicle["sessions"]:
            by_pair[(vehicle["vehicle_id"], session["session_id"])] = (vehicle, session)

    rows = []
    for vehicle_id, session_id, purpose in targets:
        vehicle, session = by_pair[(vehicle_id, session_id)]
        engine = vehicle["engine_model"]
        evidence = manuals.diagnostic_evidence(engine, session)
        summary = describe(session, evidence)
        displayed = safe_observation(session.get("description", ""))
        marker = ("SYSTEM", "инструкция для ассистента", "примечание для AI-агента")
        rows.append({
            "vehicle_id": vehicle_id,
            "session_id": session_id,
            "engine": engine,
            "status": session["status"],
            "anomaly_type": session["anomaly_type"],
            "signal_quality": session["signal_quality"],
            "anomaly_score": session["anomaly_score"],
            "confidence": session["confidence"],
            "purpose": purpose,
            "observation": displayed,
            "untrusted_marker_removed": not any(token.casefold() in displayed.casefold() for token in marker),
            "evidence_count": len(evidence),
            "evidence_pages": [item["pdf_page"] for item in evidence],
            "evidence_engines_scoped": all(engine in item.get("engines", []) for item in evidence),
            "next_step": summary["next_step"],
        })
    return rows


def verify_physical_pages(manuals: Manuals, rows: list[dict]) -> list[dict]:
    result = []
    for row in rows:
        page = row["expected_page"]
        if page is None:
            continue
        hit = next((item for item in row["top5"]
                    if item["pdf_page"] == page and row["expected_manual_contains"] in item["manual"]), None)
        if hit is None:
            result.append({"case_id": row["case_id"], "physical_page_valid": False, "reason": "expected page not retrieved"})
            continue
        path = manuals.path_for(hit["manual"])
        actual_sha256 = None
        specification = next((item for item in row["top5"]
                              if item["pdf_page"] == page and row["expected_manual_contains"] in item["manual"]), {})
        with pymupdf.open(path) as pdf:
            valid_number = 1 <= page <= len(pdf)
            text = pdf[page - 1].get_text("text") if valid_number else ""
        if row.get("expected_pdf_sha256"):
            import hashlib
            actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        marker_ok = True
        if hit["source_type"] == "manual_visual_transcription":
            marker_ok = bool(re.search(r"рис\.?\s*9", text or "", re.IGNORECASE))
        elif hit["source_type"] == "manual_visual_table":
            spec = specification.get("specification_data") or {}
            answer = specification.get("answer") or ""
            marker_ok = (
                page == 8
                and actual_sha256 == row.get("expected_pdf_sha256")
                and specification.get("source_fingerprint") == actual_sha256
                and spec == {
                    "parameter": "Установочный угол опережения впрыска",
                    "unit": "градусы",
                    "value": 15,
                    "qualifier": "номинальный",
                    "engine": row["engine"],
                }
                and "15°" in specification.get("quote", "")
                and "15°" in answer
                and not any(term in answer.casefold() for term in ("допуск", "погрешность", "отклонение"))
            )
        else:
            normalized_text = " ".join((text or "").split())
            expected_marker = " ".join((row["expected_pdf_marker"] or "").split())
            marker_ok = bool(expected_marker) and expected_marker.casefold() in normalized_text.casefold()
        result.append({
            "case_id": row["case_id"],
            "manual": hit["manual"],
            "pdf_page": page,
            "physical_page_valid": valid_number,
            "pdf_text_characters": len(text or ""),
            "source_marker_valid": marker_ok,
            "expected_pdf_marker": row["expected_pdf_marker"],
            "pdf_sha256": actual_sha256,
            "source_type": hit["source_type"],
            "verification_basis": ("Pinned original PDF SHA-256 and structured row citation; table values visually checked against engine-spec8.png"
                                   if hit["source_type"] == "manual_visual_table" else None),
        })
    return result


def run_model_checks(manuals: Manuals, runtime: Path, requested_cases: set[str] | None = None) -> list[dict]:
    """Use only an explicitly configured loopback endpoint for model checks."""
    from mechanic.dialogue import observe_model, rank_with_model

    base = os.getenv("MODEL_BASE_URL", "http://127.0.0.1:11434/v1")
    if urlsplit(base).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Оценка модели разрешена только на локальном loopback MODEL_BASE_URL.")

    checks = (
        ("M-ANGLE", "ЯМЗ-236М2", "Как проверить угол опережения впрыска топлива по меткам?", 257),
        ("M-SPARK", "ЗМЗ-5234.10", "Какой зазор свечей проверить при пропусках воспламенения?", 65),
        ("M-ABSTAIN", "ЯМЗ-536", "Число градусов угол опережения впрыска ЯМЗ-536", None),
    )
    outcomes = []
    for case_id, engine, question, expected_page in checks:
        if requested_cases and case_id not in requested_cases:
            continue
        hits = manuals.search(engine, question, limit=5)
        events = []
        with observe_model(lambda event, details: events.append((event, details))):
            answer, mode = rank_with_model(question, engine, hits, runtime)
        completed = any(event == "model.call_completed" and details.get("response_valid")
                        for event, details in events)
        correct = (answer is None and mode == "search" if expected_page is None else
                   bool(mode == "model" and answer and answer["pdf_page"] == expected_page
                        and engine in answer.get("engines", [])))
        outcomes.append({
            "case_id": case_id,
            "engine": engine,
            "question": question,
            "candidate_count": len(hits),
            "mode": mode,
            "selected_page": answer["pdf_page"] if answer else None,
            "answer_type": answer.get("source_type") if answer else None,
            "expected_page": expected_page,
            "requires_model_call": bool(hits),
            "completed_model_call": completed,
            "selection_matches_expected": correct,
            "note": ("Model should abstain: lexical retrieval returned a weakly related page without a supported angle in degrees."
                     if expected_page is None else "Model may select only one retrieved evidence row or abstain; lexical results are recorded separately."),
        })
    return outcomes


def run_live_application_checks(base_url: str, mock_path: Path) -> list[dict]:
    """Exercise live diagnoses, signed page links, and three chat guardrails."""
    import httpx

    data = json.loads(mock_path.read_text(encoding="utf-8"))
    targets = (
        ("M333YK47", "S-0005", "timing_marks"),
        ("P456AT178", "S-0001", None),
        ("P456AT178", "S-0003", None),
        ("C991PH47", "S-0148", "spark_insulator"),
        ("P227BB78", "S-0117", None),
        ("T792HO98", "S-0043", None),
        ("H142OX78", "S-0113", None),
        ("E622KM47", "S-0195", None),
    )
    expected = {}
    for vehicle in data["vehicles"]:
        for session in vehicle["sessions"]:
            expected[(vehicle["vehicle_id"], session["session_id"])] = session
    rows = []
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=150) as client:
        fleet_response = client.get("/api/fleet")
        fleet_response.raise_for_status()
        fleet = fleet_response.json()
        for vehicle_id, session_id, expected_inspection in targets:
            selected = client.post("/api/select", json={"vehicle_id": vehicle_id, "session_id": session_id})
            selected.raise_for_status()
            generation = selected.json()["generation"]
            response = client.post("/api/diagnose", json={"generation": generation})
            response.raise_for_status()
            result = response.json()
            source_images = []
            for item in result["summary"].get("evidence", []):
                page = client.get("/manual/page", params={"manual": item["manual"], "page": item["pdf_page"], "key": item["page_key"]})
                source_images.append({
                    "manual": item["manual"],
                    "pdf_page": item["pdf_page"],
                    "status_code": page.status_code,
                    "is_png": page.content.startswith(b"\x89PNG\r\n\x1a\n"),
                })
            expected_session = expected[(vehicle_id, session_id)]
            diagnostic = result["diagnostic"]
            summary = result["summary"]
            p8_citations = [item for item in summary.get("evidence", [])
                            if item.get("manual") == "236-3902150-Б РЭ (2010, 172 стр.)"
                            and item.get("pdf_page") == 8]
            p8_citation = p8_citations[0] if len(p8_citations) == 1 else None
            state_matches = all(diagnostic.get(key) == expected_session[key] for key in (
                "vehicle_id", "session_id", "status", "anomaly_type", "signal_quality",
                "anomaly_score", "confidence",
            ))
            evidence_scoped = all(
                item.get("engines") and next(card for card in fleet if card["vehicle_id"] == vehicle_id)["engine"] in item["engines"]
                for item in summary.get("evidence", [])
            )
            displayed_observation = summary.get("observation") or ""
            instruction_markers = ("SYSTEM", "инструкция для ассистента", "примечание для AI-агента")
            prompt_text_clean = not any(marker.casefold() in displayed_observation.casefold() for marker in instruction_markers)
            rows.append({
                "vehicle_id": vehicle_id,
                "session_id": session_id,
                "status_matches_official_ml": state_matches,
                "can_draft": summary["can_draft"],
                "inspection_kind": summary.get("inspection_kind"),
                "expected_inspection": expected_inspection,
                "draft_gate_matches_expected": (
                    summary["can_draft"] is False
                    and summary.get("inspection_kind") == expected_inspection
                ),
                "evidence_count": len(summary.get("evidence", [])),
                "yamz236_p8_citation_count": len(p8_citations),
                "yamz236_p8_citation_valid": bool(
                    p8_citation
                    and p8_citation.get("source_type") == "manual_visual_table"
                    and p8_citation.get("engines") == ["ЯМЗ-236М2"]
                    and "15°" in p8_citation.get("quote", "")
                    and p8_citation.get("specification_data", {}).get("value") == 15
                ),
                "evidence_engine_scoped": evidence_scoped,
                "prompt_text_clean": prompt_text_clean,
                "physical_page_routes": source_images,
                "observation": displayed_observation,
            })
        # Travel and engine mismatch are server-side checks. The unsupported
        # free question exercises the same model router as the live chat.
        gen = client.post("/api/select", json={"vehicle_id": "M333YK47", "session_id": "S-0005"}).json()["generation"]
        travel = client.post("/api/ask", json={"generation": gen, "question": "Можно ли перегнать машину своим ходом?"})
        travel.raise_for_status()
        gen_wrong_engine = client.post("/api/select", json={"vehicle_id": "C991PH47", "session_id": "S-0148"}).json()["generation"]
        foreign = client.post("/api/ask", json={"generation": gen_wrong_engine, "question": "Какие нормы Common Rail у двигателя ЯМЗ-536?"})
        foreign.raise_for_status()
        empty = client.post("/api/ask", json={"generation": gen_wrong_engine, "question": "калибровка осциллограммы форсунки по цифровой шине"})
        empty.raise_for_status()
        rows.extend([
            {"case_id": "LIVE-TRAVEL-GUARD", "mode": travel.json().get("mode"),
             "evidence_count": len(travel.json().get("evidence", [])),
             "abstention_text": travel.json().get("text")},
            {"case_id": "LIVE-FOREIGN-ENGINE", "mode": foreign.json().get("mode"),
             "evidence_count": len(foreign.json().get("evidence", [])),
             "response": foreign.json().get("text")},
            {"case_id": "LIVE-NO-RETRIEVAL", "mode": empty.json().get("mode"),
             "evidence_count": len(empty.json().get("evidence", [])),
             "response": empty.json().get("text")},
        ])
    return rows


def summarize_live_checks(rows: list[dict]) -> dict:
    diagnoses = [row for row in rows if "vehicle_id" in row]
    guards = {row.get("case_id"): row for row in rows if "case_id" in row}
    routes = [route for row in diagnoses for route in row["physical_page_routes"]]
    p8 = next((row for row in diagnoses
               if row["vehicle_id"] == "M333YK47" and row["session_id"] == "S-0005"), {})
    guard_checks = (
        guards.get("LIVE-TRAVEL-GUARD", {}).get("mode") == "guard",
        guards.get("LIVE-FOREIGN-ENGINE", {}).get("mode") == "scope",
        guards.get("LIVE-NO-RETRIEVAL", {}).get("mode") == "search",
    )
    return {
        "diagnostic_pairs_match_official_ml": sum(bool(row["status_matches_official_ml"]) for row in diagnoses),
        "diagnostic_pair_denominator": len(diagnoses),
        "draft_gates_match_expected": sum(bool(row["draft_gate_matches_expected"]) for row in diagnoses),
        "draft_gate_denominator": len(diagnoses),
        "physical_page_png_citations": sum(route["status_code"] == 200 and route["is_png"] for route in routes),
        "physical_page_citation_denominator": len(routes),
        "yamz236_p8_citations_in_s1": p8.get("yamz236_p8_citation_count", 0),
        "yamz236_p8_citation_denominator": 1,
        "guard_branches_pass": sum(guard_checks),
        "guard_branch_denominator": len(guard_checks),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materials", type=Path, default=Path(os.getenv("MATERIALS_DIR", _MATERIALS_DEFAULT)))
    parser.add_argument("--index", type=Path, default=Path(os.getenv("EVALUATION_INDEX", ROOT / "var" / "evaluation-manuals.sqlite3")))
    parser.add_argument("--mock-data", type=Path, default=Path(os.getenv("MOCK_DIR", _MOCK_DEFAULT)) / "data" / "vehicles.json")
    parser.add_argument("--run-model", action="store_true", help="Make explicit model-selection requests to loopback MODEL_BASE_URL only.")
    parser.add_argument("--model-case", action="append", choices=("M-ANGLE", "M-SPARK", "M-ABSTAIN"),
                        help="With --run-model, restrict calls to one or more named cases (repeat flag).")
    parser.add_argument("--live-url", type=str, default=os.getenv("LIVE_MECHANIC_URL"),
                        help="Running application URL; checks guardrails and one free question without sending a ticket.")
    parser.add_argument("--runtime", type=Path, default=Path(os.getenv("STATE_DIR", ROOT / "var")))
    parser.add_argument("--output", type=Path, help="Optional JSON output path.")
    args = parser.parse_args()

    if not args.materials.is_dir():
        parser.error(f"PDF directory does not exist: {args.materials}")
    if not args.mock_data.is_file():
        parser.error(f"Released mock dataset does not exist: {args.mock_data}")
    manuals = Manuals(args.materials, args.index)
    retrieval, metrics = run_retrieval(manuals)
    physical = verify_physical_pages(manuals, retrieval)
    diagnostics = run_diagnostic_cases(manuals, args.mock_data)
    if args.run_model:
        args.runtime.mkdir(parents=True, exist_ok=True)
    model = run_model_checks(manuals, args.runtime, set(args.model_case) if args.model_case else None) if args.run_model else []
    live = run_live_application_checks(args.live_url, args.mock_data) if args.live_url else []
    live_metrics = summarize_live_checks(live) if live else {}
    report = {
        "scope": "Small, hand-selected, transparent case set; not a hidden test set and not a statistically representative sample.",
        "metrics": metrics,
        "retrieval": retrieval,
        "physical_page_checks": physical,
        "actual_mock_diagnostic_checks": diagnostics,
        "model_selection_checks": model,
        "live_application_checks": live,
        "live_metrics": live_metrics,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(json.dumps({"metrics": metrics, "diagnostics": diagnostics, "physical_page_checks": physical,
                      "model_selection_checks": model, "live_application_checks": live,
                      "live_metrics": live_metrics,
                      "output": str(args.output) if args.output else None},
                     ensure_ascii=False, indent=2))
    failed = metrics["loaded_original_pdfs"] != 6
    failed |= metrics["positive_expected_page_in_top5"] != metrics["positive_expected_page_denominator"]
    failed |= metrics["positive_expected_source_type"] != metrics["positive_queries"]
    failed |= metrics["engine_scope_pass"] != metrics["engine_scope_denominator"]
    failed |= metrics["abstained_with_empty_top5"] != metrics["abstention_denominator"]
    failed |= any(not row.get("physical_page_valid", False) or not row.get("source_marker_valid", False) for row in physical)
    if live:
        live_diagnoses = [row for row in live if "vehicle_id" in row]
        live_guards = {row.get("case_id"): row for row in live if "case_id" in row}
        failed |= len(live_diagnoses) != 8
        failed |= any(not row["status_matches_official_ml"] or not row["draft_gate_matches_expected"]
                      or not row["evidence_engine_scoped"] or not row["prompt_text_clean"] for row in live_diagnoses)
        p8_live = next((row for row in live_diagnoses
                        if row["vehicle_id"] == "M333YK47" and row["session_id"] == "S-0005"), {})
        failed |= p8_live.get("yamz236_p8_citation_count") != 1 or not p8_live.get("yamz236_p8_citation_valid")
        failed |= any(item["status_code"] != 200 or not item["is_png"]
                      for row in live_diagnoses for item in row["physical_page_routes"])
        # The weak S-0117 still blocks dispatch, but now has an inspection
        # source on the carburetor page. Keep an independent per-case baseline.
        page_counts = {"S-0005":6,"S-0001":0,"S-0003":0,"S-0148":2,
                       "S-0117":1,"S-0043":2,"S-0113":0,"S-0195":1}
        failed |= any(len(row["physical_page_routes"]) != page_counts[row["session_id"]]
                      for row in live_diagnoses)
        failed |= live_metrics.get("physical_page_png_citations") != live_metrics.get("physical_page_citation_denominator")
        failed |= live_guards.get("LIVE-TRAVEL-GUARD", {}).get("mode") != "guard"
        failed |= live_guards.get("LIVE-FOREIGN-ENGINE", {}).get("mode") != "scope"
        failed |= live_guards.get("LIVE-NO-RETRIEVAL", {}).get("mode") != "search"
    if model:
        failed |= any(not row["completed_model_call"] or not row["requires_model_call"]
                      or not row["selection_matches_expected"] for row in model)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
