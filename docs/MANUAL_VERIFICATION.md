# Manual verification

自動テストとGUI操作を区別して記録します。公開用確認では必ず `samples/` の架空データだけを使用します。

## Environment

- OS: Windows 11
- Python: 3.13.5
- PySide6: 6.10.1
- Matplotlib: 3.10.3
- Revision: この文書を含むリビジョン
- Date: 2026-08-08

## Automated checks

| Check | Result | Notes |
| --- | --- | --- |
| `compileall` | Pass | `python -B -m compileall -q src tests scripts` |
| unit tests | Pass | 47 tests、0 failures |
| GUI module import | Pass | PySide6へ移行後、windowを開かずimport |
| sample index rebuild | Pass | 2 sources parsed、0 failures、2 physical sessions、8 events |
| offscreen render | Pass | 架空indexだけを使い `docs/vrc-log-viewer.png` を生成 |
| sample exports | Pass | events／presence CSV、occupancy／gantt PNGをtempへ生成 |

## GUI checks

| Flow | Result | Notes |
| --- | --- | --- |
| sample raw／ZIPから索引を作成 | Pass | 再構築scriptで確認。実データ不使用 |
| 期間・world・user検索 | Not run | |
| セッション詳細と入退室表示 | Not run | |
| CSV保存 | Pass (core) | GUI dialog以外の出力処理をtempで確認 |
| 人数推移PNG保存／コピー | Partial | PNG保存処理はPass、clipboard操作は未確認 |
| 滞在区間とランキング | Not run | |
| 2重起動時の既存window通知 | Not run | |

未確認項目をPassとして扱いません。確認後は実行環境、commit、入力fixture、結果を更新します。
