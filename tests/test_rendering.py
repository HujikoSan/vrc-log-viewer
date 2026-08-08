from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from vrc_log_viewer.rendering import spreadsheet_safe_csv_cell, write_csv


class SpreadsheetSafeCsvTests(unittest.TestCase):
    def test_neutralizes_formula_and_control_character_prefixes(self) -> None:
        unsafe_values = [
            "=1+1",
            "+cmd",
            "-2+3",
            "@SUM(A1:A2)",
            "\t=1+1",
            "\r=1+1",
            "\n=1+1",
            "\x00=1+1",
            "\x7f=1+1",
        ]

        for value in unsafe_values:
            with self.subTest(value=repr(value)):
                self.assertEqual(f"'{value}", spreadsheet_safe_csv_cell(value))

    def test_preserves_safe_and_embedded_formula_like_text(self) -> None:
        safe_values = ["", "Alice", "  =not-a-leading-formula", "note\n=still text", "'literal"]

        for value in safe_values:
            with self.subTest(value=repr(value)):
                self.assertEqual(value, spreadsheet_safe_csv_cell(value))

    def test_write_csv_sanitizes_every_string_cell(self) -> None:
        row = {
            "Formula": "=1+1",
            "Plus": "+cmd",
            "Minus": "-2+3",
            "At": "@SUM(A1:A2)",
            "Tab": "\tformula",
            "CarriageReturn": "\rformula",
            "LineFeed": "\nformula",
            "Safe": "Alice",
        }

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "safe.csv"
            write_csv(path, [row])
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                exported = next(csv.DictReader(stream))

        for key, value in row.items():
            with self.subTest(key=key):
                expected = spreadsheet_safe_csv_cell(value)
                self.assertEqual(expected, exported[key])

    def test_write_csv_sanitizes_header_cells(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "safe-header.csv"
            write_csv(path, [{"=FormulaHeader": "safe"}])
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                exported = list(csv.reader(stream))

        self.assertEqual([["'=FormulaHeader"], ["safe"]], exported)


if __name__ == "__main__":
    unittest.main()
