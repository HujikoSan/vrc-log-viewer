from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import MaxNLocator
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from .analytics import event_rows_for_analysis, format_seconds_label, presence_rows
from .config import OUTPUT_DIR
from .models import RankingRow, SessionRow
from .parser import JOIN_WORDS, LEAVE_WORDS, START_WORDS, iso_to_dt


def spreadsheet_safe_csv_cell(value: str) -> str:
    """Return a CSV value that spreadsheet apps will treat as literal text.

    A leading apostrophe is an export-only safety marker.  The characters after
    it are the original value; the marker prevents formula and control-character
    prefixes from being interpreted when the CSV is opened in a spreadsheet.
    """
    if not value:
        return value
    first = value[0]
    if first in "=+-@" or ord(first) < 0x20 or ord(first) == 0x7F:
        return f"'{value}"
    return value


def safe_file_part(value: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value)
    value = re.sub(r"\s+", "_", value).strip("._")
    return value or "world"


def default_output_path(session: SessionRow, suffix: str) -> Path:
    start = session.start_ts.replace("-", "").replace(":", "").replace(" ", "_")
    return OUTPUT_DIR / f"VRChat_{start}_{safe_file_part(session.world_name)}_{suffix}"


def batch_output_dir(parent: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    directory = parent / f"VRChat_event_csv_{stamp}"
    if not directory.exists():
        return directory

    counter = 2
    while True:
        candidate = parent / f"VRChat_event_csv_{stamp}_{counter}"
        if not candidate.exists():
            return candidate
        counter += 1


def batch_csv_filename(session: SessionRow) -> str:
    start = session.start_ts.replace("-", "").replace(":", "").replace(" ", "_")
    world = safe_file_part(session.world_name)
    instance = safe_file_part(session.instance_id or "instance")
    return f"VRChat_{start}_{world}_{instance}_events.csv"


def unique_output_path(directory: Path, filename: str) -> Path:
    path = directory / filename
    if not path.exists():
        return path

    stem = path.stem
    suffix = path.suffix
    counter = 2
    while True:
        candidate = directory / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        rows = [{"Time": "", "Event": "", "DisplayName": "", "Note": ""}]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        fieldnames = list(rows[0].keys())
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writerow({key: spreadsheet_safe_csv_cell(key) for key in fieldnames})
        writer.writerows(
            {
                key: spreadsheet_safe_csv_cell(value) if isinstance(value, str) else value
                for key, value in row.items()
            }
            for row in rows
        )


def normalize_event(value: str) -> str:
    text = str(value).strip()
    if text in JOIN_WORDS:
        return "JOIN"
    if text in LEAVE_WORDS:
        return "LEAVE"
    if text in START_WORDS:
        return "START"
    upper = text.upper()
    if "JOIN" in upper:
        return "JOIN"
    if "LEAVE" in upper:
        return "LEAVE"
    if "START" in upper or "開始" in text:
        return "START"
    raise ValueError(f"未知のEvent: {value!r}")


def occupancy_data(session: SessionRow) -> dict:
    rows = event_rows_for_analysis(session)
    present: set[str] = set()
    changes: list[dict] = []

    groups: dict[datetime, list[dict[str, str]]] = {}
    for row in rows:
        dt = iso_to_dt(row["Time"])
        groups.setdefault(dt, []).append(row)

    for dt in sorted(groups):
        change_text: list[str] = []
        for row in groups[dt]:
            kind = normalize_event(row["Event"])
            name = row["DisplayName"]
            if kind == "START":
                change_text.append("インスタンス開始")
            elif kind == "JOIN":
                if name:
                    present.add(name)
                    change_text.append(f"JOIN {name}")
            elif kind == "LEAVE":
                if name:
                    present.discard(name)
                    change_text.append(f"LEAVE {name}")

        changes.append(
            {
                "dt": dt,
                "changes": " / ".join(change_text),
                "occupancy": len(present),
                "present": "、".join(sorted(present)),
            }
        )

    if not changes:
        raise ValueError("グラフ化できるイベントがありません。")

    end_time = max(iso_to_dt(session.end_ts), changes[-1]["dt"])
    intervals = []
    for i, row in enumerate(changes):
        start = row["dt"]
        end = changes[i + 1]["dt"] if i + 1 < len(changes) else end_time
        seconds = max(0, int((end - start).total_seconds()))
        intervals.append({**row, "start": start, "end": end, "seconds": seconds})

    total_seconds = sum(row["seconds"] for row in intervals)
    weighted = sum(row["seconds"] * row["occupancy"] for row in intervals)
    avg = weighted / total_seconds if total_seconds else float(changes[-1]["occupancy"])

    return {
        "changes": changes,
        "intervals": intervals,
        "start": changes[0]["dt"],
        "end": end_time,
        "max": max(row["occupancy"] for row in changes),
        "avg": avg,
        "final": changes[-1]["occupancy"],
        "final_members": changes[-1]["present"],
    }


def setup_matplotlib_font() -> None:
    available = {font.name for font in font_manager.fontManager.ttflist}
    for candidate in ("Yu Gothic", "Meiryo", "MS Gothic", "Noto Sans CJK JP"):
        if candidate in available:
            matplotlib.rcParams["font.family"] = [candidate]
            break
    else:
        matplotlib.rcParams["font.family"] = ["sans-serif"]
    matplotlib.rcParams["axes.unicode_minus"] = False


def save_occupancy_png(session: SessionRow, path: Path) -> None:
    setup_matplotlib_font()
    data = occupancy_data(session)
    path.parent.mkdir(parents=True, exist_ok=True)

    points_t = [row["dt"] for row in data["changes"]] + [data["end"]]
    points_n = [row["occupancy"] for row in data["changes"]] + [data["changes"][-1]["occupancy"]]

    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    ax.step(points_t, points_n, where="post", linewidth=2.4)
    ax.set_title(f"{session.world_name} 人数遷移 ({session.start_ts} - {session.end_ts})")
    ax.set_xlabel("Time")
    ax.set_ylabel("滞在人数")
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_ylim(bottom=-0.1)
    ax.grid(True, axis="y", alpha=0.4)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))

    total_minutes = max(1, int((data["end"] - data["start"]).total_seconds() // 60))
    interval = 5 if total_minutes <= 60 else 15 if total_minutes <= 180 else 30
    ax.xaxis.set_major_locator(mdates.MinuteLocator(interval=interval))
    ax.text(
        0.99,
        0.98,
        f"Max {data['max']} / Avg {data['avg']:.2f} / Final {data['final']}",
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=10,
        color="#555555",
    )
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)


def save_gantt_png(session: SessionRow, path: Path) -> None:
    setup_matplotlib_font()
    rows = presence_rows(session)
    if not rows:
        raise ValueError("ガントチャート化できる滞在区間がありません。")

    path.parent.mkdir(parents=True, exist_ok=True)
    names = []
    for row in rows:
        if row["DisplayName"] not in names:
            names.append(row["DisplayName"])

    height = max(4.8, 1.2 + len(names) * 0.36)
    fig, ax = plt.subplots(figsize=(12, height))
    name_to_y = {name: i for i, name in enumerate(names)}
    session_start = iso_to_dt(session.start_ts)
    session_end = iso_to_dt(session.end_ts)

    for row in rows:
        y = name_to_y[row["DisplayName"]]
        start = iso_to_dt(row["Entered"]) if row["Entered"] else session_start
        end = iso_to_dt(row["Exited"]) if row["Exited"] else session_end
        width = max(1 / 86400, mdates.date2num(end) - mdates.date2num(start))
        color = "#f59e0b" if row["Status"].startswith("退室ログなし") else "#0078d7"
        ax.broken_barh([(mdates.date2num(start), width)], (y - 0.36, 0.72), facecolors=color, edgecolors="#333333", linewidth=0.5)

    ax.set_yticks(range(len(names)))
    ax.set_yticklabels(names)
    ax.invert_yaxis()
    ax.set_xlabel("Time")
    ax.set_title(f"{session.world_name} 滞在者タイムライン ({session.start_ts} - {session.end_ts})")
    ax.grid(True, axis="x", alpha=0.35)
    ax.xaxis_date()
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    total_minutes = max(1, int((session_end - session_start).total_seconds() // 60))
    interval = 5 if total_minutes <= 60 else 15 if total_minutes <= 180 else 30
    ax.xaxis.set_major_locator(mdates.MinuteLocator(interval=interval))
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)


def save_ranking_png(
    rows: list[RankingRow],
    path: Path,
    limit: int = 20,
    title: str = "よく会う人ランキング",
    xlabel: str = "推定同席時間 (hours)",
) -> None:
    setup_matplotlib_font()
    rows = rows[:limit]
    if not rows:
        raise ValueError("ランキング表示できるデータがありません。")

    path.parent.mkdir(parents=True, exist_ok=True)
    plot_rows = list(reversed(rows))
    labels = [row.display_name for row in plot_rows]
    hours = [row.total_seconds / 3600 for row in plot_rows]
    height = max(5.0, 1.5 + len(plot_rows) * 0.42)

    fig, ax = plt.subplots(figsize=(11.5, height))
    bars = ax.barh(labels, hours, color="#0078d7")
    ax.set_xlabel(xlabel)
    ax.set_title(title)
    ax.grid(True, axis="x", alpha=0.35)

    max_hours = max(hours) if hours else 0
    ax.set_xlim(right=max(max_hours * 1.18, 1))
    for bar, row in zip(bars, plot_rows):
        ax.text(
            bar.get_width() + max(max_hours * 0.015, 0.02),
            bar.get_y() + bar.get_height() / 2,
            f"{format_seconds_label(row.total_seconds)} / {row.session_count}回",
            va="center",
            fontsize=9,
        )

    fig.tight_layout()
    fig.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)


def copy_png_to_clipboard(path: Path) -> None:
    pixmap = QPixmap(str(path))
    if pixmap.isNull():
        raise RuntimeError(f"PNGを読み込めません: {path}")
    QApplication.clipboard().setPixmap(pixmap)
