from __future__ import annotations

import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QDate, QTimer, Qt
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QSpinBox,
    QTabWidget,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .analytics import (
    event_rows_for_export,
    format_duration,
    format_seconds,
    presence_rows,
    ranking_rows,
    session_overlaps_bounds,
    two_person_daily_segments,
    two_person_daily_seconds,
)
from .config import DB_PATH, OUTPUT_DIR, read_self_user_id
from .models import RankingRow, SessionRow, TwoPersonSegment
from .parser import iso_to_dt
from .rendering import (
    batch_csv_filename,
    batch_output_dir,
    copy_png_to_clipboard,
    default_output_path,
    save_gantt_png,
    save_occupancy_png,
    save_ranking_png,
    unique_output_path,
    write_csv,
)
from .repository import (
    backup_current_logs,
    index_requires_parser_update,
    load_sessions,
    prewarm_index_db_file_cache,
    session_ids_matching_user,
    update_index,
)
from .table_models import RankingTableModel


def session_date_span(sessions: list[SessionRow]) -> tuple[date, date]:
    return (
        min(iso_to_dt(session.start_ts).date() for session in sessions),
        max(iso_to_dt(session.end_ts).date() for session in sessions),
    )


def period_preset_dates(
    preset: str,
    log_start: date,
    log_end: date,
    today: date | None = None,
) -> tuple[date, date] | None:
    current_day = today or datetime.now().date()
    if preset == "カスタム":
        return None
    if preset == "今日":
        return current_day, current_day
    if preset == "昨日":
        yesterday = current_day - timedelta(days=1)
        return yesterday, yesterday
    if preset == "直近7日":
        return max(log_start, log_end - timedelta(days=6)), log_end
    if preset == "直近30日":
        return max(log_start, log_end - timedelta(days=29)), log_end
    if preset == "今月":
        return current_day.replace(day=1), current_day
    return log_start, log_end


def date_edit_limits(
    log_start: date,
    log_end: date,
    today: date | None = None,
) -> tuple[date, date]:
    current_day = today or datetime.now().date()
    return (
        min(log_start, current_day.replace(day=1), current_day - timedelta(days=1)),
        max(log_end, current_day),
    )


def to_qdate(value: date) -> QDate:
    return QDate(value.year, value.month, value.day)


class SortableTableWidgetItem(QTableWidgetItem):
    SORT_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, text: str, sort_value: object | None = None) -> None:
        super().__init__(text)
        self.setData(self.SORT_ROLE, text if sort_value is None else sort_value)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        left = self.data(self.SORT_ROLE)
        right = other.data(self.SORT_ROLE)
        if left is None or right is None:
            return super().__lt__(other)
        try:
            return left < right
        except TypeError:
            return str(left) < str(right)


class VrcLogViewer(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.sessions: list[SessionRow] = []
        self.filtered_sessions: list[SessionRow] = []
        self.session_by_id: dict[str, SessionRow] = {}
        self.ranking_rows: list[RankingRow] = []
        self.ranking_loaded = False
        self.ranking_graph_tmp: Path | None = None
        self._graph_temp_paths: set[Path] = set()
        self.metric_tabs: dict[str, dict[str, object]] = {}
        self.self_user_id = read_self_user_id()
        self.setWindowTitle("VRChat Log Viewer")
        self.resize(1320, 820)
        self.setup_ui()
        self.set_status("Loading index...")
        QTimer.singleShot(0, lambda: self.load_from_index(auto_update_if_empty=True))

    def setup_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)

        source_row = QHBoxLayout()
        self.backup_logs_button = QPushButton("ログバックアップ")
        self.update_button = QPushButton("インデックス更新")
        self.reload_button = QPushButton("再読み込み")
        self.status_label = QLabel("Ready")
        source_row.addWidget(QLabel("DB:"))
        db_path_label = QLabel(DB_PATH.name)
        db_path_label.setToolTip(str(DB_PATH))
        source_row.addWidget(db_path_label)
        source_row.addStretch(1)
        source_row.addWidget(self.backup_logs_button)
        source_row.addWidget(self.update_button)
        source_row.addWidget(self.reload_button)
        layout.addLayout(source_row)

        self.main_tabs = QTabWidget()
        layout.addWidget(self.main_tabs, 1)

        instance_tab = QWidget()
        instance_layout = QVBoxLayout(instance_tab)
        self.main_tabs.addTab(instance_tab, "インスタンス")

        filter_row = QHBoxLayout()
        self.period_combo = QComboBox()
        self.period_combo.addItems(["すべて", "今日", "昨日", "直近7日", "直近30日", "今月", "カスタム"])
        self.from_date_edit = QDateEdit()
        self.from_date_edit.setCalendarPopup(True)
        self.from_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.to_date_edit = QDateEdit()
        self.to_date_edit.setCalendarPopup(True)
        self.to_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.world_filter_edit = QLineEdit()
        self.world_filter_edit.setPlaceholderText("ワールド名・インスタンス・ログ名")
        self.user_filter_edit = QLineEdit()
        self.user_filter_edit.setPlaceholderText("ユーザー名")
        filter_row.addWidget(QLabel("期間:"))
        filter_row.addWidget(self.period_combo)
        filter_row.addWidget(QLabel("From:"))
        filter_row.addWidget(self.from_date_edit)
        filter_row.addWidget(QLabel("To:"))
        filter_row.addWidget(self.to_date_edit)
        filter_row.addWidget(QLabel("ワールド:"))
        filter_row.addWidget(self.world_filter_edit, 1)
        filter_row.addWidget(QLabel("ユーザー:"))
        filter_row.addWidget(self.user_filter_edit, 1)
        instance_layout.addLayout(filter_row)

        action_row = QHBoxLayout()
        self.csv_button = QPushButton("CSV保存")
        self.batch_csv_button = QPushButton("CSV一括出力")
        self.png_copy_button = QPushButton("PNGコピー")
        self.png_save_button = QPushButton("PNG保存")
        self.presence_csv_button = QPushButton("滞在区間CSV")
        self.gantt_copy_button = QPushButton("ガントコピー")
        self.gantt_save_button = QPushButton("ガント保存")
        action_row.addStretch(1)
        action_row.addWidget(self.csv_button)
        action_row.addWidget(self.batch_csv_button)
        action_row.addWidget(self.png_copy_button)
        action_row.addWidget(self.png_save_button)
        action_row.addWidget(self.presence_csv_button)
        action_row.addWidget(self.gantt_copy_button)
        action_row.addWidget(self.gantt_save_button)
        instance_layout.addLayout(action_row)

        splitter = QSplitter(Qt.Orientation.Vertical)
        instance_layout.addWidget(splitter, 1)

        self.session_table = QTableWidget(0, 9)
        self.session_table.setHorizontalHeaderLabels(
            ["開始", "終了", "ワールド", "インスタンス", "人数", "イベント数", "再接続", "終了理由", "ログ"]
        )
        self.session_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.session_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.session_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.session_table.setSortingEnabled(True)
        splitter.addWidget(self.session_table)

        self.event_table = QTableWidget(0, 4)
        self.event_table.setHorizontalHeaderLabels(["時刻", "種別", "表示名", "備考"])
        self.event_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.event_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        splitter.addWidget(self.event_table)
        splitter.setSizes([520, 260])

        self.setup_ranking_tab()
        self.setup_metric_ranking_tab(
            mode="adjusted",
            tab_title="よく会う人(人数調整版)",
            value_header="人数調整同席量",
            graph_title="よく会う人ランキング（人数調整版）",
            graph_xlabel="人数調整同席量 (hours相当)",
        )
        self.setup_metric_ranking_tab(
            mode="two_only",
            tab_title="よく2人で会う人",
            value_header="2人のみ同席時間",
            graph_title="よく2人で会う人ランキング",
            graph_xlabel="2人のみ同席時間 (hours)",
            include_calendar=True,
        )

        layout.addWidget(self.status_label)

        self.backup_logs_button.clicked.connect(self.backup_logs_clicked)
        self.update_button.clicked.connect(self.update_index_clicked)
        self.reload_button.clicked.connect(lambda: self.load_from_index(auto_update_if_empty=False))
        self.period_combo.currentTextChanged.connect(self.period_preset_changed)
        self.from_date_edit.dateChanged.connect(self.custom_period_changed)
        self.to_date_edit.dateChanged.connect(self.custom_period_changed)
        self.world_filter_edit.textChanged.connect(self.apply_filter)
        self.user_filter_edit.textChanged.connect(self.apply_filter)
        self.session_table.itemSelectionChanged.connect(self.refresh_events)
        self.session_table.cellDoubleClicked.connect(lambda _row, _col: self.copy_occupancy_png())
        self.csv_button.clicked.connect(self.save_events_csv)
        self.batch_csv_button.clicked.connect(self.batch_export_events_csv)
        self.presence_csv_button.clicked.connect(self.save_presence_csv)
        self.png_copy_button.clicked.connect(self.copy_occupancy_png)
        self.png_save_button.clicked.connect(self.save_occupancy_png_dialog)
        self.gantt_copy_button.clicked.connect(self.copy_gantt_png)
        self.gantt_save_button.clicked.connect(self.save_gantt_png_dialog)
        self.main_tabs.currentChanged.connect(self.main_tab_changed)

    def setup_ranking_tab(self) -> None:
        self.ranking_tab = QWidget()
        ranking_layout = QVBoxLayout(self.ranking_tab)
        self.main_tabs.addTab(self.ranking_tab, "よく会う人")

        control_row = QHBoxLayout()
        self.ranking_period_combo = QComboBox()
        self.ranking_period_combo.addItems(["すべて", "今日", "昨日", "直近7日", "直近30日", "今月", "カスタム"])
        self.ranking_from_date_edit = QDateEdit()
        self.ranking_from_date_edit.setCalendarPopup(True)
        self.ranking_from_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.ranking_to_date_edit = QDateEdit()
        self.ranking_to_date_edit.setCalendarPopup(True)
        self.ranking_to_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.ranking_min_sessions_spin = QSpinBox()
        self.ranking_min_sessions_spin.setRange(1, 9999)
        self.ranking_min_sessions_spin.setValue(1)
        self.ranking_min_hours_spin = QDoubleSpinBox()
        self.ranking_min_hours_spin.setRange(0, 100000)
        self.ranking_min_hours_spin.setDecimals(1)
        self.ranking_min_hours_spin.setSingleStep(0.5)
        self.ranking_min_hours_spin.setSuffix(" h")
        self.ranking_refresh_button = QPushButton("ランキング更新")
        self.ranking_png_copy_button = QPushButton("PNGコピー")
        self.ranking_png_save_button = QPushButton("PNG保存")

        control_row.addWidget(QLabel("期間:"))
        control_row.addWidget(self.ranking_period_combo)
        control_row.addWidget(QLabel("From:"))
        control_row.addWidget(self.ranking_from_date_edit)
        control_row.addWidget(QLabel("To:"))
        control_row.addWidget(self.ranking_to_date_edit)
        control_row.addWidget(QLabel("最低回数:"))
        control_row.addWidget(self.ranking_min_sessions_spin)
        control_row.addWidget(QLabel("最低時間:"))
        control_row.addWidget(self.ranking_min_hours_spin)
        control_row.addStretch(1)
        control_row.addWidget(self.ranking_refresh_button)
        control_row.addWidget(self.ranking_png_copy_button)
        control_row.addWidget(self.ranking_png_save_button)
        ranking_layout.addLayout(control_row)

        self.ranking_self_label = QLabel(f"除外ユーザーID: {self.self_user_id}")
        ranking_layout.addWidget(self.ranking_self_label)

        self.ranking_view_tabs = QTabWidget()
        ranking_layout.addWidget(self.ranking_view_tabs, 1)

        graph_tab = QWidget()
        graph_layout = QVBoxLayout(graph_tab)
        graph_scroll = QScrollArea()
        graph_scroll.setWidgetResizable(True)
        self.ranking_graph_label = QLabel("ランキング未生成")
        self.ranking_graph_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        graph_scroll.setWidget(self.ranking_graph_label)
        graph_layout.addWidget(graph_scroll)
        self.ranking_view_tabs.addTab(graph_tab, "グラフ")

        table_tab = QWidget()
        table_layout = QVBoxLayout(table_tab)
        ranking_headers = [
            "順位",
            "表示名",
            "推定同席時間",
            "同席インスタンス数",
            "入室イベント数",
            "退室ログあり区間数",
            "自分退席まで補完した区間数",
            "補完時間",
            "初回同席",
            "最終同席",
        ]
        self.ranking_table = QTableView()
        self.ranking_table_model = RankingTableModel(ranking_headers, self.ranking_table)
        self.ranking_table.setModel(self.ranking_table_model)
        self.ranking_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ranking_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ranking_table.setSortingEnabled(True)
        self.ranking_table.setColumnWidth(0, 60)
        self.ranking_table.setColumnWidth(1, 220)
        self.ranking_table.horizontalHeader().setStretchLastSection(True)
        table_layout.addWidget(self.ranking_table)
        self.ranking_view_tabs.addTab(table_tab, "表")
        self.ranking_view_tabs.setCurrentIndex(0)

        self.ranking_period_combo.currentTextChanged.connect(self.ranking_period_preset_changed)
        self.ranking_from_date_edit.dateChanged.connect(self.ranking_custom_period_changed)
        self.ranking_to_date_edit.dateChanged.connect(self.ranking_custom_period_changed)
        self.ranking_min_sessions_spin.valueChanged.connect(self.refresh_ranking)
        self.ranking_min_hours_spin.valueChanged.connect(self.refresh_ranking)
        self.ranking_refresh_button.clicked.connect(self.refresh_ranking)
        self.ranking_png_copy_button.clicked.connect(self.copy_ranking_png)
        self.ranking_png_save_button.clicked.connect(self.save_ranking_png_dialog)

    def setup_metric_ranking_tab(
        self,
        mode: str,
        tab_title: str,
        value_header: str,
        graph_title: str,
        graph_xlabel: str,
        include_calendar: bool = False,
    ) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.main_tabs.addTab(tab, tab_title)

        control_row = QHBoxLayout()
        period_combo = QComboBox()
        period_combo.addItems(["すべて", "今日", "昨日", "直近7日", "直近30日", "今月", "カスタム"])
        from_date_edit = QDateEdit()
        from_date_edit.setCalendarPopup(True)
        from_date_edit.setDisplayFormat("yyyy-MM-dd")
        to_date_edit = QDateEdit()
        to_date_edit.setCalendarPopup(True)
        to_date_edit.setDisplayFormat("yyyy-MM-dd")
        min_sessions_spin = QSpinBox()
        min_sessions_spin.setRange(1, 9999)
        min_sessions_spin.setValue(1)
        min_hours_spin = QDoubleSpinBox()
        min_hours_spin.setRange(0, 100000)
        min_hours_spin.setDecimals(1)
        min_hours_spin.setSingleStep(0.5)
        min_hours_spin.setSuffix(" h")
        refresh_button = QPushButton("ランキング更新")
        png_copy_button = QPushButton("PNGコピー")
        png_save_button = QPushButton("PNG保存")

        control_row.addWidget(QLabel("期間:"))
        control_row.addWidget(period_combo)
        control_row.addWidget(QLabel("From:"))
        control_row.addWidget(from_date_edit)
        control_row.addWidget(QLabel("To:"))
        control_row.addWidget(to_date_edit)
        control_row.addWidget(QLabel("最低回数:"))
        control_row.addWidget(min_sessions_spin)
        control_row.addWidget(QLabel("最低量:"))
        control_row.addWidget(min_hours_spin)
        control_row.addStretch(1)
        control_row.addWidget(refresh_button)
        control_row.addWidget(png_copy_button)
        control_row.addWidget(png_save_button)
        layout.addLayout(control_row)

        view_tabs = QTabWidget()
        layout.addWidget(view_tabs, 1)

        graph_tab = QWidget()
        graph_layout = QVBoxLayout(graph_tab)
        graph_scroll = QScrollArea()
        graph_scroll.setWidgetResizable(True)
        graph_label = QLabel("ランキング未生成")
        graph_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        graph_scroll.setWidget(graph_label)
        graph_layout.addWidget(graph_scroll)
        view_tabs.addTab(graph_tab, "グラフ")

        table_tab = QWidget()
        table_layout = QVBoxLayout(table_tab)
        metric_headers = [
            "順位",
            "表示名",
            value_header,
            "同席インスタンス数",
            "入室イベント数",
            "退室ログあり区間数",
            "自分退席まで補完した区間数",
            "補完量",
            "初回",
            "最終",
        ]
        table = QTableView()
        table_model = RankingTableModel(metric_headers, table)
        table.setModel(table_model)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSortingEnabled(True)
        table.setColumnWidth(0, 60)
        table.setColumnWidth(1, 220)
        table.horizontalHeader().setStretchLastSection(True)
        table_layout.addWidget(table)
        view_tabs.addTab(table_tab, "表")

        widgets: dict[str, object] = {
            "tab": tab,
            "period_combo": period_combo,
            "from_date_edit": from_date_edit,
            "to_date_edit": to_date_edit,
            "min_sessions_spin": min_sessions_spin,
            "min_hours_spin": min_hours_spin,
            "refresh_button": refresh_button,
            "png_copy_button": png_copy_button,
            "png_save_button": png_save_button,
            "view_tabs": view_tabs,
            "graph_label": graph_label,
            "table": table,
            "table_model": table_model,
            "rows": [],
            "graph_tmp": None,
            "graph_title": graph_title,
            "graph_xlabel": graph_xlabel,
            "value_header": value_header,
        }

        if include_calendar:
            calendar_tab = QWidget()
            calendar_layout = QVBoxLayout(calendar_tab)
            calendar_control_row = QHBoxLayout()
            calendar_user_combo = QComboBox()
            calendar_refresh_button = QPushButton("カレンダー更新")
            calendar_control_row.addWidget(QLabel("ユーザー:"))
            calendar_control_row.addWidget(calendar_user_combo, 1)
            calendar_control_row.addWidget(calendar_refresh_button)
            calendar_layout.addLayout(calendar_control_row)
            calendar_table = QTableWidget(0, 7)
            calendar_table.setHorizontalHeaderLabels(["月", "火", "水", "木", "金", "土", "日"])
            calendar_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            calendar_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
            calendar_layout.addWidget(calendar_table, 1)
            calendar_detail_table = QTableWidget(0, 6)
            calendar_detail_table.setHorizontalHeaderLabels(["開始", "終了", "時間", "ワールド", "インスタンス", "source"])
            calendar_detail_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            calendar_detail_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            calendar_layout.addWidget(calendar_detail_table)
            view_tabs.addTab(calendar_tab, "カレンダー")
            widgets["calendar_user_combo"] = calendar_user_combo
            widgets["calendar_refresh_button"] = calendar_refresh_button
            widgets["calendar_table"] = calendar_table
            widgets["calendar_detail_table"] = calendar_detail_table
            widgets["calendar_segments_by_day"] = {}
            calendar_user_combo.currentIndexChanged.connect(lambda _index, m=mode: self.refresh_two_person_calendar(m))
            calendar_refresh_button.clicked.connect(lambda _checked=False, m=mode: self.refresh_two_person_calendar(m))
            calendar_table.itemClicked.connect(lambda item, m=mode: self.calendar_day_clicked(m, item))
            calendar_detail_table.cellDoubleClicked.connect(lambda row, _col, m=mode: self.calendar_detail_double_clicked(m, row))

        view_tabs.setCurrentIndex(0)
        self.metric_tabs[mode] = widgets

        period_combo.currentTextChanged.connect(lambda _text, m=mode: self.metric_period_preset_changed(m))
        from_date_edit.dateChanged.connect(lambda _date, m=mode: self.metric_custom_period_changed(m))
        to_date_edit.dateChanged.connect(lambda _date, m=mode: self.metric_custom_period_changed(m))
        min_sessions_spin.valueChanged.connect(lambda _value, m=mode: self.refresh_metric_ranking(m))
        min_hours_spin.valueChanged.connect(lambda _value, m=mode: self.refresh_metric_ranking(m))
        refresh_button.clicked.connect(lambda _checked=False, m=mode: self.refresh_metric_ranking(m))
        png_copy_button.clicked.connect(lambda _checked=False, m=mode: self.copy_metric_png(m))
        png_save_button.clicked.connect(lambda _checked=False, m=mode: self.save_metric_png_dialog(m))

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)
        QApplication.processEvents()

    def sync_date_bounds(self) -> None:
        if not self.sessions:
            today = QDate.currentDate()
            self.from_date_edit.setDateRange(today, today)
            self.to_date_edit.setDateRange(today, today)
            self.from_date_edit.setDate(today)
            self.to_date_edit.setDate(today)
            return

        log_start, log_end = session_date_span(self.sessions)
        edit_start, edit_end = date_edit_limits(log_start, log_end)
        min_qdate = to_qdate(edit_start)
        max_qdate = to_qdate(edit_end)
        self.from_date_edit.blockSignals(True)
        self.to_date_edit.blockSignals(True)
        self.from_date_edit.setDateRange(min_qdate, max_qdate)
        self.to_date_edit.setDateRange(min_qdate, max_qdate)

        if self.period_combo.currentText() == "すべて":
            self.from_date_edit.setDate(to_qdate(log_start))
            self.to_date_edit.setDate(to_qdate(log_end))
        self.from_date_edit.blockSignals(False)
        self.to_date_edit.blockSignals(False)

    def period_preset_changed(self) -> None:
        self.apply_period_preset()
        self.apply_filter()

    def custom_period_changed(self) -> None:
        if self.period_combo.currentText() != "カスタム":
            self.period_combo.blockSignals(True)
            self.period_combo.setCurrentText("カスタム")
            self.period_combo.blockSignals(False)
        self.apply_filter()

    def apply_period_preset(self) -> None:
        if not self.sessions:
            return

        preset = self.period_combo.currentText()
        log_start, log_end = session_date_span(self.sessions)
        bounds = period_preset_dates(preset, log_start, log_end)
        if bounds is None:
            return
        start, end = bounds

        self.from_date_edit.blockSignals(True)
        self.to_date_edit.blockSignals(True)
        self.from_date_edit.setDate(to_qdate(start))
        self.to_date_edit.setDate(to_qdate(end))
        self.from_date_edit.blockSignals(False)
        self.to_date_edit.blockSignals(False)

    def date_filter_bounds(self) -> tuple[datetime, datetime]:
        start_qdate = self.from_date_edit.date()
        end_qdate = self.to_date_edit.date()
        start = datetime(start_qdate.year(), start_qdate.month(), start_qdate.day(), 0, 0, 0)
        end = datetime(end_qdate.year(), end_qdate.month(), end_qdate.day(), 23, 59, 59)
        if end < start:
            start, end = end, start
        return start, end

    def sync_ranking_date_bounds(self) -> None:
        if not self.sessions:
            today = QDate.currentDate()
            self.ranking_from_date_edit.setDateRange(today, today)
            self.ranking_to_date_edit.setDateRange(today, today)
            self.ranking_from_date_edit.setDate(today)
            self.ranking_to_date_edit.setDate(today)
            return

        log_start, log_end = session_date_span(self.sessions)
        edit_start, edit_end = date_edit_limits(log_start, log_end)
        min_qdate = to_qdate(edit_start)
        max_qdate = to_qdate(edit_end)
        self.ranking_from_date_edit.blockSignals(True)
        self.ranking_to_date_edit.blockSignals(True)
        self.ranking_from_date_edit.setDateRange(min_qdate, max_qdate)
        self.ranking_to_date_edit.setDateRange(min_qdate, max_qdate)

        if self.ranking_period_combo.currentText() == "すべて":
            self.ranking_from_date_edit.setDate(to_qdate(log_start))
            self.ranking_to_date_edit.setDate(to_qdate(log_end))
        self.ranking_from_date_edit.blockSignals(False)
        self.ranking_to_date_edit.blockSignals(False)

    def ranking_period_preset_changed(self) -> None:
        self.apply_ranking_period_preset()
        self.refresh_ranking()

    def ranking_custom_period_changed(self) -> None:
        if self.ranking_period_combo.currentText() != "カスタム":
            self.ranking_period_combo.blockSignals(True)
            self.ranking_period_combo.setCurrentText("カスタム")
            self.ranking_period_combo.blockSignals(False)
        self.refresh_ranking()

    def apply_ranking_period_preset(self) -> None:
        if not self.sessions:
            return

        preset = self.ranking_period_combo.currentText()
        log_start, log_end = session_date_span(self.sessions)
        bounds = period_preset_dates(preset, log_start, log_end)
        if bounds is None:
            return
        start, end = bounds

        self.ranking_from_date_edit.blockSignals(True)
        self.ranking_to_date_edit.blockSignals(True)
        self.ranking_from_date_edit.setDate(to_qdate(start))
        self.ranking_to_date_edit.setDate(to_qdate(end))
        self.ranking_from_date_edit.blockSignals(False)
        self.ranking_to_date_edit.blockSignals(False)

    def ranking_date_filter_bounds(self) -> tuple[datetime, datetime]:
        start_qdate = self.ranking_from_date_edit.date()
        end_qdate = self.ranking_to_date_edit.date()
        start = datetime(start_qdate.year(), start_qdate.month(), start_qdate.day(), 0, 0, 0)
        end = datetime(end_qdate.year(), end_qdate.month(), end_qdate.day(), 23, 59, 59)
        if end < start:
            start, end = end, start
        return start, end

    def metric_widgets(self, mode: str) -> dict[str, object]:
        return self.metric_tabs[mode]

    def sync_metric_date_bounds(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        from_date_edit = widgets["from_date_edit"]
        to_date_edit = widgets["to_date_edit"]
        period_combo = widgets["period_combo"]
        if not self.sessions:
            today = QDate.currentDate()
            from_date_edit.setDateRange(today, today)
            to_date_edit.setDateRange(today, today)
            from_date_edit.setDate(today)
            to_date_edit.setDate(today)
            return

        log_start, log_end = session_date_span(self.sessions)
        edit_start, edit_end = date_edit_limits(log_start, log_end)
        min_qdate = to_qdate(edit_start)
        max_qdate = to_qdate(edit_end)
        from_date_edit.blockSignals(True)
        to_date_edit.blockSignals(True)
        from_date_edit.setDateRange(min_qdate, max_qdate)
        to_date_edit.setDateRange(min_qdate, max_qdate)
        if period_combo.currentText() == "すべて":
            from_date_edit.setDate(to_qdate(log_start))
            to_date_edit.setDate(to_qdate(log_end))
        from_date_edit.blockSignals(False)
        to_date_edit.blockSignals(False)

    def apply_metric_period_preset(self, mode: str) -> None:
        if not self.sessions:
            return

        widgets = self.metric_widgets(mode)
        period_combo = widgets["period_combo"]
        from_date_edit = widgets["from_date_edit"]
        to_date_edit = widgets["to_date_edit"]
        preset = period_combo.currentText()
        log_start, log_end = session_date_span(self.sessions)
        bounds = period_preset_dates(preset, log_start, log_end)
        if bounds is None:
            return
        start, end = bounds

        from_date_edit.blockSignals(True)
        to_date_edit.blockSignals(True)
        from_date_edit.setDate(to_qdate(start))
        to_date_edit.setDate(to_qdate(end))
        from_date_edit.blockSignals(False)
        to_date_edit.blockSignals(False)

    def metric_period_preset_changed(self, mode: str) -> None:
        self.apply_metric_period_preset(mode)
        self.refresh_metric_ranking(mode)

    def metric_custom_period_changed(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        period_combo = widgets["period_combo"]
        if period_combo.currentText() != "カスタム":
            period_combo.blockSignals(True)
            period_combo.setCurrentText("カスタム")
            period_combo.blockSignals(False)
        self.refresh_metric_ranking(mode)

    def metric_date_filter_bounds(self, mode: str) -> tuple[datetime, datetime]:
        widgets = self.metric_widgets(mode)
        from_date_edit = widgets["from_date_edit"]
        to_date_edit = widgets["to_date_edit"]
        start_qdate = from_date_edit.date()
        end_qdate = to_date_edit.date()
        start = datetime(start_qdate.year(), start_qdate.month(), start_qdate.day(), 0, 0, 0)
        end = datetime(end_qdate.year(), end_qdate.month(), end_qdate.day(), 23, 59, 59)
        if end < start:
            start, end = end, start
        return start, end

    def selected_session(self) -> SessionRow | None:
        row = self.session_table.currentRow()
        if row < 0:
            return None
        item = self.session_table.item(row, 0)
        if item is None:
            return None
        session_id = item.data(Qt.ItemDataRole.UserRole)
        if not session_id:
            return None
        return self.session_by_id.get(str(session_id))

    def load_from_index(self, auto_update_if_empty: bool) -> None:
        self.sessions = load_sessions()
        self.session_by_id = {session.id: session for session in self.sessions}
        if auto_update_if_empty and (not self.sessions or index_requires_parser_update()):
            self.update_index_clicked()
            return
        self.sync_date_bounds()
        self.apply_period_preset()
        self.apply_filter()
        self.sync_ranking_date_bounds()
        self.apply_ranking_period_preset()
        self.reset_ranking()
        self.refresh_all_metric_rankings()
        self.set_status(f"{len(self.sessions)} インスタンスを読み込みました。")

    def backup_logs_clicked(self) -> None:
        try:
            result = backup_current_logs()
            self.set_status(
                "ログバックアップ完了: "
                f"copied={result.copied}, updated={result.updated}, "
                f"skipped={result.skipped}, failed={result.failed}"
            )
            if result.failed:
                QMessageBox.warning(
                    self,
                    "ログバックアップ",
                    "一部のログをバックアップできませんでした。\n" + "\n".join(result.errors or []),
                )
        except Exception as exc:
            QMessageBox.critical(self, "ログバックアップエラー", str(exc))
            self.set_status("ログバックアップに失敗しました。")

    def update_index_clicked(self) -> None:
        try:
            self.set_status("ログバックアップ中...")
            backup_result = backup_current_logs()
            if backup_result.failed:
                QMessageBox.warning(
                    self,
                    "ログバックアップ",
                    "一部のログをバックアップできませんでした。処理は続行します。\n"
                    + "\n".join(backup_result.errors or []),
                )
            self.set_status(
                "インデックス更新中... "
                f"(backup copied={backup_result.copied}, updated={backup_result.updated}, "
                f"skipped={backup_result.skipped}, failed={backup_result.failed})"
            )
            parsed, skipped, failed = update_index(self.set_status)
            self.sessions = load_sessions()
            self.session_by_id = {session.id: session for session in self.sessions}
            self.sync_date_bounds()
            self.apply_period_preset()
            self.apply_filter()
            self.sync_ranking_date_bounds()
            self.apply_ranking_period_preset()
            self.reset_ranking()
            self.refresh_all_metric_rankings()
            self.set_status(
                f"インデックス更新完了: backup_copied={backup_result.copied}, "
                f"backup_updated={backup_result.updated}, backup_failed={backup_result.failed}, "
                f"parsed={parsed}, skipped={skipped}, failed={failed}, sessions={len(self.sessions)}"
            )
        except Exception as exc:
            QMessageBox.critical(self, "インデックス更新エラー", str(exc))
            self.set_status("インデックス更新に失敗しました。")

    def apply_filter(self) -> None:
        world_term = self.world_filter_edit.text().strip().lower()
        user_term = self.user_filter_edit.text().strip()
        start_bound, end_bound = self.date_filter_bounds()
        matched_user_session_ids = session_ids_matching_user(user_term) if user_term else None

        self.filtered_sessions = []
        for session in self.sessions:
            if not session_overlaps_bounds(session, start_bound, end_bound):
                continue

            if world_term and not (
                world_term in session.world_name.lower()
                or world_term in session.instance_id.lower()
                or world_term in session.location.lower()
                or world_term in session.log_name.lower()
            ):
                continue

            if matched_user_session_ids is not None and not any(
                session_id in matched_user_session_ids for session_id in session.event_session_ids
            ):
                continue

            self.filtered_sessions.append(session)

        self.populate_sessions()
        self.set_status(f"{len(self.filtered_sessions)} / {len(self.sessions)} インスタンスを表示中。")

    def populate_sessions(self) -> None:
        self.session_table.setSortingEnabled(False)
        self.session_table.setUpdatesEnabled(False)
        self.session_table.setRowCount(len(self.filtered_sessions))
        for row, session in enumerate(self.filtered_sessions):
            values: list[tuple[str, object]] = [
                (session.start_ts, session.start_ts),
                (session.end_ts, session.end_ts),
                (session.world_name, session.world_name),
                (session.instance_id, session.instance_id),
                (str(session.player_count), session.player_count),
                (str(session.event_count), session.event_count),
                (str(session.rejoin_count), session.rejoin_count),
                (session.end_reason, session.end_reason),
                (session.log_name, session.log_name),
            ]
            for col, (display_value, sort_value) in enumerate(values):
                item = SortableTableWidgetItem(display_value, sort_value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, session.id)
                self.session_table.setItem(row, col, item)
        self.session_table.setSortingEnabled(True)
        self.session_table.resizeColumnsToContents()
        self.session_table.setUpdatesEnabled(True)
        if self.filtered_sessions:
            self.session_table.selectRow(0)
        self.refresh_events()

    def refresh_events(self) -> None:
        session = self.selected_session()
        self.event_table.setRowCount(0)
        if not session:
            return
        for event in event_rows_for_export(session):
            row = self.event_table.rowCount()
            self.event_table.insertRow(row)
            for col, key in enumerate(["Time", "Event", "DisplayName", "Note"]):
                self.event_table.setItem(row, col, QTableWidgetItem(event[key]))
        self.event_table.resizeColumnsToContents()

    def reset_ranking(self) -> None:
        self.ranking_loaded = False
        self.ranking_rows = []
        self.populate_ranking_table()
        self.ranking_graph_label.setText("タブを開くとランキングを生成します。")
        self.ranking_graph_label.setPixmap(QPixmap())

    def refresh_ranking(self) -> None:
        self.ranking_loaded = True
        if not self.sessions:
            self.ranking_rows = []
            self.populate_ranking_table()
            self.ranking_graph_label.setText("ランキング表示できるデータがありません。")
            return

        start_bound, end_bound = self.ranking_date_filter_bounds()
        min_sessions = self.ranking_min_sessions_spin.value()
        min_seconds = int(self.ranking_min_hours_spin.value() * 3600)
        self.ranking_rows = ranking_rows(
            self.sessions,
            self.self_user_id,
            start_bound,
            end_bound,
            min_sessions,
            min_seconds,
        )
        self.populate_ranking_table()
        self.refresh_ranking_graph()
        self.set_status(f"よく会う人ランキング {len(self.ranking_rows)} 人を表示中。")

    def populate_ranking_table(self) -> None:
        self.ranking_table_model.set_rows(self.ranking_rows)

    def _track_graph_temp_file(self, path: Path) -> None:
        self._graph_temp_paths.add(path)

    def _remove_graph_temp_file(self, path: Path | None) -> None:
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return
        self._graph_temp_paths.discard(path)

    def cleanup_graph_temp_files(self) -> None:
        for path in tuple(self._graph_temp_paths):
            self._remove_graph_temp_file(path)
        self.ranking_graph_tmp = None
        for widgets in self.metric_tabs.values():
            widgets["graph_tmp"] = None

    def closeEvent(self, event: QCloseEvent) -> None:
        self.cleanup_graph_temp_files()
        super().closeEvent(event)

    def refresh_ranking_graph(self) -> None:
        self._remove_graph_temp_file(self.ranking_graph_tmp)
        self.ranking_graph_tmp = None

        if not self.ranking_rows:
            self.ranking_graph_label.setText("ランキング表示できるデータがありません。")
            self.ranking_graph_label.setPixmap(QPixmap())
            return

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            self._track_graph_temp_file(tmp_path)
            save_ranking_png(self.ranking_rows, tmp_path)
            pixmap = QPixmap(str(tmp_path))
            if pixmap.isNull():
                self.ranking_graph_label.setText("ランキングPNGを読み込めませんでした。")
                self._remove_graph_temp_file(tmp_path)
                return
            self.ranking_graph_label.setText("")
            self.ranking_graph_label.setPixmap(pixmap)
            self.ranking_graph_tmp = tmp_path
        except Exception:
            self._remove_graph_temp_file(tmp_path)
            raise

    def refresh_all_metric_rankings(self) -> None:
        for mode in self.metric_tabs:
            self.sync_metric_date_bounds(mode)
            self.apply_metric_period_preset(mode)
            widgets = self.metric_widgets(mode)
            widgets["rows"] = []
            self.populate_metric_table(mode)
            graph_label = widgets["graph_label"]
            graph_label.setText("タブを開くかランキング更新を押すと生成します。")
            graph_label.setPixmap(QPixmap())
        self.refresh_current_metric_tab(force=False)

    def main_tab_changed(self, _index: int) -> None:
        if self.main_tabs.currentWidget() is self.ranking_tab:
            if not self.ranking_loaded:
                self.refresh_ranking()
            return
        self.refresh_current_metric_tab(force=False)

    def refresh_current_metric_tab(self, force: bool) -> None:
        current = self.main_tabs.currentWidget()
        for mode, widgets in self.metric_tabs.items():
            if widgets.get("tab") is current and (force or not widgets["rows"]):
                self.refresh_metric_ranking(mode)
                return

    def refresh_metric_ranking(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        graph_label = widgets["graph_label"]
        if not self.sessions:
            widgets["rows"] = []
            self.populate_metric_table(mode)
            graph_label.setText("ランキング表示できるデータがありません。")
            graph_label.setPixmap(QPixmap())
            return

        start_bound, end_bound = self.metric_date_filter_bounds(mode)
        min_sessions = widgets["min_sessions_spin"].value()
        min_seconds = int(widgets["min_hours_spin"].value() * 3600)
        rows = ranking_rows(
            self.sessions,
            self.self_user_id,
            start_bound,
            end_bound,
            min_sessions,
            min_seconds,
            mode=mode,
        )
        widgets["rows"] = rows
        self.populate_metric_table(mode)
        self.refresh_metric_graph(mode)
        if mode == "two_only":
            self.populate_two_person_calendar_users(mode)
        self.set_status(f"{widgets['graph_title']} {len(rows)} 人を表示中。")

    def populate_metric_table(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        rows = widgets["rows"]
        model = widgets["table_model"]
        model.set_rows(rows)

    def refresh_metric_graph(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        old_tmp = widgets.get("graph_tmp")
        if isinstance(old_tmp, Path):
            self._remove_graph_temp_file(old_tmp)
        widgets["graph_tmp"] = None

        graph_label = widgets["graph_label"]
        rows = widgets["rows"]
        if not rows:
            graph_label.setText("ランキング表示できるデータがありません。")
            graph_label.setPixmap(QPixmap())
            return

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            self._track_graph_temp_file(tmp_path)
            save_ranking_png(
                rows,
                tmp_path,
                title=str(widgets["graph_title"]),
                xlabel=str(widgets["graph_xlabel"]),
            )
            pixmap = QPixmap(str(tmp_path))
            if pixmap.isNull():
                graph_label.setText("ランキングPNGを読み込めませんでした。")
                self._remove_graph_temp_file(tmp_path)
                return
            graph_label.setText("")
            graph_label.setPixmap(pixmap)
            widgets["graph_tmp"] = tmp_path
        except Exception:
            self._remove_graph_temp_file(tmp_path)
            raise

    def populate_two_person_calendar_users(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        combo = widgets.get("calendar_user_combo")
        if combo is None:
            return
        current_key = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        for row in widgets["rows"]:
            combo.addItem(f"{row.display_name} ({format_seconds(row.total_seconds)})", row.key)
        if current_key:
            index = combo.findData(current_key)
            if index >= 0:
                combo.setCurrentIndex(index)
        combo.blockSignals(False)
        self.refresh_two_person_calendar(mode)

    def refresh_two_person_calendar(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        combo = widgets.get("calendar_user_combo")
        table = widgets.get("calendar_table")
        detail_table = widgets.get("calendar_detail_table")
        if combo is None or table is None:
            return

        target_key = combo.currentData()
        table.setRowCount(0)
        if detail_table is not None:
            detail_table.setRowCount(0)
        widgets["calendar_segments_by_day"] = {}
        if not target_key:
            return

        start_bound, end_bound = self.metric_date_filter_bounds(mode)
        segments_by_day = two_person_daily_segments(
            self.sessions,
            self.self_user_id,
            str(target_key),
            start_bound,
            end_bound,
        )
        widgets["calendar_segments_by_day"] = segments_by_day
        totals = {
            day_start: sum(segment.seconds for segment in segments)
            for day_start, segments in segments_by_day.items()
        }
        if not totals:
            table.setRowCount(1)
            table.setSpan(0, 0, 1, 7)
            table.setItem(0, 0, QTableWidgetItem("2人のみ時間はありません。"))
            return

        min_day = min(totals).date()
        max_day = max(totals).date()
        grid_start = datetime(min_day.year, min_day.month, min_day.day) - timedelta(days=min_day.weekday())
        grid_end_date = max_day + timedelta(days=(6 - max_day.weekday()))
        weeks = ((grid_end_date - grid_start.date()).days // 7) + 1
        table.setRowCount(weeks)
        table.clearSpans()

        max_seconds = max(totals.values())
        for week in range(weeks):
            for day_index in range(7):
                day = grid_start.date() + timedelta(days=week * 7 + day_index)
                day_start = datetime(day.year, day.month, day.day, 8, 0, 0)
                seconds = totals.get(day_start, 0)
                if seconds:
                    text = f"{day.month}/{day.day}\n{format_seconds(seconds)}"
                else:
                    text = f"{day.month}/{day.day}\n"
                item = SortableTableWidgetItem(text, seconds)
                item.setData(Qt.ItemDataRole.UserRole, day_start.strftime("%Y-%m-%d %H:%M:%S"))
                if seconds:
                    intensity = min(1.0, seconds / max_seconds) if max_seconds else 0
                    blue = 255 - int(95 * intensity)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setData(
                        Qt.ItemDataRole.ToolTipRole,
                        self.two_person_day_tooltip(day_start, segments_by_day.get(day_start, [])),
                    )
                    item.setBackground(QColor(210, 232, blue))
                    item.setForeground(QBrush(QColor(0, 0, 0)))
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setData(Qt.ItemDataRole.ToolTipRole, f"{day} 08:00 - 翌08:00\n2人のみ: 00:00:00")
                table.setItem(week, day_index, item)

        table.resizeColumnsToContents()
        table.resizeRowsToContents()

    def two_person_day_tooltip(self, day_start: datetime, segments: list[TwoPersonSegment]) -> str:
        total_seconds = sum(segment.seconds for segment in segments)
        longest = max((segment.seconds for segment in segments), default=0)
        worlds: dict[str, int] = {}
        for segment in segments:
            worlds[segment.world_name] = worlds.get(segment.world_name, 0) + segment.seconds
        top_worlds = sorted(worlds, key=worlds.get, reverse=True)[:3]
        world_text = ", ".join(top_worlds) if top_worlds else "-"
        return (
            f"{day_start:%Y-%m-%d} 08:00 - 翌08:00\n"
            f"2人のみ: {format_seconds(total_seconds)}\n"
            f"区間: {len(segments)} / 最長: {format_seconds(longest)}\n"
            f"ワールド数: {len(worlds)}\n"
            f"主なワールド: {world_text}"
        )

    def calendar_day_clicked(self, mode: str, item: QTableWidgetItem) -> None:
        day_text = item.data(Qt.ItemDataRole.UserRole)
        if not day_text:
            return
        day_start = iso_to_dt(str(day_text))
        widgets = self.metric_widgets(mode)
        segments_by_day = widgets.get("calendar_segments_by_day") or {}
        self.populate_calendar_detail_table(mode, segments_by_day.get(day_start, []))

    def populate_calendar_detail_table(self, mode: str, segments: list[TwoPersonSegment]) -> None:
        widgets = self.metric_widgets(mode)
        table = widgets.get("calendar_detail_table")
        if table is None:
            return
        table.setSortingEnabled(False)
        table.setRowCount(0)
        for segment in sorted(segments, key=lambda item: item.start):
            row = table.rowCount()
            table.insertRow(row)
            values: list[tuple[str, object]] = [
                (segment.start.strftime("%Y-%m-%d %H:%M:%S"), segment.start.strftime("%Y-%m-%d %H:%M:%S")),
                (segment.end.strftime("%Y-%m-%d %H:%M:%S"), segment.end.strftime("%Y-%m-%d %H:%M:%S")),
                (format_seconds(segment.seconds), segment.seconds),
                (segment.world_name, segment.world_name),
                (segment.instance_id, segment.instance_id),
                (segment.source_type, segment.source_type),
            ]
            for col, (display_value, sort_value) in enumerate(values):
                cell = SortableTableWidgetItem(display_value, sort_value)
                if col == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, segment.session_id)
                table.setItem(row, col, cell)
        table.setSortingEnabled(True)
        table.resizeColumnsToContents()

    def calendar_detail_double_clicked(self, mode: str, row: int) -> None:
        widgets = self.metric_widgets(mode)
        table = widgets.get("calendar_detail_table")
        if table is None:
            return
        item = table.item(row, 0)
        if item is None:
            return
        session_id = item.data(Qt.ItemDataRole.UserRole)
        if not session_id:
            return
        self.select_session_by_id(str(session_id))

    def select_session_by_id(self, session_id: str) -> None:
        for row in range(self.session_table.rowCount()):
            item = self.session_table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == session_id:
                self.main_tabs.setCurrentIndex(0)
                self.session_table.selectRow(row)
                self.session_table.scrollToItem(item)
                return

    def choose_save_path(self, default_path: Path, filter_text: str) -> Path | None:
        path, _ = QFileDialog.getSaveFileName(self, "保存先を選択", str(default_path), filter_text)
        return Path(path) if path else None

    def choose_output_directory(self) -> Path | None:
        path = QFileDialog.getExistingDirectory(self, "CSV一括出力先フォルダを選択", str(OUTPUT_DIR))
        return Path(path) if path else None

    def save_events_csv(self) -> None:
        session = self.selected_session()
        if not session:
            return
        path = self.choose_save_path(default_output_path(session, "events.csv"), "CSV Files (*.csv)")
        if not path:
            return
        write_csv(path, event_rows_for_export(session))
        self.set_status(f"CSVを保存しました: {path}")

    def batch_export_events_csv(self) -> None:
        if not self.filtered_sessions:
            QMessageBox.information(self, "CSV一括出力", "表示中のインスタンスがありません。")
            return

        parent = self.choose_output_directory()
        if not parent:
            return

        output_dir = batch_output_dir(parent)
        output_dir.mkdir(parents=True, exist_ok=False)
        summary_rows: list[dict[str, str]] = []
        success_count = 0
        failed_count = 0

        for index, session in enumerate(self.filtered_sessions, start=1):
            output_path = unique_output_path(output_dir, batch_csv_filename(session))
            try:
                self.set_status(f"CSV一括出力中 {index}/{len(self.filtered_sessions)}: {session.world_name}")
                write_csv(output_path, event_rows_for_export(session))
                success_count += 1
                summary_rows.append(
                    {
                        "Status": "OK",
                        "SessionStart": session.start_ts,
                        "SessionEnd": session.end_ts,
                        "RejoinCount": str(session.rejoin_count),
                        "WorldName": session.world_name,
                        "InstanceId": session.instance_id,
                        "OutputFile": str(output_path),
                        "Error": "",
                    }
                )
            except Exception as exc:
                failed_count += 1
                summary_rows.append(
                    {
                        "Status": "FAILED",
                        "SessionStart": session.start_ts,
                        "SessionEnd": session.end_ts,
                        "RejoinCount": str(session.rejoin_count),
                        "WorldName": session.world_name,
                        "InstanceId": session.instance_id,
                        "OutputFile": str(output_path),
                        "Error": str(exc),
                    }
                )

        write_csv(output_dir / "summary.csv", summary_rows)
        self.set_status(f"CSV一括出力完了: success={success_count}, failed={failed_count}, folder={output_dir}")
        if failed_count:
            QMessageBox.warning(
                self,
                "CSV一括出力",
                f"CSV一括出力が完了しましたが、{failed_count} 件失敗しました。\nsummary.csv を確認してください。",
            )

    def save_presence_csv(self) -> None:
        session = self.selected_session()
        if not session:
            return
        path = self.choose_save_path(default_output_path(session, "presence.csv"), "CSV Files (*.csv)")
        if not path:
            return
        write_csv(path, presence_rows(session))
        self.set_status(f"滞在区間CSVを保存しました: {path}")

    def save_occupancy_png_dialog(self) -> None:
        session = self.selected_session()
        if not session:
            return
        path = self.choose_save_path(default_output_path(session, "occupancy.png"), "PNG Files (*.png)")
        if not path:
            return
        save_occupancy_png(session, path)
        self.set_status(f"人数遷移PNGを保存しました: {path}")

    def save_gantt_png_dialog(self) -> None:
        session = self.selected_session()
        if not session:
            return
        path = self.choose_save_path(default_output_path(session, "gantt.png"), "PNG Files (*.png)")
        if not path:
            return
        save_gantt_png(session, path)
        self.set_status(f"ガントチャートPNGを保存しました: {path}")

    def save_ranking_png_dialog(self) -> None:
        if not self.ranking_rows:
            self.refresh_ranking()
        if not self.ranking_rows:
            return
        path = self.choose_save_path(OUTPUT_DIR / "VRChat_frequent_people_ranking.png", "PNG Files (*.png)")
        if not path:
            return
        save_ranking_png(self.ranking_rows, path)
        self.set_status(f"よく会う人ランキングPNGを保存しました: {path}")

    def save_metric_png_dialog(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        rows = widgets["rows"]
        if not rows:
            self.refresh_metric_ranking(mode)
            rows = widgets["rows"]
        if not rows:
            return
        filename = "VRChat_adjusted_people_ranking.png" if mode == "adjusted" else "VRChat_two_person_ranking.png"
        path = self.choose_save_path(OUTPUT_DIR / filename, "PNG Files (*.png)")
        if not path:
            return
        save_ranking_png(
            rows,
            path,
            title=str(widgets["graph_title"]),
            xlabel=str(widgets["graph_xlabel"]),
        )
        self.set_status(f"{widgets['graph_title']} PNGを保存しました: {path}")

    def copy_occupancy_png(self) -> None:
        session = self.selected_session()
        if not session:
            return
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            save_occupancy_png(session, tmp_path)
            copy_png_to_clipboard(tmp_path)
            self.set_status("人数遷移PNGをクリップボードへコピーしました。")
        except Exception as exc:
            QMessageBox.critical(self, "PNGコピーエラー", str(exc))
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def copy_gantt_png(self) -> None:
        session = self.selected_session()
        if not session:
            return
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            save_gantt_png(session, tmp_path)
            copy_png_to_clipboard(tmp_path)
            self.set_status("ガントチャートPNGをクリップボードへコピーしました。")
        except Exception as exc:
            QMessageBox.critical(self, "ガントコピーエラー", str(exc))
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def copy_ranking_png(self) -> None:
        if not self.ranking_rows:
            self.refresh_ranking()
        if not self.ranking_rows:
            return
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            save_ranking_png(self.ranking_rows, tmp_path)
            copy_png_to_clipboard(tmp_path)
            self.set_status("よく会う人ランキングPNGをクリップボードへコピーしました。")
        except Exception as exc:
            QMessageBox.critical(self, "ランキングPNGコピーエラー", str(exc))
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def copy_metric_png(self, mode: str) -> None:
        widgets = self.metric_widgets(mode)
        rows = widgets["rows"]
        if not rows:
            self.refresh_metric_ranking(mode)
            rows = widgets["rows"]
        if not rows:
            return
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            save_ranking_png(
                rows,
                tmp_path,
                title=str(widgets["graph_title"]),
                xlabel=str(widgets["graph_xlabel"]),
            )
            copy_png_to_clipboard(tmp_path)
            self.set_status(f"{widgets['graph_title']} PNGをクリップボードへコピーしました。")
        except Exception as exc:
            QMessageBox.critical(self, "ランキングPNGコピーエラー", str(exc))
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass


INSTANCE_SERVER_NAME = "VRCLogViewer-single-instance-v1"


def notify_existing_instance() -> bool:
    socket = QLocalSocket()
    socket.connectToServer(INSTANCE_SERVER_NAME)
    if not socket.waitForConnected(250):
        return False
    socket.write(b"activate")
    socket.waitForBytesWritten(250)
    socket.disconnectFromServer()
    return True


def listen_for_additional_launches() -> QLocalServer | None:
    server = QLocalServer()
    if server.listen(INSTANCE_SERVER_NAME):
        return server

    if notify_existing_instance():
        return None

    QLocalServer.removeServer(INSTANCE_SERVER_NAME)
    return server if server.listen(INSTANCE_SERVER_NAME) else None


def main() -> None:
    app = QApplication(sys.argv)
    if notify_existing_instance():
        return

    instance_server = listen_for_additional_launches()
    if instance_server is None:
        return

    prewarm_index_db_file_cache()
    window = VrcLogViewer()

    def activate_window() -> None:
        while instance_server.hasPendingConnections():
            connection = instance_server.nextPendingConnection()
            if connection is not None:
                connection.disconnectFromServer()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    instance_server.newConnection.connect(activate_window)
    window.show()
    sys.exit(app.exec())
