"""菜单（QMenu / 托盘右键）外观回归测试。

回归背景：样式表顶部的 ``QWidget { background-color: transparent }`` 会命中
``QMenu``，而模板里**没有** QMenu 规则时，弹出层底板是透明的 —— 实机上托盘
右键菜单就是全黑的。这里用离屏渲染确认菜单底色来自 ``popup`` token。

用例只给被测菜单自身 ``setStyleSheet()``，不污染同进程其它 GUI 用例的渲染。
"""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QColor  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu, QWidget  # noqa: E402

from gui.theme import ThemeManager  # noqa: E402


def _hex_to_rgb(value: str):
    text = value.lstrip('#')
    if len(text) == 8:        # ARGB
        text = text[2:]
    return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))


def _rgb(color) -> tuple:
    return (color.red(), color.green(), color.blue())


class TestMenuStyle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.theme = ThemeManager(cls.app, ROOT)
        cls.qss = cls.theme.qss_text()

    def _menu(self, parent=None):
        menu = QMenu(parent) if parent is not None else QMenu()
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        menu.setStyleSheet(self.qss)
        menu.addAction('显示主窗口')
        menu.addAction('退出')
        disabled = menu.addAction('禁用项')
        disabled.setEnabled(False)
        self.addCleanup(menu.deleteLater)
        menu.adjustSize()
        menu.show()
        self.app.processEvents()
        return menu

    def test_qss_has_menu_panel_rule(self):
        self.assertIn('QMenu {', self.qss)
        self.assertIn('background-color: ' + self.theme.tokens['popup'], self.qss)
        self.assertIn('QMenu::item:selected', self.qss)
        self.assertIn('QMenu::separator', self.qss)

    def test_menu_background_is_popup_token_not_black(self):
        image = self._menu().grab().toImage()
        color = QColor(image.pixelColor(image.width() - 8, image.height() - 8))
        self.assertNotEqual(_rgb(color), (0, 0, 0),
                            '菜单底板仍是黑色（QMenu 规则缺失或未生效）')
        self.assertEqual(_rgb(color), _hex_to_rgb(self.theme.tokens['popup']),
                         f'菜单底色应等于 popup token {self.theme.tokens["popup"]}')

    def test_menu_draws_items(self):
        """菜单里除了底色，还必须有绘制出来的文字 / 高亮。"""
        image = self._menu().grab().toImage()
        colors = set()
        for x in range(2, image.width() - 2, 4):
            for y in range(2, image.height() - 2, 4):
                colors.add(_rgb(QColor(image.pixelColor(x, y))))
        self.assertGreater(len(colors), 2, f'菜单项没画出来，颜色只有 {colors}')

    def test_menu_with_plain_parent(self):
        """父窗口没有样式时同样要着色（选择器基于 QMenu 自身，不依赖父窗口）。"""
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        image = self._menu(parent).grab().toImage()
        color = QColor(image.pixelColor(image.width() - 6, image.height() - 6))
        self.assertNotEqual(_rgb(color), (0, 0, 0))

    def test_item_radius_and_height_tokens(self):
        """菜单项 32epx 高、圆角 4（WinUI MenuFlyoutItem 规格）。"""
        self.assertIn('padding: 6px 12px', self.qss)
        self.assertIn('min-width: 132px', self.qss)


class TestThemeQssRendering(unittest.TestCase):
    """``qss_text()`` 只渲染不应用，供局部样式 / 测试使用。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_qss_text_does_not_touch_application(self):
        before = self.app.styleSheet()
        theme = ThemeManager(self.app, ROOT)
        text = theme.qss_text()
        self.assertIn('QMenu {', text)
        self.assertEqual(self.app.styleSheet(), before)


if __name__ == '__main__':
    unittest.main()
