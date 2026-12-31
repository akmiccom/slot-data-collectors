import csv
from datetime import date
import json
from unittest.mock import MagicMock

import pytest

from collectors.pscube.validation import write_rows
from jobs import status_pscube_data as cli
from jobs.import_pscube_results import REQUIRED_COLUMNS
from storage.supabase import DatabaseError, DatabaseSettings, SupabaseStore
from tests.test_database_import import HALL, row

DAY = "2026-12-28"


def store():
    value = MagicMock()
    value.result_columns.return_value = REQUIRED_COLUMNS
    value.find_halls.return_value = [{"hall_id": 10, "name": HALL.name}]
    value.models.return_value = [{"model_id": 20, "name": "マイジャグラーV"}]
    value.result_rows.return_value = [{"unit_no": 100, "source": None},
                                       {"unit_no": 105, "source": "pscube"}]
    return value


def test_saved_and_db_are_distinct():
    saved = {(HALL.key, DAY): [row(), row(unit_no="0101"),
                               row(unit_no="0102", status="unit_fetch_failed"),
                               row(unit_no="0103", status="graph_low_confidence"),
                               row(unit_no="0105")]}
    db = store()
    result = cli.status_rows([HALL], [DAY], saved, {}, db)[0]
    assert result["saved"] == 5 and result["success"] == 3 and result["failed"] == 2
    assert result["db_total_units"] == 2 and result["db_matches"] == 2
    assert result["db_pscube_matches"] == 1
    assert result["unregistered"] == 3 and result["ready"] == 1
    assert result["ineligible_unregistered"] == 2
    assert result["state"] == "未成功等あり"
    db.insert_missing.assert_not_called()


def test_missing_csv_still_reads_db():
    result = cli.status_rows([HALL], [DAY], {}, {}, store())[0]
    assert result["saved"] == 0 and result["state"] == "CSVなし"
    assert result["db_total_units"] == 2 and result["db_matches"] == 0


def test_zero_bonuses_unknown_game_are_normal_pending_rows():
    saved = {(HALL.key, DAY): [row(unit_no="0101", bb="0", rb="0", estimated_game="")]}
    result = cli.status_rows([HALL], [DAY], saved, {}, store())[0]
    assert result["state"] == "回転数不明あり" and result["ready"] == 0
    assert result["invalid_rows"] == 0 and result["unknown_game_rows"] == 1


def test_db_unavailable_is_not_zero():
    db = store()
    db.result_rows.side_effect = DatabaseError(status_code=503)
    result = cli.status_rows([HALL], [DAY], {(HALL.key, DAY): [row()]}, {}, db)[0]
    assert result["saved"] == 1 and result["state"] == "DB確認失敗"
    assert result["db_matches"] is None and result["ready"] is None


def test_local_only():
    result = cli.status_rows([HALL], [DAY], {(HALL.key, DAY): [row()]}, {}, None)[0]
    assert result["saved"] == 1 and result["state"] == "DB未確認"
    assert result["db_matches"] is None


def test_aliases_and_invalid_values():
    db = store()
    db.models.return_value = [{"model_id": 9, "name": "アイムジャグラーEX-TP"}]
    saved = {(HALL.key, DAY): [row(machine_name="アイムジャグラーＥＸ", unit_no="0101")]}
    result = cli.status_rows([HALL], [DAY], saved, {}, db)[0]
    assert result["state"] == "機種対応待ち" and result["ready"] == 0
    aliases = {"アイムジャグラーＥＸ": "アイムジャグラーEX-TP"}
    result = cli.status_rows([HALL], [DAY], saved, aliases, db)[0]
    assert result["ready"] == 1 and result["state"] == "追加候補あり"
    saved[(HALL.key, DAY)][0]["estimated_game"] = ""
    result = cli.status_rows([HALL], [DAY], saved, aliases, db)[0]
    assert result["invalid_rows"] == 1 and result["ready"] == 0


def test_registered_unit_stays_registered_even_if_model_alias_is_unknown():
    db = store()
    db.models.return_value = []
    result = cli.status_rows([HALL], [DAY], {(HALL.key, DAY): [row()]}, {}, db)[0]
    assert result["db_matches"] == 1 and result["unregistered"] == 0
    assert result["state"] == "登録済"
    assert result["unresolved_models"] == [row()["machine_name"]]


def test_unknown_hall_is_unconfirmed():
    db = store()
    db.find_halls.return_value = []
    result = cli.status_rows([HALL], [DAY], {(HALL.key, DAY): [row()]}, {}, db)[0]
    assert result["state"] == "DB店舗不明" and result["db_matches"] is None
    db.result_rows.assert_not_called()


def test_missing_schema_is_not_ready_to_apply():
    db = store()
    db.result_columns.return_value = REQUIRED_COLUMNS - {"source"}
    result = cli.status_rows([HALL], [DAY], {(HALL.key, DAY): [row(unit_no="0101")]}, {}, db)[0]
    assert result["state"] == "DB列不足"
    db.result_rows.assert_called_once_with(10, DAY, include_source=False)


def test_conflicting_duplicates_and_missing_days(tmp_path):
    write_rows(tmp_path / "a/20261228_validation.csv", [row()])
    write_rows(tmp_path / "b/20261228_validation.csv", [row()])
    assert len(cli.saved_rows(tmp_path, [HALL])[(HALL.key, DAY)]) == 1
    write_rows(tmp_path / "b/20261228_validation.csv", [row(estimated_medal="111")])
    with pytest.raises(ValueError):
        cli.saved_rows(tmp_path, [HALL])


def test_reader_rejects_mixed_context(tmp_path):
    write_rows(tmp_path / "a/20261228_validation.csv", [row(), row(hall_path="/h/other")])
    with pytest.raises(ValueError):
        cli.saved_rows(tmp_path, [HALL])


@pytest.fixture
def setup_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "load_halls", lambda: {HALL.key: HALL})
    monkeypatch.setattr(cli, "load_model_aliases", lambda path: {})
    monkeypatch.setattr(cli, "resolve_dates", lambda dates: [date(2026, 12, 28)])
    write_rows(tmp_path / "input/a/20261228_validation.csv", [row()])
    args = ["--hall", HALL.key, "--input-root", str(tmp_path / "input"), "--output", str(tmp_path / "status.csv")]
    return args, tmp_path / "status.csv"


def test_cli_local_table_and_csv(setup_cli, capsys):
    args, output = setup_cli
    assert cli.main(args + ["--local-only"]) == 0
    assert "DB未確認" in capsys.readouterr().out
    with output.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["saved"] == "1" and rows[0]["db_matches"] == ""


def test_cli_db_failure_keeps_local_counts(setup_cli, monkeypatch, capsys):
    args, _ = setup_cli
    def fail(path):
        raise ValueError("private-settings")
    monkeypatch.setattr(cli.DatabaseSettings, "from_file", fail)
    assert cli.main(args + ["--format", "json"]) == 1
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["rows"][0]["saved"] == 1 and data["rows"][0]["db_matches"] is None
    assert "private-settings" not in output


def test_cli_db_read_only(setup_cli, monkeypatch, capsys):
    args, _ = setup_cli
    db = store()
    db.__enter__.return_value = db
    monkeypatch.setattr(cli.DatabaseSettings, "from_file", lambda path: DatabaseSettings("https://example.invalid", "private"))
    monkeypatch.setattr(cli, "SupabaseStore", lambda settings: db)
    assert cli.main(args + ["--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"][0]["db_matches"] == 1
    db.insert_missing.assert_not_called()


def test_status_result_read_is_get_only():
    session = MagicMock()
    response = MagicMock(status_code=200)
    response.json.return_value = [{"unit_no": 100, "source": "pscube"}]
    empty = MagicMock(status_code=200)
    empty.json.return_value = []
    session.request.side_effect = [response, empty]
    db = SupabaseStore(DatabaseSettings("https://example.invalid", "private"), session=session)
    assert db.result_rows(10, DAY) == [{"unit_no": 100, "source": "pscube"}]
    assert all(call.args[0] == "GET" for call in session.request.call_args_list)
