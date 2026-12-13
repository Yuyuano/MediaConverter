"""启动闪窗回归测试：控件必须先获得父控件，再设置可见性。

背景
----
无父控件的 ``QWidget`` 本身就是顶层窗口。构造期间调用 ``setVisible(True)`` /
``show()`` 会让 Windows 立刻映射出一个标题为应用名的独立小窗口，随后 reparent
又销毁它 —— 表现为程序启动时“连续闪出很多小窗口才出现主窗口”（v5.6.0 修复）。

这里在 offscreen 平台用补丁记录所有“无父控件时被显示”的控件，保证
``Card`` / ``PageHeader`` / ``CollapsibleSection`` 不会再踩同样的坑。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication, QWidget

from gui.widgets.card import Card, PageHeader
from gui.widgets.media_pool import MediaPool
from gui.widgets.param_panel import CollapsibleSection


class TestNoOrphanWindowShown(unittest.TestCase):
    """构造 GUI 组件时，不应在控件挂进父级前显示它。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.shown_without_parent = []
        orig_set_visible = QWidget.setVisible
        orig_show = QWidget.show

        def set_visible(widget, visible):
            if visible and widget.parent() is None:
                self.shown_without_parent.append(type(widget).__name__)
            return orig_set_visible(widget, visible)

        def show(widget):
            if widget.parent() is None:
                self.shown_without_parent.append(type(widget).__name__)
            return orig_show(widget)

        self._patches = [
            patch.object(QWidget, 'setVisible', set_visible),
            patch.object(QWidget, 'show', show),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def test_detector_records_parentless_show(self):
        """补丁自身有效：故意在无父控件时显示必须被记录（防止测试假绿）。"""
        probe = QWidget()
        try:
            probe.setVisible(True)
        finally:
            probe.hide()
        self.assertEqual(self.shown_without_parent, ['QWidget'])

    def test_widgets_are_parented_before_visibility(self):
        """Card / PageHeader / CollapsibleSection 都先挂父级再控制可见性。"""
        card = Card("源文件", "支持拖放")
        blank_card = Card()
        header = PageHeader("视频转换", "选择文件 → 选择输出格式 → 开始转换")
        section = CollapsibleSection("基础参数", expanded=True)
        collapsed = CollapsibleSection("编码设置", expanded=False)

        # 没有“无父控件时被显示”的控件（否则 Windows 上会一闪一个独立小窗）
        self.assertEqual(self.shown_without_parent, [])

        # 可见性语义保持不变：有标题的 Card / 有副标题的页头 / 展开分区可见
        self.assertFalse(card._header.isHidden())
        self.assertTrue(blank_card._header.isHidden())
        self.assertFalse(header.subtitle_label.isHidden())
        self.assertFalse(section.content.isHidden())
        self.assertTrue(collapsed.content.isHidden())
        self.assertIsNotNone(section.content.parent())

    def test_media_pool_does_not_show_orphan_label(self):
        """视频池空状态不能用无父 QStackedLayout，否则启动会闪出独立小窗。"""
        pool = MediaPool()
        self.addCleanup(pool.deleteLater)
        self.assertEqual(self.shown_without_parent, [])
        self.assertIs(pool.empty_label.parent(), pool._stack)
        self.assertIs(pool.list_widget.parent(), pool._stack)
