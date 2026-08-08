# VRC Log Viewer

VRChat のローカル出力ログを差分インデックスし、インスタンス履歴・入退室・同席時間を検索／可視化するデスクトップツールです。

> [!IMPORTANT]
> このリポジトリのサンプルはすべて架空です。実際のログ、ユーザーID、ワールドID、表示名、SQLite DB、CSV、PNGは含みません。

![架空ログを読み込んだVRC Log Viewer](docs/vrc-log-viewer.png)

## できること

- 現在の raw log、保存済み raw log、本ツール専用のfiltered-log ZIP archiveをSQLiteへ差分登録
- 同じログの重複コピーを除外し、短時間の再接続を1つの論理セッションへ統合
- 期間、ワールド、インスタンス、ログ名、表示名で検索
- 入退室一覧、人数推移、滞在区間、よく会う人を表示
- CSVとPNGを保存、またはPNGをクリップボードへコピー
- parser version・ファイル情報・ZIP entry情報を使い、変更された入力だけを再解析

## この実装で見てほしい点

1. `parser.py` はログ表現を小さなドメインモデルへ変換し、文字コード差も入口で吸収します。
2. `repository.py` は raw／対応ZIP entryを同じ `SourceItem` として扱い、SQLite索引の更新、重複排除、再接続統合を担当します。
3. `analytics.py` は欠損し得る入退室イベントから滞在区間とランキングを組み立て、UIや描画から計算規則を分離しています。

詳しいデータフローは [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) を参照してください。

## 架空データで試す

Windows、Python 3.11以上を想定しています。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe scripts\rebuild_sample_index.py
```

スクリプトが最後に表示する環境変数コマンドを同じPowerShellへコピーし、次を実行します。

```powershell
.\.venv\Scripts\vrc-log-viewer.exe
```

デバッグ時は `VRCLogViewer.cmd`、コンソールを表示しない起動には `VRCLogViewer.pyw` も使えます。

## 自分のログで使う

既定では `%USERPROFILE%\AppData\LocalLow\VRChat\VRChat` の `output_log_*.txt` を読みます。配置を変える場合は次の環境変数で上書きできます。

- `VRC_LOG_VIEWER_HOME`
- `VRC_LOG_VIEWER_DATA_DIR`
- `VRC_LOG_VIEWER_CURRENT_LOG_DIR`
- `VRC_LOG_VIEWER_RAW_LOG_DIR`
- `VRC_LOG_VIEWER_ARCHIVE_DIR`
- `VRC_LOG_VIEWER_BACKUP_DB`
- `VRC_LOG_VIEWER_INDEX_DB`
- `VRC_LOG_VIEWER_OUTPUT_DIR`
- `VRC_LOG_VIEWER_CONFIG_DIR`
- `VRC_LOG_VIEWER_ME_CONFIG`
- `VRC_LOG_VIEWER_SELF_USER_ID`

自己ユーザーIDは環境変数、または `config/me.example.txt` を参考に作成した追跡外の `config/me.txt` で指定できます。未設定時は空のままで、実IDの既定値はありません。

### 対応するZIP archive

`VRC_LOG_VIEWER_ARCHIVE_DIR` から読み込むZIPは、本ツール用のfiltered-log archiveに限定しています。ZIP直下に `manifest.json` があり、`archive_version` が2以上で、ログが `filtered_logs/` 配下の `.txt` entryとして格納されている必要があります。一般的なZIPや、任意の場所へログを入れただけのZIPは索引対象になりません。構造例は `samples/archive/sample_logs.zip` と `scripts/build_sample_archive.py` を参照してください。

## プライバシー

このアプリはローカルで動作し、telemetryや外部送信機能を持ちません。ただし、生成するSQLite索引には入力元の絶対パス、表示名、ユーザーID、ワールド、時刻が入り、CSV／PNGにも活動情報が現れます。

- 実ログ、ZIP、DB、設定、出力をGitへ追加しないでください。
- 画面共有やスクリーンショットの前に表示名とワールド名を確認してください。
- 公開用デモでは `samples/` だけを入力にしてください。

CSV出力では、表計算ソフトによる数式実行を防ぐため、`=`、`+`、`-`、`@` またはASCII制御文字から始まる文字列の先頭へ安全化用の `'` を追加します。この `'` は元ログの一部ではなく、その後に続く文字列が元の値です。

`.gitignore` は代表的な個人データ形式を除外しますが、公開前の確認を置き換えるものではありません。

## 開発

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q src tests scripts
.\.venv\Scripts\python.exe scripts\smoke_sample_exports.py
```

架空sampleを使った画面画像は、索引を作成した後に次のコマンドで再生成できます。

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe scripts\capture_sample_screenshot.py
```

自動テストは parser、文字コード、ZIP構造と読込上限、差分索引、重複除外、再接続統合、期間境界と滞在区間補正、CSV安全化、一時PNG cleanup、SQLite query plan を中心に扱います。GUI操作は [docs/MANUAL_VERIFICATION.md](docs/MANUAL_VERIFICATION.md) へ記録します。

## 設計上の判断

- 元ログを加工して保存するのではなく、再生成可能なSQLite索引を派生データとして扱う
- raw fileと対応filtered-log ZIP entryを共通のsourceモデルへ正規化する
- 表示名が変わり得るため、取得できる箇所ではuser IDを同一性に使う
- 途中退出や再接続があるため、単純な最初のjoin／最後のleaveだけに依存しない
- 大規模なGUI全面改修は避け、parser／storage／analytics／rendering／UIの境界を明示する

## 既知の制約

- VRChatのログ形式変更に追従が必要です。
- ログに記録されなかったイベントを完全には復元できません。
- 自己ユーザーID未設定時、自己除外や一部の滞在推定は精度が下がります。
- 現時点の対象OSはWindowsです。
- インストーラーや実行バイナリは配布していません。

## AIの利用

初期実装および今回の公開向け整備でAI支援を利用しています。要件の採否、プライバシー境界、設計判断、テスト結果の確認、公開判断はプロジェクト所有者が担当しています。

## ライセンスと第三者ソフトウェア

このプロジェクト本体のライセンスは未選択です。公開されているコードの閲覧はできますが、再利用・改変・再配布の許諾を意味しません。

依存ソフトウェアのライセンスは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照してください。本プロジェクトはVRChat Inc.の公式製品ではなく、同社による承認・提携を示すものではありません。
