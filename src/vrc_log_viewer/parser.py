from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from .models import ParsedEvent, ParsedSession


MAX_LOG_SOURCE_BYTES = 64 * 1024 * 1024


class SourceReadError(RuntimeError):
    pass


LOG_TS_RE = re.compile(r"^(?P<ts>\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2})")


ENTERING_RE = re.compile(
    r"^(?P<ts>\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2}) .*?\[Behaviour\] Entering Room: (?P<world>.+)$"
)


JOINING_RE = re.compile(
    r"^(?P<ts>\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2}) .*?\[Behaviour\] Joining (?P<loc>wrld_.+)$"
)


PLAYER_RE = re.compile(
    r"^(?P<ts>\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2}) .*?\[Behaviour\] OnPlayer(?P<action>Joined|Left) (?P<name>.+) \((?P<user_id>usr_[^)]+)\)"
)


APP_QUIT_RE = re.compile(
    r"^(?P<ts>\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2}) .*?VRCApplication: HandleApplicationQuit"
)


JOIN_WORDS = {"入室", "JOIN", "Join", "join"}


LEAVE_WORDS = {"退室", "LEAVE", "Leave", "leave"}


START_WORDS = {"インスタンス入室開始", "INSTANCE_START", "START", "Start", "start"}


def log_time_to_dt(raw: str) -> datetime:
    return datetime.strptime(raw, "%Y.%m.%d %H:%M:%S")


def log_time_to_iso(raw: str) -> str:
    return log_time_to_dt(raw).strftime("%Y-%m-%d %H:%M:%S")


def iso_to_dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def ms_to_dt(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1000)


def ms_to_log_time(value: int) -> str:
    return ms_to_dt(value).strftime("%Y.%m.%d %H:%M:%S")


def ms_to_iso(value: int) -> str:
    return ms_to_dt(value).strftime("%Y-%m-%d %H:%M:%S")


def decode_text(data: bytes) -> str:
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp932", "shift_jis"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError as exc:
            last_error = exc
    raise RuntimeError(f"ログの文字コードを判定できません: {last_error}")


def read_limited_bytes(stream: BinaryIO, maximum_bytes: int, label: str) -> bytes:
    data = stream.read(maximum_bytes + 1)
    if len(data) > maximum_bytes:
        raise SourceReadError(f"{label} exceeds the {maximum_bytes}-byte safety limit")
    return data


def read_text_file(path: Path, maximum_bytes: int | None = None) -> str:
    maximum_bytes = MAX_LOG_SOURCE_BYTES if maximum_bytes is None else maximum_bytes
    if path.stat().st_size > maximum_bytes:
        raise SourceReadError(f"log source exceeds the {maximum_bytes}-byte safety limit")
    with path.open("rb") as f:
        return decode_text(read_limited_bytes(f, maximum_bytes, "log source"))


def parse_world_location(location: str) -> tuple[str, str]:
    m = re.match(r"^(?P<world_id>wrld_[0-9a-fA-F-]+)(?::(?P<instance>[^~]+))?", location)
    if not m:
        return "", ""
    return m.group("world_id") or "", m.group("instance") or ""


def close_session(session: dict, end_raw: str, reason: str) -> ParsedSession:
    session["end_raw"] = end_raw
    session["end_ts"] = log_time_to_iso(end_raw)
    session["end_reason"] = reason
    return ParsedSession(
        start_raw=session["start_raw"],
        start_ts=session["start_ts"],
        end_raw=session["end_raw"],
        end_ts=session["end_ts"],
        end_reason=session["end_reason"],
        world_name=session["world_name"],
        location=session["location"],
        world_id=session["world_id"],
        instance_id=session["instance_id"],
        events=session["events"],
        index_in_source=session["index_in_source"],
    )


def parse_log_text(text: str) -> list[ParsedSession]:
    sessions: list[ParsedSession] = []
    current: dict | None = None
    last_ts_raw: str | None = None
    app_quit_raw: str | None = None
    source_session_index = 0
    event_seq = 0

    for line in text.splitlines():
        ts_match = LOG_TS_RE.match(line)
        if ts_match:
            last_ts_raw = ts_match.group("ts")

        entering = ENTERING_RE.match(line)
        if entering:
            if current is not None:
                sessions.append(close_session(current, entering.group("ts"), "次のワールド/インスタンスへ移動"))

            source_session_index += 1
            event_seq = 0
            current = {
                "index_in_source": source_session_index,
                "start_raw": entering.group("ts"),
                "start_ts": log_time_to_iso(entering.group("ts")),
                "world_name": entering.group("world").strip(),
                "location": "",
                "world_id": "",
                "instance_id": "",
                "events": [],
            }
            continue

        if current is not None and not current["location"]:
            joining = JOINING_RE.match(line)
            if joining:
                location = joining.group("loc").strip()
                world_id, instance_id = parse_world_location(location)
                current["location"] = location
                current["world_id"] = world_id
                current["instance_id"] = instance_id
                continue

        if current is not None:
            player = PLAYER_RE.match(line)
            if player:
                action = player.group("action")
                event_seq += 1
                current["events"].append(
                    ParsedEvent(
                        time_raw=player.group("ts"),
                        time_iso=log_time_to_iso(player.group("ts")),
                        event="入室" if action == "Joined" else "退室",
                        action=action,
                        display_name=player.group("name").strip(),
                        user_id=player.group("user_id").strip(),
                        seq=event_seq,
                    )
                )
                continue

        app_quit = APP_QUIT_RE.match(line)
        if app_quit:
            app_quit_raw = app_quit.group("ts")

    if current is not None:
        if app_quit_raw:
            sessions.append(close_session(current, app_quit_raw, "VRChat終了"))
        elif last_ts_raw:
            sessions.append(close_session(current, last_ts_raw, "ログ最終時刻"))

    return sessions
