"""Plan or insert saved PScube CSV results; never overwrite existing DB rows."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
import unicodedata
from urllib.parse import urlsplit

from collectors.pscube.config import get_hall, load_halls, PscubeHall
from collectors.pscube.normalize import normalize_validation_row
from collectors.pscube.validation import read_rows
from common.exceptions import CollectorError
from common.logging_config import configure_logging
from jobs.validate_pscube_hall import resolve_dates
from storage.supabase import DatabaseSettings, SupabaseStore

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_COLUMNS = {"hall_id", "model_id", "unit_no", "date", "game", "bb", "rb", "medal",
                    "medal_estimated", "source"}


def canonical_name(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).split())


def load_model_aliases(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        raise ValueError("Invalid model mapping")
    aliases = data["models"]
    if any(not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
           for k, v in aliases.items()):
        raise ValueError("Invalid model alias")
    return aliases


def load_rows(root: Path, hall: PscubeHall, days: list[str]) -> list[dict[str, str]]:
    parts = urlsplit(hall.base_url)
    rows: list[dict[str, str]] = []
    for day in days:
        found = False
        for path in sorted(root.glob(f"*/{day.replace('-', '')}_validation.csv")):
            batch = read_rows(path)
            if not batch or batch[0]["hall_host"] != parts.hostname or batch[0]["hall_path"].rstrip("/") != parts.path.rstrip("/"):
                continue
            if any(row["business_date"] != day or row["hall_host"] != parts.hostname
                   or row["hall_path"].rstrip("/") != parts.path.rstrip("/") for row in batch):
                raise ValueError("Mixed CSV context")
            found = True
            rows.extend(batch)
        if not found:
            raise ValueError("No saved CSV for selected hall/date")
    return rows


def build_plan(store: SupabaseStore, hall: PscubeHall, rows: list[dict[str, str]],
               aliases: dict[str, str], now: datetime) -> dict[str, object]:
    halls = store.find_halls(hall.name)
    if len(halls) != 1 or type(halls[0].get("hall_id")) is not int:
        raise ValueError("Hall must match exactly one existing DB hall")
    hall_id = halls[0]["hall_id"]
    models: dict[str, list[dict[str, object]]] = {}
    for model in store.models():
        if not isinstance(model.get("name"), str) or type(model.get("model_id")) is not int:
            raise ValueError("Invalid model master")
        models.setdefault(canonical_name(model["name"]), []).append(model)
    days = sorted({row["business_date"] for row in rows})
    existing = {day: store.existing_units(hall_id, day) for day in days}
    records: dict[tuple[str, int], dict[str, object]] = {}
    ignored: Counter[str] = Counter()
    unresolved: set[str] = set()
    unknown_game_units: set[tuple[str, int]] = set()
    for row in rows:
        if row["status"] != "success":
            ignored[row["status"]] += 1
            continue
        if row["graph_confidence"] != "high":
            ignored["graph_not_high"] += 1
            continue
        name = aliases.get(row["machine_name"], row["machine_name"])
        matches = models.get(canonical_name(name), [])
        if len(matches) != 1:
            unresolved.add(row["machine_name"])
            continue
        value = normalize_validation_row(row, hall=hall, hall_id=hall_id,
                                         model_id=matches[0]["model_id"], collected_at=now)
        if value.game is None:
            unknown_game_units.add((value.date.isoformat(), value.unit_no))
            ignored["game_unknown"] += 1
            continue
        record: dict[str, object] = {
            "hall_id": value.hall_id, "model_id": value.model_id, "unit_no": value.unit_no,
            "date": value.date.isoformat(), "game": value.game, "bb": value.bb, "rb": value.rb,
            "medal": value.medal, "medal_estimated": False, "source": value.source,
        }
        identity = (record["date"], record["unit_no"])
        if identity in records:
            if records[identity] != record:
                raise ValueError("Conflicting input rows for one hall/day/unit")
            ignored["duplicate_input"] += 1
            continue
        records[identity] = record
    present = [row for row in records.values() if row["unit_no"] in existing[row["date"]]]
    ready = [row for row in records.values() if row["unit_no"] not in existing[row["date"]]]
    missing = sorted(REQUIRED_COLUMNS - store.result_columns())
    return {"hall": hall.key, "hall_id": hall_id, "planned_at": now.isoformat(),
            "input_rows": len(rows), "existing_rows": len(present), "ready_rows": len(ready),
            "unknown_game_rows": len(unknown_game_units),
            "ignored": dict(ignored), "unresolved_models": sorted(unresolved),
            "missing_schema_columns": missing, "records": ready}


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import saved PScube CSVs (default: read-only dry run)")
    parser.add_argument("--hall", help="Configured hall key (omit for all halls in config/pscube.json)")
    parser.add_argument("--dates", nargs="+", default=["前日"], help="前日 or YYYYMMDD (spaces/commas)")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env",
                        help="Explicit DB env file; no credentials are copied")
    parser.add_argument("--mapping-file", type=Path, default=ROOT / "config/pscube_db_mapping.json",
                        help="Model aliases (default: config/pscube_db_mapping.json)")
    parser.add_argument("--input-root", type=Path, default=ROOT / "debug/pscube/validation")
    parser.add_argument("--output", type=Path, help="Plan JSON path (under debug by default)")
    parser.add_argument("--apply", action="store_true", help="Insert missing rows after all checks pass")
    args = parser.parse_args(argv)
    if args.hall is None and args.output is not None:
        parser.error("--output requires --hall; batch plans use separate hall directories")
    return args


def import_one(args: argparse.Namespace) -> int:
    """Execute the established plan/insert/verify workflow for one hall."""
    stage = "configuration"
    try:
        hall = get_hall(args.hall)
        days = [day.isoformat() for day in resolve_dates(args.dates)]
        rows = load_rows(args.input_root, hall, days)
        aliases = load_model_aliases(args.mapping_file)
        settings = DatabaseSettings.from_file(args.env_file)
        now = datetime.now(timezone.utc)
        output = args.output or ROOT / "debug/pscube/import" / hall.key / f"{now:%Y%m%d_%H%M%S_%f}_plan.json"
        with SupabaseStore(settings) as store:
            stage = "plan"
            plan = build_plan(store, hall, rows, aliases, now)
            plan["mode"] = "apply" if args.apply else "dry_run"
            # Save the exact plan before sending any write request.
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            blocked = bool(plan["missing_schema_columns"] or plan["unresolved_models"])
            inserted = 0
            if args.apply and not blocked:
                stage = "insert"
                inserted = store.insert_missing(plan["records"])
                # Read after write: confirm the selected units are now present.
                stage = "verify"
                for day in days:
                    expected = {row["unit_no"] for row in plan["records"] if row["date"] == day}
                    if expected and not expected <= store.existing_units(plan["hall_id"], day):
                        raise ValueError("Post-insert verification failed")
        summary = {k: v for k, v in plan.items() if k != "records"}
        summary.update(inserted=inserted, blocked=blocked, output=str(output))
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        return 2 if blocked else 0
    except (CollectorError, ValueError, OSError) as error:
        logging.getLogger("slot_collectors.database").error("pscube_import_failed", extra={
            "source": "pscube", "stage": stage, "error_type": type(error).__name__,
            "status_code": getattr(error, "status_code", None), "status": "failure"})
        return 1


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    configure_logging()
    if args.hall is not None:
        return import_one(args)
    try:
        halls = load_halls()
        if not halls:
            raise ValueError("No configured halls")
        # Resolve yesterday once so a batch spanning midnight uses one date.
        dates = [day.strftime("%Y%m%d") for day in resolve_dates(args.dates)]
    except (ValueError, OSError) as error:
        logging.getLogger("slot_collectors.database").error("pscube_import_failed", extra={
            "source": "pscube", "stage": "configuration", "error_type": type(error).__name__,
            "status": "failure"})
        return 1
    reports = []
    for hall in halls:
        single = argparse.Namespace(**{**vars(args), "hall": hall, "dates": dates})
        code = import_one(single)
        reports.append({"hall": hall, "exit_code": code})
    code = 1 if any(r["exit_code"] == 1 for r in reports) else 2 if any(r["exit_code"] for r in reports) else 0
    sys.stdout.write(json.dumps({"scope": "all_halls", "mode": "apply" if args.apply else "dry_run",
        "dates": dates, "reports": reports, "exit_code": code}, ensure_ascii=False, indent=2) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
