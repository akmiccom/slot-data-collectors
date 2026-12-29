"""Synthetic regressions for label ambiguity and visibly occluded grid lines."""

from datetime import date
from unittest.mock import MagicMock

from PIL import Image, ImageDraw
import pytest
import requests

from collectors.pscube import axis_labels
from collectors.pscube.client import PscubeClient
from collectors.pscube.graph import GraphProfile, estimate_graph
from common.exceptions import FetchError
from tests.test_axis_labels import labeled_fixture

DAY = date(2026, 12, 28)


def test_exact_shape_beats_different_nearby_numeral(monkeypatch):
    correct = Image.new("1", (7, 7), 1)
    near = correct.copy()
    near.putpixel((3, 3), 0)
    # Only 2.04% separates these candidates. A unique exact mask is decisive.
    monkeypatch.setattr(axis_labels, "_templates", lambda: ((5000, correct), (3000, near)))
    image = Image.new("RGB", (800, 100), "black")
    image.paste("white", (50, 17), correct.convert("L"))
    labels = axis_labels.recognize_axis_labels(image, 79, [20])
    assert labels[0].recognized_value == 5000


@pytest.mark.parametrize("grid_y,end_x", [(348, 510), (567, 779)])
def test_colored_line_covering_grid(tmp_path, grid_y, end_x):
    path = labeled_fixture(tmp_path / "covered.png", GraphProfile(1500, -1500, 500))
    with Image.open(path) as source:
        image = source.copy()
    draw = ImageDraw.Draw(image)
    # Rebuild the plot using generated pixels; retain the numeric labels.
    draw.rectangle((79, 20, 780, 676), fill="black")
    draw.line((79, 20, 79, 676), fill=(140, 140, 140))
    for y in (20, 129, 238, 348, 457, 567, 676):
        for x in range(79, 780, 10):
            draw.line((x, y, min(x + 5, 780), y), fill="white" if y == 348 else (123,123,123))
    draw.line((79,676,780,676), fill="white")
    points = ([(79,348),(end_x,348),(779,400)] if grid_y == 348
              else [(79,348),(500,567),(779,567)])
    draw.line(points, fill=(255, 204, 82), width=3)
    image.save(path)
    result = estimate_graph(path, DAY, "0001")
    assert len(result.horizontal_grid_y) == 7
    assert result.selected_profile == GraphProfile(1500, -1500, 500)
    assert result.estimated_medal is not None


def test_fully_missing_gray_grid_is_not_invented(tmp_path):
    path = labeled_fixture(tmp_path / "missing.png", GraphProfile(1500,-1500,500))
    with Image.open(path) as source:
        image = source.copy()
    draw = ImageDraw.Draw(image)
    draw.line((80, 129, 780, 129), fill=(255,204,82), width=3)
    image.save(path)
    result = estimate_graph(path, DAY, "0001")
    assert result.estimated_medal is None
    assert len(result.horizontal_grid_y) == 6


@pytest.mark.parametrize("error", [requests.Timeout, requests.ConnectionError])
def test_transport_error_retains_only_cause_type(error):
    session = MagicMock(spec=requests.Session)
    session.get.side_effect = error("private-secret")
    with PscubeClient(session=session, request_interval=0) as client:
        with pytest.raises(FetchError) as caught:
            client.fetch("https://example.invalid/")
    assert caught.value.cause_type == error.__name__
    assert "private-secret" not in str(caught.value)


def test_http_error_retains_status_without_request_details():
    session = MagicMock(spec=requests.Session)
    response = requests.Response()
    response.status_code = 503
    session.get.return_value.__enter__.return_value.raise_for_status.side_effect = requests.HTTPError(
        "private-secret", response=response)
    with PscubeClient(session=session, request_interval=0) as client:
        with pytest.raises(FetchError) as caught:
            client.fetch("https://example.invalid/")
    assert caught.value.status_code == 503
    assert caught.value.cause_type == "HTTPError"
    assert "private-secret" not in str(caught.value)
