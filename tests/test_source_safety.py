from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from vrc_log_viewer import repository
from vrc_log_viewer.parser import SourceReadError, read_text_file


VALID_MANIFEST = {"archive_version": 2, "description": "Synthetic test archive"}


def write_filtered_archive(
    path: Path,
    *,
    manifest: object = VALID_MANIFEST,
    manifest_bytes: bytes | None = None,
    logs: dict[str, bytes] | None = None,
    compression: int = zipfile.ZIP_STORED,
) -> None:
    with zipfile.ZipFile(path, "w", compression=compression) as zf:
        if manifest_bytes is not None:
            zf.writestr("manifest.json", manifest_bytes)
        elif manifest is not None:
            zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        for name, data in (logs or {}).items():
            zf.writestr(f"filtered_logs/{name}", data)


class ManifestValidationTests(unittest.TestCase):
    def test_malformed_list_and_bad_versions_become_failed_sources(self) -> None:
        cases = {
            "malformed": (None, b"{"),
            "list": ([{"archive_version": 2}], None),
            "string_version": ({"archive_version": "2"}, None),
            "old_version": ({"archive_version": 1}, None),
            "boolean_version": ({"archive_version": True}, None),
        }
        for name, (manifest, manifest_bytes) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp_dir:
                archive_path = Path(temp_dir) / "invalid.zip"
                write_filtered_archive(
                    archive_path,
                    manifest=manifest,
                    manifest_bytes=manifest_bytes,
                    logs={"output_log_sample.txt": b"synthetic"},
                )

                items = repository.scan_filtered_archive_sources(Path(temp_dir))

                self.assertEqual(1, len(items))
                self.assertEqual(repository.ARCHIVE_VALIDATION_ENTRY, items[0].entry_name)
                self.assertTrue(items[0].validation_error)
                with self.assertRaises(SourceReadError):
                    repository.read_source_text(items[0])

    def test_zip_without_manifest_is_not_treated_as_a_filtered_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            archive_path = Path(temp_dir) / "unrelated.zip"
            write_filtered_archive(
                archive_path,
                manifest=None,
                logs={"output_log_sample.txt": b"synthetic"},
            )

            self.assertEqual([], repository.scan_filtered_archive_sources(Path(temp_dir)))


class SourceSizeLimitTests(unittest.TestCase):
    def test_oversized_file_is_rejected_before_unbounded_read(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            path = directory / "output_log_large.txt"
            path.write_bytes(b"x" * 33)

            with patch.object(repository, "MAX_LOG_SOURCE_BYTES", 32):
                item = repository.scan_file_sources(directory, "raw")[0]
                self.assertIn("safety limit", item.validation_error)
                with self.assertRaises(SourceReadError):
                    repository.read_source_text(item)
            with self.assertRaises(SourceReadError):
                read_text_file(path, 32)

    def test_oversized_archive_entry_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            archive_path = Path(temp_dir) / "oversized.zip"
            write_filtered_archive(
                archive_path,
                logs={"output_log_large.txt": b"x" * 33},
            )

            with patch.object(repository, "MAX_LOG_SOURCE_BYTES", 32):
                item = repository.scan_filtered_archive_sources(Path(temp_dir))[0]
                self.assertIn("safety limit", item.validation_error)
                with self.assertRaises(SourceReadError):
                    repository.read_source_text(item)

    def test_high_compression_ratio_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            archive_path = Path(temp_dir) / "compressed.zip"
            write_filtered_archive(
                archive_path,
                logs={"output_log_compressed.txt": b"A" * 4_096},
                compression=zipfile.ZIP_DEFLATED,
            )

            with patch.object(repository, "MAX_ARCHIVE_COMPRESSION_RATIO", 5.0):
                item = repository.scan_filtered_archive_sources(Path(temp_dir))[0]
                self.assertIn("compression ratio", item.validation_error)
                with self.assertRaises(SourceReadError):
                    repository.read_source_text(item)

    def test_archive_entry_count_and_total_size_are_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            entry_archive = directory / "entries.zip"
            write_filtered_archive(
                entry_archive,
                logs={"output_log_a.txt": b"a", "output_log_b.txt": b"b"},
            )
            with patch.object(repository, "MAX_ARCHIVE_ENTRY_COUNT", 2):
                item = repository.scan_filtered_archive_sources(directory)[0]
                self.assertIn("entries", item.validation_error)

        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            total_archive = directory / "total.zip"
            write_filtered_archive(
                total_archive,
                logs={"output_log_a.txt": b"a" * 32},
            )
            with patch.object(repository, "MAX_ARCHIVE_TOTAL_UNCOMPRESSED_BYTES", 40):
                item = repository.scan_filtered_archive_sources(directory)[0]
                self.assertIn("total", item.validation_error)

    def test_archive_file_size_is_bounded_before_zipfile_open(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            archive_path = directory / "physical.zip"
            write_filtered_archive(archive_path, logs={"output_log_a.txt": b"a"})

            with (
                patch.object(repository, "MAX_ARCHIVE_FILE_BYTES", 1),
                patch.object(repository.zipfile, "ZipFile", wraps=zipfile.ZipFile) as zip_mock,
            ):
                item = repository.scan_filtered_archive_sources(directory)[0]

            self.assertIn("archive exceeds", item.validation_error)
            zip_mock.assert_not_called()


class IndexFailureIsolationTests(unittest.TestCase):
    def test_unsafe_entry_is_recorded_as_one_failed_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_dir = root / "archive"
            archive_dir.mkdir()
            write_filtered_archive(
                archive_dir / "oversized.zip",
                logs={"output_log_large.txt": b"x" * 33},
            )

            db_path = root / "data" / "vrc_log_index.sqlite3"
            with (
                patch.multiple(
                    repository,
                    DATA_DIR=root / "data",
                    OUTPUT_DIR=root / "output",
                    DB_PATH=db_path,
                    DEFAULT_CURRENT_LOG_DIR=root / "no-current",
                    DEFAULT_RAW_LOG_DIR=root / "no-raw",
                    DEFAULT_ARCHIVE_DIR=archive_dir,
                ),
                patch.object(repository, "scan_db_reconstructed_source", return_value=[]),
                patch.object(repository, "MAX_LOG_SOURCE_BYTES", 32),
            ):
                self.assertEqual((0, 0, 1), repository.update_index())

            conn = sqlite3.connect(db_path)
            try:
                status, error = conn.execute("SELECT status, error FROM sources").fetchone()
            finally:
                conn.close()
            self.assertEqual("error", status)
            self.assertIn("safety limit", error)

    def test_connection_closes_when_source_scan_raises(self) -> None:
        conn = MagicMock()
        with (
            patch.object(repository, "connect_db", return_value=conn),
            patch.object(repository, "all_default_sources", side_effect=RuntimeError("scan failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "scan failed"):
                repository.update_index()

        conn.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
