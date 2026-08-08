from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from vrc_log_viewer.models import RankingRow
from vrc_log_viewer import ui


class NamedTempFileStub:
    def __init__(self, path: Path) -> None:
        self.name = str(path)
        self.path = path

    def __enter__(self) -> NamedTempFileStub:
        self.path.touch()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        return None


class GraphTempCleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        with (
            patch.object(ui.QTimer, "singleShot"),
            patch.object(ui, "read_self_user_id", return_value="usr_example_self"),
        ):
            self.window = ui.VrcLogViewer()

    def tearDown(self) -> None:
        self.window.cleanup_graph_temp_files()
        self.window.deleteLater()

    def test_refresh_removes_previous_ranking_png(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_path = Path(directory) / "old-ranking.png"
            old_path.touch()
            self.window._track_graph_temp_file(old_path)
            self.window.ranking_graph_tmp = old_path
            self.window.ranking_rows = []

            self.window.refresh_ranking_graph()

            self.assertFalse(old_path.exists())
            self.assertIsNone(self.window.ranking_graph_tmp)
            self.assertNotIn(old_path, self.window._graph_temp_paths)

    def test_render_exception_removes_new_ranking_png(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            failed_path = Path(directory) / "failed-ranking.png"
            self.window.ranking_rows = [RankingRow(key="usr_example", display_name="Example")]

            with (
                patch.object(
                    ui.tempfile,
                    "NamedTemporaryFile",
                    return_value=NamedTempFileStub(failed_path),
                ),
                patch.object(ui, "save_ranking_png", side_effect=RuntimeError("render failed")),
            ):
                with self.assertRaisesRegex(RuntimeError, "render failed"):
                    self.window.refresh_ranking_graph()

            self.assertFalse(failed_path.exists())
            self.assertIsNone(self.window.ranking_graph_tmp)
            self.assertNotIn(failed_path, self.window._graph_temp_paths)

    def test_render_exception_removes_new_metric_png(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            failed_path = Path(directory) / "failed-metric.png"
            mode = next(iter(self.window.metric_tabs))
            widgets = self.window.metric_tabs[mode]
            widgets["rows"] = [RankingRow(key="usr_example", display_name="Example")]

            with (
                patch.object(
                    ui.tempfile,
                    "NamedTemporaryFile",
                    return_value=NamedTempFileStub(failed_path),
                ),
                patch.object(ui, "save_ranking_png", side_effect=RuntimeError("render failed")),
            ):
                with self.assertRaisesRegex(RuntimeError, "render failed"):
                    self.window.refresh_metric_graph(mode)

            self.assertFalse(failed_path.exists())
            self.assertIsNone(widgets["graph_tmp"])
            self.assertNotIn(failed_path, self.window._graph_temp_paths)

    def test_close_event_removes_ranking_and_metric_pngs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            ranking_path = Path(directory) / "ranking.png"
            metric_path = Path(directory) / "metric.png"
            ranking_path.touch()
            metric_path.touch()
            self.window._track_graph_temp_file(ranking_path)
            self.window._track_graph_temp_file(metric_path)
            self.window.ranking_graph_tmp = ranking_path
            metric_widgets = next(iter(self.window.metric_tabs.values()))
            metric_widgets["graph_tmp"] = metric_path

            event = QCloseEvent()
            self.window.closeEvent(event)

            self.assertTrue(event.isAccepted())
            self.assertFalse(ranking_path.exists())
            self.assertFalse(metric_path.exists())
            self.assertIsNone(self.window.ranking_graph_tmp)
            self.assertIsNone(metric_widgets["graph_tmp"])
            self.assertEqual(set(), self.window._graph_temp_paths)

    def test_copy_graph_handles_temp_file_creation_error(self) -> None:
        for method_name in ("copy_occupancy_png", "copy_gantt_png"):
            with self.subTest(method=method_name):
                with (
                    patch.object(self.window, "selected_session", return_value=object()),
                    patch.object(
                        ui.tempfile,
                        "NamedTemporaryFile",
                        side_effect=OSError("temp unavailable"),
                    ),
                    patch.object(ui.QMessageBox, "critical") as critical,
                    patch.object(ui, "save_occupancy_png") as save_occupancy,
                    patch.object(ui, "save_gantt_png") as save_gantt,
                    patch.object(ui, "copy_png_to_clipboard") as copy_clipboard,
                ):
                    getattr(self.window, method_name)()

                critical.assert_called_once()
                self.assertIn("temp unavailable", str(critical.call_args.args[2]))
                save_occupancy.assert_not_called()
                save_gantt.assert_not_called()
                copy_clipboard.assert_not_called()


if __name__ == "__main__":
    unittest.main()
