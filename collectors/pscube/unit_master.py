"""Offline unit registry and machine-list conversion; no transport dependencies."""

from dataclasses import asdict, dataclass
from datetime import date, datetime
import json
import math
import os
from pathlib import Path
import tempfile
import unicodedata

from collectors.pscube.config import PscubeHall
from collectors.pscube.models import PscubeMachinePage
from collectors.pscube.parser import parse_machine_page

MASTER_ROOT = Path(__file__).resolve().parents[2] / "config/pscube_units"


def timestamp(value: object) -> str:
    if not isinstance(value, str) or datetime.fromisoformat(value).utcoffset() is None:
        raise ValueError("Expected an aware ISO timestamp")
    return value


@dataclass(frozen=True)
class UnitEntry:
    unit_no: str
    machine_name: str
    updated_at: str
    enabled: bool
    machine_code: str | None = None
    rate: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.unit_no, str) or not self.unit_no.isascii() or not self.unit_no.isdigit():
            raise ValueError("Invalid unit number")
        if not isinstance(self.machine_name, str) or not self.machine_name.strip():
            raise ValueError("Missing machine name")
        timestamp(self.updated_at)
        if type(self.enabled) is not bool:
            raise ValueError("enabled must be boolean")
        if self.machine_code is not None and not isinstance(self.machine_code, str):
            raise ValueError("Invalid machine code")
        if self.rate is not None and (type(self.rate) not in (int, float) or not math.isfinite(self.rate) or self.rate < 0):
            raise ValueError("Invalid rate")


@dataclass(frozen=True)
class UnitMaster:
    hall_key: str
    updated_at: str
    units: list[UnitEntry]
    source_business_date: str | None = None


def read_master(hall: PscubeHall, path: Path | None = None) -> UnitMaster:
    data = json.loads((path or MASTER_ROOT / f"{hall.key}.json").read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1 or data.get("hall_key") != hall.key
            or not isinstance(data.get("units"), list)):
        raise ValueError("Invalid unit master or hall mismatch")
    updated = timestamp(data.get("updated_at"))
    try:
        units = [UnitEntry(**row) for row in data["units"]]
    except TypeError:
        raise ValueError("Invalid master unit structure") from None
    if len({int(u.unit_no) for u in units}) != len(units):
        raise ValueError("Duplicate master unit")
    source_day = data.get("source_business_date")
    if source_day is not None and (not isinstance(source_day, str) or date.fromisoformat(source_day).isoformat() != source_day):
        raise ValueError("Invalid master source business date")
    return UnitMaster(hall.key, updated, units, source_day)


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def master_payload(master: UnitMaster) -> dict[str, object]:
    return {"schema_version": 1, **asdict(master)}


def build_master(hall: PscubeHall, pages: list[PscubeMachinePage], updated_at: str,
                 previous: UnitMaster | None = None) -> UnitMaster:
    timestamp(updated_at)
    if not pages:
        raise ValueError("No machine pages supplied")
    pages = sorted(pages, key=lambda p: p.page)
    first = pages[0]
    if ([p.page for p in pages] != list(range(1, max(1, first.page_max) + 1))
            or any((p.page_max, p.count, p.business_date) != (first.page_max, first.count, first.business_date) for p in pages)
            or sum(len(p.machines) for p in pages) != first.count):
        raise ValueError("Missing, duplicate, or inconsistent machine pages")
    old = {u.unit_no: u for u in previous.units} if previous else {}
    entries: dict[int, UnitEntry] = {}
    for page in pages:
        for machine in page.machines:
            if machine.cd_ps != 2:
                raise ValueError("Only confirmed slot machines can initialize this master")
            for unit in machine.unit_numbers:
                prior = old.get(unit)
                enabled = ("ジャグラー" in unicodedata.normalize("NFKC", machine.machine_name)
                           and machine.rate is not None and machine.rate != 5.0)
                if prior:
                    same = (prior.machine_name, prior.machine_code, prior.rate) == (machine.machine_name, machine.machine_code, machine.rate)
                    enabled = prior.enabled if same else False
                entry = UnitEntry(unit, machine.machine_name, updated_at, enabled, machine.machine_code, machine.rate)
                if int(unit) in entries:
                    raise ValueError("Duplicate unit across machine rows")
                entries[int(unit)] = entry
    return UnitMaster(hall.key, updated_at, list(entries.values()),
                      first.business_date.isoformat() if first.business_date else None)


def from_json_files(hall: PscubeHall, paths: list[Path], updated_at: str,
                    previous: UnitMaster | None = None) -> UnitMaster:
    # The source m03 JSON has no reliable hall binding. The operator supplies
    # --hall explicitly; file names/other stores' units are never used to guess it.
    pages = [parse_machine_page(json.loads(p.read_text(encoding="utf-8"))) for p in paths]
    return build_master(hall, pages, updated_at, previous)


def select_entries(master: UnitMaster, *, units: str | None = None,
                   names: list[str] | None = None, limit: int | None = None) -> list[UnitEntry]:
    selected = [u for u in master.units if u.enabled]
    if names and "店舗にある全ジャグラー" in names:
        if names != ["店舗にある全ジャグラー"]:
            raise ValueError("The all-Juggler selection cannot be combined with names")
        selected = [u for u in selected if "ジャグラー" in unicodedata.normalize("NFKC", u.machine_name)]
        names = None
    if names:
        missing = set(names) - {u.machine_name for u in selected}
        if missing:
            raise ValueError("Requested machine is absent from enabled units")
        selected = [u for u in selected if u.machine_name in names]
    if units is not None:
        requested = units.split(",")
        if len(set(requested)) != len(requested) or not set(requested) <= {u.unit_no for u in selected}:
            raise ValueError("Units must exist and be enabled in the selected master")
        by_unit = {u.unit_no: u for u in selected}
        selected = [by_unit[unit] for unit in requested]
    if limit is not None:
        if type(limit) is not int or limit <= 0:
            raise ValueError("limit must be a positive integer")
        selected = selected[:limit]
    if not selected:
        raise ValueError("No enabled units; initialize or review the unit master first")
    return selected
