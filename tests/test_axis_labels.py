"""Pillow-generated numeric labels; no Web or original graph images."""
from datetime import date
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter
import pytest
from collectors.pscube.graph import CONFIRMED_PROFILES, GraphProfile, estimate_graph
from collectors.pscube import axis_labels
from tests.test_graph import dashed_profile_fixture

DAY = date(2026, 10, 1)
TEMPLATES = json.loads((Path(__file__).parents[1] / "collectors/pscube/axis_templates.json").read_text())


def near_zero_fixture(path, *, missing_grid=False, missing_label=False, offset=0):
    profile = GraphProfile(1500, -1500, 500)
    labeled_fixture(path, profile, missing=3 if missing_label else None)
    with Image.open(path) as source:
        image = source.copy()
    draw = ImageDraw.Draw(image)
    # Replace the old trace with a near-zero trace while retaining the labels.
    draw.rectangle((80, 21, 799, 675), fill="black")
    for i,y in enumerate((20,129,238,348,457,567,676)):
        if missing_grid and i == 3:
            continue
        for x in range(80,780,10):
            draw.line((x,y,min(x+5,780),y),fill="white" if i==3 else (123,123,123))
    draw.line([(80,348+offset),(570,348+offset),(597,352+offset),(779,352+offset)],fill=(70,250,170),width=3)
    image.save(path)
    return path


def test_near_zero_trace_obscures_zero_grid(tmp_path):
    result = estimate_graph(near_zero_fixture(tmp_path/'nearzero.png'), DAY, '0112')
    assert result.horizontal_grid_y == [20,129,238,348,457,567,676]
    assert result.selected_profile == GraphProfile(1500,-1500,500)
    assert result.axis_recognition_confidence == 'high'
    assert result.estimated_medal == -18 and result.confidence == 'high'


@pytest.mark.parametrize('kwargs',[{'missing_grid':True},{'missing_label':True},{'offset':15}])
def test_near_zero_requires_remaining_grid_and_readable_labels(tmp_path,kwargs):
    result = estimate_graph(near_zero_fixture(tmp_path/'ambiguous.png',**kwargs), DAY, '0112')
    if kwargs.get('offset'):
        # A separate near-zero line must not be mistaken for an extra grid.
        assert len(result.horizontal_grid_y) == 7
        assert result.estimated_medal == -87
    else:
        assert result.estimated_medal is None


def labeled_fixture(path, profile, *, missing=None, override=None, noise=False, unreadable=False, variant=0):
    dashed_profile_fixture(path, profile.top_medal // profile.step_medal, 400)
    with Image.open(path) as source:
        image = source.copy()
    for i, y in enumerate((20,129,238,348,457,567,676)):
        if i == missing:
            continue
        value = profile.top_medal-i*profile.step_medal
        if override and i in override:
            value = override[i]
        variants = TEMPLATES[str(value)]
        rows = min(variants, key=lambda rows: len(rows[0])) if variant == "plain" else variants[variant]
        mask = Image.new("L", (len(rows[0]), len(rows)))
        mask.putdata([255*int(bit) for row in rows for bit in row])
        image.paste("white", (65-mask.width, y-mask.height//2), mask)
    if noise:
        ImageDraw.Draw(image).rectangle((3, 124, 15, 133), fill="white")
    if unreadable:
        image = image.filter(ImageFilter.GaussianBlur(3))
    image.save(path)
    return path


@pytest.mark.parametrize("profile", CONFIRMED_PROFILES)
def test_all_profiles_and_a_d_disambiguation(tmp_path, profile):
    result = estimate_graph(labeled_fixture(tmp_path/"axis.png", profile), DAY, "0001")
    assert result.selected_profile == profile
    assert result.axis_recognition_confidence == "high"
    assert [label.recognized_value for label in result.axis_labels] == [profile.top_medal-i*profile.step_medal for i in range(7)]
    assert result.estimated_medal is not None


@pytest.mark.parametrize("kwargs", [
    {"missing": 1}, {"noise": True}, {"unreadable": True},
    {"override": {1: 1500}},  # repeated/nonuniform values
    {"override": {0: 5000}},  # one A label does not override D
])
def test_failures_return_none(tmp_path, kwargs):
    result = estimate_graph(labeled_fixture(tmp_path/"bad.png", CONFIRMED_PROFILES[3], **kwargs), DAY, "0001")
    assert result.selected_profile is None
    assert result.estimated_medal is None and result.confidence == "low"
    assert result.axis_recognition_confidence == "low"
    assert result.warnings


def test_zero_line_contradiction(tmp_path):
    path = labeled_fixture(tmp_path/"zero.png", CONFIRMED_PROFILES[3])
    with Image.open(path) as source:
        image = source.copy()
    draw = ImageDraw.Draw(image)
    draw.line((79,567,780,567), fill=(123,123,123))
    draw.line((79,348,780,348), fill="white")
    image.save(path)
    result = estimate_graph(path, DAY, "0001")
    assert result.selected_profile is None and result.estimated_medal is None
    assert "axis labels inconsistent" in result.warnings


def test_unknown_mathematically_consistent_profile(tmp_path, monkeypatch):
    profile = GraphProfile(4000,-2000,1000)
    # This range is now confirmed; explicitly remove it to retain coverage of
    # mathematically consistent labels whose range has not been registered.
    monkeypatch.setattr('collectors.pscube.graph.CONFIRMED_PROFILES',
                        tuple(p for p in CONFIRMED_PROFILES if p != profile))
    result = estimate_graph(labeled_fixture(tmp_path/"unknown.png", profile), DAY, "0001")
    assert result.selected_profile is None and result.estimated_medal is None
    assert "axis profile ambiguous or unknown profile" in result.warnings


def test_plain_numeric_templates(tmp_path):
    # The narrowest label variant has no thousands separator.
    profile = CONFIRMED_PROFILES[3]
    result = estimate_graph(labeled_fixture(tmp_path/"plain.png", profile, variant="plain"), DAY, "0001")
    assert result.selected_profile == profile


def test_ten_thousand_scale_without_unit_specific_rules(tmp_path):
    profile = GraphProfile(10000, -2000, 2000)
    path = labeled_fixture(tmp_path / "large.png", profile, variant=-1)
    for unit in ("0039", "9999"):
        result = estimate_graph(path, DAY, unit)
        assert result.selected_profile == profile
        assert result.estimated_medal == 3055
        assert result.confidence == "high"
        assert [label.recognized_value for label in result.axis_labels] == [10000,8000,6000,4000,2000,0,-2000]


def test_unknown_shifted_two_thousand_scale(tmp_path):
    profile = GraphProfile(8000, -4000, 2000)
    result = estimate_graph(labeled_fixture(tmp_path / "unknown_large.png", profile), DAY, "0039")
    assert result.estimated_medal is None
    assert "axis profile ambiguous or unknown profile" in result.warnings


def test_equal_template_scores_are_ambiguous(tmp_path, monkeypatch):
    path = labeled_fixture(tmp_path/"ambiguous.png", CONFIRMED_PROFILES[3])
    templates = axis_labels._templates()
    duplicate = next(mask for value, mask in templates if value == 2500)
    monkeypatch.setattr(axis_labels, "_templates", lambda: templates + ((5000, duplicate),))
    result = estimate_graph(path, DAY, "0001")
    assert result.axis_labels[0].recognized_value is None
    assert result.selected_profile is None and result.estimated_medal is None


def test_profile_k_observed_3000_variant(tmp_path):
    profile = GraphProfile(4000,-2000,1000)
    path = labeled_fixture(tmp_path/'profile_k.png',profile,variant=-1)
    result = estimate_graph(path, DAY, '0011')
    assert [label.recognized_value for label in result.axis_labels] == [4000,3000,2000,1000,0,-1000,-2000]
    assert result.selected_profile == profile and result.confidence == 'high'


def test_profile_k_does_not_infer_missing_3000_label(tmp_path):
    path = labeled_fixture(tmp_path/'missing_k.png',GraphProfile(4000,-2000,1000),missing=1)
    result = estimate_graph(path, DAY, '0011')
    assert result.estimated_medal is None and result.confidence == 'low'


def test_profile_l_observed_negative_label_variants(tmp_path):
    profile = GraphProfile(2000,-4000,1000)
    path = labeled_fixture(tmp_path/'profile_l.png',profile,variant=-1)
    result = estimate_graph(path, DAY, '0781')
    assert [label.recognized_value for label in result.axis_labels] == [2000,1000,0,-1000,-2000,-3000,-4000]
    assert result.selected_profile == profile and result.confidence == 'high'
    assert result.estimated_medal < 0


@pytest.mark.parametrize('missing',[4,5,6])
def test_profile_l_does_not_infer_missing_negative_labels(tmp_path,missing):
    path = labeled_fixture(tmp_path/'missing_l.png',GraphProfile(2000,-4000,1000),missing=missing)
    result = estimate_graph(path, DAY, '0781')
    assert result.estimated_medal is None and result.confidence == 'low'


def test_trace_on_solid_bottom_frame_is_not_a_second_zero(tmp_path):
    profile = GraphProfile(3000,-3000,1000)
    path = labeled_fixture(tmp_path/'clipped_bottom.png',profile)
    with Image.open(path) as source:
        image = source.copy()
    draw = ImageDraw.Draw(image)
    draw.rectangle((80,21,799,675),fill='black')
    for i,y in enumerate((20,129,238,348,457,567)):
        for x in range(80,780,10):
            draw.line((x,y,min(x+5,780),y),fill='white' if i==3 else (123,123,123))
    draw.line((80,676,780,676),fill='white')
    draw.line([(80,348),(300,400),(600,600),(697,676),(779,676)],fill=(250,110,220),width=2)
    image.save(path)
    result = estimate_graph(path,DAY,'0795')
    assert result.selected_profile == profile
    assert result.zero_y == 348 and result.axis_recognition_confidence == 'high'
    assert result.estimated_medal is None and result.confidence == 'low'
    assert 'Line may be clipped vertically.' in result.warnings
    assert 'axis labels inconsistent' not in result.warnings
    accepted = estimate_graph(path,DAY,'0795',allow_clipped_endpoint=True)
    assert accepted.estimated_medal == -3000 and accepted.confidence == 'high'
    assert 'Line may be clipped vertically.' not in accepted.warnings
