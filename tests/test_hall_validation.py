from datetime import date, datetime
from dataclasses import replace
import json
from unittest.mock import MagicMock

import pytest

from collectors.pscube.models import PscubeMachine
from common.exceptions import FetchError
from jobs import validate_pscube_hall as cli


@pytest.fixture(autouse=True)
def keep_test_logging(monkeypatch):
    # CLI logging changes process-wide handlers; leave pytest capture intact.
    monkeypatch.setattr(cli, "configure_logging", lambda: None)


def machine(name):
    return PscubeMachine(None, name, 2, 0, 1, "sample", ["0100"], None)


def test_dates():
    assert cli.resolve_dates(["前日", "20261231,20261230"], today=date(2027, 1, 1)) == [
        date(2026, 12, 31), date(2026, 12, 30)]
    for value in ("2026121", "20260230", "", "20261225,"):
        with pytest.raises(ValueError):
            cli.resolve_dates([value])


def test_machine_selection():
    machines = [machine("マイジャグラーＶ"), machine("ｼﾞｬｸﾞﾗｰ sample"), machine("other")]
    assert cli.select_machines(machines, [cli.ALL_JUGGLERS]) == machines[:2]
    assert cli.select_machines(machines, ["other", "other"]) == machines[2:]
    for names in ([cli.ALL_JUGGLERS, "other"], ["missing"]):
        with pytest.raises(ValueError):
            cli.select_machines(machines, names)
    with pytest.raises(ValueError):
        cli.select_machines([machine("other")], [cli.ALL_JUGGLERS])


@pytest.mark.parametrize("names", [[cli.ALL_JUGGLERS], ["ジャグラーA"]])
def test_same_machine_across_rates(names):
    first = replace(machine("ジャグラーA"), rate=21.74, unit_numbers=["0100", "0101"])
    second = replace(first, rate=20.0, unit_numbers=["0208", "0209"])
    result = cli.select_machines([first, second, second], names)
    assert len(result) == 1
    assert result[0].unit_numbers == ["0100", "0101", "0208", "0209"]
    assert result[0].unit_count == 4
    assert result[0].rate is None
    assert result[0].machine_code == first.machine_code
    assert first.unit_numbers == ["0100", "0101"]


@pytest.mark.parametrize("change", [{"machine_code": "different"}, {"machine_code": None},
                                    {"cd_ps": 1}, {"business_date": date(2026, 12, 25)}])
def test_same_name_different_identity_rejected(change):
    first = machine("ジャグラーA")
    with pytest.raises(ValueError):
        cli.select_machines([first, replace(first, **change)], [cli.ALL_JUGGLERS])


@pytest.fixture
def setup_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)
    hall = MagicMock()
    hall.machine_list_url.return_value = "https://example.invalid/h/test/cgi-bin/nc-v03-001.php?cd_ps=2"
    monkeypatch.setattr(cli, "get_hall", lambda key: hall)
    client = MagicMock()
    client.return_value.__enter__.return_value.metrics.snapshot.return_value = {}
    monkeypatch.setattr(cli, "PscubeClient", client)
    collector = MagicMock()
    collector.collect_machines.return_value = [machine("ジャグラーA"), machine("ジャグラーB")]
    monkeypatch.setattr(cli, "PscubeCollector", lambda client: collector)
    validate = MagicMock()
    monkeypatch.setattr(cli, "validate_units", validate)
    return collector, validate


def args():
    return ["--hall", "sample", "--dates", "20261225,20261226", "--machine-names",
            cli.ALL_JUGGLERS, "--all-units", "--annotate"]


def report(*, failure=0, stopped=False):
    return {"processed": 1, "skipped": 0, "success": 1 - failure, "failure": failure,
            "not_processed": 0, "stopped": stopped, "output": "sample.csv"}


def test_continue_and_paths(setup_cli, capsys):
    collector, validate = setup_cli
    validate.side_effect = [report(failure=1), OSError("private"), report(), report()]
    assert cli.main(args()) == 2
    collector.collect_machines.assert_called_once()
    assert validate.call_count == 4
    calls = validate.call_args_list
    assert calls[0].args[5].parent != calls[1].args[5].parent
    assert calls[0].args[5].parent == calls[2].args[5].parent
    assert calls[0].args[5].name == "20261225_validation.csv"
    assert calls[2].args[5].name == "20261226_validation.csv"
    assert calls[0].args[4] == ["0100"]
    assert calls[0].kwargs == {"force": False, "annotate": True, "allow_clipped_endpoint": False}
    output = capsys.readouterr().out
    assert "private" not in output
    assert json.loads(output)["not_processed_combinations"] == 0


@pytest.mark.parametrize("code", [403, 429])
@pytest.mark.parametrize("raised", [False, True])
def test_access_stop(setup_cli, capsys, code, raised):
    _, validate = setup_cli
    if raised:
        validate.side_effect = FetchError("private", status_code=code)
    else:
        validate.return_value = report(failure=1, stopped=True)
    assert cli.main(args()) == 2
    assert validate.call_count == 1
    output = json.loads(capsys.readouterr().out)
    assert output["stopped"] is True
    assert output["not_processed_combinations"] == 3


def test_all_success(setup_cli, capsys):
    _, validate = setup_cli
    validate.return_value = report()
    assert cli.main(args() + ["--force"]) == 0
    assert validate.call_count == 4
    assert validate.call_args.kwargs["force"] is True


def test_machine_list_error(setup_cli):
    collector, validate = setup_cli
    collector.collect_machines.side_effect = FetchError("private", status_code=429)
    assert cli.main(args()) == 1
    validate.assert_not_called()


def test_bad_date_before_http(setup_cli):
    collector, validate = setup_cli
    arguments = args()
    arguments[3] = "20260230"
    assert cli.main(arguments) == 1
    collector.collect_machines.assert_not_called()


def test_hall_only_defaults(setup_cli, monkeypatch):
    collector, validate = setup_cli
    collector.collect_machines.return_value.append(machine("other"))
    validate.return_value = report()

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == cli.JST
            return cls(2027, 1, 1, 0, 1, tzinfo=tz)

    monkeypatch.setattr(cli, "datetime", FixedDatetime)
    assert cli.main(["--hall", "sample"]) == 0
    assert validate.call_count == 2
    for call in validate.call_args_list:
        assert call.args[3] == date(2026, 12, 31)
        assert call.args[4] == ["0100"]
        assert call.kwargs["annotate"] is True


def test_hall_excludes_five_yen_before_validation(setup_cli):
    collector, validate = setup_cli
    first = replace(machine("ジャグラーA"), rate=21.74)
    second = replace(first, rate=5.0, unit_numbers=["0208"])
    collector.collect_machines.return_value = [first, second]
    validate.return_value = report()
    assert cli.main(["--hall", "sample", "--dates", "20261225"]) == 0
    validate.assert_called_once()
    assert validate.call_args.args[4] == ["0100"]


@pytest.mark.parametrize("names", [[cli.ALL_JUGGLERS], ["ジャグラーA"]])
def test_exclude_five_yen_with_same_name(names):
    first = replace(machine("ジャグラーA"), rate=21.74)
    five_yen = replace(first, rate=5.0, unit_numbers=["0208"])
    assert cli.select_machines([five_yen, first], names) == [first]


def test_five_yen_only_machine_not_selected():
    regular = replace(machine("ジャグラーA"), rate=21.74)
    five_yen = replace(machine("ジャグラーB"), rate=5.0, unit_numbers=["0208"])
    assert cli.select_machines([regular, five_yen], [cli.ALL_JUGGLERS]) == [regular]
    for names in ([cli.ALL_JUGGLERS], [five_yen.machine_name]):
        with pytest.raises(ValueError):
            cli.select_machines([five_yen], names)


def test_default_overrides(setup_cli):
    collector, validate = setup_cli
    collector.collect_machines.return_value = [
        PscubeMachine(None, "other", 2, 0, 2, "sample", ["0100", "0101"], None)]
    validate.return_value = report()
    assert cli.main(["--hall", "sample", "--dates", "20261225", "--machine-names", "other",
                     "--limit", "1", "--no-annotate"]) == 0
    validate.assert_called_once()
    assert validate.call_args.args[3] == date(2026, 12, 25)
    assert validate.call_args.args[4] == ["0100"]
    assert validate.call_args.kwargs["annotate"] is False


def test_unit_selection_exclusive():
    with pytest.raises(SystemExit) as error:
        cli.main(["--hall", "sample", "--all-units", "--limit", "1"])
    assert error.value.code == 2
