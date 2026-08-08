from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from .config import (
    REJOIN_MAX_GAP_SECONDS,
    REJOIN_PLAYER_EVENT_WINDOW_SECONDS,
    TWO_PERSON_MIN_SEGMENT_SECONDS,
    read_self_user_id,
)
from .models import PlayerInterval, PresenceSlice, RankingRow, SessionRow, TwoPersonSegment
from .parser import iso_to_dt
from .repository import load_events, load_events_for_sessions


def event_rows_from_events(
    session: SessionRow,
    events: list[sqlite3.Row],
) -> list[dict[str, str]]:
    local_name = ""
    for event in events:
        if event["action"] == "Joined":
            local_name = event["display_name"]
            break

    rows = [
        {
            "Time": session.start_ts,
            "Event": "インスタンス入室開始",
            "DisplayName": local_name,
            "Note": session.location,
        }
    ]
    for event in events:
        rows.append(
            {
                "Time": event["time_ts"],
                "Event": event["event"],
                "DisplayName": event["display_name"],
                "Note": event["note"],
            }
        )
    return rows


def event_rows_for_export(session: SessionRow) -> list[dict[str, str]]:
    return event_rows_from_events(session, load_events(session))


def event_rows_for_analysis(session: SessionRow) -> list[dict[str, str]]:
    events = events_for_presence_analysis(
        session,
        load_events(session),
        read_self_user_id(),
    )
    return event_rows_from_events(session, events)


def presence_rows(session: SessionRow) -> list[dict[str, str]]:
    events = events_for_presence_analysis(
        session,
        load_events(session),
        read_self_user_id(),
    )
    open_by_key: dict[str, list[sqlite3.Row]] = {}
    rows: list[dict[str, str]] = []

    for event in events:
        key = event_user_key(event)
        name = event["display_name"] or ""
        open_by_key.setdefault(key, [])
        if event["action"] == "Joined":
            open_by_key[key].append(event)
            continue

        if open_by_key[key]:
            join = open_by_key[key].pop()
            display_name = join["display_name"] or name
            rows.append(
                {
                    "DisplayName": display_name,
                    "Entered": join["time_ts"],
                    "Exited": event["time_ts"],
                    "Duration": format_duration(iso_to_dt(join["time_ts"]), iso_to_dt(event["time_ts"])),
                    "Status": "退室ログあり",
                }
            )
        else:
            rows.append(
                {
                    "DisplayName": name,
                    "Entered": "",
                    "Exited": event["time_ts"],
                    "Duration": "",
                    "Status": "入室ログなし、退室のみ検出",
                }
            )

    for joins in open_by_key.values():
        for join in joins:
            name = join["display_name"] or ""
            rows.append(
                {
                    "DisplayName": name,
                    "Entered": join["time_ts"],
                    "Exited": session.end_ts,
                    "Duration": format_duration(iso_to_dt(join["time_ts"]), iso_to_dt(session.end_ts)),
                    "Status": "退室ログなし（インスタンス終了まで）",
                }
            )

    return sorted(rows, key=lambda row: (row["Entered"], row["DisplayName"]))


def format_duration(start: datetime, end: datetime) -> str:
    seconds = max(0, int((end - start).total_seconds()))
    return format_seconds(seconds)


def format_seconds(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_seconds_label(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return f"{seconds / 3600:.1f}h"
    if seconds >= 60:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def session_overlaps_bounds(
    session: SessionRow,
    start_bound: datetime,
    end_bound: datetime,
) -> bool:
    session_start = iso_to_dt(session.start_ts)
    session_end = iso_to_dt(session.end_ts)
    return session_start <= end_bound and session_end >= start_bound


def clip_interval_to_bounds(
    start: datetime,
    end: datetime,
    start_bound: datetime,
    end_bound: datetime,
) -> tuple[datetime, datetime] | None:
    clipped_start = max(start, start_bound)
    clipped_end = min(end, end_bound)
    if clipped_end <= clipped_start:
        return None
    return clipped_start, clipped_end


def overlap_seconds(
    start: datetime,
    end: datetime,
    self_intervals: list[tuple[datetime, datetime]],
) -> tuple[int, datetime | None, datetime | None]:
    total = 0
    first: datetime | None = None
    last: datetime | None = None
    for self_start, self_end in self_intervals:
        overlap_start = max(start, self_start)
        overlap_end = min(end, self_end)
        seconds = max(0, int((overlap_end - overlap_start).total_seconds()))
        if seconds <= 0:
            continue
        total += seconds
        first = overlap_start if first is None else min(first, overlap_start)
        last = overlap_end if last is None else max(last, overlap_end)
    return total, first, last


def build_self_intervals(
    session: SessionRow,
    events: list[sqlite3.Row],
    self_user_id: str,
) -> list[tuple[datetime, datetime]]:
    session_start = iso_to_dt(session.start_ts)
    session_end = iso_to_dt(session.end_ts)
    open_time: datetime | None = None
    intervals: list[tuple[datetime, datetime]] = []

    for event in events:
        if event["user_id"] != self_user_id:
            continue
        event_time = iso_to_dt(event["time_ts"])
        if event["action"] == "Joined":
            if open_time is None:
                open_time = event_time
        elif event["action"] == "Left" and open_time is not None:
            if event_time > open_time:
                intervals.append((max(session_start, open_time), min(session_end, event_time)))
            open_time = None

    if open_time is not None and session_end > open_time:
        intervals.append((max(session_start, open_time), session_end))

    if not intervals:
        event_times = [iso_to_dt(event["time_ts"]) for event in events]
        fallback_end = max(event_times) if event_times else session_end
        if fallback_end <= session_start:
            fallback_end = session_end
        intervals.append((session_start, min(session_end, fallback_end)))

    return [(start, end) for start, end in intervals if end > start]


def event_user_key(event: sqlite3.Row) -> str:
    user_id = event["user_id"] or ""
    name = event["display_name"] or ""
    return user_id or f"name:{name}"


def event_record_id(event: sqlite3.Row) -> str:
    return str(event["id"])


def user_was_present_before_event(
    events: list[sqlite3.Row],
    target_event: sqlite3.Row,
    user_key: str,
) -> bool:
    present = False
    target_id = event_record_id(target_event)
    for event in events:
        if event_record_id(event) == target_id:
            return present
        if event_user_key(event) != user_key:
            continue
        if event["action"] == "Joined":
            present = True
        elif event["action"] == "Left":
            present = False
    return False


def events_for_presence_analysis(
    session: SessionRow,
    events: list[sqlite3.Row],
    self_user_id: str,
) -> list[sqlite3.Row]:
    session_ids = session.event_session_ids
    if len(session_ids) < 2:
        return events

    events_by_session: dict[str, list[sqlite3.Row]] = {}
    for event in events:
        events_by_session.setdefault(str(event["session_id"]), []).append(event)

    suppressed_event_ids: set[str] = set()
    for previous_id, following_id in zip(session_ids, session_ids[1:]):
        previous_events = events_by_session.get(previous_id, [])
        following_events = events_by_session.get(following_id, [])
        previous_self_events = [
            event for event in previous_events if event["user_id"] == self_user_id
        ]
        following_self_events = [
            event for event in following_events if event["user_id"] == self_user_id
        ]
        if not previous_self_events or not following_self_events:
            continue

        previous_self_left = previous_self_events[-1]
        following_self_joined = following_self_events[0]
        if previous_self_left["action"] != "Left" or following_self_joined["action"] != "Joined":
            continue

        self_left_time = iso_to_dt(previous_self_left["time_ts"])
        self_joined_time = iso_to_dt(following_self_joined["time_ts"])
        left_by_user: dict[str, sqlite3.Row] = {}
        joined_by_user: dict[str, sqlite3.Row] = {}

        for event in previous_events:
            if event["action"] != "Left":
                continue
            event_time = iso_to_dt(event["time_ts"])
            if abs((event_time - self_left_time).total_seconds()) > REJOIN_PLAYER_EVENT_WINDOW_SECONDS:
                continue
            user_key = event_user_key(event)
            if user_key and user_key != "name:":
                left_by_user[user_key] = event

        for event in following_events:
            if event["action"] != "Joined":
                continue
            event_time = iso_to_dt(event["time_ts"])
            if abs((event_time - self_joined_time).total_seconds()) > REJOIN_PLAYER_EVENT_WINDOW_SECONDS:
                continue
            user_key = event_user_key(event)
            if user_key and user_key != "name:" and user_key not in joined_by_user:
                joined_by_user[user_key] = event

        for user_key in left_by_user.keys() & joined_by_user.keys():
            left_event = left_by_user[user_key]
            joined_event = joined_by_user[user_key]
            if not user_was_present_before_event(previous_events, left_event, user_key):
                continue
            gap_seconds = (
                iso_to_dt(joined_event["time_ts"]) - iso_to_dt(left_event["time_ts"])
            ).total_seconds()
            if not 0 <= gap_seconds <= REJOIN_MAX_GAP_SECONDS:
                continue
            suppressed_event_ids.add(event_record_id(left_event))
            suppressed_event_ids.add(event_record_id(joined_event))

    if not suppressed_event_ids:
        return events
    return [event for event in events if event_record_id(event) not in suppressed_event_ids]


def build_player_intervals(
    session: SessionRow,
    events: list[sqlite3.Row],
    self_user_id: str,
    join_count_start: datetime | None = None,
    join_count_end: datetime | None = None,
) -> tuple[list[PlayerInterval], dict[str, int]]:
    session_start = iso_to_dt(session.start_ts)
    session_end = iso_to_dt(session.end_ts)
    open_by_key: dict[str, tuple[datetime, str]] = {}
    join_counts: dict[str, int] = {}
    intervals: list[PlayerInterval] = []
    next_interval_id = 1

    for event in events:
        key = event_user_key(event)
        name = event["display_name"] or ""
        user_id = event["user_id"] or ""
        if user_id == self_user_id or not key.strip() or not name.strip():
            continue

        event_time = iso_to_dt(event["time_ts"])
        if event["action"] == "Joined":
            if key not in open_by_key:
                if (
                    (join_count_start is None or event_time >= join_count_start)
                    and (join_count_end is None or event_time <= join_count_end)
                ):
                    join_counts[key] = join_counts.get(key, 0) + 1
                open_by_key[key] = (event_time, name)
            continue

        if event["action"] == "Left" and key in open_by_key:
            joined_at, joined_name = open_by_key.pop(key)
            start = max(session_start, joined_at)
            end = min(session_end, event_time)
            if end > start:
                intervals.append(
                    PlayerInterval(
                        interval_id=next_interval_id,
                        key=key,
                        display_name=joined_name or name,
                        start=start,
                        end=end,
                        complete=True,
                    )
                )
                next_interval_id += 1

    for key, (joined_at, joined_name) in open_by_key.items():
        start = max(session_start, joined_at)
        end = session_end
        if end > start:
            intervals.append(
                PlayerInterval(
                    interval_id=next_interval_id,
                    key=key,
                    display_name=joined_name,
                    start=start,
                    end=end,
                    complete=False,
                )
            )
            next_interval_id += 1

    return intervals, join_counts


def interval_covers(interval: tuple[datetime, datetime], start: datetime, end: datetime) -> bool:
    return interval[0] <= start and end <= interval[1]


def session_presence_slices(
    session: SessionRow,
    events: list[sqlite3.Row],
    self_user_id: str,
    join_count_start: datetime | None = None,
    join_count_end: datetime | None = None,
) -> tuple[list[PresenceSlice], list[PlayerInterval], dict[str, int]]:
    events = events_for_presence_analysis(session, events, self_user_id)
    self_intervals = build_self_intervals(session, events, self_user_id)
    player_intervals, join_counts = build_player_intervals(
        session,
        events,
        self_user_id,
        join_count_start,
        join_count_end,
    )
    breakpoints: set[datetime] = set()
    for start, end in self_intervals:
        breakpoints.add(start)
        breakpoints.add(end)
    for interval in player_intervals:
        breakpoints.add(interval.start)
        breakpoints.add(interval.end)

    ordered = sorted(breakpoints)
    slices: list[PresenceSlice] = []
    for start, end in zip(ordered, ordered[1:]):
        if end <= start:
            continue
        if not any(interval_covers(self_interval, start, end) for self_interval in self_intervals):
            continue
        active = [
            interval
            for interval in player_intervals
            if interval.start <= start and end <= interval.end
        ]
        if not active:
            continue
        occupancy = 1 + len({interval.key for interval in active})
        slices.append(PresenceSlice(start=start, end=end, occupancy=occupancy, active_intervals=active))

    return slices, player_intervals, join_counts


def update_ranking_seen(row: RankingRow, start: datetime, end: datetime) -> None:
    start_text = start.strftime("%Y-%m-%d %H:%M:%S")
    end_text = end.strftime("%Y-%m-%d %H:%M:%S")
    if not row.first_seen or start_text < row.first_seen:
        row.first_seen = start_text
    if not row.last_seen or end_text > row.last_seen:
        row.last_seen = end_text


def ranking_rows(
    sessions: list[SessionRow],
    self_user_id: str,
    start_bound: datetime,
    end_bound: datetime,
    min_sessions: int,
    min_seconds: int,
    mode: str = "normal",
) -> list[RankingRow]:
    eligible_sessions = [
        session
        for session in sessions
        if session_overlaps_bounds(session, start_bound, end_bound)
    ]
    events_by_session = load_events_for_sessions(eligible_sessions)
    rows: dict[str, RankingRow] = {}

    for session in eligible_sessions:
        events = [
            event
            for session_id in session.event_session_ids
            for event in events_by_session.get(session_id, [])
        ]
        slices, player_intervals, join_counts = session_presence_slices(
            session,
            events,
            self_user_id,
            start_bound,
            end_bound,
        )
        for interval in player_intervals:
            row = rows.setdefault(interval.key, RankingRow(key=interval.key, display_name=interval.display_name))
            row.display_name = interval.display_name
        for key, count in join_counts.items():
            if key in rows:
                rows[key].join_event_count += count

        session_seconds_by_key: dict[str, float] = {}
        contributed_intervals: set[int] = set()

        for presence_slice in slices:
            original_seconds = max(
                0,
                int((presence_slice.end - presence_slice.start).total_seconds()),
            )
            if mode == "two_only" and presence_slice.occupancy != 2:
                continue
            if mode == "two_only" and original_seconds <= TWO_PERSON_MIN_SEGMENT_SECONDS:
                continue
            clipped = clip_interval_to_bounds(
                presence_slice.start,
                presence_slice.end,
                start_bound,
                end_bound,
            )
            if clipped is None:
                continue
            clipped_start, clipped_end = clipped
            seconds = max(0, int((clipped_end - clipped_start).total_seconds()))
            if seconds <= 0:
                continue
            denominator = max(1, presence_slice.occupancy - 1)

            for interval in presence_slice.active_intervals:
                if mode == "adjusted":
                    amount = seconds / denominator
                else:
                    amount = seconds
                if amount <= 0:
                    continue

                row = rows.setdefault(interval.key, RankingRow(key=interval.key, display_name=interval.display_name))
                row.display_name = interval.display_name
                row.total_seconds += amount
                session_seconds_by_key[interval.key] = session_seconds_by_key.get(interval.key, 0) + amount
                contributed_intervals.add(interval.interval_id)
                if not interval.complete:
                    row.imputed_seconds += amount
                update_ranking_seen(row, clipped_start, clipped_end)

        interval_by_id = {interval.interval_id: interval for interval in player_intervals}
        for interval_id in contributed_intervals:
            interval = interval_by_id[interval_id]
            row = rows[interval.key]
            if interval.complete:
                row.complete_segment_count += 1
            else:
                row.imputed_segment_count += 1

        for key, seconds in session_seconds_by_key.items():
            if seconds > 0:
                rows[key].session_count += 1

    filtered = [
        row
        for row in rows.values()
        if row.total_seconds >= min_seconds and row.session_count >= min_sessions
    ]
    return sorted(filtered, key=lambda row: (row.total_seconds, row.session_count, row.join_event_count), reverse=True)


def two_person_day_start(dt: datetime) -> datetime:
    day = dt.date()
    if dt.hour < 8:
        day = day - timedelta(days=1)
    return datetime(day.year, day.month, day.day, 8, 0, 0)


def add_seconds_by_two_person_day(
    totals: dict[datetime, int],
    start: datetime,
    end: datetime,
) -> None:
    cursor = start
    while cursor < end:
        day_start = two_person_day_start(cursor)
        next_day_start = day_start + timedelta(days=1)
        chunk_end = min(end, next_day_start)
        totals[day_start] = totals.get(day_start, 0) + max(0, int((chunk_end - cursor).total_seconds()))
        cursor = chunk_end


def split_two_person_segment_by_day(
    session: SessionRow,
    start: datetime,
    end: datetime,
) -> list[TwoPersonSegment]:
    segments: list[TwoPersonSegment] = []
    cursor = start
    while cursor < end:
        day_start = two_person_day_start(cursor)
        next_day_start = day_start + timedelta(days=1)
        chunk_end = min(end, next_day_start)
        if chunk_end > cursor:
            segments.append(
                TwoPersonSegment(
                    day_start=day_start,
                    start=cursor,
                    end=chunk_end,
                    world_name=session.world_name,
                    instance_id=session.instance_id,
                    source_type=session.source_type,
                    session_id=session.id,
                )
            )
        cursor = chunk_end
    return segments


def two_person_daily_segments(
    sessions: list[SessionRow],
    self_user_id: str,
    target_key: str,
    start_bound: datetime,
    end_bound: datetime,
) -> dict[datetime, list[TwoPersonSegment]]:
    eligible_sessions = [
        session
        for session in sessions
        if session_overlaps_bounds(session, start_bound, end_bound)
    ]
    events_by_session = load_events_for_sessions(eligible_sessions)
    segments_by_day: dict[datetime, list[TwoPersonSegment]] = {}
    for session in eligible_sessions:
        events = [
            event
            for session_id in session.event_session_ids
            for event in events_by_session.get(session_id, [])
        ]
        slices, _player_intervals, _join_counts = session_presence_slices(session, events, self_user_id)
        for presence_slice in slices:
            if presence_slice.occupancy != 2:
                continue
            original_seconds = max(
                0,
                int((presence_slice.end - presence_slice.start).total_seconds()),
            )
            if original_seconds <= TWO_PERSON_MIN_SEGMENT_SECONDS:
                continue
            clipped = clip_interval_to_bounds(
                presence_slice.start,
                presence_slice.end,
                start_bound,
                end_bound,
            )
            if clipped is None:
                continue
            clipped_start, clipped_end = clipped
            seconds = max(0, int((clipped_end - clipped_start).total_seconds()))
            if seconds <= 0:
                continue
            if not any(interval.key == target_key for interval in presence_slice.active_intervals):
                continue
            for segment in split_two_person_segment_by_day(session, clipped_start, clipped_end):
                segments_by_day.setdefault(segment.day_start, []).append(segment)
    return segments_by_day


def two_person_daily_seconds(
    sessions: list[SessionRow],
    self_user_id: str,
    target_key: str,
    start_bound: datetime,
    end_bound: datetime,
) -> dict[datetime, int]:
    return {
        day_start: sum(segment.seconds for segment in segments)
        for day_start, segments in two_person_daily_segments(
            sessions,
            self_user_id,
            target_key,
            start_bound,
            end_bound,
        ).items()
    }
