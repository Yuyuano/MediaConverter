"""WinUI 3 设计规范「锁」：把可度量的规范数值钉成断言。

目的：防止后续改动悄悄偏离 Windows 11 / WinUI 3 规范（间距刻度、圆角、控件高度、
字阶、动效时长与缓动），以及防止有人绕过 :mod:`gui.anim` 在控件里另写动画参数。

规范来源（Microsoft Learn / Fluent 2）
-------------------------------------
* Content layout and spacing：4 / 8 / 12 / 16 / 24 epx 刻度
* Geometry in Windows：``ControlCornerRadius = 4``、``OverlayCornerRadius = 8``
* WinUI 控件默认高度 32epx、NavigationView 导航项 36epx
* Typography in Windows apps：Caption 12 / Body 14 / Subtitle 20 / Title 28
* Timing and easing：83 / 167 / 250ms（+333ms 字面量），两条贝塞尔缓动
"""
import ast
import os
import re
import sys
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from gui import anim  # noqa: E402
from gui import design as D  # noqa: E402

QSS_PATH = ROOT / 'gui' / 'styles' / 'material.qss'


def _gui_sources():
    """gui 包下所有 Python 源文件（不含 anim.py 自身）。"""
    for path in sorted((ROOT / 'gui').rglob('*.py')):
        if path.name == 'anim.py':
            continue
        yield path


class TestSpacingAndGeometry(unittest.TestCase):
    def test_spacing_scale(self):
        self.assertEqual(D.SPACE_XS, 4)
        self.assertEqual(D.SPACE_SM, 8)
        self.assertEqual(D.SPACE_MD, 12)
        self.assertEqual(D.SPACE_LG, 16)
        self.assertEqual(D.SPACE_2XL, 24)

    def test_corner_radii(self):
        self.assertEqual(D.RADIUS_CONTROL, 4)     # ControlCornerRadius
        self.assertEqual(D.RADIUS_OVERLAY, 8)     # OverlayCornerRadius
        self.assertEqual(D.RADIUS_CARD, 8)

    def test_control_heights(self):
        self.assertEqual(D.H_BUTTON, 32)
        self.assertEqual(D.H_INPUT, 32)
        self.assertEqual(D.H_NAV_ITEM, 36)        # NavigationView 导航项

    def test_typography_ramp(self):
        self.assertEqual(D.FONT_CAPTION, 12)
        self.assertEqual(D.FONT_BODY, 14)
        self.assertEqual(D.FONT_BODY_STRONG, 14)
        self.assertEqual(D.FONT_SUBTITLE, 20)
        self.assertEqual(D.FONT_TITLE, 28)


class TestMotionIsCentralized(unittest.TestCase):
    """动效参数只能来自 gui/anim.py（WinUI 时长 / 缓动唯一来源）。"""

    @staticmethod
    def _duration_offenders(path):
        """返回该文件里「setDuration(字面量)」的调用次数（用 AST，跳过文档字符串）。"""
        tree = ast.parse(path.read_text(encoding='utf-8'))
        count = 0
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'setDuration'):
                continue
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)):
                    count += 1
        return count

    def test_no_hardcoded_durations_outside_anim(self):
        offenders = {path.name: self._duration_offenders(path)
                     for path in _gui_sources()
                     if self._duration_offenders(path)}
        self.assertEqual(offenders, {}, f'控件里写死了动画时长：{offenders}')

    def test_no_foreign_easing_outside_anim(self):
        offenders = [path.name for path in _gui_sources()
                     if 'QEasingCurve' in path.read_text(encoding='utf-8')]
        self.assertEqual(offenders, [], f'控件里自建缓动曲线：{offenders}')

    def test_anim_uses_named_tokens_only(self):
        """anim 内部也只传令牌 / 函数参数，不再出现 magic 时长。"""
        anim_path = ROOT / 'gui' / 'anim.py'
        self.assertEqual(self._duration_offenders(anim_path), 0)
        self.assertEqual(anim.DURATION_FASTER, 83)
        self.assertEqual(anim.DURATION_FAST, 167)
        self.assertEqual(anim.DURATION_NORMAL, 250)
        self.assertEqual(anim.DURATION_SLOW, 333)


class TestStyleSheetCompliance(unittest.TestCase):
    def setUp(self):
        self.qss = QSS_PATH.read_text(encoding='utf-8')

    def test_no_hardcoded_colors(self):
        """QSS 只允许 token 占位，不允许写死颜色（项目硬规则 + WinUI 资源化）。"""
        literals = re.findall(r'#[0-9a-fA-F]{3,8}\b', self.qss)
        self.assertEqual(literals, [])

    def test_font_sizes_stay_on_the_ramp(self):
        sizes = {int(value) for value in
                 re.findall(r'font-size:\s*(\d+)px', self.qss)}
        # 1px = 发丝线分隔条，不属于字号
        self.assertLessEqual(sizes - {1}, {12, 14, 20, 28}, f'字阶外的字号：{sizes}')

    def test_border_radius_values(self):
        radii = {int(value) for value in
                 re.findall(r'border-radius:\s*(\d+)px', self.qss)}
        # 4 / 8 来自 WinUI；2 用于细条，9 / 10 是胶囊控件（高度的一半）
        self.assertLessEqual(radii, {2, 4, 8, 9, 10}, f'规范外的圆角：{radii}')

    def test_app_title_uses_winui_title_size(self):
        block = re.search(r'QLabel#appTitle\s*\{\{(.*?)\}\}', self.qss, re.S)
        self.assertIsNotNone(block)
        self.assertIn(f'font-size: {D.FONT_TITLE}px', block.group(1))

    def test_menu_panel_is_styled(self):
        """菜单必须有底板颜色 + 8px 圆角（OverlayCornerRadius）。

        回归：通用 ``QWidget`` 规则把 QMenu 刷成透明，缺 QMenu 规则时实机托盘
        右键菜单会整块变黑。
        """
        block = re.search(r'\nQMenu\s*\{\{(.*?)\}\}', self.qss, re.S)
        self.assertIsNotNone(block, 'material.qss 缺少 QMenu 规则')
        body = block.group(1)
        self.assertIn('background-color: {popup}', body)
        self.assertIn('border-radius: 8px', body)
        for selector in ('QMenu::item', 'QMenu::item:selected',
                         'QMenu::item:disabled', 'QMenu::separator'):
            self.assertIn(selector, self.qss, f'material.qss 缺少 {selector} 规则')


if __name__ == '__main__':
    unittest.main()
