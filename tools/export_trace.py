"""Export a local mechanic run as UTF-8 JSON Lines for operator review."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys


def export(directory, ticket, vehicle, session):
    run_number = 0
    for db_path in sorted(directory.glob("*.sqlite")):
        if not re.fullmatch(r"[a-f0-9]{32}", db_path.stem):
            continue
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_events'").fetchone():
                continue
            if ticket:
                runs = db.execute(
                    "SELECT DISTINCT generation, vehicle_id, session_id FROM workflow_events WHERE json_extract(metadata_json, '$.ticket_id') = ? ORDER BY generation",
                    (ticket,),
                )
            else:
                runs = db.execute(
                    "SELECT DISTINCT generation, vehicle_id, session_id FROM workflow_events WHERE vehicle_id=? AND session_id=? ORDER BY generation",
                    (vehicle, session),
                )
            for run_key in runs:
                run_number += 1
                events = db.execute(
                    "SELECT occurred_at, vehicle_id, session_id, event_type, metadata_json FROM workflow_events "
                    "WHERE generation=? AND vehicle_id=? AND session_id=? ORDER BY event_id",
                    run_key,
                )
                for timestamp, vehicle_id, session_id, event, metadata in events:
                    yield {"run": run_number, "time": timestamp, "vehicle_id": vehicle_id, "session_id": session_id,
                           "event": event, "details": json.loads(metadata)}


def export_review_queue(directory):
    """Yield flagged chat turns with their private context for local review."""
    for db_path in sorted(directory.glob("*.sqlite")):
        if not re.fullmatch(r"[a-f0-9]{32}", db_path.stem):
            continue
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_events'").fetchone():
                continue
            events = db.execute(
                "SELECT occurred_at,generation,vehicle_id,session_id,event_type,metadata_json "
                "FROM workflow_events ORDER BY event_id"
            )
            rows = list(events)
            turns = {}
            for _, generation, vehicle_id, session_id, event, metadata in rows:
                if event != "conversation.turn":
                    continue
                details = json.loads(metadata)
                turn_id = details.get("turn_id")
                if turn_id:
                    turns[(generation, vehicle_id, session_id, turn_id)] = details
            for timestamp, generation, vehicle_id, session_id, event, metadata in rows:
                if event != "question.review_flagged":
                    continue
                flag = json.loads(metadata)
                turn_id = flag.get("turn_id")
                turn = turns.get((generation, vehicle_id, session_id, turn_id), {})
                details = {
                    key: turn[key] for key in (
                        "turn_id", "question", "answer", "result_mode", "citations",
                        "critical", "critical_gap", "review_required", "review_reason",
                    ) if key in turn
                }
                details.setdefault("turn_id", turn_id)
                details["review_reason"] = flag.get("reason")
                yield {
                    "time": timestamp, "vehicle_id": vehicle_id, "session_id": session_id,
                    "event": event, "details": details,
                }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path(os.getenv("STATE_DIR", Path(__file__).resolve().parents[1] / "var")))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--ticket")
    group.add_argument("--vehicle")
    group.add_argument("--review-queue", action="store_true")
    parser.add_argument("--session")
    args = parser.parse_args()
    if args.review_queue and (args.session or args.vehicle):
        parser.error("--review-queue cannot be combined with a ticket, vehicle, or session.")
    if not args.review_queue and bool(args.vehicle) != bool(args.session):
        parser.error("Use --vehicle and --session together.")
    if not args.state_dir.is_dir():
        parser.error("State directory does not exist.")
    sys.stdout.reconfigure(encoding="utf-8")
    count = 0
    events = (export_review_queue(args.state_dir) if args.review_queue else
              export(args.state_dir, args.ticket, args.vehicle, args.session))
    for event in events:
        print(json.dumps(event, ensure_ascii=False))
        count += 1
    if not count:
        print("No matching recorded events.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
