from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt

from .analytics import format_seconds
from .models import RankingRow


class RankingTableModel(QAbstractTableModel):
    def __init__(self, headers: list[str], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._headers = headers
        self._rows: list[tuple[int, RankingRow]] = []

    def set_rows(self, rows: list[RankingRow]) -> None:
        self.beginResetModel()
        self._rows = list(enumerate(rows, start=1))
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._headers)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object | None:
        if not index.isValid():
            return None

        rank, row = self._rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.UserRole and column == 0:
            return row.key
        if role != Qt.ItemDataRole.DisplayRole:
            return None

        values = (
            str(rank),
            row.display_name,
            format_seconds(row.total_seconds),
            str(row.session_count),
            str(row.join_event_count),
            str(row.complete_segment_count),
            str(row.imputed_segment_count),
            format_seconds(row.imputed_seconds),
            row.first_seen,
            row.last_seen,
        )
        return values[column]

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object | None:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(self._headers):
            return self._headers[section]
        return section + 1

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        if not 0 <= column < len(self._headers):
            return

        key_functions = (
            lambda item: item[0],
            lambda item: item[1].display_name.casefold(),
            lambda item: item[1].total_seconds,
            lambda item: item[1].session_count,
            lambda item: item[1].join_event_count,
            lambda item: item[1].complete_segment_count,
            lambda item: item[1].imputed_segment_count,
            lambda item: item[1].imputed_seconds,
            lambda item: item[1].first_seen,
            lambda item: item[1].last_seen,
        )
        self.layoutAboutToBeChanged.emit()
        self._rows.sort(
            key=key_functions[column],
            reverse=order == Qt.SortOrder.DescendingOrder,
        )
        self.layoutChanged.emit()
