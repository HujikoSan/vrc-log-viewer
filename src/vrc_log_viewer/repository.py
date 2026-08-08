from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import struct
import zipfile
from datetime import datetime
from pathlib import Path

from .config import (
    ARCHIVE_FILTERED_SOURCE_TYPE,
    DATA_DIR,
    DB_PATH,
    DB_RECONSTRUCTED_MERGE_GAP_MS,
    DB_RECONSTRUCTED_SOURCE_TYPE,
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_BACKUP_DB_PATH,
    DEFAULT_CURRENT_LOG_DIR,
    DEFAULT_RAW_LOG_DIR,
    OUTPUT_DIR,
    PARSER_VERSION,
    REJOIN_HEAD_WINDOW_SECONDS,
    REJOIN_MAX_GAP_SECONDS,
    REJOIN_TAIL_WINDOW_SECONDS,
    read_self_user_id,
)
from .models import DbInterval, DbLocationRow, LogBackupResult, ParsedEvent, ParsedSession, SessionRow, SourceItem
from .parser import (
    MAX_LOG_SOURCE_BYTES,
    SourceReadError,
    decode_text,
    iso_to_dt,
    ms_to_iso,
    ms_to_log_time,
    parse_log_text,
    parse_world_location,
    read_limited_bytes,
    read_text_file,
)


INDEX_DB_PREWARM_CHUNK_SIZE = 4 * 1024 * 1024
MAX_ARCHIVE_FILE_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_ENTRY_COUNT = 4_096
MAX_ARCHIVE_CENTRAL_DIRECTORY_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_TOTAL_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_MANIFEST_BYTES = 64 * 1024
MAX_ARCHIVE_COMPRESSION_RATIO = 200.0
FILTERED_ARCHIVE_MIN_VERSION = 2
ARCHIVE_VALIDATION_ENTRY = "<archive>"
ZIP_EOCD_SIGNATURE = b"PK\x05\x06"
ZIP_EOCD_STRUCT = struct.Struct("<4s4H2LH")
ZIP_EOCD_MAX_SIZE = ZIP_EOCD_STRUCT.size + 65_535
_prewarmed_db_paths: set[Path] = set()


def zip_entry_safety_error(info: zipfile.ZipInfo, maximum_bytes: int) -> str:
    if info.file_size < 0 or info.compress_size < 0:
        return "archive entry has invalid size metadata"
    if info.file_size > maximum_bytes:
        return f"archive entry exceeds the {maximum_bytes}-byte safety limit"
    if info.flag_bits & 0x1:
        return "encrypted archive entries are not supported"
    if info.file_size > 0:
        if info.compress_size == 0:
            return "archive entry has an unsafe compression ratio"
        if info.file_size / info.compress_size > MAX_ARCHIVE_COMPRESSION_RATIO:
            return "archive entry has an unsafe compression ratio"
    return ""


def zip_path_preflight_error(path: Path, size: int | None = None) -> str:
    size = path.stat().st_size if size is None else size
    if size > MAX_ARCHIVE_FILE_BYTES:
        return f"archive exceeds the {MAX_ARCHIVE_FILE_BYTES}-byte safety limit"
    if size < ZIP_EOCD_STRUCT.size:
        return "archive end record is missing"

    with path.open("rb") as stream:
        tail_size = min(size, ZIP_EOCD_MAX_SIZE)
        stream.seek(size - tail_size)
        tail = read_limited_bytes(stream, tail_size, "archive metadata")

    offset = tail.rfind(ZIP_EOCD_SIGNATURE)
    if offset < 0 or offset + ZIP_EOCD_STRUCT.size > len(tail):
        return "archive end record is missing"
    (
        _signature,
        disk_number,
        central_disk,
        entries_on_disk,
        entry_count,
        central_size,
        _central_offset,
        comment_length,
    ) = ZIP_EOCD_STRUCT.unpack_from(tail, offset)
    if offset + ZIP_EOCD_STRUCT.size + comment_length != len(tail):
        return "archive end record is malformed"
    if disk_number != 0 or central_disk != 0 or entries_on_disk != entry_count:
        return "multi-disk archives are not supported"
    if entry_count == 0xFFFF or central_size == 0xFFFFFFFF:
        return "ZIP64 archives are not supported"
    if entry_count > MAX_ARCHIVE_ENTRY_COUNT:
        return f"archive contains more than {MAX_ARCHIVE_ENTRY_COUNT} entries"
    if central_size > MAX_ARCHIVE_CENTRAL_DIRECTORY_BYTES:
        return "archive central directory exceeds the safety limit"
    return ""


def zip_contents_safety_error(infos: list[zipfile.ZipInfo]) -> str:
    if len(infos) > MAX_ARCHIVE_ENTRY_COUNT:
        return f"archive contains more than {MAX_ARCHIVE_ENTRY_COUNT} entries"
    total_size = 0
    for info in infos:
        if info.file_size < 0 or info.compress_size < 0:
            return "archive contains invalid size metadata"
        if not info.is_dir():
            total_size += info.file_size
            if total_size > MAX_ARCHIVE_TOTAL_UNCOMPRESSED_BYTES:
                return "archive uncompressed total exceeds the safety limit"
    return ""


def read_zip_entry_bytes(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    maximum_bytes: int,
    label: str,
) -> bytes:
    error = zip_entry_safety_error(info, maximum_bytes)
    if error:
        raise SourceReadError(error)
    with zf.open(info) as stream:
        return read_limited_bytes(stream, maximum_bytes, label)


def invalid_archive_source(
    zip_path: Path,
    zip_stat,
    source_type: str,
    error: str,
) -> SourceItem:
    return SourceItem(
        source_key=source_id_for_zip_entry(
            zip_path,
            ARCHIVE_VALIDATION_ENTRY,
            source_type,
        ),
        source_type=source_type,
        path=zip_path,
        entry_name=ARCHIVE_VALIDATION_ENTRY,
        size=zip_stat.st_size,
        mtime_ns=zip_stat.st_mtime_ns,
        parent_size=zip_stat.st_size,
        parent_mtime_ns=zip_stat.st_mtime_ns,
        validation_error=error,
    )


def read_filtered_archive_manifest(
    zf: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
) -> tuple[dict[str, object] | None, str]:
    manifest_infos = [info for info in infos if info.filename == "manifest.json"]
    if not manifest_infos:
        return None, ""
    if len(manifest_infos) != 1:
        return None, "archive contains duplicate manifest.json entries"

    try:
        manifest_data = read_zip_entry_bytes(
            zf,
            manifest_infos[0],
            MAX_ARCHIVE_MANIFEST_BYTES,
            "archive manifest",
        )
        manifest = json.loads(decode_text(manifest_data))
    except (json.JSONDecodeError, RuntimeError, UnicodeDecodeError) as exc:
        return None, f"archive manifest is invalid: {type(exc).__name__}"

    if not isinstance(manifest, dict):
        return None, "archive manifest must be a JSON object"
    archive_version = manifest.get("archive_version")
    if type(archive_version) is not int or archive_version < FILTERED_ARCHIVE_MIN_VERSION:
        return None, "archive manifest has an unsupported archive_version"
    if "description" in manifest and not isinstance(manifest["description"], str):
        return None, "archive manifest description must be a string"
    return manifest, ""

SESSION_LIST_SQL = """
    SELECT id, identity_key, source_key, source_type, log_name, start_ts, end_ts,
           end_reason, world_name, location, world_id, instance_id,
           player_count, event_count
    FROM sessions NOT INDEXED
    WHERE source_type <> 'archive'
    ORDER BY start_ts DESC
"""

SESSION_MERGE_METADATA_SQL = """
    SELECT e.session_id, e.time_ts, e.action, e.display_name, e.user_id
    FROM events AS e NOT INDEXED
    INNER JOIN sessions AS s ON s.id = e.session_id
    WHERE s.source_type <> 'archive'
      AND (e.user_id = ? OR e.action = 'Joined')
    ORDER BY e.session_id, e.time_ts, e.id
"""


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    DEFAULT_RAW_LOG_DIR.mkdir(parents=True, exist_ok=True)


def prewarm_index_db_file_cache(path: Path = DB_PATH) -> int:
    try:
        cache_key = path.resolve()
    except OSError:
        return 0
    if cache_key in _prewarmed_db_paths:
        return 0
    _prewarmed_db_paths.add(cache_key)

    total_bytes = 0
    buffer = bytearray(INDEX_DB_PREWARM_CHUNK_SIZE)
    try:
        with path.open("rb", buffering=0) as stream:
            while read_bytes := stream.readinto(buffer):
                total_bytes += read_bytes
    except OSError:
        return 0
    return total_bytes


def files_match(left: Path, right: Path) -> bool:
    try:
        left_stat = left.stat()
        right_stat = right.stat()
    except OSError:
        return False
    return left_stat.st_size == right_stat.st_size and left_stat.st_mtime_ns == right_stat.st_mtime_ns


def backup_current_logs(
    source_dir: Path = DEFAULT_CURRENT_LOG_DIR,
    destination_dir: Path = DEFAULT_RAW_LOG_DIR,
) -> LogBackupResult:
    result = LogBackupResult(errors=[])
    destination_dir.mkdir(parents=True, exist_ok=True)
    if not source_dir.exists():
        result.failed += 1
        result.errors.append(f"ログフォルダが見つかりません: {source_dir}")
        return result

    for source_path in sorted(source_dir.glob("output_log_*.txt")):
        destination_path = destination_dir / source_path.name
        try:
            exists = destination_path.exists()
            if exists and files_match(source_path, destination_path):
                result.skipped += 1
                continue
            shutil.copy2(source_path, destination_path)
            if exists:
                result.updated += 1
            else:
                result.copied += 1
        except Exception as exc:
            result.failed += 1
            result.errors.append(f"{source_path.name}: {exc}")
    return result


def connect_db() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sources (
            source_key TEXT PRIMARY KEY,
            source_type TEXT NOT NULL,
            path TEXT NOT NULL,
            entry_name TEXT NOT NULL DEFAULT '',
            size INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            parent_size INTEGER NOT NULL DEFAULT 0,
            parent_mtime_ns INTEGER NOT NULL DEFAULT 0,
            parsed_at TEXT NOT NULL,
            parser_version INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            identity_key TEXT NOT NULL,
            source_key TEXT NOT NULL,
            source_type TEXT NOT NULL,
            log_name TEXT NOT NULL,
            start_ts TEXT NOT NULL,
            end_ts TEXT NOT NULL,
            end_reason TEXT NOT NULL,
            world_name TEXT NOT NULL,
            location TEXT NOT NULL,
            world_id TEXT NOT NULL,
            instance_id TEXT NOT NULL,
            player_count INTEGER NOT NULL,
            event_count INTEGER NOT NULL,
            FOREIGN KEY(source_key) REFERENCES sources(source_key) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            time_ts TEXT NOT NULL,
            event TEXT NOT NULL,
            action TEXT NOT NULL,
            display_name TEXT NOT NULL,
            user_id TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_sessions_start ON sessions(start_ts);
        CREATE INDEX IF NOT EXISTS idx_sessions_identity ON sessions(identity_key);
        CREATE INDEX IF NOT EXISTS idx_events_session_seq ON events(session_id, seq);
        """
    )
    ensure_column(conn, "sources", "parser_version", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "events", "user_id", "TEXT NOT NULL DEFAULT ''")
    conn.commit()


def ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def source_id_for_file(path: Path, source_type: str) -> str:
    return f"{source_type}|{str(path.resolve()).lower()}"


def source_id_for_zip_entry(zip_path: Path, entry_name: str, source_type: str = "archive") -> str:
    return f"{source_type}|{str(zip_path.resolve()).lower()}|{entry_name}"


def scan_file_sources(directory: Path, source_type: str) -> list[SourceItem]:
    if not directory.exists():
        return []
    items: list[SourceItem] = []
    for path in sorted(directory.glob("output_log_*.txt")):
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append(
            SourceItem(
                source_key=source_id_for_file(path, source_type),
                source_type=source_type,
                path=path,
                entry_name="",
                size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
                parent_size=0,
                parent_mtime_ns=0,
                validation_error=(
                    f"log source exceeds the {MAX_LOG_SOURCE_BYTES}-byte safety limit"
                    if stat.st_size > MAX_LOG_SOURCE_BYTES
                    else ""
                ),
            )
        )
    return items


def scan_archive_sources(directory: Path) -> list[SourceItem]:
    if not directory.exists():
        return []
    items: list[SourceItem] = []
    for zip_path in sorted(directory.glob("*.zip")):
        zip_stat = None
        try:
            zip_stat = zip_path.stat()
            preflight_error = zip_path_preflight_error(zip_path, zip_stat.st_size)
            if preflight_error:
                items.append(invalid_archive_source(zip_path, zip_stat, "archive", preflight_error))
                continue
            with zipfile.ZipFile(zip_path) as zf:
                infos = zf.infolist()
                contents_error = zip_contents_safety_error(infos)
                if contents_error:
                    items.append(invalid_archive_source(zip_path, zip_stat, "archive", contents_error))
                    continue
                for info in infos:
                    if info.is_dir() or not info.filename.lower().endswith(".txt"):
                        continue
                    items.append(
                        SourceItem(
                            source_key=source_id_for_zip_entry(zip_path, info.filename),
                            source_type="archive",
                            path=zip_path,
                            entry_name=info.filename,
                            size=info.file_size,
                            mtime_ns=info.CRC,
                            parent_size=zip_stat.st_size,
                            parent_mtime_ns=zip_stat.st_mtime_ns,
                            validation_error=zip_entry_safety_error(info, MAX_LOG_SOURCE_BYTES),
                        )
                    )
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
            if zip_stat is not None:
                items.append(
                    invalid_archive_source(
                        zip_path,
                        zip_stat,
                        "archive",
                        f"archive cannot be read: {type(exc).__name__}",
                    )
                )
    return items


def scan_filtered_archive_sources(directory: Path) -> list[SourceItem]:
    if not directory.exists():
        return []
    items: list[SourceItem] = []
    for zip_path in sorted(directory.glob("*.zip")):
        zip_stat = None
        try:
            zip_stat = zip_path.stat()
            preflight_error = zip_path_preflight_error(zip_path, zip_stat.st_size)
            if preflight_error:
                items.append(
                    invalid_archive_source(
                        zip_path,
                        zip_stat,
                        ARCHIVE_FILTERED_SOURCE_TYPE,
                        preflight_error,
                    )
                )
                continue
            with zipfile.ZipFile(zip_path) as zf:
                infos = zf.infolist()
                contents_error = zip_contents_safety_error(infos)
                if contents_error:
                    items.append(
                        invalid_archive_source(
                            zip_path,
                            zip_stat,
                            ARCHIVE_FILTERED_SOURCE_TYPE,
                            contents_error,
                        )
                    )
                    continue
                manifest, manifest_error = read_filtered_archive_manifest(zf, infos)
                if manifest_error:
                    items.append(
                        invalid_archive_source(
                            zip_path,
                            zip_stat,
                            ARCHIVE_FILTERED_SOURCE_TYPE,
                            manifest_error,
                        )
                    )
                    continue
                if manifest is None:
                    continue

                for info in infos:
                    normalized_name = info.filename.replace("\\", "/")
                    if (
                        info.is_dir()
                        or not normalized_name.startswith("filtered_logs/")
                        or not normalized_name.lower().endswith(".txt")
                    ):
                        continue
                    items.append(
                        SourceItem(
                            source_key=source_id_for_zip_entry(
                                zip_path,
                                info.filename,
                                ARCHIVE_FILTERED_SOURCE_TYPE,
                            ),
                            source_type=ARCHIVE_FILTERED_SOURCE_TYPE,
                            path=zip_path,
                            entry_name=info.filename,
                            size=info.file_size,
                            mtime_ns=info.CRC,
                            parent_size=zip_stat.st_size,
                            parent_mtime_ns=zip_stat.st_mtime_ns,
                            validation_error=zip_entry_safety_error(info, MAX_LOG_SOURCE_BYTES),
                        )
                    )
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
            if zip_stat is not None:
                items.append(
                    invalid_archive_source(
                        zip_path,
                        zip_stat,
                        ARCHIVE_FILTERED_SOURCE_TYPE,
                        f"archive cannot be read: {type(exc).__name__}",
                    )
                )
    return items


def scan_db_reconstructed_source(path: Path = DEFAULT_BACKUP_DB_PATH) -> list[SourceItem]:
    if not path.exists():
        return []
    try:
        stat = path.stat()
    except OSError:
        return []
    return [
        SourceItem(
            source_key=f"{DB_RECONSTRUCTED_SOURCE_TYPE}|{str(path.resolve()).lower()}",
            source_type=DB_RECONSTRUCTED_SOURCE_TYPE,
            path=path,
            entry_name="",
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            parent_size=0,
            parent_mtime_ns=0,
        )
    ]


def all_default_sources() -> list[SourceItem]:
    return (
        scan_db_reconstructed_source()
        + scan_filtered_archive_sources(DEFAULT_ARCHIVE_DIR)
        + scan_file_sources(DEFAULT_RAW_LOG_DIR, "raw")
        + scan_file_sources(DEFAULT_CURRENT_LOG_DIR, "current")
    )


def source_is_current(conn: sqlite3.Connection, item: SourceItem) -> bool:
    row = conn.execute(
        """
        SELECT size, mtime_ns, parent_size, parent_mtime_ns, parser_version, status
        FROM sources WHERE source_key = ?
        """,
        (item.source_key,),
    ).fetchone()
    if not row:
        return False
    return (
        row["size"] == item.size
        and row["mtime_ns"] == item.mtime_ns
        and row["parent_size"] == item.parent_size
        and row["parent_mtime_ns"] == item.parent_mtime_ns
        and row["parser_version"] == PARSER_VERSION
        and row["status"] == "ok"
    )


def clean_db_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).replace("\r", " ").replace("\n", " ").strip()


def db_location_from_row(row: sqlite3.Row) -> DbLocationRow:
    return DbLocationRow(
        id=int(row["id"]),
        user_id=int(row["userId"]),
        user_api_id=clean_db_text(row["userApiId"]),
        display_name=clean_db_text(row["displayName"]),
        start_at=int(row["startAt"]),
        end_at=int(row["endAt"]),
        world_api_id=clean_db_text(row["worldApiId"]),
        world_name=clean_db_text(row["worldName"]),
        instance_number=clean_db_text(row["instanceNumber"]),
        instance_id=clean_db_text(row["instanceId"]),
        location_key=int(row["locationKey"]),
        master_location=clean_db_text(row["masterLocation"]),
        master_instance_number=clean_db_text(row["masterInstanceNumber"]),
        master_instance_id=clean_db_text(row["masterInstanceId"]),
    )


def db_normalized_location(row: DbLocationRow) -> str:
    if row.master_location:
        return row.master_location
    if not row.world_api_id:
        return ""
    instance = row.master_instance_id or row.instance_id or row.instance_number or row.master_instance_number
    if not instance:
        return row.world_api_id
    if instance.startswith("wrld_"):
        return instance
    return f"{row.world_api_id}:{instance}"


def fetch_db_location_rows(path: Path) -> list[DbLocationRow]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        sql = """
            SELECT
                l.id,
                l.userId,
                u.apiId AS userApiId,
                u.displayName,
                l.startAt,
                l.endAt,
                w.apiId AS worldApiId,
                w.name AS worldName,
                l.instanceNumber,
                l.instanceId,
                l.locationKey,
                lm.location AS masterLocation,
                lm.instanceNumber AS masterInstanceNumber,
                lm.instanceId AS masterInstanceId
            FROM Location AS l
            JOIN User AS u ON u.id = l.userId
            LEFT JOIN World AS w ON w.id = l.worldId
            LEFT JOIN LocationMaster AS lm ON lm.id = l.locationKey
            WHERE l.endAt > l.startAt
            ORDER BY l.userId, l.startAt, l.endAt
        """
        return [db_location_from_row(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def merge_db_location_rows(rows: list[DbLocationRow]) -> list[DbInterval]:
    grouped: dict[tuple[int, str], list[DbLocationRow]] = {}
    for row in rows:
        location = db_normalized_location(row)
        if not location or not row.world_name or row.end_at <= row.start_at:
            continue
        grouped.setdefault((row.user_id, location), []).append(row)

    intervals: list[DbInterval] = []
    for (_, location), group_rows in grouped.items():
        group_rows.sort(key=lambda item: (item.start_at, item.end_at, item.id))
        current: DbInterval | None = None
        for row in group_rows:
            if current is not None and row.start_at <= current.end_at + DB_RECONSTRUCTED_MERGE_GAP_MS:
                current.end_at = max(current.end_at, row.end_at)
                continue

            current = DbInterval(
                user_id=row.user_id,
                user_api_id=row.user_api_id,
                display_name=row.display_name,
                start_at=row.start_at,
                end_at=row.end_at,
                location=location,
                world_api_id=row.world_api_id,
                world_name=row.world_name,
                instance_number=row.instance_number or row.master_instance_number,
            )
            intervals.append(current)

    intervals.sort(key=lambda item: (item.start_at, item.end_at, item.user_id, item.location))
    return intervals


def db_reconstructed_sessions(path: Path, self_user_id: str) -> list[ParsedSession]:
    intervals = merge_db_location_rows(fetch_db_location_rows(path))
    by_location: dict[str, list[DbInterval]] = {}
    for interval in intervals:
        by_location.setdefault(interval.location, []).append(interval)

    self_intervals = [
        interval
        for interval in intervals
        if interval.user_api_id == self_user_id and interval.end_at > interval.start_at and interval.world_name
    ]
    self_intervals.sort(key=lambda item: (item.start_at, item.end_at, item.location))

    sessions: list[ParsedSession] = []
    for index, self_interval in enumerate(self_intervals, start=1):
        events: list[ParsedEvent] = [
            ParsedEvent(
                time_raw=ms_to_log_time(self_interval.start_at),
                time_iso=ms_to_iso(self_interval.start_at),
                event="入室",
                action="Joined",
                display_name=self_interval.display_name,
                user_id=self_interval.user_api_id,
                seq=1,
            )
        ]

        for other in by_location.get(self_interval.location, []):
            if other.user_id == self_interval.user_id:
                continue
            if other.end_at <= self_interval.start_at or other.start_at >= self_interval.end_at:
                continue

            visible_start = max(self_interval.start_at, other.start_at)
            visible_end = min(self_interval.end_at, other.end_at)
            if visible_end <= visible_start:
                continue

            events.append(
                ParsedEvent(
                    time_raw=ms_to_log_time(visible_start),
                    time_iso=ms_to_iso(visible_start),
                    event="入室",
                    action="Joined",
                    display_name=other.display_name,
                    user_id=other.user_api_id,
                    seq=0,
                )
            )
            if other.end_at < self_interval.end_at:
                events.append(
                    ParsedEvent(
                        time_raw=ms_to_log_time(other.end_at),
                        time_iso=ms_to_iso(other.end_at),
                        event="退室",
                        action="Left",
                        display_name=other.display_name,
                        user_id=other.user_api_id,
                        seq=0,
                    )
                )

        events.append(
            ParsedEvent(
                time_raw=ms_to_log_time(self_interval.end_at),
                time_iso=ms_to_iso(self_interval.end_at),
                event="退室",
                action="Left",
                display_name=self_interval.display_name,
                user_id=self_interval.user_api_id,
                seq=0,
            )
        )
        event_priority = {"Joined": 0, "Left": 1}
        events.sort(
            key=lambda event: (
                event.time_iso,
                0 if event.user_id == self_interval.user_api_id and event.action == "Joined" else 1,
                event_priority.get(event.action, 9),
                event.display_name,
                event.user_id,
            )
        )
        for seq, event in enumerate(events, start=1):
            event.seq = seq

        world_id, instance_id = parse_world_location(self_interval.location)
        sessions.append(
            ParsedSession(
                start_raw=ms_to_log_time(self_interval.start_at),
                start_ts=ms_to_iso(self_interval.start_at),
                end_raw=ms_to_log_time(self_interval.end_at),
                end_ts=ms_to_iso(self_interval.end_at),
                end_reason="db_backup.sqlite復元",
                world_name=self_interval.world_name,
                location=self_interval.location,
                world_id=world_id or self_interval.world_api_id,
                instance_id=instance_id or self_interval.instance_number,
                events=events,
                index_in_source=index,
            )
        )

    return sessions


def read_source_text(item: SourceItem) -> str:
    if item.validation_error:
        raise SourceReadError(item.validation_error)
    if item.entry_name:
        preflight_error = zip_path_preflight_error(item.path)
        if preflight_error:
            raise SourceReadError(preflight_error)
        with zipfile.ZipFile(item.path) as zf:
            infos = zf.infolist()
            contents_error = zip_contents_safety_error(infos)
            if contents_error:
                raise SourceReadError(contents_error)
            try:
                info = zf.getinfo(item.entry_name)
            except KeyError as exc:
                raise SourceReadError("archive entry is missing") from exc
            return decode_text(
                read_zip_entry_bytes(
                    zf,
                    info,
                    MAX_LOG_SOURCE_BYTES,
                    "archive log entry",
                )
            )
    return read_text_file(item.path, MAX_LOG_SOURCE_BYTES)


def store_source_result(
    conn: sqlite3.Connection,
    item: SourceItem,
    sessions: list[ParsedSession],
    status: str = "ok",
    error: str = "",
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with conn:
        conn.execute("DELETE FROM sources WHERE source_key = ?", (item.source_key,))
        conn.execute(
            """
            INSERT INTO sources (
                source_key, source_type, path, entry_name, size, mtime_ns,
                parent_size, parent_mtime_ns, parsed_at, parser_version, status, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.source_key,
                item.source_type,
                str(item.path),
                item.entry_name,
                item.size,
                item.mtime_ns,
                item.parent_size,
                item.parent_mtime_ns,
                now,
                PARSER_VERSION,
                status,
                error,
            ),
        )

        for session in sessions:
            basis = f"{item.source_key}|{session.index_in_source}|{session.start_ts}|{session.location}"
            session_id = hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()
            conn.execute(
                """
                INSERT INTO sessions (
                    id, identity_key, source_key, source_type, log_name, start_ts, end_ts,
                    end_reason, world_name, location, world_id, instance_id,
                    player_count, event_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    session.identity_key,
                    item.source_key,
                    item.source_type,
                    item.log_name,
                    session.start_ts,
                    session.end_ts,
                    session.end_reason,
                    session.world_name,
                    session.location,
                    session.world_id,
                    session.instance_id,
                    session.player_count,
                    session.event_count,
                ),
            )

            for event in session.events:
                conn.execute(
                    """
                    INSERT INTO events (
                        session_id, seq, time_ts, event, action, display_name, user_id, note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, '')
                    """,
                    (
                        session_id,
                        event.seq,
                        event.time_iso,
                        event.event,
                        event.action,
                        event.display_name,
                        event.user_id,
                    ),
                )


def update_index(progress: callable | None = None) -> tuple[int, int, int]:
    conn = connect_db()
    try:
        sources = all_default_sources()
        if sources:
            source_keys = [item.source_key for item in sources]
            placeholders = ",".join("?" for _ in source_keys)
            with conn:
                conn.execute(f"DELETE FROM sources WHERE source_key NOT IN ({placeholders})", source_keys)
        parsed = 0
        skipped = 0
        failed = 0

        for i, item in enumerate(sources, start=1):
            if source_is_current(conn, item):
                skipped += 1
                continue

            if progress:
                progress(f"解析中 {i}/{len(sources)}: {item.log_name}")

            try:
                if item.source_type == DB_RECONSTRUCTED_SOURCE_TYPE:
                    sessions = db_reconstructed_sessions(item.path, read_self_user_id())
                else:
                    text = read_source_text(item)
                    sessions = parse_log_text(text)
                store_source_result(conn, item, sessions)
                parsed += 1
            except Exception as exc:
                store_source_result(conn, item, [], status="error", error=str(exc))
                failed += 1
        return parsed, skipped, failed
    finally:
        conn.close()


def sessions_are_duplicates(left: SessionRow, right: SessionRow) -> bool:
    if left.source_key == right.source_key:
        return False
    if left.identity_key == right.identity_key:
        return True

    approximate_source_types = {ARCHIVE_FILTERED_SOURCE_TYPE, DB_RECONSTRUCTED_SOURCE_TYPE}
    if left.source_type not in approximate_source_types and right.source_type not in approximate_source_types:
        return False

    if left.world_id and right.world_id:
        if left.world_id != right.world_id:
            return False
    elif left.world_name != right.world_name:
        return False

    if left.instance_id and right.instance_id and left.instance_id != right.instance_id:
        return False

    left_start = iso_to_dt(left.start_ts)
    left_end = iso_to_dt(left.end_ts)
    right_start = iso_to_dt(right.start_ts)
    right_end = iso_to_dt(right.end_ts)
    overlaps = left_start < right_end and right_start < left_end
    close_start = abs((left_start - right_start).total_seconds()) <= 120
    return overlaps or close_start


def deduplicate_source_copies(candidates: list[SessionRow]) -> list[SessionRow]:
    priority = {
        "current": 0,
        "raw": 1,
        ARCHIVE_FILTERED_SOURCE_TYPE: 2,
        DB_RECONSTRUCTED_SOURCE_TYPE: 3,
    }
    ordered = sorted(
        candidates,
        key=lambda session: (
            priority.get(session.source_type, 9),
            session.start_ts,
            session.end_ts,
        ),
    )
    selected: list[SessionRow] = []
    for session in ordered:
        if any(sessions_are_duplicates(session, existing) for existing in selected):
            continue
        selected.append(session)
    return selected


def load_session_merge_metadata(
    conn: sqlite3.Connection,
    self_user_id: str,
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, set[str]]]:
    self_events_by_session: dict[str, list[tuple[str, str]]] = {}
    joined_users_by_session: dict[str, set[str]] = {}
    rows = conn.execute(SESSION_MERGE_METADATA_SQL, (self_user_id,)).fetchall()
    for row in rows:
        session_id = str(row["session_id"])
        action = str(row["action"])
        user_id = str(row["user_id"] or "")
        display_name = str(row["display_name"] or "")
        if action == "Joined":
            user_key = user_id or (f"name:{display_name}" if display_name else "")
            if user_key:
                joined_users_by_session.setdefault(session_id, set()).add(user_key)
        if user_id == self_user_id:
            self_events_by_session.setdefault(session_id, []).append((str(row["time_ts"]), action))
    return self_events_by_session, joined_users_by_session


def sessions_form_rejoin(
    previous: SessionRow,
    following: SessionRow,
    self_events_by_session: dict[str, list[tuple[str, str]]],
) -> bool:
    if previous.source_key != following.source_key:
        return False
    previous_location = previous.location.strip().casefold()
    following_location = following.location.strip().casefold()
    if not previous_location or previous_location != following_location:
        return False
    if previous.end_reason != "次のワールド/インスタンスへ移動":
        return False

    previous_end = iso_to_dt(previous.end_ts)
    following_start = iso_to_dt(following.start_ts)
    if following_start < previous_end:
        return False

    previous_self_events = self_events_by_session.get(previous.id, [])
    following_self_events = self_events_by_session.get(following.id, [])
    if not previous_self_events or not following_self_events:
        return False

    previous_time_raw, previous_action = previous_self_events[-1]
    following_time_raw, following_action = following_self_events[0]
    if previous_action != "Left" or following_action != "Joined":
        return False

    previous_left = iso_to_dt(previous_time_raw)
    following_joined = iso_to_dt(following_time_raw)
    tail_seconds = (previous_end - previous_left).total_seconds()
    head_seconds = (following_joined - following_start).total_seconds()
    gap_seconds = (following_joined - previous_left).total_seconds()
    return (
        0 <= tail_seconds <= REJOIN_TAIL_WINDOW_SECONDS
        and 0 <= head_seconds <= REJOIN_HEAD_WINDOW_SECONDS
        and 0 <= gap_seconds <= REJOIN_MAX_GAP_SECONDS
    )


def merged_rejoin_session(
    members: list[SessionRow],
    joined_users_by_session: dict[str, set[str]],
) -> SessionRow:
    if len(members) == 1:
        return members[0]

    member_ids = tuple(member.id for member in members)
    joined_users: set[str] = set()
    for member_id in member_ids:
        joined_users.update(joined_users_by_session.get(member_id, set()))
    player_count = len(joined_users) if joined_users else max(member.player_count for member in members)
    first = members[0]
    last = members[-1]
    return SessionRow(
        id=first.id,
        identity_key=first.identity_key,
        source_key=first.source_key,
        source_type=first.source_type,
        log_name=first.log_name,
        start_ts=first.start_ts,
        end_ts=last.end_ts,
        end_reason=last.end_reason,
        world_name=first.world_name,
        location=first.location,
        world_id=first.world_id,
        instance_id=first.instance_id,
        player_count=player_count,
        event_count=sum(member.event_count for member in members),
        member_session_ids=member_ids,
        rejoin_count=len(members) - 1,
    )


def merge_rejoin_sessions(
    sessions: list[SessionRow],
    self_events_by_session: dict[str, list[tuple[str, str]]],
    joined_users_by_session: dict[str, set[str]],
) -> list[SessionRow]:
    by_source: dict[str, list[SessionRow]] = {}
    for session in sessions:
        by_source.setdefault(session.source_key, []).append(session)

    merged: list[SessionRow] = []
    for source_sessions in by_source.values():
        ordered = sorted(source_sessions, key=lambda session: (session.start_ts, session.end_ts))
        current_members: list[SessionRow] = []
        for session in ordered:
            if current_members and not sessions_form_rejoin(
                current_members[-1],
                session,
                self_events_by_session,
            ):
                merged.append(merged_rejoin_session(current_members, joined_users_by_session))
                current_members = []
            current_members.append(session)
        if current_members:
            merged.append(merged_rejoin_session(current_members, joined_users_by_session))

    return sorted(merged, key=lambda session: session.start_ts, reverse=True)


def load_sessions() -> list[SessionRow]:
    conn = connect_db()
    try:
        rows = conn.execute(SESSION_LIST_SQL).fetchall()
        self_events_by_session, joined_users_by_session = load_session_merge_metadata(
            conn,
            read_self_user_id(),
        )
    finally:
        conn.close()

    candidates = [SessionRow(**dict(row)) for row in rows]
    canonical_sessions = deduplicate_source_copies(candidates)
    return merge_rejoin_sessions(
        canonical_sessions,
        self_events_by_session,
        joined_users_by_session,
    )


def load_events_by_session_ids(
    session_ids: list[str] | tuple[str, ...],
) -> dict[str, list[sqlite3.Row]]:
    ordered_ids = list(dict.fromkeys(session_ids))
    events_by_session = {session_id: [] for session_id in ordered_ids}
    if not ordered_ids:
        return events_by_session

    conn = connect_db()
    try:
        for offset in range(0, len(ordered_ids), 500):
            batch = ordered_ids[offset : offset + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT id, session_id, time_ts, event, action, display_name, user_id, note, seq
                FROM events
                WHERE session_id IN ({placeholders})
                ORDER BY session_id, seq, id
                """,
                batch,
            ).fetchall()
            for row in rows:
                events_by_session[str(row["session_id"])].append(row)
        return events_by_session
    finally:
        conn.close()


def load_events_for_sessions(sessions: list[SessionRow]) -> dict[str, list[sqlite3.Row]]:
    session_ids = [
        session_id
        for session in sessions
        for session_id in session.event_session_ids
    ]
    return load_events_by_session_ids(session_ids)


def load_events(session: SessionRow | str) -> list[sqlite3.Row]:
    session_ids = session.event_session_ids if isinstance(session, SessionRow) else (session,)
    events_by_session = load_events_by_session_ids(session_ids)
    return [
        event
        for session_id in session_ids
        for event in events_by_session.get(session_id, [])
    ]


def index_requires_parser_update() -> bool:
    conn = connect_db()
    try:
        current_keys = {item.source_key for item in all_default_sources()}
        if not current_keys:
            return False
        placeholders = ",".join("?" for _ in current_keys)
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS stale_count
            FROM sources
            WHERE status = 'ok'
              AND source_key IN ({placeholders})
              AND parser_version <> ?
            """,
            (*current_keys, PARSER_VERSION),
        ).fetchone()
        return bool(row and row["stale_count"] > 0)
    finally:
        conn.close()


def session_ids_matching_user(term: str) -> set[str]:
    term = term.strip()
    if not term:
        return set()

    conn = connect_db()
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT events.session_id
            FROM events
            WHERE display_name LIKE ? COLLATE NOCASE
            """,
            (f"%{term}%",),
        ).fetchall()
        return {str(row["session_id"]) for row in rows}
    finally:
        conn.close()
