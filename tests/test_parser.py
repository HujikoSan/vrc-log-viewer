from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from vrc_log_viewer.analytics import build_player_intervals
from vrc_log_viewer.models import SessionRow
from vrc_log_viewer.parser import decode_text, parse_log_text


WORLD_ID = "wrld_00000000-0000-0000-0000-000000000000"
LOCATION = f"{WORLD_ID}:00000~friends(usr_example_local)~region(test)"


def log_line(timestamp: str, message: str) -> str:
    return f"{timestamp} Log        -  {message}"


def make_log(*event_lines: str, quit_at: str = "2000.01.01 12:10:00") -> str:
    lines = [
        log_line("2000.01.01 12:00:00", "[Behaviour] Entering Room: Synthetic World"),
        log_line("2000.01.01 12:00:01", f"[Behaviour] Joining {LOCATION}"),
        *event_lines,
        log_line(quit_at, "VRCApplication: HandleApplicationQuit"),
    ]
    return "\n".join(lines) + "\n"


def session_row_from_parsed(parsed) -> SessionRow:
    return SessionRow(
        id="sample-session",
        identity_key=parsed.identity_key,
        source_key="raw|sample",
        source_type="raw",
        log_name="output_log_sample.txt",
        start_ts=parsed.start_ts,
        end_ts=parsed.end_ts,
        end_reason=parsed.end_reason,
        world_name=parsed.world_name,
        location=parsed.location,
        world_id=parsed.world_id,
        instance_id=parsed.instance_id,
        player_count=parsed.player_count,
        event_count=parsed.event_count,
    )


def event_dicts(parsed) -> list[dict[str, object]]:
    return [
        {
            "id": index,
            "session_id": "sample-session",
            "time_ts": event.time_iso,
            "event": event.event,
            "action": event.action,
            "display_name": event.display_name,
            "user_id": event.user_id,
            "note": "",
            "seq": event.seq,
        }
        for index, event in enumerate(parsed.events, start=1)
    ]


class TextDecodingTests(unittest.TestCase):
    def test_decodes_utf8_and_cp932(self) -> None:
        text = make_log(
            log_line(
                "2000.01.01 12:00:05",
                "[Behaviour] OnPlayerJoined サンプル訪問者 (usr_example_visitor)",
            )
        )

        for encoding in ("utf-8", "cp932"):
            with self.subTest(encoding=encoding):
                decoded = decode_text(text.encode(encoding))
                sessions = parse_log_text(decoded)
                self.assertEqual(1, len(sessions))
                self.assertEqual("サンプル訪問者", sessions[0].events[0].display_name)


class ParserEdgeCaseTests(unittest.TestCase):
    def test_missing_leave_is_imputed_to_session_end(self) -> None:
        text = make_log(
            log_line(
                "2000.01.01 12:00:05",
                "[Behaviour] OnPlayerJoined Sample Visitor (usr_example_visitor)",
            )
        )

        sessions = parse_log_text(text)

        self.assertEqual(1, len(sessions))
        parsed = sessions[0]
        self.assertEqual(["Joined"], [event.action for event in parsed.events])
        intervals, join_counts = build_player_intervals(
            session_row_from_parsed(parsed),
            event_dicts(parsed),
            "usr_example_local",
        )
        self.assertEqual(1, len(intervals))
        self.assertFalse(intervals[0].complete)
        self.assertEqual(parsed.end_ts, intervals[0].end.isoformat(sep=" "))
        self.assertEqual(1, join_counts["usr_example_visitor"])

    def test_duplicate_join_does_not_create_duplicate_intervals(self) -> None:
        text = make_log(
            log_line(
                "2000.01.01 12:00:05",
                "[Behaviour] OnPlayerJoined Sample Visitor (usr_example_visitor)",
            ),
            log_line(
                "2000.01.01 12:00:06",
                "[Behaviour] OnPlayerJoined Sample Visitor (usr_example_visitor)",
            ),
            log_line(
                "2000.01.01 12:05:00",
                "[Behaviour] OnPlayerLeft Sample Visitor (usr_example_visitor)",
            ),
        )

        parsed = parse_log_text(text)[0]
        intervals, join_counts = build_player_intervals(
            session_row_from_parsed(parsed),
            event_dicts(parsed),
            "usr_example_local",
        )

        self.assertEqual(["Joined", "Joined", "Left"], [event.action for event in parsed.events])
        self.assertEqual(1, len(intervals))
        self.assertTrue(intervals[0].complete)
        self.assertEqual("2000-01-01 12:00:05", intervals[0].start.isoformat(sep=" "))
        self.assertEqual("2000-01-01 12:05:00", intervals[0].end.isoformat(sep=" "))
        self.assertEqual(1, join_counts["usr_example_visitor"])


if __name__ == "__main__":
    unittest.main()
