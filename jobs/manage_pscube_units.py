"""Build/review a unit master separately from daily collection."""

import argparse
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

from collectors.pscube.client import PscubeClient
from collectors.pscube.collector import PscubeCollector
from collectors.pscube.config import get_hall
from collectors.pscube.unit_master import (MASTER_ROOT, build_master, from_json_files,
                                          master_payload, read_master, select_entries, write_json)
from common.exceptions import CollectorError
from common.logging_config import configure_logging

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PScube unit master management (offline unless --refresh)")
    parser.add_argument("--hall", required=True)
    parser.add_argument("--master", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--from-json", nargs="+", type=Path, help="All m03 pages for the explicitly selected hall")
    action.add_argument("--refresh", action="store_true", help="Explicitly fetch machine list to refresh the master")
    action.add_argument("--show", action="store_true")
    action.add_argument("--urls", action="store_true", help="Show selected unit URLs without network access")
    parser.add_argument("--units")
    parser.add_argument("--machine-names", nargs="+")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--dry-run", action="store_true", help="Preview a master update without writing")
    args = parser.parse_args(argv)
    configure_logging()
    try:
        hall = get_hall(args.hall)
        path = args.master or MASTER_ROOT / f"{hall.key}.json"
        previous = read_master(hall, path) if path.exists() else None
        metrics = None
        if args.from_json or args.refresh:
            updated = datetime.now(timezone.utc).isoformat()
            if args.from_json:
                master = from_json_files(hall, args.from_json, updated, previous)
            else:
                load_dotenv(ROOT / ".env")
                with PscubeClient(timeout=float(os.getenv("REQUEST_TIMEOUT") or "15"),
                                  request_interval=float(os.getenv("REQUEST_INTERVAL") or "1")) as client:
                    pages = list(PscubeCollector(client).iter_machine_pages(hall.machine_list_url()))
                    master = build_master(hall, pages, updated, previous)
                    metrics = client.metrics.snapshot()
            if not args.dry_run:
                write_json(path, master_payload(master))
        else:
            if previous is None:
                raise ValueError("Unit master does not exist")
            master = previous
        payload = master_payload(master)
        if args.urls:
            payload["selected"] = [{"unit_no": u.unit_no, "machine_name": u.machine_name,
                                    "url": hall.unit_url(u.unit_no)} for u in select_entries(
                                        master, units=args.units, names=args.machine_names, limit=args.limit)]
        payload.update(output=str(path), written=bool((args.from_json or args.refresh) and not args.dry_run),
                       enabled_units=sum(u.enabled for u in master.units), metrics=metrics)
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0
    except (CollectorError, ValueError, TypeError, OSError) as error:
        logging.getLogger("slot_collectors.master").error("unit_master_failed", extra={
            "source": "pscube", "stage": "unit_master", "error_type": type(error).__name__,
            "status_code": getattr(error, "status_code", None), "status": "failure"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
