
@REM 週一回実行 台別URL取得
python -m jobs.manage_pscube_units --refresh

@REM 毎日実行 ホール別取得
python -m jobs.validate_pscube_hall --hall yasuda9 --mode direct
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct
python -m jobs.validate_pscube_hall --hall yasuda_shimizucho --mode direct
python -m jobs.validate_pscube_hall --hall yasuda_nakajuku --mode direct
python -m jobs.validate_pscube_hall --hall yasuda_nishiikebukuro --mode direct
python -m jobs.validate_pscube_hall --hall yasuda9 --mode direct
python -m jobs.validate_pscube_hall --hall yasuda_hibarigaoka --mode direct

@REM 台別取得（特定の台・日付を指定する場合）
python -m jobs.validate_pscube_hall --hall yasuda9 --mode direct --units 0112 --dates 20261230 --force

@REM 取得済み一覧で確認するコマンド
python -m jobs.status_pscube_data --local-only

@REM 取得済み・DB登録済みを一覧で確認するコマンド
python -m jobs.status_pscube_data --env-file ../Slot-Data-Analysis/.env
@REM 取得済み・DB登録済みをホール・日付で確認するコマンド
python -m jobs.status_pscube_data --hall yasuda9 yasuda_nakajuku --dates 20261226,20261229 --env-file ../Slot-Data-Analysis/.env

@REM DB登録を一括で行うコマンド
python -m jobs.import_pscube_results --env-file ../Slot-Data-Analysis/.env --apply

@REM 日付を指定してDB登録を一括で行うコマンド
python -m jobs.import_pscube_results --env-file ../Slot-Data-Analysis/.env `
  --dates 20261228,20261229,20261230 --apply


@REM python -m jobs.manage_pscube_units --hall yasuda5 --refresh
@REM python -m jobs.manage_pscube_units --hall yasuda9 --refresh
@REM python -m jobs.manage_pscube_units --hall yasuda_nishiikebukuro --refresh
@REM python -m jobs.manage_pscube_units --hall yasuda_nakajuku --refresh
@REM python -m jobs.manage_pscube_units --hall yasuda_shimizucho --refresh
@REM python -m jobs.manage_pscube_units --hall yasuda_hibarigaoka --refresh


@REM 店・日付のCSVを探す
$hall = (Get-Content "config/pscube.json" -Raw -Encoding UTF8 |
    ConvertFrom-Json).halls |
    Where-Object { $_.key -eq "yasuda_hibarigaoka" }

$hallPath = ([uri]$hall.base_url).AbsolutePath.TrimEnd("/")

Get-ChildItem "debug/pscube/validation/*/20261229_validation.csv" |
    Where-Object {
        $row = Import-Csv $_.FullName | Select-Object -First 1
        $row.hall_path.TrimEnd("/") -eq $hallPath
    } |
    Select-Object FullName