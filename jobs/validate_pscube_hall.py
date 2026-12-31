"""Validate multiple dates and machines at one hall sequentially."""

import argparse
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import sys
import time
import unicodedata
from urllib.parse import urlsplit

from dotenv import load_dotenv

from collectors.pscube.client import PscubeClient
from collectors.pscube.collector import PscubeCollector
from collectors.pscube.config import get_hall
from collectors.pscube.models import PscubeMachine
from collectors.pscube.validation import select_units, validate_units
from collectors.pscube.validation import read_rows
from collectors.pscube.direct import collect_direct, dry_run
from collectors.pscube.unit_master import read_master, select_entries, write_json
from common.exceptions import CollectorError
from common.logging_config import configure_logging

ROOT = Path(__file__).resolve().parents[1]
JST = timezone(timedelta(hours=9))
ALL_JUGGLERS = "店舗にある全ジャグラー"


def resolve_dates(values: list[str], *, today: date | None = None) -> list[date]:
    """Resolve yesterday once in JST; preserve order while removing duplicates."""
    today = today if today is not None else datetime.now(JST).date()
    days: list[date] = []
    for value in values:
        for token in value.split(","):
            if token == "前日":
                day = today - timedelta(days=1)
            else:
                day = datetime.strptime(token, "%Y%m%d").date()
                if day.strftime("%Y%m%d") != token:
                    raise ValueError("Dates must be YYYYMMDD or 前日")
            if day not in days:
                days.append(day)
    return days


def select_machines(machines: list[PscubeMachine], names: list[str]) -> list[PscubeMachine]:
    # Exclude 5-yen rows before name selection and same-machine merging.
    machines = [m for m in machines if m.rate != 5.0]
    if ALL_JUGGLERS in names:
        if names != [ALL_JUGGLERS]:
            raise ValueError("The all-Juggler selection cannot be combined with names")
        names = [m.machine_name for m in machines
                 if "ジャグラー" in unicodedata.normalize("NFKC", m.machine_name)]
    if not names:
        raise ValueError("No matching machines")
    selected: list[PscubeMachine] = []
    for name in dict.fromkeys(names):
        matches = [m for m in machines if m.machine_name == name]
        if not matches:
            raise ValueError("No matching machine")
        first = matches[0]
        if len(matches) == 1:
            selected.append(first)
            continue
        if (not first.machine_code or any(
                (m.machine_code, m.cd_ps, m.business_date) !=
                (first.machine_code, first.cd_ps, first.business_date) for m in matches)):
            raise ValueError("Ambiguous machine identity")
        units = list(dict.fromkeys(unit for m in matches for unit in m.unit_numbers))
        selected.append(replace(first, unit_numbers=units, unit_count=len(units),
                                rate=first.rate if all(m.rate == first.rate for m in matches) else None,
                                machine_path=None))
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PScube hall validation (sequential, CSV)")
    parser.add_argument("--hall", required=True, help="Hall key from config/pscube.json")
    parser.add_argument("--mode", choices=("list", "direct"), default="list",
                        help="Use direct for daily collection without machine-list HTTP (default: list for compatibility)")
    parser.add_argument("--master", type=Path, help="Unit master override (direct mode)")
    parser.add_argument("--dry-run", action="store_true", help="Preview direct-mode targets without HTTP or writes")
    parser.add_argument("--dates", default=["前日"], nargs="+",
                        help="前日 or YYYYMMDD (spaces/commas; default: 前日)")
    parser.add_argument("--machine-names", nargs="+",
                        help="Exact machine names or 店舗にある全ジャグラー (default)")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--all-units", action="store_true", help="All units (default)")
    selection.add_argument("--units", help="Comma-separated enabled unit numbers (direct mode)")
    selection.add_argument("--limit", type=int, help="First N units per machine (list), or N master units total (direct)")
    parser.add_argument("--annotate", action=argparse.BooleanOptionalAction, default=True,
                        help="Save annotated graphs (default: enabled; disable with --no-annotate)")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--allow-clipped-endpoint", action="store_true",
                        help="Use the visible endpoint even when it touches the plot boundary")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")
    if args.mode != "direct" and (args.dry_run or args.units is not None or args.master):
        parser.error("--dry-run, --units and --master require --mode direct")
    configure_logging()
    load_dotenv(ROOT / ".env")
    stage = "configuration"
    reports: list[dict[str, object]] = []
    stopped = False
    had_error = False
    started = time.monotonic()
    processed_ids: set[str] = set()
    failed_ids: set[str] = set()
    skipped_ids: set[str] = set()
    client = None
    try:
        hall = get_hall(args.hall)
        hall_url = hall.machine_list_url()
        days = resolve_dates(args.dates)
        parts = urlsplit(hall_url)
        if args.mode == "direct":
            master = read_master(hall, args.master)
            entries = select_entries(master, units=args.units, names=args.machine_names, limit=args.limit)
            root = ROOT / "debug/pscube/validation"
            if args.dry_run:
                sys.stdout.write(json.dumps({"mode": "direct", "hall": hall.key, "dry_run": True,
                    "targets": dry_run(hall, entries, days, root, force=args.force)},
                    ensure_ascii=False, indent=2) + "\n")
                return 0
            with PscubeClient(timeout=float(os.getenv("REQUEST_TIMEOUT") or "15"),
                              request_interval=float(os.getenv("REQUEST_INTERVAL") or "1")) as client:
                report = collect_direct(PscubeCollector(client), hall, entries, days, root,
                                         ROOT / "debug/pscube/direct" / hall.key,
                                         force=args.force, annotate=args.annotate,
                                         allow_clipped_endpoint=args.allow_clipped_endpoint)
            summary = {k: v for k, v in report.items() if k not in ("outcomes", "returned_business_dates")}
            summary["output"] = str(ROOT / "debug/pscube/direct" / hall.key / "latest_run.json")
            sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
            return 2 if report["stopped"] or report["metrics"]["failed_units"] else 0
        with PscubeClient(timeout=float(os.getenv("REQUEST_TIMEOUT") or "15"),
                          request_interval=float(os.getenv("REQUEST_INTERVAL") or "1")) as client:
            collector = PscubeCollector(client)
            stage = "machine_list"
            machines = select_machines(collector.collect_machines(hall_url), args.machine_names or [ALL_JUGGLERS])
            for day in days:
                for machine in machines:
                    identity = sha256((str(parts.hostname) + parts.path + machine.machine_name)
                                      .encode()).hexdigest()[:12]
                    directory = ROOT / "debug/pscube/validation" / identity
                    output = directory / f"{day:%Y%m%d}_validation.csv"
                    stage = "unit_validation"
                    context = {"business_date": day.isoformat(), "machine_name": machine.machine_name}
                    try:
                        units = select_units(machine, limit=args.limit, all_units=args.limit is None)
                        report = validate_units(collector, hall_url, machine, day, units, output,
                                                directory, force=args.force, annotate=args.annotate,
                                                allow_clipped_endpoint=args.allow_clipped_endpoint)
                        reports.append({**context, **report})
                        processed_ids.update(report.get("processed_unit_numbers", []))
                        skipped_ids.update(report.get("skipped_unit_numbers", []))
                        if output.exists():
                            failed_ids.update(row["unit_no"] for row in read_rows(output)
                                              if row["unit_no"] in report.get("processed_unit_numbers", []) and row["status"] != "success")
                        stopped = bool(report["stopped"])
                        had_error = had_error or bool(report["failure"])
                    except (CollectorError, ValueError, OSError) as error:
                        # Keep exception text and request details out of logs/reports.
                        status_code = getattr(error, "status_code", None)
                        stopped = status_code in (403, 429)
                        had_error = True
                        reports.append({**context, "error_type": type(error).__name__,
                                        "status_code": status_code, "stopped": stopped,
                                        "output": str(output)})
                    if stopped:
                        break
                if stopped:
                    break
        metrics = {**client.metrics.snapshot(), "success_units": len(processed_ids - failed_ids),
                   "failed_units": len(failed_ids), "skipped_units": len(skipped_ids - processed_ids),
                   "elapsed_seconds": round(time.monotonic() - started, 3)}
        result = {"mode": "list", "hall": args.hall, "stopped": stopped, "metrics": metrics,
                                     "not_processed_combinations": len(days) * len(machines) - len(reports),
                                     "reports": reports}
        write_json(ROOT / "debug/pscube/list" / hall.key / "latest_run.json", result)
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        return 2 if had_error or stopped else 0
    except (CollectorError, ValueError, OSError) as error:
        logging.getLogger("slot_collectors.validation").error("hall_validation_failed", extra={
            "source": "pscube", "stage": stage, "error_type": type(error).__name__,
            "status_code": getattr(error, "status_code", None), "status": "failure"})
        if client is not None and args.mode == "list":
            sys.stdout.write(json.dumps({"mode": "list", "hall": args.hall,
                "stage": stage, "error_type": type(error).__name__,
                "stopped": getattr(error, "status_code", None) in (403, 429),
                "metrics": {**client.metrics.snapshot(), "success_units": len(processed_ids - failed_ids),
                    "failed_units": len(failed_ids), "skipped_units": len(skipped_ids - processed_ids),
                    "elapsed_seconds": round(time.monotonic() - started, 3)}},
                ensure_ascii=False, indent=2) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
