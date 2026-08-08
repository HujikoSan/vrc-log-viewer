from __future__ import annotations

import json
import zipfile
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
RAW_LOG_PATH = ROOT_DIR / "samples" / "raw_logs" / "output_log_sample.txt"
ARCHIVE_PATH = ROOT_DIR / "samples" / "archive" / "sample_logs.zip"
ZIP_TIMESTAMP = (2000, 1, 1, 0, 0, 0)


def write_entry(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, ZIP_TIMESTAMP)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    archive.writestr(info, data)


def main() -> None:
    manifest = {
        "archive_version": 2,
        "description": "Synthetic example data only",
    }
    ARCHIVE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(ARCHIVE_PATH, "w") as archive:
        write_entry(
            archive,
            "manifest.json",
            (json.dumps(manifest, ensure_ascii=True, indent=2) + "\n").encode("utf-8"),
        )
        write_entry(
            archive,
            f"filtered_logs/{RAW_LOG_PATH.name}",
            RAW_LOG_PATH.read_bytes(),
        )
    print(f"Wrote synthetic archive: {ARCHIVE_PATH}")


if __name__ == "__main__":
    main()
