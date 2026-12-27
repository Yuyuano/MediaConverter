"""转换历史页。

v2 变化
-------
* 页头统一用 PageHeader，工具区放搜索框 / 类型筛选 / 刷新 / 清空。
* 表格操作列改为「重新转换 + 两个图标按钮」，行高与列宽随内容自适应。
* 空态区分「还没有记录」和「筛选后无结果」，避免用户以为记录丢了。
"""
import os
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QPushButton, QHeaderView, QMessageBox, QLabel, QLineEdit, QComboBox,
    QSizePolicy,
)
from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtGui import QIcon

from core.history import HistoryManager
from core import platform_compat as pc
from gui import design as D
from gui.helpers import escape_rich_text
from gui.theme import get_theme
from gui.widgets.card import Card, PageHeader

_MEDIA_FILTERS = [
    ("全部类型", None),
    ("视频", ('video',)),
    ("图片", ('image',)),
    ("音频", ('audio',)),
]

_VIDEO_EXT = {'.mp4', '.avi', '.mkv', '.mov', '.webm', '.wmv', '.flv', '.m4v', '.gif'}
_IMAGE_EXT = {'.jpg', '.jpeg', '.png', '.bmp', '.webp', '.tiff'}
_AUDIO_EXT = {'.mp3', '.wav', '.aac', '.flac', '.ogg', '.m4a', '.wma'}


def _media_type_of(fmt: str) -> str:
    ext = f".{fmt.lower()}"
    if ext in _VIDEO_EXT:
        return 'video'
    if ext in _IMAGE_EXT:
        return 'image'
    if ext in _AUDIO_EXT:
        return 'audio'
    return 'video'


class HistoryTable(QWidget):
    replay_requested = pyqtSignal(dict)

    def __init__(self, history_mgr: HistoryManager):
        super().__init__()
        self._history = history_mgr
        self._records = []
        self._row_to_index = []
        self._init_ui()
        self.refresh()

    # ── 构建 ────────────────────────────────────────────
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(D.PAGE_MARGIN, D.PAGE_MARGIN, D.PAGE_MARGIN, D.PAGE_MARGIN)
        layout.setSpacing(D.SPACE_LG)

        self.header = PageHeader("转换历史", "最近 20 条记录，可一键按原参数重新转换")
        self.input_search = QLineEdit()
        self.input_search.setPlaceholderText("搜索文件名…")
        D.apply_control_height(self.input_search, D.H_INPUT)
        # 固定 200px 在窄窗口下会与筛选下拉重叠（实测 560 宽时重叠 10px）；
        # 改为可收缩的最小宽度 + 可扩展，交给响应式行分配空间。
        self.input_search.setMinimumWidth(160)
        self.input_search.setMaximumWidth(240)
        self.input_search.setSizePolicy(QSizePolicy.Policy.Expanding,
                                        QSizePolicy.Policy.Fixed)
        self.input_search.setClearButtonEnabled(True)
        self.input_search.textChanged.connect(lambda _: self.refresh())
        self.header.add_action(self.input_search)

        self.combo_filter = QComboBox()
        D.apply_control_height(self.combo_filter, D.H_INPUT)
        self.combo_filter.setMinimumWidth(110)
        for label, _types in _MEDIA_FILTERS:
            self.combo_filter.addItem(label)
        self.combo_filter.currentIndexChanged.connect(lambda _: self.refresh())
        self.header.add_action(self.combo_filter)

        self.btn_refresh = QPushButton("刷新")
        D.apply_control_height(self.btn_refresh, D.H_BUTTON)
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.refresh)
        self.header.add_action(self.btn_refresh)

        self.btn_clear = QPushButton("清空历史")
        self.btn_clear.setObjectName("dangerBtn")
        D.apply_control_height(self.btn_clear, D.H_BUTTON)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self._clear_all)
        self.header.add_action(self.btn_clear)
        layout.addWidget(self.header)

        self.card = Card()
        self.empty_label = QLabel("暂无转换记录")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setObjectName("emptyLabel")
        self.card.add(self.empty_label)

        self.table = QTableWidget()
        self.table.setObjectName("plainTable")
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["时间", "文件", "格式", "操作"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(3, 168)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setShowGrid(False)
        self.card.add(self.table)
        layout.addWidget(self.card, 1)

        self._apply_icons()

    # ── 图标 ────────────────────────────────────────────
    def _icon(self, name: str, variant: str = 'muted') -> QIcon:
        tm = get_theme()
        if tm is None:
            return QIcon()
        path = tm.icon_path(name, variant)
        return QIcon(path) if path else QIcon()

    def _apply_icons(self):
        self.btn_refresh.setIcon(self._icon('refresh'))

    def refresh_theme(self):
        self._apply_icons()
        self.refresh()

    # ── 数据 ────────────────────────────────────────────
    def _filtered(self):
        keyword = self.input_search.text().strip().lower()
        types = _MEDIA_FILTERS[max(0, self.combo_filter.currentIndex())][1]
        out = []
        for i, rec in enumerate(self._records):
            name = Path(rec.get('file', '')).name
            if keyword and keyword not in name.lower():
                continue
            if types and _media_type_of(rec.get('format', '')) not in types:
                continue
            out.append((i, rec))
        return out

    def refresh(self):
        self._records = self._history.get_recent(20)
        rows = self._filtered()
        has_rows = len(rows) > 0
        if not has_rows:
            self.empty_label.setText(
                "没有匹配的记录" if self._records else "暂无转换记录")
        self.empty_label.setVisible(not has_rows)
        self.table.setVisible(has_rows)

        for i in range(self.table.rowCount()):
            w = self.table.cellWidget(i, 3)
            if w:
                self.table.removeCellWidget(i, 3)
                w.deleteLater()

        self.table.setRowCount(len(rows))
        self._row_to_index = [i for i, _ in rows]
        for row, (_index, rec) in enumerate(rows):
            self.table.setItem(row, 0, QTableWidgetItem(rec.get('time', '')))
            name = Path(rec.get('file', '')).name
            item = QTableWidgetItem(name)
            item.setToolTip(escape_rich_text(rec.get('file', '')))
            self.table.setItem(row, 1, item)
            fmt_item = QTableWidgetItem(rec.get('format', '').upper())
            fmt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 2, fmt_item)

            btn_replay = QPushButton("重新转换")
            btn_replay.setObjectName("tableActionBtn")
            btn_replay.setFixedHeight(26)
            btn_replay.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_replay.setToolTip("用原来的参数重新转换这个文件")
            btn_replay.clicked.connect(lambda checked, r=rec: self.replay_requested.emit(r))

            output_file = rec.get('output', '')
            btn_open = QPushButton()
            btn_open.setObjectName("iconBtn")
            btn_open.setFixedSize(26, 26)
            btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_open.setIcon(self._icon('folder'))
            btn_open.setToolTip("打开输出目录")
            if output_file:
                btn_open.clicked.connect(
                    lambda checked, p=output_file: self._open_dir(str(Path(p).parent)))
            else:
                btn_open.setEnabled(False)

            btn_delete = QPushButton()
            btn_delete.setObjectName("iconBtn")
            btn_delete.setFixedSize(26, 26)
            btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_delete.setIcon(self._icon('trash'))
            btn_delete.setToolTip("删除这条记录")
            btn_delete.clicked.connect(lambda checked, r=row: self._delete_row(r))

            action_widget = QWidget()
            action_widget.setFixedHeight(30)
            action_layout = QHBoxLayout(action_widget)
            action_layout.setContentsMargins(0, 0, 0, 0)
            action_layout.setSpacing(D.SPACE_XS)
            action_layout.addStretch()
            action_layout.addWidget(btn_replay)
            action_layout.addWidget(btn_open)
            action_layout.addWidget(btn_delete)
            action_layout.addStretch()
            self.table.setCellWidget(row, 3, action_widget)

    # ── 操作 ────────────────────────────────────────────
    def _delete_row(self, row: int):
        if 0 <= row < len(self._row_to_index):
            self._history.delete_record(self._row_to_index[row])
        self.refresh()

    def _open_dir(self, dirpath: str):
        if not os.path.exists(dirpath):
            QMessageBox.warning(
                self, "提示", escape_rich_text(f"目录不存在:\n{dirpath}"))
            return
        # 统一走跨平台封装：Windows os.startfile / macOS open / Linux xdg-open
        if not pc.open_path(dirpath):
            QMessageBox.warning(
                self, "提示", escape_rich_text(f"无法打开目录:\n{dirpath}"))

    def _clear_all(self):
        reply = QMessageBox.question(
            self, "确认", "确定要清空所有历史记录吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._history.clear_history()
            self.refresh()
