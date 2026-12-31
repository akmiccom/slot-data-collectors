# slot-data-collectors

パチスロ台データを複数のWebデータソースから取得・解析・標準化するPython基盤です。

現在は **PScube の取得経路を実サイトで検証する段階まで進んでいます**。機種一覧XHR、個別台XHR、確率からの回転数推定、グラフ画像からの差枚推定プロトタイプを実装済みです。

2026-09-22 の実サイト検証では、1店舗について機種一覧 **41機種・110台** を全3ページから取得し、サーバーの `count=41` と一致することを確認しました。個別台では BIG / REG / 3種類の確率 / 最大出玉 / グラフ参照先を取得できています。

PScubeの検証CSVから`SlotResult`への変換と、Supabaseへの追加専用登録CLIを実装しています。登録にはDB側の取得元source列の準備が必要です。回転数は既存game列、台番号は既存unit_no列の整数として保存します。HTML経由の最終標準化、複数台・複数店舗の本番収集統合、REITO収集処理は未実装です。確認できていないHTML構造やセレクタは推測で実装しません。

## 役割分担

BB・RBがともに0で回転数を復元できない行は正常な「回転数不明」として扱います。
DBのgame列へのNULL許可に合わせ、該当行はgame=NULLとして登録します。0回転への補完は行いません。

全店舗の前日分をDBへ追加する場合は
`python -m jobs.import_pscube_results --env-file ../Slot-Data-Analysis/.env --apply`
を使用します。`--hall` 省略時は `config/pscube.json` の全店舗を逐次処理し、
`--apply` を外すと登録前確認になります。詳細は[DB登録](docs/pscube/database-import.md)を参照してください。

| リポジトリ・サービス | 責務 |
| --- | --- |
| slot-data-collectors | Webからの取得・解析・標準化 |
| Supabase | データ保存・統合（将来の接続先） |
| Slot-Data-Analysis | データ分析 |
| Slot-Data-Analysis-web | Web画面・可視化 |
| Slot-Data-Analysis-DB | DB schema / migration / view / RPC管理 |

このリポジトリには分析・ランキング計算やDB書き込みを含めません。

## 構成

```text
collectors/
  __init__.py
  pscube/                  # client.py / parser.py / collector.py / inspect.py / models.py / __init__.py
  reitoweb/                # 同じ構成の未実装の骨格
common/
  __init__.py
  models.py                # dataclass SlotResultと値の検証
  normalize.py             # source固有データ → SlotResult（現時点では未実装）
  exceptions.py            # 取得・解析・標準化の例外
  logging_config.py        # JSON形式ログとURLのマスキング
jobs/
  __init__.py
  collect_pscube.py         # 通信しない設定・実装状態の確認用エントリーポイント
  inspect_pscube.py         # URLを1つ受け取る取得検証CLI
  inspect_pscube_machines.py # 機種一覧JSONの取得・検証CLI
  inspect_pscube_unit.py     # 個別台1台・4日分のJSONと回転数推定
  inspect_pscube_graph.py    # グラフ1枚の差枚推定・注釈画像
tests/
  __init__.py
  conftest.py              # テスト中の実HTTP通信を禁止
  test_models.py
  test_collectors.py
  test_inspection.py
  test_machines.py
  test_unit.py
  test_graph.py
  fixtures/               # 機密情報を除いたHTML fixtureの保存先
.env.example
.gitignore
requirements.txt
README.md
AGENTS.md               # Codex/AI開発エージェント向け作業規約
```

## Collectorの設計

```text
Web → client.fetch(url) → HTML → parser.parse(html)
    → source固有データ → normalize → SlotResult
```

- clientはHTTPのみを担当します。`requests.Session`による通常のCookie維持とセッション注入に対応します。所有するセッションはコンテキストマネージャーで閉じ、注入したセッションは呼び出し元が管理します。
- parserはレスポンス本文だけを解析し、通信しません。PScubeではHTML診断に加え、機種一覧JSON・個別台JSONを専用parserで解析します。
- normalizeはsource固有データを共通`SlotResult`へ変換する場所です。HTML/JSON解析はここに入れません。PScubeの最終マッピングはまだ未実装です。
- collectorはclientとparserを組み合わせます。PScubeでは機種一覧のページング収集まで実装済みです。今後、個別台を複数台へ展開して標準化層へ接続します。
- jobは設定読み込みと検証実行を担当します。`inspect_pscube*` 系CLIで、HTML・機種一覧・個別台・グラフを段階的に検証できます。`collect_pscube` の本番収集接続はまだ行いません。

`SlotResult`は台番号・営業日・sourceを必須とし、店舗ID・機種ID・名称・各集計値・URLは`None`を許容します。台番号は正の整数、game/bb/rbは0以上、medalは負数も許容します。boolや数値文字列は自動変換せず拒否します。営業日は`date`、取得時刻はタイムゾーン付き`datetime`で、既定はUTCです。sourceは固定列挙にせず、追加したソース名も保持します。

## 開発環境

Python 3.10以上を使用します。以下はリポジトリ直下で実行してください。
既存の`.venv`が動作する場合は作り直す必要はありません。

Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m jobs.collect_pscube --help
.\.venv\Scripts\python.exe -m jobs.collect_pscube
```

`.env`が既にある場合、コピーは省略してください。仮想環境を有効化する場合は
`.\.venv\Scripts\Activate.ps1`を実行し、以降は`python -m pytest`などを利用できます。
有効化しなくても上記の実行ファイル指定で動作します。

macOS / Linux:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
.venv/bin/python -m pytest
.venv/bin/python -m jobs.collect_pscube --help
```

既存の仮想環境が`No Python at ...`で起動しない場合は、作成元のPythonが利用できていません。
使用する仮想環境は`.venv`に統一します。起動できない`.venv`を削除してから、利用可能なPythonで上記の作成・インストール・テスト手順を実行してください。

## 環境変数と通信設定

jobはリポジトリ直下の`.env`を読み込みます。OSの環境変数を優先し、未設定・空欄は既定値を使います。

| 変数 | 既定値 | 内容 |
| --- | --- | --- |
| REQUEST_TIMEOUT | 15 | requestsのタイムアウト秒数（正の有限値） |
| REQUEST_INTERVAL | 1 | 前回リクエスト終了から次回開始までの最低間隔秒数（0以上の有限値） |

Python APIを直接使う場合は`PscubeClient(timeout=..., request_interval=...)`に渡してください。
User-Agentを設定し、逐次取得します。並列利用を想定していません。
リトライは既定で0回、`max_retries`で最大3回まで指定でき、接続エラー・タイムアウトだけを指数的な待機を挟んで再試行します。
HTTPエラー（401/403/429などを含む）は再試行しません。タイムアウトはジョブ全体の期限ではありません。

## テスト・ログ・機密情報

`python -m pytest`でモデル・HTTPモック・未実装境界・ログを検証します。実サイトへのアクセスはありません。
fixtureのHTMLは`tests/fixtures/`配下に置いてGit管理できます。一時HTML・debug・logs・`.env`・仮想環境は除外し、`.env.example`だけを共有します。

ログはloggingを使用し、source / URL / 成功・失敗 / 件数をJSON形式で記録します。
URLはoriginだけを残し、ユーザー情報・パス・クエリ・fragmentを削除します。
失敗時の件数は不明として`null`を記録します。例外本文・HTML・Cookie・ヘッダー・APIキー・DB接続文字列は記録しません。
`SlotResult.source_url`には元URLが入る想定のため、将来の保存・出力時には認証情報が含まれていないか確認が必要です。
fixtureにもCookie・トークン・個人情報や非公開データを含めないでください。

対象サイトの利用条件とアクセス可能な範囲を確認し、適切な間隔で取得します。
ログイン回避・認証突破・CAPTCHA回避・アクセス制御回避は実装しません。

## PScube検証CLIと詳細仕様

日次取得には台番号マスターを利用した直接方式を追加しました。機種一覧にアクセスせず、取得済み台・日と画像を再利用します。
既存動作の互換性のため、`--mode` 省略時は従来の一覧方式です。

```powershell
python -m jobs.manage_pscube_units --hall yasuda5 --urls --units 0091
python -m jobs.manage_pscube_units --refresh  # pscube.json の全店舗マスターを逐次更新（通信あり）
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct --dry-run
python -m jobs.validate_pscube_hall --hall yasuda5 --mode direct
```

店舗別マスターは `config/pscube_units/` にあります。YASUDA5は保存済み一覧から生成済み（250台、取得対象80台）、
他5店舗は未確認のため空です。保存JSONからの生成、明示的な一覧更新、欠損補完、アクセス回数比較は
[台番号直接取得](docs/pscube/direct-collection.md)を参照してください。直接方式の実サイト確認は利用者が実施します。

```powershell
python -m jobs.inspect_pscube "URL"
python -m jobs.inspect_pscube_machines "機種一覧URL" --save-json
python -m jobs.inspect_pscube_unit "個別台URL" --save-json
python -m jobs.inspect_pscube_unit --from-json "保存した_unit.json"
python -m jobs.inspect_pscube_graph --unit 0272 --date 20261001 --image "debug/pscube/graphs/20261001_0272.png" --annotate
```

各CLIの`--help`で引数を確認できます。グラフは確認済みの10種類の軸候補（A〜J）を扱い、ピンク・紫などの有彩色の連結線を検出します。縦軸数値の限定テンプレート照合と全ラベルの整合検証でA/Dも選択します。認識不足・矛盾・未知の軸はNoneを返します。確認した軸を`--top-medal / --bottom-medal / --step-medal`の3項目すべてで指定できます。

2026-09-21の0272は+3256枚、2026-10-01の保存画像は+1393枚と推定しました。これらは推定値で、精度保証ではありません。個別台の表示名と確認済み内部キーの両方に対応しています。

詳細は[取得とSession](docs/pscube/overview.md)、[機種一覧](docs/pscube/machine-list.md)、[個別台と回転数](docs/pscube/unit-detail.md)、[グラフ解析](docs/pscube/graph-estimation.md)、[検証記録](docs/pscube/validation.md)を参照してください。

PScube複数台差枚検証CLI `jobs.validate_pscube_units` と手入力比較値の再集計CLI `jobs.evaluate_pscube_validation` を追加済みです。選択取得・再開・CSV列・集計方法は[複数台検証の使い方](docs/pscube/validation.md#複数台検証cli)を参照してください。

店舗設定は[config/pscube.json](config/pscube.json)で管理します。`--hall`に店舗keyを指定できます。従来の`--hall-url`も利用でき、両者は相互排他です。

```powershell
python -m jobs.validate_pscube_units `
  --hall yasuda5 `
  --machine-name "マイジャグラーＶ" `
  --date 20261001 --limit 30
```

2026-10-01の30台一括実画像検証の統計、独立検証に関する制約、次回計画は[検証記録](docs/pscube/validation.md#2026-10-01-30台一括実画像検証)を参照してください。

### 店舗のジャグラー系を一括検証

```powershell
python -m jobs.validate_pscube_hall --hall yasuda5
```

店舗指定だけで、前日・全ジャグラー・全台を逐次取得し、注釈画像も保存します。
`前日`は実行時の日本時間で解決します。機種一覧の名前に「ジャグラー」を含む機種を選びます。
`--dates 20261225,20261226`や`--machine-names "マイジャグラーＶ" "ゴーゴージャグラー３"`も指定できます。
少数台で確認する場合は`--limit 3`、注釈画像が不要なら`--no-annotate`を追加します。
保存先と再開動作は単機種CLIと共通です。解析未成功・データなしは次へ進み、403/429では全体を停止します。
店舗一括CLIでは5円（rate=5.0）を除外します。同名・同機種コードが他のレート別に分かれている場合は、対象台をまとめます。
詳細は[店舗一括検証CLI](docs/pscube/validation.md#店舗一括検証cli)を参照してください。

### 保存済みCSVのDB登録

まず既存Supabaseと照合するだけのdry-runを実行します。Webの再取得は行いません。

```powershell
python -m jobs.import_pscube_results --hall yasuda5 --dates 20261225 `
  --env-file ../Slot-Data-Analysis/.env
```

`--dates`省略時は日本時間の前日です。登録予定JSONを`debug/pscube/import/`へ保存し、既存行・追加候補・未解決の機種名・不足するDB列を表示します。
必要なDB列と機種対応を確認した後、`--apply`を付けると未登録分だけ追加します。既存の台・日データは上書きしません。
接続情報は指定したファイルからだけ読み、コピーや出力をしません。
確認済みの機種名対応は`config/pscube_db_mapping.json`を自動で読み込みます。
DB側の変更は[Slot-Data-Analysis-DB](https://github.com/akmiccom/Slot-Data-Analysis-DB)で管理します。
詳細と制約は[DB登録](docs/pscube/database-import.md)を参照してください。

### 取得済み・DB登録済みの確認

```powershell
python -m jobs.status_pscube_data --env-file ../Slot-Data-Analysis/.env
```

全設定店舗について、保存されている営業日と前日の「保存・成功・未成功・DB総台数・DB一致・未登録・追加候補」を一覧表示します。
結果は`debug/pscube/status/latest.csv`にも保存します。
`--hall yasuda9 --dates 20261229`で対象を絞れます。`--local-only`ならDBに接続せず取得状況だけを確認します。
CSVがない日は「CSVなし」、DBを確認できないときは件数を`-`で表示します。
確認コマンドからWeb取得やDB登録は行いません。項目の意味は[取得・登録状況の確認](docs/pscube/database-import.md#取得登録状況の確認)を参照してください。

## データソース追加と今後

同じシステムを使う店舗は同じcollectorを共有し、店舗ごとのURLやIDは呼び出し側の設定として扱います。
PScube、REITO、その他のソースは`collectors/<source>/`でHTTP・解析・収集を分離し、共通の`SlotResult`へ変換します。
現時点では汎用基底クラスやプラグイン基盤を導入していません。

1. 許可された実際のPScube HTMLを機密情報除去済みfixtureとして用意する。
2. 店舗・機種・台番号・営業日・game/bb/rb/medalの意味、欠損表記、文字コード、必要な通常セッション操作を確認する。
3. parserとnormalizeをfixtureと期待値で実装・検証し、jobを収集用に接続する。
4. REITOの実HTMLを確認し、同じ責務分離で追加する。

未対応：取得CLIからのDB登録自動実行、既存DB行のUPDATE、Materialized View更新、GitHub Actions、Playwright/Selenium、並列大量アクセス、みんレポ既存コードの移植、分析ロジック。DB構造変更はDB管理リポジトリで扱います。
