"""响应式容器（gui/widgets/responsive.py）测试（offscreen）。

覆盖 FieldRow 的「标签在左 / 标签在上」切换、最小宽度契约，以及
ResponsiveRow / ResponsiveGrid 在窄容器下的折行与可压缩性——这三条是右侧
参数栏不出现水平滚动条、不被裁断的前提。
"""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import QSize, Qt  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QLabel, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout,
    QWidget,
)

from gui import design as D  # noqa: E402
from gui.widgets.responsive import (  # noqa: E402
    ElidedLabel, FieldRow, ResponsiveGrid, ResponsiveRow,
)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _show(self, widget, size):
        """把控件放进固定尺寸容器里显示（顶层窗口会被自身布局最小尺寸撑大）"""
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(widget)
        container.resize(size)
        container.show()
        QApplication.processEvents()
        self.addCleanup(container.deleteLater)
        return container

    def _resize(self, container, size):
        container.resize(size)
        QApplication.processEvents()

    @staticmethod
    def _label(text):
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        return label

    def _field_row(self):
        spin = QSpinBox()
        spin.setRange(0, 8192)
        spin.setMinimumWidth(D.INPUT_MIN_W)
        row = FieldRow(self._label("输出宽"), spin)
        self.addCleanup(row.deleteLater)
        return row


class TestFieldRow(_Base):

    def test_inline_when_wide(self):
        row = self._field_row()
        self._show(row, QSize(420, 40))
        self.assertFalse(row.is_stacked())
        label, spin = row._label, row._fields[0]
        self.assertLess(label.geometry().right(), spin.geometry().left())

    def test_stacks_label_above_field_when_narrow(self):
        row = self._field_row()
        self._show(row, QSize(100, 60))
        self.assertTrue(row.is_stacked())
        label, spin = row._label, row._fields[0]
        self.assertLessEqual(label.geometry().bottom(), spin.geometry().top())

    def test_minimum_width_can_shrink_to_stacked_size(self):
        row = self._field_row()
        self.assertLessEqual(row.minimumSizeHint().width(),
                             D.INPUT_MIN_W + D.SPACE_SM * 2)

    def test_switches_back_after_resize(self):
        row = self._field_row()
        container = self._show(row, QSize(100, 60))
        self.assertTrue(row.is_stacked())
        self._resize(container, QSize(420, 40))
        self.assertFalse(row.is_stacked())


class TestResponsiveRow(_Base):

    def test_stacks_and_reports_small_minimum(self):
        first = QPushButton("比较长的按钮一")
        second = QPushButton("比较长的按钮二")
        row = ResponsiveRow([first, second], stretches=[1, 1])
        self.addCleanup(row.deleteLater)
        self._show(row, QSize(120, 80))
        self.assertTrue(row.is_stacked())
        self.assertLessEqual(
            row.minimumSizeHint().width(),
            max(first.minimumSizeHint().width(),
                second.minimumSizeHint().width()) + 1)

    def test_inline_when_wide(self):
        first = QPushButton("A")
        second = QPushButton("B")
        row = ResponsiveRow([first, second], stretches=[1, 1])
        self.addCleanup(row.deleteLater)
        self._show(row, QSize(400, 40))
        self.assertFalse(row.is_stacked())


class TestResponsiveGrid(_Base):

    def test_wraps_into_rows_with_max_columns(self):
        buttons = [QPushButton(f"按钮{i}") for i in range(6)]
        grid = ResponsiveGrid(buttons, max_columns=3)
        self.addCleanup(grid.deleteLater)
        self._show(grid, QSize(600, 120))
        # 6 个按钮最多 3 列 → 2 行，高度固定为两行
        self.assertEqual(grid._cols, 3)
        rows = {btn.geometry().top() for btn in buttons}
        self.assertEqual(len(rows), 2)

    def test_shrinks_without_horizontal_request(self):
        buttons = [QPushButton(f"按钮{i}") for i in range(6)]
        grid = ResponsiveGrid(buttons, max_columns=3)
        self.addCleanup(grid.deleteLater)
        self._show(grid, QSize(200, 200))
        self.assertEqual(grid.minimumSizeHint().width(), 0)
        self.assertLessEqual(grid._cols, 3)


class TestWidgetMinimumWidth(_Base):
    """显式 minimumWidth 必须能压过 QSpinBox 偏大的 minimumSizeHint"""

    def test_field_row_uses_explicit_minimum(self):
        spin = QSpinBox()
        spin.setRange(0, 8192)
        spin.setMinimumWidth(68)
        row = FieldRow(self._label("宽"), spin)
        self.addCleanup(row.deleteLater)
        self.assertLessEqual(row.minimumSizeHint().width(),
                             68 + D.SPACE_SM * 2)

    def test_plain_widget_is_used_as_is(self):
        label = QLabel("很长的中文标签文本")
        row = FieldRow(label, QWidget())
        self.addCleanup(row.deleteLater)
        self.assertGreater(row.minimumSizeHint().width(), 0)


class TestElidedLabel(_Base):
    """超长文本省略策略：默认右省略；文件名可用中间省略保留扩展名。"""

    def test_default_is_right_elision_with_tooltip(self):
        label = ElidedLabel("默认右省略的文本")
        self.addCleanup(label.deleteLater)
        self.assertEqual(label.elide_mode(), Qt.TextElideMode.ElideRight)
        self.assertEqual(label.fullText(), "默认右省略的文本")
        self.assertEqual(label.toolTip(), "默认右省略的文本")
        self.assertEqual(
            label.sizePolicy().horizontalPolicy(),
            QSizePolicy.Policy.Ignored,
            'ElidedLabel 必须可被布局压到 0 宽，否则会撑出水平滚动条')

    def test_middle_elision_keeps_extension(self):
        name = "非常长的视频文件名" * 6 + ".mkv"
        label = ElidedLabel(name, elide_mode=Qt.TextElideMode.ElideMiddle)
        self.addCleanup(label.deleteLater)
        self._show(label, QSize(120, 30))
        elided = label.fontMetrics().elidedText(
            name, label.elide_mode(), label.width())
        self.assertTrue(elided.endswith(".mkv"), elided)
        self.assertNotEqual(elided, name)

    def test_set_text_refreshes_tooltip(self):
        label = ElidedLabel("first")
        self.addCleanup(label.deleteLater)
        label.setText("second")
        self.assertEqual(label.fullText(), "second")
        self.assertEqual(label.toolTip(), "second")

    def test_set_elide_mode_updates_policy(self):
        label = ElidedLabel("clip.mkv")
        self.addCleanup(label.deleteLater)
        label.set_elide_mode(Qt.TextElideMode.ElideMiddle)
        self.assertEqual(label.elide_mode(), Qt.TextElideMode.ElideMiddle)


if __name__ == '__main__':
    unittest.main()