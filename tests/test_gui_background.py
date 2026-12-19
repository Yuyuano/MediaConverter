"""自定义背景：BackgroundHost 绘制 + ThemeManager 玻璃 QSS 单元测试。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QColor, QImage  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from gui.theme import ThemeManager, _hex_to_rgb  # noqa: E402
from gui.widgets.background import BackgroundHost  # noqa: E402


class TestBackgroundHost(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-bg-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.host = BackgroundHost()
        self.host.set_base_color('#ffffff')
        self.host.resize(120, 80)
        self.addCleanup(self.host.deleteLater)
        self.host.show()
        self.app.processEvents()

    def _image(self, name='wall.png', color='#ff0000', width=120, height=80):
        path = self.dir / name
        image = QImage(width, height, QImage.Format.Format_RGB32)
        image.fill(QColor(color))
        self.assertTrue(image.save(str(path)))
        return str(path)

    def test_disabled_host_falls_back_to_ordinary_widget(self):
        self.assertFalse(self.host.enabled)
        self.assertFalse(self.host.set_background('', enabled=False))
        image = self.host.grab().toImage()
        self.assertEqual(image.size(), self.host.size())
        # 未开启时由 QSS / 普通绘制路径负责；这里只确认没有启用自定义背景。
        self.assertFalse(self.host.enabled)

    def test_stretch_image_is_drawn_at_full_opacity(self):
        path = self._image()
        self.assertTrue(self.host.set_background(
            path, enabled=True, opacity=100, dim=0, blur=0, fit='stretch'))
        self.assertTrue(self.host.enabled)
        self.assertEqual(self.host.load_error, '')
        image = self.host.grab().toImage()
        color = image.pixelColor(60, 40)
        self.assertGreater(color.red(), 200)
        self.assertLess(color.green(), 20)
        self.assertLess(color.blue(), 20)

    def test_opacity_and_dim_lighten_the_image(self):
        path = self._image()
        self.host.set_background(path, enabled=True, opacity=50, dim=0,
                                 fit='stretch')
        half = self.host.grab().toImage().pixelColor(60, 40)
        self.assertGreater(half.green(), 80, '50% 红图叠在白底上应是浅红')
        self.assertLess(half.green(), 180)
        self.host.set_background(path, enabled=True, opacity=100, dim=60,
                                 fit='stretch')
        veiled = self.host.grab().toImage().pixelColor(60, 40)
        self.assertGreater(veiled.green(), half.green(),
                           '主题柔和遮罩应把壁纸压向底色')

    def test_contain_leaves_base_and_cover_fills_corner(self):
        path = self._image('wide.png', '#ff0000', 240, 80)
        self.host.set_background(path, enabled=True, opacity=100, dim=0,
                                 fit='contain')
        contain = self.host.grab().toImage()
        # 宽图 contain 缩放到 120×40 后居中；y=2 处是白底、y=40 处是图片。
        self.assertGreater(contain.pixelColor(2, 2).green(), 240)
        self.assertLess(contain.pixelColor(60, 40).green(), 20)
        self.host.set_background(path, enabled=True, opacity=100, dim=0,
                                 fit='cover')
        cover = self.host.grab().toImage()
        self.assertLess(cover.pixelColor(2, 2).green(), 20,
                        'cover 应把角落也铺上图片')

    def test_blur_runs_without_error(self):
        path = self._image()
        self.assertTrue(self.host.set_background(
            path, enabled=True, opacity=70, dim=20, blur=8, fit='cover'))
        image = self.host.grab().toImage()
        self.assertEqual(image.size(), self.host.size())
        self.assertEqual(self.host.load_error, '')

    def test_missing_image_reports_error_and_falls_back(self):
        missing = str(self.dir / 'missing.jpg')
        self.assertFalse(self.host.set_background(
            missing, enabled=True, opacity=50))
        self.assertTrue(self.host.load_error)
        image = self.host.grab().toImage()
        self.assertEqual(image.size(), self.host.size())


class TestGlassThemeQss(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.theme = ThemeManager(cls.app, ROOT)

    def test_glass_qss_uses_translucent_tokens_without_mutating_theme(self):
        before = self.app.styleSheet()
        self.theme._glass_background = False
        plain = self.theme.qss_text()
        self.assertNotIn('rgba(0,0,0,0)', plain)
        self.theme._glass_background = True
        try:
            glass = self.theme.qss_text()
            self.assertIn('rgba(0,0,0,0)', glass)
            self.assertIn('background-color: rgba(', glass)
            self.assertEqual(self.theme.tokens['card'],
                             self.theme.THEMES[self.theme.current]['card'])
            self.assertNotIn(
                f"background-color: {self.theme.tokens['card']};",
                glass.split('QFrame#card', 1)[1].split('}', 1)[0])
        finally:
            self.theme._glass_background = False
        self.assertEqual(self.app.styleSheet(), before)


if __name__ == '__main__':
    unittest.main()
