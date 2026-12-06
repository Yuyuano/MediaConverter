"""响应式容器 —— 宽度不足时自动换行 / 堆叠，杜绝「内容被裁断」。

为什么不用 FlowLayout
---------------------
Qt 会缓存 `heightForWidth()` 的结果，窗口高度变化后流式布局的第二行会与后续控件重叠
（本项目踩过这个坑）。这里的做法是**显式重排 + 显式管理高度**：
`ResponsiveGrid` 在 resize 时重新摆放控件并 `setFixedHeight()`，
父布局拿到的尺寸永远和实际内容一致，因此不会被压缩、也不会重叠。
"""
from PyQt6.QtWidgets import QWidget, QGridLayout, QLabel, QSizePolicy
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QPainter, QPalette

from gui import design as D


class ResponsiveRow(QWidget):
    """把若干控件并排成一行；容器宽度不够时自动改为纵向堆叠。

    `stretches` 决定并排时各列的宽度比例。
    """

    def __init__(self, items: list, stretches: list = None,
                 spacing: int = D.SPACE_MD, parent=None):
        super().__init__(parent)
        self._items = list(items)
        self._stretches = list(stretches) if stretches else [1] * len(self._items)
        self._spacing = spacing
        self._stacked = None
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(spacing)
        self._grid.setVerticalSpacing(spacing)
        for w in self._items:
            w.setParent(self)
        self._apply(stacked=False)

    # ── 排布 ──
    def _apply(self, stacked: bool):
        g = self._grid
        for c in range(len(self._items) + 1):
            g.setColumnStretch(c, 0)
        for r in range(len(self._items) + 1):
            g.setRowStretch(r, 0)
        if stacked:
            for i, w in enumerate(self._items):
                g.addWidget(w, i, 0)
            g.setColumnStretch(0, 1)
        else:
            for i, w in enumerate(self._items):
                # 顶部对齐：并排时各控件高度不同也不会被拉伸或垂直居中
                g.addWidget(w, 0, i, Qt.AlignmentFlag.AlignTop)
                g.setColumnStretch(i, self._stretches[i])
        self._stacked = stacked
        self.updateGeometry()

    def _needed_width(self) -> int:
        # 用 sizeHint（期望宽度）判断：窄于期望值就堆叠，保证内容永不被压缩裁断
        total = sum(max(0, w.sizeHint().width()) for w in self._items)
        return total + self._spacing * max(0, len(self._items) - 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._maybe_relayout()

    def _maybe_relayout(self):
        stacked = self.width() < self._needed_width()
        if stacked != self._stacked:
            self._apply(stacked)

    def is_stacked(self) -> bool:
        return bool(self._stacked)


class ResponsiveGrid(QWidget):
    """等宽控件的自动折行栅格（格式芯片等）。

    列数按容器宽度实时计算，并用 `setFixedHeight()` 把高度钉死，
    父布局因此永远不会把内容压扁或裁掉。
    """

    def __init__(self, items: list, spacing: int = D.SPACE_SM, parent=None):
        super().__init__(parent)
        self._items = list(items)
        self._spacing = spacing
        self._cols = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(spacing)
        self._grid.setVerticalSpacing(spacing)
        for w in self._items:
            w.setParent(self)
        self._apply(1)

    # ── 排布 ──
    def _item_width(self) -> int:
        return max((w.sizeHint().width() for w in self._items), default=0)

    def _item_height(self) -> int:
        return max((w.sizeHint().height() for w in self._items), default=0)

    def _apply(self, cols: int):
        g = self._grid
        for c in range(max(cols, self._cols) + 1):
            g.setColumnStretch(c, 0)
        for r in range(8):
            g.setRowStretch(r, 0)
        for i, w in enumerate(self._items):
            row, col = divmod(i, cols)
            g.addWidget(w, row, col)
        rows = (len(self._items) + cols - 1) // cols
        for c in range(cols):
            g.setColumnStretch(c, 1)
        self._cols = cols
        height = rows * self._item_height() + max(0, rows - 1) * self._spacing
        self.setFixedHeight(height)
        self.updateGeometry()

    def minimumSizeHint(self):
        # 不向父布局索取宽度：列数由自身按实际宽度决定，最窄可到 1 列
        return QSize(0, self.height())

    def sizeHint(self):
        return QSize(self._item_width(), self.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self):
        item_w = self._item_width()
        if item_w <= 0:
            return
        cols = max(1, int((self.width() + self._spacing) // (item_w + self._spacing)))
        cols = min(cols, len(self._items))
        if cols != self._cols:
            self._apply(cols)


class ElidedLabel(QLabel):
    """超长文本自动省略号，而不是被裁断。

    用于卡片副标题、文件名、提示文案等「可以牺牲完整度但不能被切掉一半」的位置。
    水平尺寸策略为 Ignored，布局可以把它压到 0，绘制时再按实际宽度省略。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._full = text or ''
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)

    def setText(self, text: str):
        self._full = text or ''
        super().setText(self._full)
        self.setToolTip(self._full)
        self.update()

    def fullText(self) -> str:
        return self._full

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        elided = self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideRight, self.width())
        painter.drawText(self.rect(), int(self.alignment()), elided)
