from __future__ import annotations

import os
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from vrc_log_viewer import ui
from vrc_log_viewer.analytics import (
    presence_rows,
    ranking_rows,
    session_overlaps_bounds,
    two_person_daily_segments,
)
from vrc_log_viewer.models import SessionRow
from vrc_log_viewer.ui import date_edit_limits, period_preset_dates, session_date_span


SELF_USER_ID = "usr_synthetic_self"
OTHER_USER_ID = "usr_synthetic_other"


def make_session(
    session_id: str = "session-a",
    start_ts: str = "2026-07-10 09:00:00",
    end_ts: str = "2026-07-10 12:00:00",
) -> SessionRow:
    return SessionRow(
        id=session_id,
        identity_key=f"identity-{session_id}",
        source_key=f"synthetic|{session_id}",
        source_type="synthetic",
        log_name="synthetic.log",
        start_ts=start_ts,
        end_ts=end_ts,
        end_reason="synthetic end",
        world_name="Synthetic World",
        location="wrld_00000000-0000-0000-0000-000000000000:00000",
        world_id="wrld_00000000-0000-0000-0000-000000000000",
        instance_id="00000",
        player_count=2,
        event_count=4,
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
        "event": "synthetic event",
        "action": action,
        "display_name": display_name,
        "user_id": user_id,
        "note": "",
        "seq": event_id,
    }


def interval_events(session_id: str) -> list[dict[str, object]]:
    return [
        make_event(1, session_id, "2026-07-10 09:00:00", "Joined", SELF_USER_ID, "Self"),
        make_event(2, session_id, "2026-07-10 09:15:00", "Joined", OTHER_USER_ID, "Other"),
        make_event(3, session_id, "2026-07-10 11:45:00", "Left", OTHER_USER_ID, "Other"),
        make_event(4, session_id, "2026-07-10 12:00:00", "Left", SELF_USER_ID, "Self"),
    ]


class PeriodAggregationTests(unittest.TestCase):
    def test_session_overlap_uses_both_start_and_end(self) -> None:
        session = make_session()

        self.assertTrue(
            session_overlaps_bounds(
                session,
                datetime(2026, 7, 10, 10, 0, 0),
                datetime(2026, 7, 10, 11, 0, 0),
            )
        )
        self.assertFalse(
            session_overlaps_bounds(
                session,
                datetime(2026, 7, 10, 12, 1, 0),
                datetime(2026, 7, 10, 13, 0, 0),
            )
        )

    def test_ranking_includes_overlapping_session_and_clips_both_edges(self) -> None:
        session = make_session()
        events = interval_events(session.id)

        with patch(
            "vrc_log_viewer.analytics.load_events_for_sessions",
            return_value={session.id: events},
        ):
            rows = ranking_rows(
                [session],
                SELF_USER_ID,
                datetime(2026, 7, 10, 10, 0, 0),
                datetime(2026, 7, 10, 11, 0, 0),
                min_sessions=1,
                min_seconds=0,
            )

        self.assertEqual(1, len(rows))
        self.assertEqual(OTHER_USER_ID, rows[0].key)
        self.assertEqual(3600, rows[0].total_seconds)
        self.assertEqual(1, rows[0].session_count)
        self.assertEqual(0, rows[0].join_event_count)
        self.assertEqual("2026-07-10 10:00:00", rows[0].first_seen)
        self.assertEqual("2026-07-10 11:00:00", rows[0].last_seen)

    def test_two_person_segments_are_clipped_to_selected_period(self) -> None:
        session = make_session()
        events = interval_events(session.id)

        with patch(
            "vrc_log_viewer.analytics.load_events_for_sessions",
            return_value={session.id: events},
        ):
            by_day = two_person_daily_segments(
                [session],
                SELF_USER_ID,
                OTHER_USER_ID,
                datetime(2026, 7, 10, 10, 0, 0),
                datetime(2026, 7, 10, 11, 0, 0),
            )

        segments = by_day[datetime(2026, 7, 10, 8, 0, 0)]
        self.assertEqual(1, len(segments))
        self.assertEqual(datetime(2026, 7, 10, 10, 0, 0), segments[0].start)
        self.assertEqual(datetime(2026, 7, 10, 11, 0, 0), segments[0].end)
        self.assertEqual(3600, segments[0].seconds)


class PeriodPresetTests(unittest.TestCase):
    def test_current_presets_are_not_clamped_to_historical_logs(self) -> None:
        log_start = date(2026, 7, 1)
        log_end = date(2026, 7, 31)
        today = date(2026, 8, 8)

        self.assertEqual((today, today), period_preset_dates("今日", log_start, log_end, today))
        self.assertEqual(
            (date(2026, 8, 7), date(2026, 8, 7)),
            period_preset_dates("昨日", log_start, log_end, today),
        )
        self.assertEqual(
            (date(2026, 8, 1), today),
            period_preset_dates("今月", log_start, log_end, today),
        )
        self.assertEqual((log_start, today), date_edit_limits(log_start, log_end, today))

    def test_session_date_span_uses_session_end_for_upper_limit(self) -> None:
        session = make_session(
            start_ts="2026-07-31 23:50:00",
            end_ts="2026-08-01 00:10:00",
        )

        self.assertEqual(
            (date(2026, 7, 31), date(2026, 8, 1)),
            session_date_span([session]),
        )


class PeriodPresetWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        with (
            patch.object(ui.QTimer, "singleShot"),
            patch.object(ui, "read_self_user_id", return_value=SELF_USER_ID),
        ):
            self.window = ui.VrcLogViewer()

    def tearDown(self) -> None:
        self.window.cleanup_graph_temp_files()
        self.window.deleteLater()

    @staticmethod
    def select_preset(combo: object, preset: str) -> None:
        combo.blockSignals(True)
        combo.setCurrentText(preset)
        combo.blockSignals(False)

    def test_current_presets_remain_selectable_and_main_view_becomes_empty(self) -> None:
        current = date.today()
        historical = current - timedelta(days=60)
        self.window.sessions = [
            make_session(
                start_ts=f"{historical:%Y-%m-%d} 09:00:00",
                end_ts=f"{historical:%Y-%m-%d} 12:00:00",
            )
        ]

        self.select_preset(self.window.period_combo, "今日")
        self.window.sync_date_bounds()
        self.window.apply_period_preset()
        self.assertEqual(QDate.currentDate(), self.window.from_date_edit.date())
        self.assertEqual(QDate.currentDate(), self.window.to_date_edit.date())
        self.window.apply_filter()
        self.assertEqual([], self.window.filtered_sessions)

        self.select_preset(self.window.ranking_period_combo, "昨日")
        self.window.sync_ranking_date_bounds()
        self.window.apply_ranking_period_preset()
        yesterday = QDate.currentDate().addDays(-1)
        self.assertEqual(yesterday, self.window.ranking_from_date_edit.date())
        self.assertEqual(yesterday, self.window.ranking_to_date_edit.date())

        widgets = self.window.metric_widgets("two_only")
        self.select_preset(widgets["period_combo"], "今月")
        self.window.sync_metric_date_bounds("two_only")
        self.window.apply_metric_period_preset("two_only")
        today = QDate.currentDate()
        month_start = QDate(today.year(), today.month(), 1)
        self.assertEqual(month_start, widgets["from_date_edit"].date())
        self.assertEqual(today, widgets["to_date_edit"].date())


class PresenceIdentityTests(unittest.TestCase):
    def test_same_display_name_with_different_user_ids_uses_separate_stacks(self) -> None:
        session = make_session()
        events = [
            make_event(1, session.id, "2026-07-10 10:00:00", "Joined", "usr_alpha", "Same"),
            make_event(2, session.id, "2026-07-10 10:05:00", "Joined", "usr_beta", "Same"),
            make_event(3, session.id, "2026-07-10 10:10:00", "Left", "usr_alpha", "Same"),
            make_event(4, session.id, "2026-07-10 10:15:00", "Left", "usr_beta", "Same"),
        ]

        with patch("vrc_log_viewer.analytics.load_events", return_value=events):
            rows = presence_rows(session)

        self.assertEqual(
            [
                ("2026-07-10 10:00:00", "2026-07-10 10:10:00", "00:10:00"),
                ("2026-07-10 10:05:00", "2026-07-10 10:15:00", "00:10:00"),
            ],
            [(row["Entered"], row["Exited"], row["Duration"]) for row in rows],
        )

    def test_missing_user_id_falls_back_to_display_name(self) -> None:
        session = make_session()
        events = [
            make_event(1, session.id, "2026-07-10 10:00:00", "Joined", "", "Fallback"),
            make_event(2, session.id, "2026-07-10 10:20:00", "Left", "", "Fallback"),
        ]

        with patch("vrc_log_viewer.analytics.load_events", return_value=events):
            rows = presence_rows(session)

        self.assertEqual(1, len(rows))
        self.assertEqual("00:20:00", rows[0]["Duration"])
        self.assertEqual("退室ログあり", rows[0]["Status"])


if __name__ == "__main__":
    unittest.main()
