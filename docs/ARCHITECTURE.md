# Architecture

VRC Log Viewerは、元ログを唯一の入力事実とし、SQLite DBとCSV／PNGを再生成可能な派生物として扱います。

```mermaid
flowchart LR
    A["raw output_log"] --> P["parser"]
    Z["ZIP entries"] --> P
    B["optional backup DB"] --> R["repository adapter"]
    P --> R
    R --> S[("SQLite index")]
    S --> D["dedupe / rejoin"]
    D --> N["analytics"]
    N --> U["PySide6 UI"]
    N --> O["CSV / PNG"]
```

## 責務

| モジュール | 責務 |
| --- | --- |
| `config.py` | 追跡外データのパスと自己IDを環境変数／ローカル設定から解決 |
| `models.py` | parser、repository、analytics間のデータ契約 |
| `parser.py` | bytesのdecode、ログ行の認識、物理セッション生成 |
| `repository.py` | 入力探索、差分判定、SQLite schema、索引更新、重複除外、再接続統合 |
| `analytics.py` | 自己／他ユーザーの滞在区間、同席時間、ランキング |
| `rendering.py` | CSVとPNGの生成、クリップボード連携 |
| `table_models.py` | 大量行を表示するQt table model |
| `ui.py` | 検索条件、遅延ロード、ユーザー操作、エラー表示 |

## 索引更新

各入力はsource type、pathまたはZIP entry、ファイルサイズ、更新時刻、CRCなどで識別します。保存済みmetadataとparser versionが一致するsourceは再解析しません。parserの意味が変わった場合はversionを上げ、索引を再構築します。

更新先DBはcacheであり、元ログを削除・変更しません。公開用sample DBもGit管理せず、fixtureから再生成します。

## セッション補正

同じsource内の連続セッションを無条件に結合しません。location、時間差、終了理由、自己ユーザーの退出／再入室イベントを組み合わせ、高い確度がある場合だけlogical sessionへ統合します。分析時には境界イベントを補正しますが、CSV向けの元イベントは保持します。

## 信頼境界

- 入力ログ、ZIP、backup DBは信頼しないローカル入力として扱う
- 表示名やワールド名をファイル名に使う前に無害化する
- 個人データを含むDB／出力は常に追跡外とする
- sample fixtureは実データのマスクではなく、ゼロから作成した架空データとする
