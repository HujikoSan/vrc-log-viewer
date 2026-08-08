from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
SAMPLES_DIR = ROOT_DIR / "samples"
DEFAULT_OUTPUT_PATH = ROOT_DIR / "data" / "sample" / "vrc_log_index.sqlite3"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build an untracked SQLite index from synthetic sample logs only."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"Output database path (default: {DEFAULT_OUTPUT_PATH})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace the exact output database if it already exists.",
    )
    return parser.parse_args()


def configure_sample_environment(output_path: Path) -> None:
    os.environ["VRC_LOG_VIEWER_HOME"] = str(ROOT_DIR)
    os.environ["VRC_LOG_VIEWER_DATA_DIR"] = str(output_path.parent)
    os.environ["VRC_LOG_VIEWER_OUTPUT_DIR"] = str(output_path.parent / "output")
    os.environ["VRC_LOG_VIEWER_INDEX_DB"] = str(output_path)
    os.environ["VRC_LOG_VIEWER_CONFIG_DIR"] = str(ROOT_DIR / "config")
    os.environ["VRC_LOG_VIEWER_ME_CONFIG"] = str(ROOT_DIR / "config" / "me.example.txt")
    os.environ["VRC_LOG_VIEWER_SELF_USER_ID"] = "usr_example_local"
    os.environ["VRC_LOG_VIEWER_CURRENT_LOG_DIR"] = str(SAMPLES_DIR / "no-current-logs")
    os.environ["VRC_LOG_VIEWER_RAW_LOG_DIR"] = str(SAMPLES_DIR / "raw_logs")
    os.environ["VRC_LOG_VIEWER_ARCHIVE_DIR"] = str(SAMPLES_DIR / "archive")
    os.environ["VRC_LOG_VIEWER_BACKUP_DB"] = str(SAMPLES_DIR / "no-backup.sqlite")


def print_powershell_environment() -> None:
    variable_names = (
        "VRC_LOG_VIEWER_HOME",
        "VRC_LOG_VIEWER_DATA_DIR",
        "VRC_LOG_VIEWER_OUTPUT_DIR",
        "VRC_LOG_VIEWER_INDEX_DB",
        "VRC_LOG_VIEWER_CONFIG_DIR",
        "VRC_LOG_VIEWER_ME_CONFIG",
        "VRC_LOG_VIEWER_SELF_USER_ID",
        "VRC_LOG_VIEWER_CURRENT_LOG_DIR",
        "VRC_LOG_VIEWER_RAW_LOG_DIR",
        "VRC_LOG_VIEWER_ARCHIVE_DIR",
        "VRC_LOG_VIEWER_BACKUP_DB",
    )
    print("\nCopy these commands into the same PowerShell before launching the GUI:")
    for name in variable_names:
        escaped_value = os.environ[name].replace("'", "''")
        print(f"$env:{name} = '{escaped_value}'")


def main() -> None:
    args = parse_args()
    output_path = args.output.expanduser().resolve()
    try:
        output_path.relative_to(SAMPLES_DIR.resolve())
    except ValueError:
        pass
    else:
        raise SystemExit("Refusing to write a generated database inside samples/.")

    if output_path.exists():
        if not args.force:
            raise SystemExit(f"Output already exists; pass --force to replace it: {output_path}")
        output_path.unlink()

    configure_sample_environment(output_path)
    sys.path.insert(0, str(ROOT_DIR / "src"))

    from vrc_log_viewer import repository

    parsed, skipped, failed = repository.update_index()
    with sqlite3.connect(output_path) as connection:
        session_count = connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        event_count = connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    print(
        "Sample index rebuilt: "
        f"parsed={parsed}, skipped={skipped}, failed={failed}, "
        f"sessions={session_count}, events={event_count}, path={output_path}"
    )
    print_powershell_environment()
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
