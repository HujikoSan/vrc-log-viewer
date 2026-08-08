from __future__ import annotations

import os
from pathlib import Path


def _path_from_env(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser().resolve() if value else default.resolve()


ROOT_DIR = _path_from_env(
    "VRC_LOG_VIEWER_HOME",
    Path(__file__).resolve().parents[2],
)
DATA_DIR = _path_from_env("VRC_LOG_VIEWER_DATA_DIR", ROOT_DIR / "data")
OUTPUT_DIR = _path_from_env(
    "VRC_LOG_VIEWER_OUTPUT_DIR",
    ROOT_DIR / "output" / "vrc_log_viewer",
)
DB_PATH = _path_from_env(
    "VRC_LOG_VIEWER_INDEX_DB",
    DATA_DIR / "vrc_log_index.sqlite3",
)
CONFIG_DIR = _path_from_env("VRC_LOG_VIEWER_CONFIG_DIR", ROOT_DIR / "config")
ME_CONFIG_PATH = _path_from_env(
    "VRC_LOG_VIEWER_ME_CONFIG",
    CONFIG_DIR / "me.txt",
)

PARSER_VERSION = 3
SELF_USER_ID_ENV = "VRC_LOG_VIEWER_SELF_USER_ID"

DEFAULT_CURRENT_LOG_DIR = _path_from_env(
    "VRC_LOG_VIEWER_CURRENT_LOG_DIR",
    Path.home() / "AppData" / "LocalLow" / "VRChat" / "VRChat",
)
DEFAULT_RAW_LOG_DIR = _path_from_env(
    "VRC_LOG_VIEWER_RAW_LOG_DIR",
    DATA_DIR / "raw_logs",
)
DEFAULT_ARCHIVE_DIR = _path_from_env(
    "VRC_LOG_VIEWER_ARCHIVE_DIR",
    ROOT_DIR / "archive",
)
DEFAULT_BACKUP_DB_PATH = _path_from_env(
    "VRC_LOG_VIEWER_BACKUP_DB",
    DATA_DIR / "db" / "db_backup.sqlite",
)

DB_RECONSTRUCTED_SOURCE_TYPE = "db_reconstructed"
ARCHIVE_FILTERED_SOURCE_TYPE = "archive_filtered"
DB_RECONSTRUCTED_MERGE_GAP_MS = 90_000
TWO_PERSON_MIN_SEGMENT_SECONDS = 5 * 60
REJOIN_TAIL_WINDOW_SECONDS = 30
REJOIN_HEAD_WINDOW_SECONDS = 120
REJOIN_MAX_GAP_SECONDS = 120
REJOIN_PLAYER_EVENT_WINDOW_SECONDS = 30


def read_self_user_id() -> str:
    env_value = os.environ.get(SELF_USER_ID_ENV, "").strip()
    if env_value.startswith("usr_"):
        return env_value

    try:
        for line in ME_CONFIG_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
            if "apiId:" not in line:
                continue
            value = line.split("apiId:", 1)[1].strip()
            if value.startswith("usr_"):
                return value
    except OSError:
        pass
    return ""
