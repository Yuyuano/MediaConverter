"""``gui/anim.py`` 动效规范测试（offscreen）。

锁定 WinUI 3 / Fluent 动效的数值契约：时长档位、缓动曲线、页面刷新过渡参数、
「系统关闭动画」时的降级行为。数值来源见 ``gui/anim.py`` 模块 docstring。

注意：动效总开关默认跟随系统。**Windows Server（CI runner）默认关闭「动画效果」**，
所以行为类用例一律先 ``set_motion_enabled(True)`` 把状态钉死，只有专门验证
系统开关语义的用例才去 patch ``pc.animations_enabled``。

Qt 动画在测试里用 ``setCurrentTime()`` 手动驱动，不依赖真实事件循环。
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import QEasingCurve  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QGraphicsOpacityEffect, QVBoxLayout, QWidget,
)

from core import platform_compat as pc  # noqa: E402
from gui import anim  # noqa: E402


class _GuiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # 与宿主系统解耦：CI 的 Windows Server 默认不播放动画
        anim.set_motion_enabled(True)

    def tearDown(self):
        anim.set_motion_enabled(None)


class TestMotionTokens(_GuiTestBase):
    """时长 / 缓动 / 页面参数必须与 WinUI 3 规范一致。"""

    def test_durations_match_winui(self):
        # ControlFasterAnimationDuration / ControlFastAnimationDuration /
        # ControlNormalAnimationDuration + 框架里 333ms 的字面量
        self.assertEqual(anim.DURATION_FASTER, 83)
        self.assertEqual(anim.DURATION_FAST, 167)
        self.assertEqual(anim.DURATION_NORMAL, 250)
        self.assertEqual(anim.DURATION_SLOW, 333)
        self.assertEqual(anim.DURATION_BASE, anim.DURATION_NORMAL)   # 旧别名

    def test_page_refresh_parameters(self):
        # NavigationThemeTransition / EntranceNavigationTransitionInfo：
        # 位移 24epx / 400ms，淡入 200ms
        self.assertEqual(anim.PAGE_ENTER_OFFSET, 24)
        self.assertEqual(anim.PAGE_ENTER_DURATION, 400)
        self.assertEqual(anim.PAGE_ENTER_FADE_DURATION, 200)

    def test_easing_endpoints_and_direction(self):
        for curve in (anim.EASE_ENTER, anim.EASE_EXIT, anim.EASE_MOVE):
            self.assertAlmostEqual(curve.valueForProgress(0.0), 0.0, places=6)
            self.assertAlmostEqual(curve.valueForProgress(1.0), 1.0, places=6)
        # Fast Out, Slow In：前段明显快于线性
        self.assertGreater(anim.EASE_ENTER.valueForProgress(0.25), 0.15)
        self.assertGreater(anim.EASE_ENTER.valueForProgress(0.5), 0.5)
        # Slow Out, Fast In：前段明显慢于线性
        self.assertLess(anim.EASE_EXIT.valueForProgress(0.25), 0.15)
        self.assertLess(anim.EASE_EXIT.valueForProgress(0.5), 0.5)

    def test_easing_is_monotonic(self):
        for curve in (anim.EASE_ENTER, anim.EASE_EXIT, anim.EASE_MOVE):
            previous = 0.0
            for step in range(1, 21):
                value = curve.valueForProgress(step / 20)
                self.assertGreaterEqual(value + 1e-9, previous)
                previous = value

    def test_cubic_bezier_out_of_range_is_clamped(self):
        ease = anim.cubic_bezier(0.0, 0.0, 0.0, 1.0)
        self.assertAlmostEqual(ease(-1.0), 0.0, places=6)
        self.assertAlmostEqual(ease(2.0), 1.0, places=6)

    def test_fade_curve_is_linear(self):
        self.assertEqual(anim.EASE_FADE, QEasingCurve.Type.Linear)


class TestMotionEnabledGate(_GuiTestBase):
    """系统关闭「动画效果」时不播动画，直接落终态（WinUI 行为）。"""

    def test_follows_platform_setting(self):
        """跟随系统开关：平台允许 → 播放，平台禁止 → 不播放。"""
        clean_env = {'MEDIACONVERTER_REDUCE_MOTION': ''}
        with patch.object(pc, 'animations_enabled', return_value=True), \
                patch.dict(os.environ, clean_env):
            anim.set_motion_enabled(None)
            self.assertTrue(anim.motion_enabled())
        with patch.object(pc, 'animations_enabled', return_value=False), \
                patch.dict(os.environ, clean_env):
            anim.set_motion_enabled(None)
            self.assertFalse(anim.motion_enabled())

    def test_env_variable_disables_motion(self):
        with patch.object(pc, 'animations_enabled', return_value=True), \
                patch.dict(os.environ, {'MEDIACONVERTER_REDUCE_MOTION': '1'}):
            anim.set_motion_enabled(None)
            self.assertFalse(anim.motion_enabled())
        with patch.object(pc, 'animations_enabled', return_value=True), \
                patch.dict(os.environ, {'MEDIACONVERTER_REDUCE_MOTION': ''}):
            anim.set_motion_enabled(None)
            self.assertTrue(anim.motion_enabled())

    def test_override_wins(self):
        with patch.object(pc, 'animations_enabled', return_value=True), \
                patch.dict(os.environ, {'MEDIACONVERTER_REDUCE_MOTION': ''}):
            anim.set_motion_enabled(False)
            self.assertFalse(anim.motion_enabled())
            anim.set_motion_enabled(True)
            self.assertTrue(anim.motion_enabled())
            anim.set_motion_enabled(None)
            self.assertTrue(anim.motion_enabled())


class TestAnimations(_GuiTestBase):
    def _widget(self):
        widget = QWidget()
        self.addCleanup(widget.deleteLater)
        return widget

    def test_fade_in_uses_linear_83ms(self):
        widget = self._widget()
        anim.fade_in(widget)
        animation = widget._anim_holder['opacity'][0]
        self.assertEqual(animation.duration(), anim.DURATION_FASTER)
        self.assertEqual(animation.easingCurve().type(), QEasingCurve.Type.Linear)
        self.assertIsInstance(widget.graphicsEffect(), QGraphicsOpacityEffect)

    def test_fade_in_disabled_jumps_to_opaque(self):
        anim.set_motion_enabled(False)
        widget = self._widget()
        finished = []
        self.assertIsNone(anim.fade_in(widget, on_finished=lambda: finished.append(True)))
        self.assertEqual(finished, [True])
        self.assertIsNone(widget.graphicsEffect())

    def test_animate_height_uses_point_to_point_curve(self):
        widget = self._widget()
        anim.animate_height(widget, 0, 120)
        animation = widget._anim_holder['maximumHeight'][0]
        self.assertEqual(animation.duration(), anim.DURATION_NORMAL)
        self.assertEqual(animation.easingCurve().type(), QEasingCurve.Type.Custom)
        self.assertAlmostEqual(
            animation.easingCurve().valueForProgress(0.5),
            anim.EASE_MOVE.valueForProgress(0.5), places=6)

    def test_animate_height_disabled_applies_end_value(self):
        anim.set_motion_enabled(False)
        widget = self._widget()
        finished = []
        anim.animate_height(widget, 0, 140, on_finished=lambda: finished.append(True))
        self.assertEqual(widget.maximumHeight(), 140)
        self.assertEqual(finished, [True])

    def test_animate_fixed_width_disabled_is_immediate(self):
        anim.set_motion_enabled(False)
        widget = self._widget()
        widget.resize(208, 100)
        anim.animate_fixed_width(widget, 64)
        self.assertEqual(widget.width(), 64)
        self.assertEqual(widget.minimumWidth(), 64)


class TestPageTransition(_GuiTestBase):
    """页面刷新过渡：24epx 上滑 + 200ms 淡入，400ms 收尾，结束恢复原边距。"""

    def _page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 16, 20, 16)
        self.addCleanup(page.deleteLater)
        return page, layout

    def test_page_enter_starts_below_and_restores_margins(self):
        page, layout = self._page()
        anim.page_enter(page)
        # 淡入：200ms 线性
        fade = page._anim_holder['opacity'][0]
        self.assertEqual(fade.duration(), anim.PAGE_ENTER_FADE_DURATION)
        # 位移：400ms，起点在下方 24px
        slide = page._anim_holder['page_slide'][0]
        self.assertEqual(slide.duration(), anim.PAGE_ENTER_DURATION)
        self.assertEqual(layout.contentsMargins().top(), 16 + anim.PAGE_ENTER_OFFSET)

        slide.setCurrentTime(anim.PAGE_ENTER_DURATION // 2)
        self.assertLess(layout.contentsMargins().top(), 16 + anim.PAGE_ENTER_OFFSET)
        self.assertGreater(layout.contentsMargins().top(), 16)

        slide.setCurrentTime(anim.PAGE_ENTER_DURATION)
        self.assertEqual(layout.contentsMargins().top(), 16)
        self.assertEqual(layout.contentsMargins().left(), 20)

    def test_page_enter_disabled_keeps_layout_still(self):
        anim.set_motion_enabled(False)
        page, layout = self._page()
        self.assertIsNone(anim.page_enter(page))
        self.assertEqual(layout.contentsMargins().top(), 16)
        self.assertFalse(hasattr(page, '_anim_holder') and 'page_slide' in page._anim_holder)


if __name__ == '__main__':
    unittest.main()
