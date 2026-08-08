from __future__ import annotations

import os
import sys
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
SCREENSHOT_PATH = ROOT_DIR / "docs" / "vrc-log-viewer.png"
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from rebuild_sample_index import DEFAULT_OUTPUT_PATH, configure_sample_environment


def main() -> None:
    index_path = DEFAULT_OUTPUT_PATH.resolve()
    if not index_path.is_file():
        raise SystemExit(
            "Sample index is missing. Run scripts/rebuild_sample_index.py first."
        )

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    configure_sample_environment(index_path)
    sys.path.insert(0, str(ROOT_DIR / "src"))

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication
    from vrc_log_viewer.ui import VrcLogViewer

    app = QApplication(sys.argv[:1])
    windows_directory = os.environ.get("WINDIR", "").strip()
    windows_font = (
        Path(windows_directory) / "Fonts" / "NotoSansJP-VF.ttf"
        if windows_directory
        else None
    )
    if windows_font is not None and windows_font.is_file():
        font_id = QFontDatabase.addApplicationFont(str(windows_font))
        families = QFontDatabase.applicationFontFamilies(font_id)
        if families:
            app.setFont(QFont(families[0], 9))
    window = VrcLogViewer()
    window.resize(1440, 900)
    window.show()

    def capture() -> None:
        SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not window.grab().save(str(SCREENSHOT_PATH), "PNG"):
            raise RuntimeError(f"Could not save screenshot: {SCREENSHOT_PATH}")
        print(f"Wrote synthetic-data screenshot: {SCREENSHOT_PATH}")
        window.close()
        app.quit()

    QTimer.singleShot(1000, capture)
    app.exec()


if __name__ == "__main__":
    main()
