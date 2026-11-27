"""Read-only full-garage check against the official dataset and running app."""
import argparse
from collections import Counter
import json
from pathlib import Path

import httpx


def check(base_url, data_file):
    vehicles = json.loads(data_file.read_text(encoding="utf-8"))["vehicles"]
    counts = Counter()
    inspection_kinds = Counter()
    with httpx.Client(base_url=base_url, timeout=90) as client:
        for car in vehicles:
            client.cookies.clear()
            web_fleet = client.get("/api/fleet")
            web_fleet.raise_for_status()
            assert len(web_fleet.json()) == len(vehicles)
            for expected in car["sessions"]:
                selected = client.post("/api/select", json={"vehicle_id":car["vehicle_id"],
                                                            "session_id":expected["session_id"]})
                selected.raise_for_status()
                response = client.post("/api/diagnose", json={"generation":selected.json()["generation"]})
                response.raise_for_status()
                result = response.json()
                actual, summary = result.get("ml_result", result["diagnostic"]), result["summary"]
                inspection_kinds[summary.get("inspection_kind") or "none"] += 1
                assert actual["vehicle_id"] == car["vehicle_id"]
                for field in ("session_id","status","signal_quality","anomaly_type","confidence","anomaly_score"):
                    assert actual[field] == expected[field], (car["vehicle_id"], expected["session_id"], field)
                evidence = summary["evidence"]
                assert all(car["engine_model"] in source["engines"] for source in evidence)
                if expected["session_id"] == "S-0132" and car["vehicle_id"] == "Y652CK98":
                    assert summary.get("classification_conflict"), (car["vehicle_id"], expected["session_id"])
                    assert not summary["hypothesis"] and not evidence and not summary["can_draft"]
                    assert "повтор" in summary["next_step"].casefold()
                if summary.get("classification_conflict"):
                    counts["classification_conflicts"] += 1
                    assert not summary["can_draft"] and not summary.get("procedure")
                if summary["can_draft"]:
                    assert expected["status"] == "anomaly" and expected["signal_quality"] != "bad"
                    assert any(item.get("operation") for item in evidence)
                counts[actual["status"]] += 1
                counts["with_evidence"] += int(bool(evidence))
                counts["with_confirmable_operation"] += int(summary["can_draft"])
            assert client.get("/api/receipts").json() == []
    return {
        "vehicles": len(vehicles),
        **counts,
        "inspection_kind_breakdown": dict(sorted(inspection_kinds.items())),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--vehicles", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.url, args.vehicles), ensure_ascii=False))
