"""Read-only comparison of local validation CSVs and the existing database."""

import argparse
from collections import defaultdict
import csv
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
import unicodedata
from urllib.parse import urlsplit

from collectors.pscube.config import load_halls, PscubeHall
from collectors.pscube.normalize import normalize_validation_row
from collectors.pscube.validation import read_rows
from common.exceptions import CollectorError, NormalizationError
from jobs.import_pscube_results import canonical_name, load_model_aliases, REQUIRED_COLUMNS
from jobs.validate_pscube_hall import resolve_dates
from storage.supabase import DatabaseSettings, SupabaseStore

ROOT = Path(__file__).resolve().parents[1]


def saved_rows(root: Path, halls: list[PscubeHall]) -> dict[tuple[str, str], list[dict[str, str]]]:
    contexts = {(urlsplit(h.base_url).hostname, urlsplit(h.base_url).path.rstrip("/")): h.key for h in halls}
    grouped: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    seen: dict[tuple[str, str, int], dict[str, str]] = {}
    for path in sorted(root.glob("*/*_validation.csv")):
        batch = read_rows(path)
        if len({(r["hall_host"], r["hall_path"].rstrip("/"), r["business_date"]) for r in batch}) > 1:
            raise ValueError("Mixed CSV context")
        for row in batch:
            hall = contexts.get((row["hall_host"], row["hall_path"].rstrip("/")))
            if hall is None:
                continue
            day = date.fromisoformat(row["business_date"])
            if path.name != f"{day:%Y%m%d}_validation.csv" or day.isoformat() != row["business_date"]:
                raise ValueError("CSV business date mismatch")
            unit = row["unit_no"]
            if not unit.isascii() or not unit.isdigit() or int(unit) <= 0:
                raise ValueError("Invalid saved unit")
            identity = (hall, day.isoformat(), int(unit))
            if identity in seen:
                if seen[identity] != row:
                    raise ValueError("Conflicting saved rows for one hall/date/unit")
                continue
            seen[identity] = row
            grouped[(hall, day.isoformat())].append(row)
    return dict(grouped)


def status_rows(halls: list[PscubeHall], days: list[str],
                saved: dict[tuple[str, str], list[dict[str, str]]],
                aliases: dict[str, str], store: SupabaseStore | None) -> list[dict[str, object]]:
    columns = store.result_columns() if store else set()
    models: dict[str, list[int]] = defaultdict(list)
    if store:
        for row in store.models():
            if type(row.get("model_id")) is not int or not isinstance(row.get("name"), str):
                raise ValueError("Invalid DB model")
            models[canonical_name(row["name"])].append(row["model_id"])
    output = []
    now = datetime.now(timezone.utc)
    for hall in halls:
        matches = store.find_halls(hall.name) if store else []
        hall_id = matches[0]["hall_id"] if len(matches) == 1 and type(matches[0].get("hall_id")) is int else None
        for day in days:
            rows = saved.get((hall.key, day), [])
            result: dict[str, object] = {
                "hall": hall.key, "hall_name": hall.name, "date": day,
                "saved": len(rows), "success": sum(r["status"] == "success" for r in rows),
                "failed": sum(r["status"] != "success" for r in rows),
                "db_total_units": None, "db_matches": None, "db_pscube_matches": None,
                "unregistered": None, "ready": None, "ineligible_unregistered": None,
                "unresolved_models": [], "invalid_rows": 0, "unknown_game_rows": 0,
                "state": "CSVなし" if not rows else "DB未確認",
            }
            if not store or hall_id is None:
                if store:
                    result["state"] = "DB店舗不明"
                output.append(result)
                continue
            try:
                db_rows = store.result_rows(hall_id, day, include_source="source" in columns)
                if any(type(r.get("unit_no")) is not int for r in db_rows):
                    raise ValueError("Invalid DB unit")
            except (CollectorError, ValueError) as error:
                result.update(state="DB確認失敗", db_error_type=type(error).__name__)
                output.append(result)
                continue
            db_units = {r["unit_no"] for r in db_rows}
            db_pscube = {r["unit_no"] for r in db_rows if r.get("source") == "pscube"}
            units = {int(r["unit_no"]) for r in rows}
            unresolved = set()
            ready = set()
            invalid = 0
            unknown_game = 0
            unknown_game_units = set()
            for row in rows:
                if row["status"] != "success" or row["graph_confidence"] != "high":
                    continue
                name = aliases.get(row["machine_name"], row["machine_name"])
                ids = models.get(canonical_name(name), [])
                if len(ids) != 1:
                    unresolved.add(row["machine_name"])
                    continue
                try:
                    normalized = normalize_validation_row(row, hall=hall, hall_id=hall_id,
                                                          model_id=ids[0], collected_at=now)
                except NormalizationError:
                    invalid += 1
                    continue
                unknown_game += int(normalized.game is None)
                if normalized.game is None:
                    unknown_game_units.add(normalized.unit_no)
                    continue
                if normalized.unit_no not in db_units:
                    ready.add(normalized.unit_no)
            unregistered = units - db_units
            state = "確認済"
            if not rows:
                state = "CSVなし"
            elif not unregistered:
                state = "登録済"
            elif REQUIRED_COLUMNS - columns:
                state = "DB列不足"
            elif unresolved:
                state = "機種対応待ち"
            elif invalid:
                state = "不正行あり"
            elif unregistered & unknown_game_units:
                state = "回転数不明あり"
            elif unregistered - ready:
                state = "未成功等あり"
            elif ready:
                state = "追加候補あり"
            else:
                state = "登録済"
            result.update(db_total_units=len(db_units), db_matches=len(units & db_units),
                          db_pscube_matches=len(units & db_pscube), unregistered=len(unregistered),
                          ready=len(ready), ineligible_unregistered=len(unregistered - ready),
                          unresolved_models=sorted(unresolved), invalid_rows=invalid,
                          unknown_game_rows=unknown_game, state=state)
            output.append(result)
    return output


def render_table(rows: list[dict[str, object]]) -> str:
    fields = [("hall", "店舗key"), ("date", "営業日"), ("saved", "保存"), ("success", "成功"),
              ("failed", "未成功"), ("db_total_units", "DB総台数"), ("db_matches", "DB一致"),
              ("unregistered", "未登録"), ("ready", "追加候補"),
              ("unknown_game_rows", "回転不明"), ("state", "状態")]
    matrix = [[title for _, title in fields]] + [["-" if row[key] is None else str(row[key]) for key, _ in fields] for row in rows]
    def width(value: str) -> int:
        return sum(2 if unicodedata.east_asian_width(c) in ("F", "W") else 1 for c in value)
    widths = [max(width(row[i]) for row in matrix) for i in range(len(fields))]
    return "\n".join("  ".join(value + " " * (widths[i] - width(value)) for i, value in enumerate(row)) for row in matrix)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only CSV/DB status by hall and date")
    parser.add_argument("--hall", nargs="+", help="Hall keys (default: all configured halls)")
    parser.add_argument("--dates", nargs="+", help="前日 or YYYYMMDD (default: saved dates and yesterday)")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--mapping-file", type=Path, default=ROOT / "config/pscube_db_mapping.json")
    parser.add_argument("--input-root", type=Path, default=ROOT / "debug/pscube/validation")
    parser.add_argument("--output", type=Path, default=ROOT / "debug/pscube/status/latest.csv")
    parser.add_argument("--local-only", action="store_true", help="Show saved CSV status without DB access")
    parser.add_argument("--format", choices=("table", "json"), default="table")
    args = parser.parse_args(argv)
    try:
        configured = load_halls()
        halls = [configured[key] for key in dict.fromkeys(args.hall)] if args.hall else list(configured.values())
        saved = saved_rows(args.input_root, halls)
        days = ([day.isoformat() for day in resolve_dates(args.dates)] if args.dates else
                sorted({day for _, day in saved} | {resolve_dates(["前日"])[0].isoformat()}))
        aliases = load_model_aliases(args.mapping_file)
        db_error = None
        rows = status_rows(halls, days, saved, aliases, None)
        if not args.local_only:
            try:
                with SupabaseStore(DatabaseSettings.from_file(args.env_file)) as store:
                    rows = status_rows(halls, days, saved, aliases, store)
            except (CollectorError, ValueError, OSError) as error:
                db_error = type(error).__name__
                for row in rows:
                    row["state"] = "DB確認失敗" if row["saved"] else "CSVなし・DB未確認"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
            writer.writeheader()
            writer.writerows(rows)
        if args.format == "json":
            sys.stdout.write(json.dumps({"rows": rows, "db_error_type": db_error, "output": str(args.output)}, ensure_ascii=False, indent=2) + "\n")
        else:
            sys.stdout.write(render_table(rows) + "\n\n")
            sys.stdout.write("DB一致=保存CSVと同じ店・日・台がDBに存在する件数（取得元・値の一致を保証しません）。\n")
            sys.stdout.write("追加候補=解析・機種対応が確認できた未登録台。状態が機種対応待ち等の場合、登録CLIは停止します。\n")
            sys.stdout.write(f"CSV: {args.output}\n")
            if db_error:
                sys.stdout.write(f"DB未確認: --env-file と接続を確認してください（{db_error}）。\n")
        return 1 if db_error or any(row["state"] in ("DB確認失敗", "DB店舗不明") for row in rows) else 0
    except (CollectorError, ValueError, OSError, KeyError) as error:
        sys.stderr.write(f"Status check failed ({type(error).__name__}).\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
