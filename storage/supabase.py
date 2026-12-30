"""Small REST adapter for existing masters and insert-only result persistence."""

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values
import requests

from common.exceptions import CollectorError


class DatabaseError(CollectorError):
    def __init__(self, *, status_code: int | None = None) -> None:
        super().__init__("Supabase request failed")
        self.status_code = status_code


@dataclass(frozen=True)
class DatabaseSettings:
    url: str
    key: str = field(repr=False)

    @classmethod
    def from_file(cls, path: Path) -> "DatabaseSettings":
        # An explicit file is authoritative; never mix another project's env values.
        if not path.is_file():
            raise ValueError("Database env file not found")
        values = dotenv_values(path, interpolate=False)
        url = values.get("SUPABASE_URL") or ""
        key = values.get("SUPABASE_SECRET_KEY") or values.get("SUPABASE_SERVICE_ROLE_KEY") or ""
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or parts.path not in ("", "/")
                or any(c.isspace() for c in url) or not key):
            raise ValueError("Invalid Supabase configuration")
        return cls(url.rstrip("/"), key)


class SupabaseStore:
    def __init__(self, settings: DatabaseSettings, *, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.session = session if session is not None else requests.Session()
        self._owned_session = session is None
        self._headers = {"apikey": settings.key}
        if not settings.key.startswith("sb_secret_"):
            self._headers["Authorization"] = "Bearer " + settings.key

    def __enter__(self) -> "SupabaseStore":
        return self

    def __exit__(self, *args: object) -> None:
        if self._owned_session:
            self.session.close()

    def _request(self, method: str, path: str, *, params: dict[str, str] | None = None,
                 payload: list[dict[str, object]] | None = None,
                 headers: dict[str, str] | None = None) -> object:
        try:
            response = self.session.request(method, self.settings.url + "/rest/v1/" + path,
                                            params=params, json=payload,
                                            headers={**self._headers, **(headers or {})},
                                            timeout=20, allow_redirects=False)
            if not 200 <= response.status_code < 300:
                raise DatabaseError(status_code=response.status_code)
            return response.json()
        except (requests.RequestException, ValueError):
            # Do not propagate request objects, headers, response bodies, or URLs.
            raise DatabaseError() from None

    def result_columns(self) -> set[str]:
        data = self._request("GET", "", headers={"Accept": "application/openapi+json"})
        if not isinstance(data, dict):
            raise DatabaseError()
        return set(data.get("definitions", {}).get("results", {}).get("properties", {}))

    def _select(self, table: str, params: dict[str, str]) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        offset = 0
        while True:
            page = self._request("GET", table, params={**params, "limit": "500", "offset": str(offset)})
            if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
                raise DatabaseError()
            rows.extend(page)
            if not page:
                return rows
            # Continue even if the server caps pages below the requested limit.
            offset += len(page)

    def find_halls(self, name: str) -> list[dict[str, object]]:
        return self._select("halls", {"select": "hall_id,name", "name": "eq." + name,
                                      "order": "hall_id.asc"})

    def models(self) -> list[dict[str, object]]:
        return self._select("models", {"select": "model_id,name", "order": "model_id.asc"})

    def existing_units(self, hall_id: int, day: str) -> set[int]:
        rows = self._select("results", {"select": "unit_no", "hall_id": f"eq.{hall_id}",
                                        "date": "eq." + day, "order": "unit_no.asc,model_id.asc"})
        if any(type(row.get("unit_no")) is not int for row in rows):
            raise DatabaseError()
        return {row["unit_no"] for row in rows}

    def result_rows(self, hall_id: int, day: str, *, include_source: bool = True) -> list[dict[str, object]]:
        return self._select("results", {"select": "unit_no,source" if include_source else "unit_no",
                                        "hall_id": f"eq.{hall_id}", "date": "eq." + day,
                                        "order": "unit_no.asc,model_id.asc"})

    def insert_missing(self, records: list[dict[str, object]]) -> int:
        """Do nothing on existing primary keys; never update an existing row."""
        inserted = 0
        for start in range(0, len(records), 100):
            batch = records[start:start + 100]
            # Recheck all model IDs for each hall/date immediately before writing.
            existing: dict[tuple[int, str], set[int]] = {}
            for row in batch:
                context = (row["hall_id"], row["date"])
                if context not in existing:
                    existing[context] = self.existing_units(*context)
            batch = [row for row in batch if row["unit_no"] not in existing[(row["hall_id"], row["date"])]]
            if not batch:
                continue
            data = self._request("POST", "results", payload=batch,
                                 params={"on_conflict": "hall_id,model_id,unit_no,date",
                                         "select": "hall_id,model_id,unit_no,date"},
                                 headers={"Prefer": "resolution=ignore-duplicates,return=representation"})
            if not isinstance(data, list):
                raise DatabaseError()
            inserted += len(data)
        return inserted
