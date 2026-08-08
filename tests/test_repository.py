from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from vrc_log_viewer.models import SessionRow
from vrc_log_viewer import repository


def make_session(session_id: str) -> SessionRow:
    return SessionRow(
        id=session_id,
        identity_key=session_id,
        source_key="raw|test",
        source_type="raw",
        log_name="output_log_test.txt",
        start_ts="2026-01-01 00:00:00",
        end_ts="2026-01-01 01:00:00",
        end_reason="test",
        world_name="Test World",
        location="wrld_test:1",
        world_id="wrld_test",
        instance_id="1",
        player_count=1,
        event_count=1,
    )


class IndexCachePrewarmTests(unittest.TestCase):
    def setUp(self) -> None:
        repository._prewarmed_db_paths.clear()

    def tearDown(self) -> None:
        repository._prewarmed_db_paths.clear()

    def test_reads_each_index_path_only_once(self) -> None:
        path = MagicMock()
        path.resolve.return_value = Path("test/vrc_log_index.sqlite3")
        stream = path.open.return_value.__enter__.return_value
        stream.readinto.side_effect = [8, 0]

        with patch.object(repository, "INDEX_DB_PREWARM_CHUNK_SIZE", 8):
            first_read = repository.prewarm_index_db_file_cache(path)
            second_read = repository.prewarm_index_db_file_cache(path)

        self.assertEqual(8, first_read)
        self.assertEqual(0, second_read)
        path.open.assert_called_once_with("rb", buffering=0)


class StartupQueryPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        repository.init_db(self.conn)

    def tearDown(self) -> None:
        self.conn.close()

    def query_plan(self, sql: str, parameters: tuple[str, ...] = ()) -> str:
        rows = self.conn.execute(f"EXPLAIN QUERY PLAN {sql}", parameters).fetchall()
        return "\n".join(str(row[3]) for row in rows)

    def test_session_startup_query_avoids_index_scan(self) -> None:
        plan = self.query_plan(repository.SESSION_LIST_SQL)

        self.assertIn("SCAN sessions", plan)
        self.assertNotIn("idx_sessions_start", plan)

    def test_merge_metadata_query_avoids_event_index_scan(self) -> None:
        plan = self.query_plan(repository.SESSION_MERGE_METADATA_SQL, ("usr_self",))

        self.assertIn("SCAN e", plan)
        self.assertNotIn("idx_events_session_seq", plan)


class BulkEventLoadingTests(unittest.TestCase):
    def test_loads_multiple_sessions_with_one_connection(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE events (
                id INTEGER PRIMARY KEY,
                session_id TEXT,
                time_ts TEXT,
                event TEXT,
                action TEXT,
                display_name TEXT,
                user_id TEXT,
                note TEXT,
                seq INTEGER
            )
            """
        )
        conn.executemany(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (2, "b", "2026-01-01 00:00:02", "Join", "Joined", "B", "usr_b", "", 1),
                (1, "a", "2026-01-01 00:00:01", "Join", "Joined", "A", "usr_a", "", 1),
            ],
        )
        conn.commit()

        with patch.object(repository, "connect_db", return_value=conn) as connect_mock:
            result = repository.load_events_for_sessions([make_session("a"), make_session("b")])

        self.assertEqual(1, connect_mock.call_count)
        self.assertEqual(["A"], [row["display_name"] for row in result["a"]])
        self.assertEqual(["B"], [row["display_name"] for row in result["b"]])


if __name__ == "__main__":
    unittest.main()
