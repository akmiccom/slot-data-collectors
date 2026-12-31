"""HTTP attempt counters without request URLs, headers, or payloads."""

from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

import requests


@dataclass
class RequestMetrics:
    machine_list_requests: int = 0
    unit_html_requests: int = 0
    unit_json_requests: int = 0
    graph_image_requests: int = 0
    other_requests: int = 0
    http_requests_total: int = 0

    def record(self, url: str) -> None:
        path = urlsplit(url).path
        if path.endswith(("/nc-v03-001.php", "/nc-m03-001.php")):
            field = "machine_list_requests"
        elif path.endswith("/nc-v06-001.php"):
            field = "unit_html_requests"
        elif path.endswith("/nc-m06-001.php"):
            field = "unit_json_requests"
        elif "/graph/" in path:
            field = "graph_image_requests"
        else:
            field = "other_requests"
        setattr(self, field, getattr(self, field) + 1)
        self.http_requests_total += 1

    def snapshot(self) -> dict[str, int]:
        return asdict(self)


class MeteredSession(requests.Session):
    """Count actual send attempts, including redirects and failed connections."""

    def __init__(self, metrics: RequestMetrics) -> None:
        super().__init__()
        self.metrics = metrics

    def send(self, request: requests.PreparedRequest, **kwargs: object) -> requests.Response:
        self.metrics.record(request.url or "")
        return super().send(request, **kwargs)
