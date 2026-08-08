from __future__ import annotations

import sys
import tempfile
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from rebuild_sample_index import DEFAULT_OUTPUT_PATH, configure_sample_environment


def main() -> None:
    index_path = DEFAULT_OUTPUT_PATH.resolve()
    if not index_path.is_file():
        raise SystemExit(
            "Sample index is missing. Run scripts/rebuild_sample_index.py first."
        )

    configure_sample_environment(index_path)
    sys.path.insert(0, str(ROOT_DIR / "src"))

    from vrc_log_viewer.analytics import event_rows_for_export, presence_rows
    from vrc_log_viewer.rendering import save_gantt_png, save_occupancy_png, write_csv
    from vrc_log_viewer.repository import load_sessions

    sessions = load_sessions()
    if not sessions:
        raise RuntimeError("The synthetic index contains no sessions.")

    with tempfile.TemporaryDirectory(prefix="vrc-log-viewer-smoke-") as temp_dir:
        output_dir = Path(temp_dir)
        session = sessions[0]
        output_paths = (
            output_dir / "events.csv",
            output_dir / "presence.csv",
            output_dir / "occupancy.png",
            output_dir / "gantt.png",
        )
        write_csv(output_paths[0], event_rows_for_export(session))
        write_csv(output_paths[1], presence_rows(session))
        save_occupancy_png(session, output_paths[2])
        save_gantt_png(session, output_paths[3])

        empty_outputs = [
            path.name for path in output_paths if not path.is_file() or not path.stat().st_size
        ]
        if empty_outputs:
            raise RuntimeError(f"Empty smoke-test outputs: {', '.join(empty_outputs)}")
        print(
            "Synthetic export smoke test passed: events CSV, presence CSV, "
            "occupancy PNG, gantt PNG"
        )


if __name__ == "__main__":
    main()
