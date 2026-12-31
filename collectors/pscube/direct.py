"""Sequential unit-master collection, safe parsed caches, and missing-day repair."""

from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import time
from urllib.parse import urlsplit

from collectors.pscube.collector import PscubeCollector
from collectors.pscube.config import PscubeHall
from collectors.pscube.models import PscubeMachine, PscubeUnitDaily, PscubeUnitDetail
from collectors.pscube.unit_master import UnitEntry, write_json
from collectors.pscube.validation import FIELDS, read_rows, validate_units, write_rows
from common.exceptions import CollectorError, FetchError


def validation_directory(hall: PscubeHall, name: str, root: Path) -> Path:
    parts = urlsplit(hall.machine_list_url())
    identity = sha256((str(parts.hostname) + parts.path + name).encode()).hexdigest()[:12]
    return root / identity


def existing_results(hall: PscubeHall, root: Path) -> dict[tuple[date, str], dict[str, str]]:
    parts = urlsplit(hall.base_url)
    result = {}
    for path in sorted(root.glob("*/*_validation.csv")):
        for row in read_rows(path):
            if row["hall_host"] != parts.hostname or row["hall_path"].rstrip("/") != parts.path.rstrip("/"):
                continue
            key = (date.fromisoformat(row["business_date"]), row["unit_no"])
            if key in result and result[key] != row:
                raise ValueError("Conflicting saved hall/unit/day results")
            result[key] = row
    return result


def save_detail(path: Path, hall: PscubeHall, unit: str, detail: PscubeUnitDetail) -> None:
    days = []
    for daily in detail.days:
        value = asdict(daily)
        value["business_date"] = daily.business_date.isoformat()
        value["graph_available"] = bool(value.pop("graph_src"))
        days.append(value)
    # Do not persist raw m06, graph URLs, legends, HTML settings or request keys.
    write_json(path, {"schema_version": 1, "hall_key": hall.key, "unit_no": unit,
                      "updated_at": datetime.now(timezone.utc).isoformat(),
                      "reported_business_date": detail.days[0].business_date.isoformat(), "days": days})


def load_detail(path: Path, hall: PscubeHall, unit: str) -> PscubeUnitDetail | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1 or data.get("hall_key") != hall.key or data.get("unit_no") != unit
            or not isinstance(data.get("days"), list) or len(data["days"]) != 4):
        raise ValueError("Invalid parsed unit cache")
    days = []
    for source in data["days"]:
        row = dict(source)
        available = row.pop("graph_available")
        if type(available) is not bool or row.get("unit_no") != unit or "graph_src" in row:
            raise ValueError("Invalid parsed unit cache fields")
        row["business_date"] = date.fromisoformat(row["business_date"])
        for key in ("bb", "rb", "max_payout", "estimated_game"):
            value = row[key]
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("Invalid cached count")
        for key in ("bb_probability", "rb_probability", "combined_probability", "game_estimation_spread"):
            value = row[key]
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError("Invalid cached number")
        candidates = row["estimated_game_candidates"]
        if not isinstance(candidates, list) or any(type(v) is not int or v < 0 for v in candidates):
            raise ValueError("Invalid cached game candidates")
        for key in ("machine_name", "machine_code"):
            if row[key] is not None and not isinstance(row[key], str):
                raise ValueError("Invalid cached machine identity")
        days.append(PscubeUnitDaily(**row, graph_src=None))
    if [d.business_date for d in days] != [days[0].business_date - timedelta(days=i) for i in range(4)]:
        raise ValueError("Invalid cached day order")
    if data.get("reported_business_date") != days[0].business_date.isoformat():
        raise ValueError("Invalid cached business date")
    return PscubeUnitDetail(days, [])


def failure_row(hall: PscubeHall, entry: UnitEntry, day: date, root: Path,
                status: str, error_type: str) -> dict[str, object]:
    directory = validation_directory(hall, entry.machine_name, root)
    output = directory / f"{day:%Y%m%d}_validation.csv"
    rows = read_rows(output)
    parts = urlsplit(hall.base_url)
    context = {"hall_host": parts.hostname, "hall_path": parts.path.rstrip("/"),
               "business_date": day.isoformat(), "machine_name": entry.machine_name}
    if any(any(row[k] != value for k, value in context.items()) for row in rows):
        raise ValueError("Failure CSV context mismatch")
    old = next((r for r in rows if r["unit_no"] == entry.unit_no), None)
    if old and old["status"] == "success":
        return old  # A failed forced refresh must not erase an earlier success.
    row: dict[str, object] = {key: "" for key in FIELDS}
    if old:
        row.update(old)
    row.update(context, unit_no=entry.unit_no, status=status, error_type=error_type)
    rows = [r for r in rows if r["unit_no"] != entry.unit_no] + [row]
    write_rows(output, rows)
    return row


def dry_run(hall: PscubeHall, entries: list[UnitEntry], days: list[date], root: Path,
            *, force: bool = False) -> list[dict[str, object]]:
    saved = existing_results(hall, root)
    return [{"unit_no": u.unit_no, "machine_name": u.machine_name, "url": hall.unit_url(u.unit_no),
             "days": [{"date": day.isoformat(), "action": "skip" if not force and
                       saved.get((day, u.unit_no), {}).get("status") == "success" else "collect"}
                      for day in days]} for u in entries]


def collect_direct(collector: PscubeCollector, hall: PscubeHall, entries: list[UnitEntry],
                   days: list[date], root: Path, cache_root: Path, *,
                   force: bool = False, annotate: bool = True,
                   allow_clipped_endpoint: bool = False) -> dict[str, object]:
    started = time.monotonic()
    initial_metrics = collector.client.metrics.snapshot()
    saved = existing_results(hall, root)
    outcomes = []
    mismatches = []
    returned_dates = {}
    successful, failed, skipped = set(), set(), set()
    stopped = False
    reused_images = 0
    for entry in entries:
        pending = [day for day in days if force or saved.get((day, entry.unit_no), {}).get("status") != "success"]
        if not pending:
            skipped.add(entry.unit_no)
            outcomes.append({"unit_no": entry.unit_no, "skipped": True})
            continue
        stage = "parsed_cache"
        unit_stage = ""
        unit_rows = []
        attempt_failed = False

        def on_stage(value: str) -> None:
            nonlocal unit_stage
            unit_stage = value

        try:
            cache = cache_root / "units" / f"{entry.unit_no}.json"
            detail = None if force else load_detail(cache, hall, entry.unit_no)
            directory = validation_directory(hall, entry.machine_name, root)
            cached_days = {d.business_date for d in detail.days} if detail else set()
            can_reuse = bool(detail) and all(day in cached_days and
                (directory / "images" / f"{day:%Y%m%d}_{entry.unit_no}.png").is_file() for day in pending)
            if not can_reuse:
                stage = "unit_fetch"
                detail = collector.collect_unit(hall.unit_url(entry.unit_no), on_stage=on_stage)
                if not detail.days or any(d.unit_no != entry.unit_no for d in detail.days):
                    raise ValueError("Unit detail identity mismatch")
                save_detail(cache, hall, entry.unit_no, detail)
            returned_dates[entry.unit_no] = detail.days[0].business_date.isoformat()
            observed_name = detail.days[0].machine_name
            observed_code = detail.days[0].machine_code
            changed = (not observed_name or observed_name != entry.machine_name or
                       (entry.machine_code is not None and observed_code is not None and entry.machine_code != observed_code))
            if changed:
                mismatches.append({"unit_no": entry.unit_no, "expected_machine_name": entry.machine_name,
                                   "observed_machine_name": observed_name, "expected_machine_code": entry.machine_code,
                                   "observed_machine_code": observed_code})
                for day in pending:
                    unit_rows.append(failure_row(hall, entry, day, root, "master_mismatch", "MasterMismatch"))
                attempt_failed = True
            else:
                machine = PscubeMachine(detail.days[0].business_date, entry.machine_name, 2, entry.rate,
                                        1, entry.machine_code, [entry.unit_no], None)
                for day in pending:
                    stage = "daily_validation"
                    image = directory / "images" / f"{day:%Y%m%d}_{entry.unit_no}.png"
                    reused_images += int(not force and image.is_file())
                    output = directory / f"{day:%Y%m%d}_validation.csv"
                    report = validate_units(collector, hall.machine_list_url(), machine, day,
                                            [entry.unit_no], output, directory, force=force,
                                            annotate=annotate, detail=detail, reuse_images=not force,
                                            allow_clipped_endpoint=allow_clipped_endpoint)
                    row = next(r for r in read_rows(output) if r["unit_no"] == entry.unit_no)
                    saved[(day, entry.unit_no)] = row
                    unit_rows.append(row)
                    attempt_failed = attempt_failed or row["status"] != "success"
                    stopped = bool(report["stopped"])
                    if stopped:
                        break
        except (CollectorError, ValueError, TypeError, KeyError, OSError) as error:
            attempt_failed = True
            stopped = isinstance(error, FetchError) and error.status_code in (403, 429)
            status = "unit_fetch_failed" if stage == "unit_fetch" else "parse_failed"
            for day in pending:
                unit_rows.append(failure_row(hall, entry, day, root, status, type(error).__name__))
            outcomes.append({"unit_no": entry.unit_no, "stage": stage, "unit_stage": unit_stage,
                             "error_type": type(error).__name__, "status_code": getattr(error, "status_code", None),
                             "cause_type": getattr(error, "cause_type", None), "records": unit_rows})
        else:
            outcomes.append({"unit_no": entry.unit_no, "records": unit_rows})
        for row in unit_rows:
            saved[(date.fromisoformat(row["business_date"]), entry.unit_no)] = row
        (failed if attempt_failed else successful).add(entry.unit_no)
        # Incremental state preserves completed work if a later unit is refused.
        write_json(cache_root / "latest_progress.json", {"hall": hall.key, "outcomes": outcomes,
                                                       "master_mismatches": mismatches, "stopped": stopped})
        if stopped:
            break
    processed = successful | failed
    not_processed = [u.unit_no for u in entries if u.unit_no not in processed | skipped]
    pending_records = [{"unit_no": u.unit_no, "date": day.isoformat(),
                        "status": saved.get((day, u.unit_no), {}).get("status", "not_acquired")}
                       for u in entries for day in days
                       if saved.get((day, u.unit_no), {}).get("status") != "success"]
    write_json(cache_root / "pending.json", {"hall": hall.key, "pending": pending_records})
    request_counts = {key: value - initial_metrics[key]
                      for key, value in collector.client.metrics.snapshot().items()}
    metrics = {**request_counts, "success_units": len(successful),
               "failed_units": len(failed), "skipped_units": len(skipped),
               "elapsed_seconds": round(time.monotonic() - started, 3)}
    report = {"mode": "direct", "hall": hall.key, "dates": [d.isoformat() for d in days],
              "allow_clipped_endpoint": allow_clipped_endpoint,
              "selected_units": len(entries), "processed_units": len(processed),
              "not_processed_units": not_processed, "stopped": stopped, "metrics": metrics,
              "reused_images": reused_images, "returned_business_dates": returned_dates,
              "master_mismatches": mismatches, "outcomes": outcomes}
    write_json(cache_root / "latest_run.json", report)
    return report
