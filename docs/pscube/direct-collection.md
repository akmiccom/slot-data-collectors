# 台番号マスターによる直接取得

境界に接する折れ線について、画像上の終点をそのまま採用する場合は
`--allow-clipped-endpoint` を指定します。例：
`python -m jobs.validate_pscube_hall --hall yasuda_hibarigaoka --mode direct --units 0795 --dates 20261228 --allow-clipped-endpoint`
保存画像・解析キャッシュが揃っていればHTTPなしで再解析します。`--force` は画像を再取得するため不要です。

日次取得には `jobs.validate_pscube_hall --mode direct` を使用します。店舗マスター
`config/pscube.json` の `base_url` と台番号から個別台URLを生成し、機種一覧HTML・m03を取得しません。
互換性のため `--mode` 省略時は従来の `list` 方式です。直接方式から一覧方式への自動フォールバックはありません。
今回の実装はオフラインテスト済みで、直接方式の実サイト確認は利用者が行います。

## マスターの初期化・確認

`config/pscube_units/<店舗キー>.json` は `schema_version`、`hall_key`、`updated_at`、
`source_business_date`、`units` を持ちます。各台は次の項目を持ちます。

| 項目 | 意味 |
| --- | --- |
| unit_no | 先頭ゼロ付きASCII数字文字列 |
| machine_name | 一覧に記載された機種名 |
| updated_at | タイムゾーン付きISO更新日時 |
| enabled | 取得対象の真偽値 |
| machine_code | 確認済み機種コード。なければnull |
| rate | 一覧の貸出レート。なければnull |

保存済みm03 JSONの**全ページ**を指定します。ページ番号・ページ数・件数・営業日の整合と台番号の重複を検証します。
元JSONには信頼できる店舗識別子がないため、保存元の店舗を確認して `--hall` を指定してください。
ファイル名や台番号から店舗を推測しません。異なる店舗・異なる取得回のページを混ぜないでください。

```powershell
$pages = Get-ChildItem "debug/pscube/20261229_010334_6bc4e028c088_yasudaya_pscube_jp_page*.json" |
    Sort-Object Name | ForEach-Object { $_.FullName }
python -m jobs.manage_pscube_units --hall yasuda5 --from-json $pages --dry-run
python -m jobs.manage_pscube_units --hall yasuda5 --from-json $pages
python -m jobs.manage_pscube_units --hall yasuda5 --show
python -m jobs.manage_pscube_units --hall yasuda5 --urls --units 0091
```

上記操作は通信しません。初期登録では確認できたスロット全台を保存し、機種名のNFKC正規化後に
「ジャグラー」を含み、レートが既知かつ5円以外の台だけ `enabled=true` とします。
取得対象はJSONの `enabled` で管理できます。同じ機種名・コード・レートで再生成した場合は既存フラグを保持し、
入替などで識別情報が変わった既存台は無効化して確認を待ちます。一覧から消えた台は更新後のマスターに含めません。

同梱YASUDA5マスターは保存済み一覧（営業日2026-12-28）から生成した250台、対象80台です。
他5店舗は確認済み一覧がないため空です。空のマスターで日次取得しても一覧を自動取得せず終了します。
一覧を新たに取得する場合だけ、利用者が次を実行します。これは通常セッションで一覧HTMLと全m03ページにアクセスします。

```powershell
python -m jobs.manage_pscube_units --hall yasuda9 --refresh --dry-run
python -m jobs.manage_pscube_units --hall yasuda9 --refresh

# config/pscube.json の全店舗を順番に更新
python -m jobs.manage_pscube_units --refresh
```

`--refresh` で `--hall` を省略すると店舗マスターの全店舗を設定順に更新します。
同じHTTPクライアントで店舗間も通信間隔を維持します。店舗ごとの件数・成否・HTTP回数をJSONに出力し、
通常の失敗は次店舗へ進みますが、403/429では残りの店舗も停止します。完了済み店舗の保存結果は保持します。
`--dry-run` の併用では全店舗を取得して結果を表示し、マスターは書き込みません。
`--from-json`・`--show`・`--urls` は引き続き `--hall` が必要です。
全店舗更新では単一ファイル指定の `--master` は使用できません。

`--refresh --dry-run` も通信します（保存だけを省略）。日次取得とは分離し、設置変更時に実行してください。
`--master PATH` で検証用マスターを指定できます。店舗キーの不一致や整数台番号は拒否します。
URL生成は `PscubeHall.unit_url()`、マスター読込・選択は `unit_master.py` に分離しており、将来の別取得方式でも再利用できます。
ブラウザ操作や追加OCRは実装していません。

## 日次取得と再開

```powershell
# 対象と生成URLだけ確認。HTTP通信・ファイル書込みなし
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct --dry-run

# 指定台のみ、日付省略はJST前日
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct --units 0091

# 指定機種。機種名はマスター記載どおり指定
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct --machine-names "マイジャグラーＶＩ"

# enabled=trueの全台、注釈自動保存
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct

# ページが返す過去4日内の欠損を補完（営業日が範囲内かは結果で確認）
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct --dates 20261228,20261229,20261230
```

`--units` はカンマ区切り、`--machine-names` は空白区切りです。対象は有効台に限定します。
`--all-units` は省略時と同じです。`--limit N` は直接方式では選択マスター全体から先頭N台、
一覧方式では従来どおり機種ごとにN台です。`--no-annotate` で注釈保存を無効化できます。

台ごとに必要な通常HTML→m06 JSONを同じ `requests.Session` で取得します。
JSONの表示用台番号・機種名（機種コードが双方にあればコードも）をマスターと照合し、差異は
`master_mismatch` として記録します。推測でマスターを変更せず、その台のグラフ取得を行いません。
台番号不一致は既存collectorでも拒否します。

JSONが返す営業日を記録し、その営業日からの4日分を解析します。対象日が含まれなければ
`no_daily_data` とし、日付の読み替えはしません。「前日」はJSTの暦上の前日で、休業日の推測はしません。
複数日指定でも台ごとのHTML・JSONは各1回、グラフは未保存の対象日だけ取得します。
BB・RB・各確率、回転数復元、差枚推定は既存処理を使います。

既存CSVを店舗・台番号・営業日で照合し、`success` をスキップします。他の状態は再処理します。
保存済み画像と4日分の解析済みキャッシュが揃えばHTTPなしで再解析できます。
画像が一部不足する場合は通常HTML・JSONで参照先を更新し、不足画像だけ取得します。
`--force` は成功済みCSV・解析キャッシュ・画像の再利用を無効化します。
取得中の通信間隔は従来の `REQUEST_INTERVAL`、timeoutは `REQUEST_TIMEOUT` を使い、逐次処理します。
403/429では以後の台・日の通信を停止します。終了コードは正常0、設定等の失敗1、取得未成功・拒否停止2です。

## 出力・未取得管理

- `debug/pscube/validation/<従来と同じ識別子>/<YYYYMMDD>_validation.csv`：既存列を維持。DB登録・状態確認CLIでも利用可能。
- 同ディレクトリの `images/`、`annotated/`：対象日・台番号の画像。
- `debug/pscube/direct/<店舗>/units/<台番号>.json`：4日分の解析済み数値・識別情報・営業日。生HTML・生JSON・APIキー・graph URL・legendは保存しない。
- `latest_progress.json`：台ごとの処理後に保存する進捗とマスター差異。
- `pending.json`：指定日のうち成功していない台・日・状態。拒否停止後の未処理分も含む。
- `latest_run.json`：今回の結果JSON、返却営業日、差異、HTTP集計、処理時間。

CSVは各台処理後に更新します。比較用に手入力した値は既存処理に従い保持します。
レポート・キャッシュ・CSVはローカル保存し、DB登録は従来の別CLIで行います。
過去4日分のキャッシュを保持することと、全4日分を自動登録することは別です。補完したい日は `--dates` で指定します。

## アクセス回数の比較

両方式の標準出力に `metrics` を付けます。一覧方式の結果も
`debug/pscube/list/<店舗>/latest_run.json` に保存します（一覧取得自体の失敗時は標準出力で集計）。

| metrics項目 | 内容 |
| --- | --- |
| machine_list_requests | 一覧HTML + m03 JSONの送信回数 |
| unit_html_requests | 個別台HTMLの送信回数 |
| unit_json_requests | m06 JSONの送信回数 |
| graph_image_requests | graph配下の画像送信回数 |
| other_requests | 上記以外（リダイレクト先等） |
| http_requests_total | 全送信試行数。失敗も含む |
| success_units / failed_units / skipped_units | 今回の成功・未成功・全日スキップ台数。同一台の複数日は1台と数える。1日でも未成功なら未成功台 |
| elapsed_seconds | 処理時間（秒） |

通常所有セッションの送信を計測し、HTTPリダイレクトも加算します。URL・query・ヘッダーはカウンターに残しません。
比較は同じ台・日・成功状態で行ってください。リダイレクトなし、対象N台、一覧Pページ、1日につき画像1枚の場合：

| 条件 | 一覧方式 | 直接方式 |
| --- | --- | --- |
| 1日、新規取得 | 1 + P + 3N | 3N |
| 2日、新規取得 | 1 + P + 6N | 4N |
| 全対象日が成功済み | 1 + P | 0 |

削減量は1日新規で `1+P` 回、2日新規で `1+P+2N` 回です。
YASUDA5の保存一覧（P=4、対象N=80）の例では、1日245→240回、2日485→320回、全成功済み5→0回となります。
これは条件付きの計算値で、実サイト測定結果ではありません。マスター更新時の `1+P` 回は別途必要です。
必要な個別台HTML・JSONの省略や認証回避による削減は行いません。
