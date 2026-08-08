from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT_DIR = Path(__file__).resolve().parents[1]
SAMPLES_DIR = ROOT_DIR / "samples"
sys.path.insert(0, str(ROOT_DIR / "src"))

from vrc_log_viewer import repository


class SampleArchiveTests(unittest.TestCase):
    def test_filtered_archive_contains_the_same_synthetic_log(self) -> None:
        items = repository.scan_filtered_archive_sources(SAMPLES_DIR / "archive")

        self.assertEqual(1, len(items))
        expected = (SAMPLES_DIR / "raw_logs" / "output_log_sample.txt").read_text(
            encoding="utf-8"
        )
        self.assertEqual(expected, repository.read_source_text(items[0]))


class IncrementalIndexTests(unittest.TestCase):
    def test_unchanged_sources_are_skipped_and_changed_source_is_reparsed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw_dir = root / "raw_logs"
            archive_dir = root / "archive"
            raw_dir.mkdir()
            archive_dir.mkdir()
            raw_path = raw_dir / "output_log_sample.txt"
            shutil.copy2(SAMPLES_DIR / "raw_logs" / raw_path.name, raw_path)
            shutil.copy2(SAMPLES_DIR / "archive" / "sample_logs.zip", archive_dir)

            with (
                patch.multiple(
                    repository,
                    DATA_DIR=root / "data",
                    OUTPUT_DIR=root / "output",
                    DB_PATH=root / "data" / "vrc_log_index.sqlite3",
                    DEFAULT_CURRENT_LOG_DIR=root / "no-current-logs",
                    DEFAULT_RAW_LOG_DIR=raw_dir,
                    DEFAULT_ARCHIVE_DIR=archive_dir,
                ),
                patch.object(repository, "scan_db_reconstructed_source", return_value=[]),
            ):
                self.assertEqual((2, 0, 0), repository.update_index())
                self.assertEqual((0, 2, 0), repository.update_index())

                with raw_path.open("a", encoding="utf-8") as stream:
                    stream.write("2000.01.01 12:10:07 Log        -  Synthetic update marker\n")

                self.assertEqual((1, 1, 0), repository.update_index())


if __name__ == "__main__":
    unittest.main()
