from __future__ import annotations

import sys
import traceback
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "src"))


def report_startup_error(error_text: str) -> None:
    output_dir = ROOT_DIR / "output" / "vrc_log_viewer"
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "startup-error.log").write_text(error_text, encoding="utf-8")
    except OSError:
        pass

    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None,
            "VRC Log Viewer could not start.\n\n" + error_text[-2000:],
            "VRC Log Viewer startup error",
            0x10,
        )
    except Exception:
        pass


if __name__ == "__main__":
    try:
        from vrc_log_viewer.ui import main

        main()
    except Exception:
        report_startup_error(traceback.format_exc())
