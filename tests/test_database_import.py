from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from collectors.pscube.config import PscubeHall
from collectors.pscube.normalize import normalize_validation_row
from collectors.pscube.validation import FIELDS, write_rows
from common.exceptions import NormalizationError
from common.models import SlotResult
from jobs import import_pscube_results as cli
from storage.supabase import DatabaseError, DatabaseSettings, SupabaseStore

NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)
HALL = PscubeHall("sample", "Sample Hall", "sample", "https://example.invalid/h/sample/")


@pytest.mark.parametrize("codes, expected", [([0, 0, 0], 0), ([0, 2, 0], 2), ([1, 2, 0], 1)])
@pytest.mark.parametrize("apply", [False, True])
def test_batch_uses_config_and_continues_after_failure(monkeypatch, capsys, codes, expected, apply):
    monkeypatch.setattr(cli, "load_halls", lambda: dict.fromkeys(["one", "two", "three"], HALL))
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    single = MagicMock(side_effect=codes)
    monkeypatch.setattr(cli, "import_one", single)
    argv = ["--dates", "20261228,20261229", "--env-file", "explicit.env"]
    if apply:
        argv.append("--apply")
    assert cli.main(argv) == expected
    calls = [call.args[0] for call in single.call_args_list]
    assert [args.hall for args in calls] == ["one", "two", "three"]
    assert all(args.dates == ["20261228", "20261229"] and args.apply is apply
               and args.env_file == Path("explicit.env") for args in calls)
    summary = json.loads(capsys.readouterr().out)
    assert summary["reports"] == [{"hall": hall, "exit_code": code}
                                  for hall, code in zip(["one", "two", "three"], codes)]


def test_batch_resolves_default_yesterday_once(monkeypatch, capsys):
    from datetime import date
    resolve = MagicMock(return_value=[date(2026, 12, 30)])
    monkeypatch.setattr(cli, "resolve_dates", resolve)
    monkeypatch.setattr(cli, "load_halls", lambda: {"one": HALL, "two": HALL})
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    single = MagicMock(return_value=0)
    monkeypatch.setattr(cli, "import_one", single)
    assert cli.main([]) == 0
    resolve.assert_called_once_with(["前日"])
    assert all(call.args[0].dates == ["20261230"] for call in single.call_args_list)


def test_batch_output_cannot_overwrite_other_hall_plan():
    with pytest.raises(SystemExit) as error:
        cli.main(["--output", "shared.json"])
    assert error.value.code == 2


def row(**changes):
    value = {key: "" for key in FIELDS}
    value.update(hall_host="example.invalid", hall_path="/h/sample", business_date="2026-12-28",
                 machine_name="マイジャグラーＶ", unit_no="0100", bb="20", rb="10",
                 estimated_game="5000", estimated_medal="-123", max_payout="9999",
                 graph_confidence="high", status="success")
    return {**value, **changes}


def normalize(value):
    return normalize_validation_row(value, hall=HALL, hall_id=10, model_id=20, collected_at=NOW)


def test_normalize_provenance_and_values():
    result = normalize(row())
    assert isinstance(result, SlotResult)
    assert result.unit_no == 100 and result.source_unit_no == "0100"
    assert result.game == 5000 and result.game_estimated is True
    assert result.medal == -123  # never max_payout
    assert result.source == "pscube" and result.collected_at == NOW


@pytest.mark.parametrize("changes", [
    {"status": "graph_low_confidence"}, {"graph_confidence": "low"}, {"estimated_game": ""},
    {"estimated_medal": ""}, {"estimated_game": "-1"}, {"bb": "True"}, {"rb": "1.0"},
    {"unit_no": "０１００"}, {"unit_no": "0000"}, {"hall_path": "/h/other"},
    {"business_date": "20261228"}, {"machine_name": ""},
])
def test_normalize_rejects_invalid_input(changes):
    with pytest.raises(NormalizationError):
        normalize(row(**changes))


def fake_store():
    store = MagicMock()
    store.find_halls.return_value = [{"hall_id": 10, "name": HALL.name}]
    store.models.return_value = [{"model_id": 20, "name": "マイジャグラーV"}]
    store.existing_units.return_value = set()
    store.result_columns.return_value = cli.REQUIRED_COLUMNS
    return store


def test_zero_bonuses_preserve_unknown_game_and_do_not_block_other_rows():
    source = row(bb="0", rb="0", estimated_game="", estimated_medal="-364")
    result = normalize(source)
    assert result.game is None and result.game_estimated is None
    assert result.bb == result.rb == 0 and result.medal == -364
    plan = cli.build_plan(fake_store(), HALL, [source, row(unit_no="0101")], {}, NOW)
    assert plan["ready_rows"] == 2 and plan["unknown_game_rows"] == 1
    assert plan["ignored"] == {}
    assert plan["records"][0]["unit_no"] == 100
    assert plan["records"][0]["game"] is None
    assert '"game": null' in json.dumps(plan["records"])
    assert plan["records"][1]["game"] == 5000


@pytest.mark.parametrize("game", ["bad", "None", "-1", "1.0"])
def test_zero_bonuses_do_not_hide_corrupt_game(game):
    with pytest.raises(NormalizationError):
        normalize(row(bb="0", rb="0", estimated_game=game))


def test_zero_bonuses_preserve_known_game():
    assert normalize(row(bb="0", rb="0", estimated_game="0")).game == 0


def test_plan_skips_existing_and_unsuccessful():
    store = fake_store()
    store.existing_units.return_value = {100}
    plan = cli.build_plan(store, HALL, [row(), row(unit_no="0101"),
                                       row(unit_no="0102", status="no_daily_data")], {}, NOW)
    assert plan["existing_rows"] == 1 and plan["ready_rows"] == 1
    assert plan["ignored"] == {"no_daily_data": 1}
    record = plan["records"][0]
    assert record["unit_no"] == 101 and type(record["unit_no"]) is int
    assert record["game"] == 5000 and record["medal_estimated"] is False
    assert "game_estimated" not in record and "source_unit_no" not in record
    store.insert_missing.assert_not_called()


def test_no_fuzzy_model_inference_and_explicit_alias():
    store = fake_store()
    source = row(machine_name="アイムジャグラーＥＸ")
    store.models.return_value = [{"model_id": 30, "name": "アイムジャグラーEX-TP"}]
    assert cli.build_plan(store, HALL, [source], {}, NOW)["unresolved_models"] == [source["machine_name"]]
    plan = cli.build_plan(store, HALL, [source], {source["machine_name"]: "アイムジャグラーEX-TP"}, NOW)
    assert plan["records"][0]["model_id"] == 30


def test_ambiguous_master_is_not_selected():
    store = fake_store()
    store.models.return_value.append({"model_id": 21, "name": "マイジャグラーＶ"})
    assert cli.build_plan(store, HALL, [row()], {}, NOW)["unresolved_models"]


def test_input_duplicate_and_conflict():
    store = fake_store()
    plan = cli.build_plan(store, HALL, [row(), row()], {}, NOW)
    assert plan["ready_rows"] == 1 and plan["ignored"]["duplicate_input"] == 1
    with pytest.raises(ValueError):
        cli.build_plan(store, HALL, [row(), row(estimated_medal="-124")], {}, NOW)


def test_read_selected_hall_and_date(tmp_path):
    write_rows(tmp_path / "sample" / "20261228_validation.csv", [row()])
    write_rows(tmp_path / "other" / "20261228_validation.csv", [row(hall_path="/h/other")])
    assert cli.load_rows(tmp_path, HALL, ["2026-12-28"]) == [row()]
    with pytest.raises(ValueError):
        cli.load_rows(tmp_path, HALL, ["2026-12-27"])
    write_rows(tmp_path / "sample" / "20261228_validation.csv", [row(), row(hall_path="/h/other")])
    with pytest.raises(ValueError):
        cli.load_rows(tmp_path, HALL, ["2026-12-28"])


@pytest.fixture
def run_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    monkeypatch.setattr(cli, "get_hall", lambda key: HALL)
    monkeypatch.setattr(cli.DatabaseSettings, "from_file", lambda path: DatabaseSettings("https://example.invalid", "private-key"))
    store = fake_store()
    store.__enter__.return_value = store
    monkeypatch.setattr(cli, "SupabaseStore", lambda settings: store)
    write_rows(tmp_path / "input" / "machine" / "20261228_validation.csv", [row()])
    arguments = ["--hall", "sample", "--dates", "20261228", "--input-root", str(tmp_path / "input"),
                 "--output", str(tmp_path / "plan.json")]
    return store, arguments, tmp_path / "plan.json"


def test_dry_run_never_writes(run_cli, capsys):
    store, arguments, path = run_cli
    assert cli.main(arguments) == 0
    store.insert_missing.assert_not_called()
    plan = json.loads(path.read_text(encoding="utf-8"))
    assert plan["records"][0]["unit_no"] == 100
    assert "source_unit_no" not in plan["records"][0]
    assert "private-key" not in path.read_text(encoding="utf-8") + capsys.readouterr().out


@pytest.mark.parametrize("source_name,db_name,model_id", [
    ("アイムジャグラーＥＸ", "アイムジャグラーEX-TP", 9),
    ("ジャグラーガールズＳＳ", "ジャグラーガールズ", 2),
])
def test_cli_uses_confirmed_default_alias(run_cli, source_name, db_name, model_id):
    store, arguments, path = run_cli
    source = row(machine_name=source_name)
    write_rows(Path(arguments[arguments.index("--input-root") + 1]) / "machine/20261228_validation.csv", [source])
    store.models.return_value = [{"model_id": model_id, "name": db_name}]
    assert cli.main(arguments) == 0
    plan = json.loads(path.read_text(encoding="utf-8"))
    assert plan["unresolved_models"] == []
    assert plan["records"][0]["model_id"] == model_id
    store.insert_missing.assert_not_called()


def test_cli_explicit_mapping_replaces_default(run_cli, tmp_path):
    store, arguments, path = run_cli
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps({"models": {"マイジャグラーＶ": "別機種の確認用"}}), encoding="utf-8")
    store.models.return_value = [{"model_id": 31, "name": "別機種の確認用"}]
    assert cli.main(arguments + ["--mapping-file", str(mapping)]) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["records"][0]["model_id"] == 31


@pytest.mark.parametrize("block", ["schema", "model"])
def test_apply_blocks_before_any_write(run_cli, block):
    store, arguments, _ = run_cli
    if block == "schema":
        store.result_columns.return_value = cli.REQUIRED_COLUMNS - {"source"}
    else:
        store.models.return_value = []
    assert cli.main(arguments + ["--apply"]) == 2
    store.insert_missing.assert_not_called()


def test_apply_inserts_and_verifies(run_cli):
    store, arguments, _ = run_cli
    store.insert_missing.return_value = 1
    store.existing_units.side_effect = [set(), {100}]
    assert cli.main(arguments + ["--apply"]) == 0
    store.insert_missing.assert_called_once()
    record = store.insert_missing.call_args.args[0][0]
    assert record == {"hall_id": 10, "model_id": 20, "unit_no": 100, "date": "2026-12-28",
                      "game": 5000, "bb": 20, "rb": 10, "medal": -123,
                      "medal_estimated": False, "source": "pscube"}


def test_apply_verification_failure(run_cli):
    store, arguments, _ = run_cli
    assert cli.main(arguments + ["--apply"]) == 1


def response(data, status=200):
    mock = MagicMock()
    mock.status_code = status
    mock.json.return_value = data
    return mock


def test_db_session_auth_redirects_and_pagination():
    session = MagicMock()
    session.request.side_effect = [response([{"unit_no": 100}]), response([{"unit_no": 101}]), response([])]
    with SupabaseStore(DatabaseSettings("https://example.invalid", "sb_secret_private"), session=session) as store:
        assert store.existing_units(10, "2026-12-28") == {100, 101}
    assert session.request.call_args_list[1].kwargs["params"]["offset"] == "1"
    for call in session.request.call_args_list:
        assert call.kwargs["allow_redirects"] is False
        assert "Authorization" not in call.kwargs["headers"]
    session.close.assert_not_called()


def test_db_error_does_not_expose_body():
    session = MagicMock()
    session.request.return_value = response({"error": "private"}, status=403)
    store = SupabaseStore(DatabaseSettings("https://example.invalid", "secret"), session=session)
    with pytest.raises(DatabaseError) as error:
        store.models()
    assert error.value.status_code == 403 and "private" not in str(error.value)


def test_unknown_game_is_sent_as_explicit_null_with_bonus_and_medal():
    plan = cli.build_plan(fake_store(), HALL,
                          [row(bb="0", rb="0", estimated_game="", estimated_medal="-14")], {}, NOW)
    session = MagicMock()
    session.request.side_effect = [response([]), response([{"unit_no": 100}])]
    with SupabaseStore(DatabaseSettings("https://example.invalid", "synthetic-key"), session=session) as store:
        assert store.insert_missing(plan["records"]) == 1
    post = session.request.call_args
    assert post.args[0] == "POST"
    record = post.kwargs["json"][0]
    assert "game" in record and record["game"] is None
    assert record["bb"] == record["rb"] == 0 and record["medal"] == -14


def test_insert_only_and_second_run_skips():
    session = MagicMock()
    store = SupabaseStore(DatabaseSettings("https://example.invalid", "legacy-key"), session=session)
    session.request.side_effect = [response([]), response([{"unit_no": 100}]),
                                   response([{"unit_no": 100}]), response([])]
    records = [{"hall_id": 10, "model_id": 20, "unit_no": 100, "date": "2026-12-28"}]
    assert store.insert_missing(records) == 1
    assert store.insert_missing(records) == 0
    writes = [call for call in session.request.call_args_list if call.args[0] == "POST"]
    assert len(writes) == 1
    assert writes[0].kwargs["headers"]["Prefer"] == "resolution=ignore-duplicates,return=representation"
    assert writes[0].kwargs["params"]["on_conflict"] == "hall_id,model_id,unit_no,date"
    assert writes[0].kwargs["headers"]["Authorization"] == "Bearer legacy-key"


def test_db_config_from_explicit_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "wrong-project")
    path = tmp_path / "settings.env"
    path.write_text("SUPABASE_URL=https://example.invalid\nSUPABASE_SECRET_KEY=private-key\n", encoding="utf-8")
    settings = DatabaseSettings.from_file(path)
    assert settings.key == "private-key" and "private-key" not in repr(settings)
    path.write_text("SUPABASE_URL=http://example.invalid\nSUPABASE_SECRET_KEY=private-key\n", encoding="utf-8")
    with pytest.raises(ValueError):
        DatabaseSettings.from_file(path)


def test_game_estimation_flag_is_strict():
    value = normalize(row())
    with pytest.raises(ValueError):
        SlotResult(**{**asdict(value), "game_estimated": 1})
