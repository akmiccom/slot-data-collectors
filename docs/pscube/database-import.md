# 保存済みPScube検証CSVのDB登録

## 範囲

`jobs.import_pscube_results`は、保存済みCSVを既存Supabaseの`results`へ追加する専用CLIです。
通常実行は読み取り専用dry-runで、`--apply`がある場合だけINSERTします。取得CLIには自動接続していません。
店舗・機種マスタの新規作成、既存結果の更新・削除、スキーマ適用、MV更新、分析処理は行いません。

```powershell
python -m jobs.import_pscube_results --hall yasuda5 --dates 20261225 `
  --env-file ../Slot-Data-Analysis/.env
```

`--dates`は日本時間の`前日`が既定値で、空白・カンマ区切りの複数日も指定できます。
入力は既定で`debug/pscube/validation/*/YYYYMMDD_validation.csv`です。
`--input-root`で別の保存領域を指定できます。店舗host・path・営業日が一致するCSVを読み、混在したCSVや指定日のCSVがない場合は停止します。

## 接続情報

### 全店舗の一括登録

`--hall` を省略すると `config/pscube.json` の全店舗を設定順に処理します。
日付省略時はバッチ開始時のJST前日を全店舗に適用します。

```powershell
# 全店舗・前日分を確認（DB書込みなし）
python -m jobs.import_pscube_results --env-file ../Slot-Data-Analysis/.env

# 全店舗・前日分の未登録データを追加
python -m jobs.import_pscube_results --env-file ../Slot-Data-Analysis/.env --apply

# 複数日を一括登録
python -m jobs.import_pscube_results --dates 20261228,20261229,20261230 --env-file ../Slot-Data-Analysis/.env --apply
```

各店舗で既存の計画作成・検証・追加専用登録・登録後確認を行い、店舗ごとの結果JSONに続いて全体の終了コード一覧を表示します。
取得CSVがない店舗や未対応機種等で失敗した店舗があっても、次の店舗へ進みます。
成功済み店舗を巻き戻す全店舗トランザクションではありません。再実行時は既存行をスキップします。
終了コードは全店舗正常なら0、失敗があれば1、失敗がなく登録ブロックがあれば2です。
計画JSONは従来どおり店舗別フォルダへ保存します。単一ファイルへの `--output` は `--hall` 指定時のみ使用できます。
このコマンドは保存済みCSVを使用し、PScubeサイトからの取得は行いません。

`--env-file`に指定したファイル（省略時はこのリポジトリの`.env`）から`SUPABASE_URL`と
`SUPABASE_SECRET_KEY`（未設定なら`SUPABASE_SERVICE_ROLE_KEY`）を読みます。
OS環境変数や他の`.env`と混ぜず、指定ファイルを接続先の正本とします。
秘密値のコピー・ログ出力・JSON保存はしません。HTTPS接続・リダイレクト禁止・リトライなしです。
このCLIは開発者が管理するローカル／バックエンド処理として使用します。

## ID対応と正規化

店舗名は設定のnameとDBのhalls.nameを完全一致させ、必ず1件だけ選びます。
機種名はNFKC正規化と空白除去だけでmodels.nameと照合します。部分一致、末尾の型番除去、類似名の推測、新規マスタ登録は行いません。
複数IDへ一致する名前も未解決です。

表記差だけでは照合できない場合、対応を確認したうえでJSONを指定します。

```json
{"models": {"確認済みのPScube機種名": "対応するDB機種名"}}
```

既定で`config/pscube_db_mapping.json`を読みます。2026-12-29にユーザーが確認した
「アイムジャグラーＥＸ」→「アイムジャグラーEX-TP」を登録済みです。
2026-12-31に「ジャグラーガールズＳＳ」→「ジャグラーガールズ」も追加しました。
これは既存`Slot-Data-Analysis/config/target_models.yaml`と`scraper/preprocess_for_db.py`の
正規化規則、およびYASUDA9・ひばりヶ丘の2026-12-29同一台の既存model_id=2による対応を確認したものです。
「SS」をすべての機種名から機械的に削除する処理は追加していません。
新たな対応は確認してから設定へ追加します。未知の機種の型番違いは推測で同一扱いしません。
`--mapping-file <JSONファイル>`を指定すると、そのファイルを既定設定の代わりに使用します。

source固有の変換は`collectors/pscube/normalize.py`で行い、共通の`SlotResult`に変換します。
既存のHTML用`common.normalize.normalize_pscube`の未実装境界はそのままです。

| 入力／意味 | DB列 | 規則 |
| --- | --- | --- |
| 店舗・機種の既存ID | hall_id / model_id | 確認できたIDのみ |
| 台番号の数値 | unit_no | 既存DBのinteger契約へ明示変換 |
| 営業日 | date | YYYY-MM-DD |
| estimated_game | game | 既知の値は整数。BB=RB=0で復元不能なら登録保留 |
| bb / rb | bb / rb | 0以上の整数 |
| estimated_medal | medal | high-confidenceのグラフ由来の整数 |
| 取得元 | source | pscube |
| 差枚計算方式 | medal_estimated | false（下記の既存DB定義による） |

ユーザー確認により、DBにはgame_estimatedとsource_unit_noを追加・送信しません。
回転数の逆算処理とCSVのestimated_gameはそのままで、DBでは既存game列の値として扱います。
台番号は0100を整数100へ変換して既存unit_no列へ保存します。元の文字列はCSVに保持します。
内部`SlotResult`のsource_unit_no・game_estimatedは元情報として保持しますが、DB送信対象には含めません。
最大出玉や手入力比較値を差枚へ転記しません。欠損値の0補完もしません。
status=successかつgraph_confidence=highを対象とし、他の状態は除外件数に記録します。
対象行の必須数値・識別情報が不正なら、登録前に全体を停止します。

BB・RBがともに0でCSVのestimated_gameが空欄の場合は、正常な「回転数不明」として扱います。
内部モデルは `game=None` とし、0回転や差枚からの推測値では補完しません。BB・RB・差枚はCSVに保持します。
登録計画と状態確認の `unknown_game_rows`（表では「回転不明」）に件数を表示し、不正行には数えません。
現在のDBはAPI定義でgameが必須です（既定値0もありますが、不明値の代用には使いません）。
不明行は `ignored.game_unknown` としてDB登録を保留し、他の正常行は登録できます。
状態表示は未登録の不明行がある場合「回転数不明あり」とします。取得・画像解析の失敗ではありません。
未知の回転数を含む行をDBへ保存するには、別途DB側でNULL許容の設計変更が必要です。この修正ではスキーマを変更しません。
BBまたはRBが正なのに回転数が欠けている行、整数以外・負の回転数などは引き続き不正として検出します。

## 既存DBの確認事項と必要な変更

2026-12-29にユーザー指定の接続先を読み取り専用で確認しました。
`results`の主キーはhall_id/model_id/unit_no/dateです。
既存medal_estimated列のコメントは「ゲーム数・ボーナス回数・想定払出率から計算した差枚ならtrue、報告値またはグラフ由来ならfalse」です。
したがってグラフ推定値を保存するPScubeではfalseとします。これは差枚が完全な実測値であるという意味ではありません。

2026-12-29にユーザーの追加指示を受け、source（text、NULL許容、既定値なし）を既存DBへ追加しました。
DB管理リポジトリのmigration versionは20261229105242です。既存行の取得元を推測で埋めていません。
適用前後でYASUDA5/2026-12-25の既存56行の値が一致し、sourceはNULLのままと確認しました。
同日のdry-runは追加候補24行、不足列なし、blocked=falseでした。この列追加操作ではデータ登録は行っていません。
今回、Docker/staging検証と全体のbaseline作成は行っていません。
CLIはAPIのテーブル定義で必要列を確認し、欠けていれば`--apply`でも書き込みを止めます。

## 追加・再実行・確認

登録予定JSONは`debug/pscube/import/<hall key>/<UTC時刻>_plan.json`へ保存します。
予定JSONに秘密値や接続URLは入りません。planned_atは計画作成時刻です。
古いCSVには取得時刻がないため、現在時刻を取得時刻としてDBへ保存しません。
内部SlotResultのcollected_atには計画作成時刻を渡しますが、DB送信対象には含めません。

既存DBのhall_id/date/unit_noが一致する行は、機種IDが違っても追加しません。
入力の同じ店舗・日付・台の完全な重複は1行へまとめ、値が異なる場合は停止します。
未解決機種・不足列が1つでもある場合、同じ実行で他の候補だけを書き込むことはしません。

すべて確認できた後に同じコマンドへ`--apply`を付けます。
DBへ送る直前にも既存台を再確認し、100件ごとに`resolution=ignore-duplicates`で送信します。
既存主キーが衝突してもUPDATEは行いません。登録後は再読込して候補の台が存在することを確認します。
途中のDB障害では前のバッチが登録済みの場合がありますが、再実行時は既存分をスキップします。

既存主キーにmodel_idが含まれるため、異なるモデルIDで同じ台・日を同時登録する他ジョブとの競合を完全には直列化しません。
このCLIは逐次実行し、同じ店舗・日付を他の登録ジョブと同時に処理しないでください。

古いCSVにはレート列がなく、過去の5円データは自動判別できません。登録予定の元台番号を確認してください。
5円除外を導入した後の取得CLIでも、過去に保存済みの5円行は削除されません。

終了コードは0=計画／登録成功、2=不足列・未解決機種により登録不可、1=設定・CSV・DBエラーです。
HTTP失敗はstage・例外型・statusだけをログに出し、レスポンス本文やキーは記録しません。

## 取得・登録状況の確認

```powershell
python -m jobs.status_pscube_data --env-file ../Slot-Data-Analysis/.env
python -m jobs.status_pscube_data --hall yasuda9 yasuda_nakajuku --dates 20261226,20261229 --env-file ../Slot-Data-Analysis/.env
python -m jobs.status_pscube_data --local-only
```

店舗省略時は全設定店舗、日付省略時は対象店舗のCSVに存在する営業日と日本時間の前日を表示します。
指定日のCSVがない場合もエラー終了せず「CSVなし」の行を表示します。
表示対象外の過去にDBだけのデータがある場合は`--dates`で営業日を指定して確認できます。

| 表示列 | 意味 |
| --- | --- |
| 保存 | CSVに存在する台数。完全重複は除外し、同じ台で値が競合するCSVはエラー |
| 成功 / 未成功 | CSVのstatus=success / それ以外の件数 |
| DB総台数 | 同じ店舗・営業日のDB台数。CSVにない台や他ソースも含む |
| DB一致 | CSVと同じ店舗・営業日・台番号がDBにある件数。取得元・値が同じという意味ではない |
| 未登録 | CSVの台のうちDBに存在しない件数。取得・解析未成功も含む |
| 追加候補 | high判定・必要値・機種対応を確認できた未登録の台数 |
| 状態 | 登録済、追加候補あり、未成功等あり、機種対応待ち、DB列不足、CSVなし等 |

「追加候補」があっても、未解決機種や不足列等があれば登録CLIはその実行を止めます。
保存台がすべてDBに存在する場合は状態を「登録済」とします。未解決機種名はCSV/JSONの詳細には残ります。
店舗指定・日付指定ごとの件数表示であり、実際の設置全台を取得できた保証ではありません。
CSVの台番号文字列は保持し、DBとの照合時に既存integerキーへ変換します。
DBに複数モデルの同じ台がある場合、表示件数は台番号の重複を除いた数です。

一覧はUTF-8 BOM付きの`debug/pscube/status/latest.csv`へ保存します。`--output`で保存先を変更できます。
CSVと`--format json`ではDB一致のうちsource=pscubeの件数`db_pscube_matches`や未解決機種名等も確認できます。
既存のsource=NULLをPScubeと推測して数えることはありません。
DB障害時はローカル取得件数を残し、DB件数は空欄（画面では`-`）、JSONではnullです。
エラー本文や接続情報は表示せず、原因の例外型だけを表示します。
`--local-only`はDBに接続しません。取得CLI・登録CLIは呼び出さず、DBへの書き込み経路もありません。

## 初回dry-run

2026-12-29にYASUDA5・2026-12-25の80行を読み取り専用で照合しました。
解析未成功9行を除外。対応できた63行のうち既存48行、追加候補15行でした。
初回はアイムジャグラーEXの成功8行を、DB名EX-TPとの対応が未確認のため保留しました。
その後ユーザーが同一機種として確認し、既定の対応設定へ追加しました。
対応設定追加後のdry-runでは未解決機種0件、既存48件、追加候補23件となりました。
初回は3列の不足によりDBへ書き込みませんでした。その後ユーザー指定により必要な追加列はsourceのみへ変更しました。
この件数は実行時点のDB状態です。source列追加後の最新確認は上の適用記録を参照してください。
