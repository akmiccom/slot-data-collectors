from dataclasses import replace
from datetime import date
import json

import pytest

from collectors.pscube.config import PscubeHall
from collectors.pscube.models import PscubeMachine, PscubeMachinePage
from collectors.pscube.unit_master import (UnitEntry, UnitMaster, build_master, from_json_files,
                                         master_payload, read_master, select_entries, write_json)
from jobs import manage_pscube_units as cli

HALL = PscubeHall("sample", "Sample", "abc", "https://example.invalid/h/abc/")
NOW = "2026-12-31T00:00:00+00:00"


def machine(name="テストジャグラー", unit="0091", rate=21.74):
    return PscubeMachine(date(2026,12,30), name, 2, rate, 1, "sample-code", [unit], None)


def page(machines):
    return PscubeMachinePage(date(2026,12,30), len(machines), 1, 1, machines)


def test_master_roundtrip_and_target_defaults(tmp_path):
    master = build_master(HALL, [page([machine(), machine("other", "0092"),
                                      machine(unit="0093", rate=5), machine(unit="0094", rate=None)])], NOW)
    assert [u.enabled for u in master.units] == [True,False,False,False]
    path = tmp_path / "master.json"
    write_json(path, master_payload(master))
    assert read_master(HALL, path) == master
    assert HALL.unit_url(master.units[0].unit_no) == "https://example.invalid/h/abc/cgi-bin/nc-v06-001.php?cd_dai=0091"
    assert select_entries(master)[0].unit_no == "0091"


@pytest.mark.parametrize("unit", [91, True, "９１", "0091&apikey=x", "../0091", ""])
def test_unit_url_rejects_nonidentifiers(unit):
    with pytest.raises(ValueError):
        HALL.unit_url(unit)


def test_preserve_disabled_and_require_review_after_model_change():
    old = build_master(HALL, [page([machine()])], NOW)
    old = replace(old, units=[replace(old.units[0], enabled=False)])
    assert build_master(HALL, [page([machine()])], NOW, old).units[0].enabled is False
    enabled = replace(old, units=[replace(old.units[0], enabled=True)])
    assert build_master(HALL, [page([machine(name="新ジャグラー")])], NOW, enabled).units[0].enabled is False


def test_complete_pages_and_duplicates_required():
    first = PscubeMachinePage(date(2026,12,30), 2, 1, 2, [machine()])
    second = replace(first, page=2, machines=[machine(unit="0092")])
    assert len(build_master(HALL, [second, first], NOW).units) == 2
    for pages in ([first], [first, first], [first, replace(second, business_date=date(2026,12,29))],
                  [first, replace(second, machines=[machine()])]):
        with pytest.raises(ValueError):
            build_master(HALL, pages, NOW)


def test_invalid_registry_values(tmp_path):
    entry = UnitEntry("0091", "テスト", NOW, True)
    for changes in ({"enabled": 1}, {"unit_no": 91}, {"machine_name": ""}, {"updated_at": "2026-12-31"}, {"rate": True}):
        with pytest.raises(ValueError):
            replace(entry, **changes)
    path = tmp_path / "master.json"
    data = master_payload(UnitMaster("wrong", NOW, [entry]))
    write_json(path, data)
    with pytest.raises(ValueError):
        read_master(HALL, path)


def test_selection_requires_known_enabled_units():
    a = UnitEntry("0091", "A", NOW, True)
    b = replace(a, unit_no="0092", machine_name="B")
    disabled = replace(a, unit_no="0093", enabled=False)
    master = UnitMaster(HALL.key, NOW, [a,b,disabled])
    assert select_entries(master, units="0092,0091") == [b,a]
    assert select_entries(master, names=["B"]) == [b]
    for kwargs in ({"units":"91"}, {"units":"0093"}, {"units":"0091,0091"}, {"names":["missing"]}, {"limit":True}):
        with pytest.raises(ValueError):
            select_entries(master, **kwargs)


def test_json_generation_and_cli_never_fetches(monkeypatch, tmp_path, capsys):
    payload = {"YMD_biz":20261230,"count":1,"page":1,"pageMax":1,"Ki":[{
        "nmk_kisyu":"テストジャグラー","cd_ps":2,"bai":21.74,"ct_dai":1,
        "list":{"cd_kisyu":"sample","cd_dai":["0091"]}}]}
    path = tmp_path / "page.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    master = tmp_path / "master.json"
    monkeypatch.setattr(cli, "get_hall", lambda key: HALL)
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    def forbidden(*args, **kwargs):
        raise AssertionError("Offline master operation must not create an HTTP client")
    monkeypatch.setattr(cli, "PscubeClient", forbidden)
    args = ["--hall", HALL.key, "--master", str(master)]
    assert cli.main(args + ["--from-json", str(path), "--dry-run"]) == 0
    assert not master.exists()
    assert cli.main(args + ["--from-json", str(path)]) == 0
    assert cli.main(args + ["--show"]) == 0
    capsys.readouterr()
    assert cli.main(args + ["--urls", "--units", "0091"]) == 0
    assert json.loads(capsys.readouterr().out)["selected"][0]["url"] == HALL.unit_url("0091")


def test_import_keeps_only_parsed_fields(tmp_path):
    payload = {"count":1,"page":1,"pageMax":1,"Ki":[{
        "nmk_kisyu":"テストジャグラー","cd_ps":2,"bai":21.74,
        "list":{"cd_kisyu":"sample","cd_dai":["0091"]}}], "private":"fixture-secret"}
    path = tmp_path / "input.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    result = from_json_files(HALL, [path], NOW)
    assert "fixture-secret" not in json.dumps(master_payload(result))
