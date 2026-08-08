from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

import vrc_log_viewer as viewer


SELF_USER_ID = "usr_self"
LOCATION = "wrld_00000000-0000-0000-0000-000000000000:00000~friends(usr_self)~region(test)"


def make_session(
    session_id: str,
    start_ts: str,
    end_ts: str,
    *,
    source_key: str = "current|log-a",
    source_type: str = "current",
    location: str = LOCATION,
    end_reason: str = "次のワールド/インスタンスへ移動",
    event_count: int = 2,
    player_count: int = 1,
) -> viewer.SessionRow:
    return viewer.SessionRow(
        id=session_id,
        identity_key=f"identity-{session_id}",
        source_key=source_key,
        source_type=source_type,
        log_name="output_log_test.txt",
        start_ts=start_ts,
        end_ts=end_ts,
        end_reason=end_reason,
        world_name="Test World",
        location=location,
        world_id="wrld_00000000-0000-0000-0000-000000000000",
        instance_id="00000",
        player_count=player_count,
        event_count=event_count,
    )


def make_event(
    event_id: int,
    session_id: str,
    time_ts: str,
    action: str,
    user_id: str,
    display_name: str,
) -> dict[str, object]:
    return {
        "id": event_id,
        "session_id": session_id,
        "time_ts": time_ts,
        "event": "入室" if action == "Joined" else "退室",
        "action": action,
        "display_name": display_name,
        "user_id": user_id,
        "note": "",
        "seq": event_id,
    }


class SourceDeduplicationTests(unittest.TestCase):
    def test_same_source_sessions_are_never_duplicates(self) -> None:
        first = make_session("a", "2026-07-27 23:05:45", "2026-07-27 23:25:00")
        second = make_session("b", "2026-07-27 23:25:00", "2026-07-27 23:40:00")

        self.assertFalse(viewer.sessions_are_duplicates(first, second))
        self.assertEqual([first, second], viewer.deduplicate_source_copies([first, second]))

    def test_current_copy_wins_over_raw_copy(self) -> None:
        current = make_session("current", "2026-07-27 23:05:45", "2026-07-27 23:25:00")
        raw = replace(
            current,
            id="raw",
            source_key="raw|log-a",
            source_type="raw",
        )

        selected = viewer.deduplicate_source_copies([raw, current])

        self.assertEqual([current], selected)


class RejoinMergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.a = make_session(
            "a",
            "2026-07-27 23:05:45",
            "2026-07-27 23:25:00",
            event_count=4,
            player_count=2,
        )
        self.b = make_session(
            "b",
            "2026-07-27 23:25:00",
            "2026-07-27 23:40:00",
            event_count=8,
            player_count=2,
        )
        self.c = make_session(
            "c",
            "2026-07-27 23:40:00",
            "2026-07-28 03:48:15",
            event_count=22,
            player_count=11,
            end_reason="VRChat終了",
        )
        self.self_events = {
            "a": [("2026-07-27 23:05:57", "Joined"), ("2026-07-27 23:24:59", "Left")],
            "b": [("2026-07-27 23:25:11", "Joined"), ("2026-07-27 23:39:59", "Left")],
            "c": [("2026-07-27 23:40:11", "Joined"), ("2026-07-28 03:48:13", "Left")],
        }
        self.joined_users = {
            "a": {"usr_self", "usr_one"},
            "b": {"usr_self", "usr_one"},
            "c": {"usr_self", "usr_one", *{f"usr_{index}" for index in range(2, 11)}},
        }

    def test_rejoin_chain_merges_all_physical_sessions(self) -> None:
        merged = viewer.merge_rejoin_sessions(
            [self.c, self.a, self.b],
            self.self_events,
            self.joined_users,
        )

        self.assertEqual(1, len(merged))
        logical = merged[0]
        self.assertEqual("a", logical.id)
        self.assertEqual(("a", "b", "c"), logical.member_session_ids)
        self.assertEqual(2, logical.rejoin_count)
        self.assertEqual("2026-07-27 23:05:45", logical.start_ts)
        self.assertEqual("2026-07-28 03:48:15", logical.end_ts)
        self.assertEqual(34, logical.event_count)
        self.assertEqual(11, logical.player_count)

    def test_other_players_after_self_left_do_not_block_rejoin(self) -> None:
        self.assertTrue(viewer.sessions_form_rejoin(self.a, self.b, self.self_events))

    def test_does_not_merge_without_high_confidence_evidence(self) -> None:
        cases = {
            "different location": (
                self.a,
                replace(self.b, location=LOCATION + "~nonce(other)"),
                self.self_events,
            ),
            "missing previous self event": (
                self.a,
                self.b,
                {"b": self.self_events["b"]},
            ),
            "missing following self event": (
                self.a,
                self.b,
                {"a": self.self_events["a"]},
            ),
            "previous session quit": (
                replace(self.a, end_reason="VRChat終了"),
                self.b,
                self.self_events,
            ),
            "last previous self event joined": (
                self.a,
                self.b,
                {
                    **self.self_events,
                    "a": [*self.self_events["a"], ("2026-07-27 23:24:59", "Joined")],
                },
            ),
        }
        for label, (previous, following, events) in cases.items():
            with self.subTest(label=label):
                self.assertFalse(viewer.sessions_form_rejoin(previous, following, events))

    def test_rejoin_gap_threshold_is_inclusive(self) -> None:
        previous = make_session("previous", "2026-07-27 23:00:00", "2026-07-27 23:10:00")
        following = make_session("following", "2026-07-27 23:10:00", "2026-07-27 23:12:00")
        at_limit = {
            "previous": [("2026-07-27 23:09:50", "Left")],
            "following": [("2026-07-27 23:11:50", "Joined")],
        }
        over_limit = {
            **at_limit,
            "following": [("2026-07-27 23:11:51", "Joined")],
        }

        self.assertTrue(viewer.sessions_form_rejoin(previous, following, at_limit))
        self.assertFalse(viewer.sessions_form_rejoin(previous, following, over_limit))


class PresenceCorrectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = make_session(
            "a",
            "2026-07-28 21:59:53",
            "2026-07-29 00:22:14",
            event_count=14,
            player_count=3,
            end_reason="次のワールド/インスタンスへ移動",
        )
        self.session = replace(
            self.session,
            member_session_ids=("a", "b"),
            rejoin_count=1,
        )
        self.events = [
            make_event(1, "a", "2026-07-28 22:00:13", "Joined", SELF_USER_ID, "Self"),
            make_event(2, "a", "2026-07-28 22:14:23", "Joined", "usr_one", "One"),
            make_event(3, "a", "2026-07-28 22:29:07", "Joined", "usr_two", "Two"),
            make_event(4, "a", "2026-07-28 22:29:28", "Left", SELF_USER_ID, "Self"),
            make_event(5, "a", "2026-07-28 22:29:28", "Left", "usr_one", "One"),
            make_event(6, "a", "2026-07-28 22:29:28", "Left", "usr_two", "Two"),
            make_event(7, "b", "2026-07-28 22:29:40", "Joined", "usr_one", "One"),
            make_event(8, "b", "2026-07-28 22:29:40", "Joined", "usr_two", "Two"),
            make_event(9, "b", "2026-07-28 22:29:40", "Joined", SELF_USER_ID, "Self"),
            make_event(10, "b", "2026-07-28 22:35:16", "Left", "usr_one", "One"),
            make_event(11, "b", "2026-07-29 00:09:21", "Left", "usr_two", "Two"),
            make_event(12, "b", "2026-07-29 00:11:50", "Joined", "usr_two", "Two"),
            make_event(13, "b", "2026-07-29 00:22:13", "Left", SELF_USER_ID, "Self"),
            make_event(14, "b", "2026-07-29 00:22:13", "Left", "usr_two", "Two"),
        ]

    def test_only_rejoin_boundary_events_are_removed_for_analysis(self) -> None:
        analyzed = viewer.events_for_presence_analysis(self.session, self.events, SELF_USER_ID)

        self.assertEqual(14, len(self.events))
        self.assertEqual([1, 2, 3, 10, 11, 12, 13, 14], [event["id"] for event in analyzed])

    def test_presence_intervals_stitch_rejoin_but_keep_normal_reentry(self) -> None:
        analyzed = viewer.events_for_presence_analysis(self.session, self.events, SELF_USER_ID)
        self_intervals = viewer.build_self_intervals(self.session, analyzed, SELF_USER_ID)
        player_intervals, join_counts = viewer.build_player_intervals(
            self.session,
            analyzed,
            SELF_USER_ID,
        )

        self.assertEqual(
            [("2026-07-28 22:00:13", "2026-07-29 00:22:13")],
            [(start.isoformat(sep=" "), end.isoformat(sep=" ")) for start, end in self_intervals],
        )
        one_intervals = [interval for interval in player_intervals if interval.key == "usr_one"]
        two_intervals = [interval for interval in player_intervals if interval.key == "usr_two"]
        self.assertEqual(1, len(one_intervals))
        self.assertEqual(2, len(two_intervals))
        self.assertEqual("2026-07-28 22:14:23", one_intervals[0].start.isoformat(sep=" "))
        self.assertEqual("2026-07-28 22:35:16", one_intervals[0].end.isoformat(sep=" "))
        self.assertEqual(1, join_counts["usr_one"])
        self.assertEqual(2, join_counts["usr_two"])

    def test_player_without_prior_join_is_not_stitched(self) -> None:
        events = [
            make_event(1, "a", "2026-07-28 22:29:20", "Joined", SELF_USER_ID, "Self"),
            make_event(2, "a", "2026-07-28 22:29:28", "Left", SELF_USER_ID, "Self"),
            make_event(3, "a", "2026-07-28 22:29:28", "Left", "usr_unknown", "Unknown"),
            make_event(4, "b", "2026-07-28 22:29:40", "Joined", "usr_unknown", "Unknown"),
            make_event(5, "b", "2026-07-28 22:29:40", "Joined", SELF_USER_ID, "Self"),
        ]

        analyzed = viewer.events_for_presence_analysis(self.session, events, SELF_USER_ID)

        self.assertIn(3, [event["id"] for event in analyzed])
        self.assertIn(4, [event["id"] for event in analyzed])


if __name__ == "__main__":
    unittest.main()
