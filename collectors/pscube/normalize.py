"""Normalize successful validation CSV rows without accessing the network."""

from collections.abc import Mapping
from datetime import date, datetime
import re
from urllib.parse import urlsplit

from collectors.pscube.config import PscubeHall
from common.exceptions import NormalizationError
from common.models import SlotResult


def normalize_validation_row(row: Mapping[str, str], *, hall: PscubeHall,
                             hall_id: int, model_id: int,
                             collected_at: datetime) -> SlotResult:
    """Keep the original unit string; numeric unit_no follows the existing DB contract.

    collected_at is supplied by the caller. Legacy validation CSVs do not contain
    acquisition timestamps, so the importer must not persist it as acquisition time.
    """
    try:
        if row["status"] != "success" or row["graph_confidence"] != "high":
            raise ValueError("Only successful high-confidence graphs can be normalized")
        parts = urlsplit(hall.base_url)
        if (row["hall_host"] != parts.hostname or
                row["hall_path"].rstrip("/") != parts.path.rstrip("/")):
            raise ValueError("Hall context mismatch")
        unit = row["unit_no"]
        if not re.fullmatch(r"[0-9]+", unit):
            raise ValueError("Invalid source unit")
        day = date.fromisoformat(row["business_date"])
        if day.isoformat() != row["business_date"] or not row["machine_name"].strip():
            raise ValueError("Invalid date or model name")
        values: dict[str, int | None] = {}
        for source, target in (("bb", "bb"), ("rb", "rb"), ("estimated_medal", "medal")):
            if not re.fullmatch(r"-?[0-9]+", row[source]):
                raise ValueError("Missing or invalid result value")
            values[target] = int(row[source])
        game = row["estimated_game"]
        if game == "" and values["bb"] == 0 and values["rb"] == 0:
            # Zero bonuses do not imply zero games. Preserve the unknown count.
            values["game"] = None
        elif re.fullmatch(r"-?[0-9]+", game):
            values["game"] = int(game)
        else:
            raise ValueError("Missing or invalid game count")
        return SlotResult(unit_no=int(unit), source_unit_no=unit, date=day, source="pscube",
                          hall_id=hall_id, model_id=model_id, hall_name=hall.name,
                          model_name=row["machine_name"], game_estimated=True if values["game"] is not None else None,
                          collected_at=collected_at, **values)
    except (KeyError, ValueError, TypeError):
        raise NormalizationError("Invalid PScube validation row") from None
