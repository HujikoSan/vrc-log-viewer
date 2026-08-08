from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class ParsedEvent:
    time_raw: str
    time_iso: str
    event: str
    action: str
    display_name: str
    user_id: str
    seq: int


@dataclass
class ParsedSession:
    start_raw: str
    start_ts: str
    end_raw: str
    end_ts: str
    end_reason: str
    world_name: str
    location: str
    world_id: str
    instance_id: str
    events: list[ParsedEvent]
    index_in_source: int

    @property
    def identity_key(self) -> str:
        basis = f"{self.start_ts}|{self.location or self.world_name}"
        return hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()

    @property
    def player_count(self) -> int:
        return len({e.display_name for e in self.events if e.action == "Joined"})

    @property
    def event_count(self) -> int:
        return len(self.events)


@dataclass
class SourceItem:
    source_key: str
    source_type: str
    path: Path
    entry_name: str
    size: int
    mtime_ns: int
    parent_size: int
    parent_mtime_ns: int
    validation_error: str = ""

    @property
    def log_name(self) -> str:
        if self.entry_name:
            return f"{self.path.name}!{self.entry_name}"
        return self.path.name


@dataclass
class DbLocationRow:
    id: int
    user_id: int
    user_api_id: str
    display_name: str
    start_at: int
    end_at: int
    world_api_id: str
    world_name: str
    instance_number: str
    instance_id: str
    location_key: int
    master_location: str
    master_instance_number: str
    master_instance_id: str


@dataclass
class DbInterval:
    user_id: int
    user_api_id: str
    display_name: str
    start_at: int
    end_at: int
    location: str
    world_api_id: str
    world_name: str
    instance_number: str


@dataclass
class SessionRow:
    id: str
    identity_key: str
    source_key: str
    source_type: str
    log_name: str
    start_ts: str
    end_ts: str
    end_reason: str
    world_name: str
    location: str
    world_id: str
    instance_id: str
    player_count: int
    event_count: int
    member_session_ids: tuple[str, ...] = ()
    rejoin_count: int = 0

    @property
    def event_session_ids(self) -> tuple[str, ...]:
        return self.member_session_ids or (self.id,)


@dataclass
class RankingRow:
    key: str
    display_name: str
    total_seconds: int = 0
    session_count: int = 0
    join_event_count: int = 0
    complete_segment_count: int = 0
    imputed_segment_count: int = 0
    imputed_seconds: int = 0
    first_seen: str = ""
    last_seen: str = ""


@dataclass
class PlayerInterval:
    interval_id: int
    key: str
    display_name: str
    start: datetime
    end: datetime
    complete: bool


@dataclass
class PresenceSlice:
    start: datetime
    end: datetime
    occupancy: int
    active_intervals: list[PlayerInterval]


@dataclass
class TwoPersonSegment:
    day_start: datetime
    start: datetime
    end: datetime
    world_name: str
    instance_id: str
    source_type: str
    session_id: str

    @property
    def seconds(self) -> int:
        return max(0, int((self.end - self.start).total_seconds()))


@dataclass
class LogBackupResult:
    copied: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[str] | None = None
