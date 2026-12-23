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


def _widget_min_width(widget) -> int:
    """控件能压缩到的最小宽度

    显式 ``setMinimumWidth()`` 优先：QSpinBox / QComboBox 的 ``minimumSizeHint()``
    往往等于 sizeHint（含 4 位数字与箭头），直接拿它当最小宽度会把参数栏撑宽；
    布局自身用的也是「显式最小尺寸优先」的规则，这里与 Qt 保持一致。
    """
    explicit = widget.minimumWidth()
    if explicit > 0:
        return explicit
    return max(0, widget.minimumSizeHint().width())


class FieldRow(QWidget):
    """「标签 + 一至多个字段」的响应式表单行。

    标签在左、字段在右是桌面表单的常规排布（WinUI / Windows 11 设置页），
    但窄容器里标签会挤掉控件的可用宽度。Fluent 2 表单规范的做法是：
    **空间允许时并排，空间不足时标签放到控件上方**；标签本身不截断。
    这里按行内「标签 + 各字段最小宽度」做阈值判断，切换时只重排网格，
    字段保持原有并排顺序。

    用法::

        FieldRow(field_label("入点"), self.input_start, self.btn_set_start,
                 stretches=[1, 0])
    """

    def __init__(self, label: QLabel, *fields, stretches=None,
                 spacing: int = D.SPACE_SM, parent=None):
        super().__init__(parent)
        self._label = label
        self._fields = list(fields)
        self._stretches = (list(stretches) if stretches is not None
                           else [1] * len(self._fields))
        self._spacing = spacing
        self._stacked = None
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(spacing)
        self._grid.setVerticalSpacing(D.SPACE_XS)
        label.setParent(self)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft
                           | Qt.AlignmentFlag.AlignVCenter)
        for field in self._fields:
            field.setParent(self)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Fixed)
        self._apply(False)

    # ── 排布 ──
    def _clear(self):
        while self._grid.count():
            self._grid.takeAt(0)

    def _apply(self, stacked: bool):
        self._stacked = stacked
        self._clear()
        self._grid.setColumnStretch(0, 0)
        for index in range(len(self._fields) + 1):
            self._grid.setColumnStretch(index + 1 if not stacked else index, 0)
        self._grid.addWidget(self._label, 0, 0)
        column = 0 if stacked else 1
        row = 1 if stacked else 0
        for offset, field in enumerate(self._fields):
            self._grid.addWidget(field, row, column + offset)
            self._grid.setColumnStretch(column + offset,
                                        self._stretches[offset])
        self.updateGeometry()

    def is_stacked(self) -> bool:
        """标签是否已换到字段上方（供测试 / 调试）"""
        return bool(self._stacked)

    def _inline_min_width(self) -> int:
        total = _widget_min_width(self._label)
        for field in self._fields:
            total += _widget_min_width(field)
        return total + self._spacing * (len(self._fields) + 1)

    def _stacked_width(self) -> int:
        widths = [_widget_min_width(self._label)]
        widths.extend(_widget_min_width(field) for field in self._fields)
        inline_fields = sum(_widget_min_width(field) for field in self._fields)
        inline_fields += self._spacing * max(0, len(self._fields) - 1)
        return max(max(widths, default=0), inline_fields)

    def _inline_height(self) -> int:
        heights = [self._label.sizeHint().height()]
        heights.extend(field.sizeHint().height() for field in self._fields)
        return max(heights, default=0)

    def _stacked_height(self) -> int:
        field_height = max((field.sizeHint().height()
                            for field in self._fields), default=0)
        return (self._label.sizeHint().height() + self._grid.verticalSpacing()
                + field_height)

    def _sync_mode(self):
        if self.width() <= 0:
            return
        stacked = self.width() < self._inline_min_width()
        if stacked != self._stacked:
            self._apply(stacked)

    # ── QWidget 尺寸契约 ──
    def minimumSizeHint(self):
        height = (self._stacked_height() if self._stacked
                  else self._inline_height())
        return QSize(self._stacked_width(), height)

    def sizeHint(self):
        if self._stacked:
            return QSize(self._stacked_width(), self._stacked_height())
        width = self._label.sizeHint().width()
        width += sum(field.sizeHint().width() for field in self._fields)
        width += self._spacing * (len(self._fields) + 1)
        return QSize(width, self._inline_height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_mode()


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

    def minimumSizeHint(self):
        """可被压窄到「堆叠后最宽一项」——否则父级滚动区会出现水平滚动条"""
        widths = [max(0, w.minimumSizeHint().width()) for w in self._items]
        return QSize(max(widths, default=0), super().minimumSizeHint().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._maybe_relayout()

    def _maybe_relayout(self):
        # 允许比期望宽度窄半个微间距：控件本身还能再收缩几个像素，
        # 否则「差 1~2px」会触发整行堆叠；但不能像原先那样容忍 12px，
        # 否则 Ubuntu 字体度量下 512px 容器（期望 523px）会把预览按钮压扁。
        stacked = self.width() + D.SPACE_XS < self._needed_width()
        if stacked != self._stacked:
            self._apply(stacked)

    def relayout(self):
        """内容期望宽度变化后由外部显式请求重排（公共入口，别调私有方法）。"""
        self._maybe_relayout()

    def is_stacked(self) -> bool:
        return bool(self._stacked)


class ResponsiveGrid(QWidget):
    """等宽控件的自动折行栅格（格式芯片、分析按钮等）。

    列数按容器宽度实时计算，并用 `setFixedHeight()` 把高度钉死，
    父布局因此永远不会把内容压扁或裁掉。``max_columns`` 用来限制列数，
    让按钮数量不是列数整数倍时也不会出现「最后一行只剩一个」的尴尬排布。
    """

    def __init__(self, items: list, spacing: int = D.SPACE_SM,
                 max_columns: int = 0, parent=None):
        super().__init__(parent)
        self._items = list(items)
        self._spacing = spacing
        self._max_columns = max(0, int(max_columns))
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
        if self._max_columns:
            cols = min(cols, self._max_columns)
        if cols != self._cols:
            self._apply(cols)


class ElidedLabel(QLabel):
    """超长文本自动省略号，而不是被裁断。

    用于卡片副标题、文件名、提示文案等「可以牺牲完整度但不能被切掉一半」的位置。
    水平尺寸策略为 Ignored，布局可以把它压到 0，绘制时再按实际宽度省略。

    ``elide_mode`` 默认右省略（:attr:`Qt.TextElideMode.ElideRight`）；文件名建议用
    中间省略（:attr:`Qt.TextElideMode.ElideMiddle`），这样开头与扩展名都保留。
    """

    def __init__(self, text: str = "", parent=None, *,
                 elide_mode=Qt.TextElideMode.ElideRight):
        super().__init__(text, parent)
        self._full = text or ''
        self._elide_mode = elide_mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        if self._full:
            self.setToolTip(self._full)

    def setText(self, text: str):
        self._full = text or ''
        super().setText(self._full)
        self.setToolTip(self._full)
        self.update()

    def fullText(self) -> str:
        return self._full

    def elide_mode(self):
        """当前省略策略（:class:`Qt.TextElideMode`）。"""
        return self._elide_mode

    def set_elide_mode(self, mode):
        """切换省略策略（文件名用 Middle，保留扩展名）。"""
        self._elide_mode = mode
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        elided = self.fontMetrics().elidedText(
            self._full, self._elide_mode, self.width())
        painter.drawText(self.rect(), int(self.alignment()), elided)
