"""动画工具 —— 按 WinUI 3 / Fluent 动效规范实现（全应用唯一动效来源）。

规范来源（Microsoft Learn，逐项对应到本模块的常量）
-------------------------------------------------
* `Timing and easing`：WinUI 3 的标准时长只有三档
  ``ControlFasterAnimationDuration = 83ms``、``ControlFastAnimationDuration = 167ms``、
  ``ControlNormalAnimationDuration = 250ms``；大面板（Flyout 等）在框架里直接写
  ``333ms`` 字面量。缓动只有两条：
  进场 *Fast Out, Slow In* ``cubic-bezier(0, 0, 0, 1)``、
  退场 *Slow Out, Fast In* ``cubic-bezier(1, 0, 1, 1)``。
* `Motion in Windows` 的用途表：
  既有元素点到点 ``cubic-bezier(0.55, 0.55, 0, 1)``；纯透明度用线性 83ms
  （Bare Minimum）；直接退场 167ms 且**必须**叠加淡出。
* `Page transitions`：默认的页面刷新（``EntranceNavigationTransitionInfo`` /
  ``NavigationThemeTransition``）是「上滑 + 淡入」，实现值为位移 24epx / 400ms、
  淡入 200ms。

约定
----
* 时长与缓动**只能用**本模块的 ``DURATION_*`` / ``EASE_*``，禁止在控件里另写
  ``setDuration(160)``、``QEasingCurve.Type.OutCubic``（与规范不一致）。
* 动画对象必须通过 `_run()` 启动：同一属性上的旧动画会被停掉并 ``deleteLater()``，
  避免动画堆积造成的掉帧与内存泄漏；回调统一 try/except RuntimeError，
  防止 C++ 对象已删除时崩溃。
* 系统关闭「动画效果」时（:func:`motion_enabled` 为假）：不播放动画，直接落到
  终态并同步调用 ``on_finished``——与 WinUI 尊重 ``UISettings.AnimationsEnabled``
  的行为一致。
* 只对「进出场 / 状态切换」做动画，不给高频刷新（进度条除外）加效果。
"""
import logging
import os

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QVariantAnimation
from PyQt6.QtWidgets import QGraphicsOpacityEffect, QWidget

from core import platform_compat as pc

logger = logging.getLogger('MediaConverter')

# ── 时长（WinUI 3 Control*AnimationDuration；333ms 为框架字面量）──
DURATION_FASTER = 83      # ControlFasterAnimationDuration：纯透明度淡入淡出
DURATION_FAST = 167       # ControlFastAnimationDuration：进场 / 直接退场 / 微交互
DURATION_NORMAL = 250     # ControlNormalAnimationDuration：标准过渡、折叠展开
DURATION_SLOW = 333       # 大面板（日志抽屉等）的收尾时长

# ── 页面过渡（NavigationThemeTransition / 页面刷新）──
PAGE_ENTER_DURATION = 400       # 位移动画总时长
PAGE_ENTER_FADE_DURATION = 200  # 淡入时长
PAGE_ENTER_OFFSET = 24          # 起始垂直位移（epx）：从下方滑入

#: 旧代码引用的别名（等价于标准时长 250ms）
DURATION_BASE = DURATION_NORMAL


# ══════════════════════════════════════════════════════════
#  cubic-bezier 缓动（Qt 没有内建贝塞尔控制点，用自定义曲线实现）
# ══════════════════════════════════════════════════════════
def _bezier_component(t: float, p1: float, p2: float) -> float:
    """三次贝塞尔单轴求值（端点固定为 0 / 1）"""
    inv = 1.0 - t
    return 3.0 * inv * inv * t * p1 + 3.0 * inv * t * t * p2 + t * t * t


def cubic_bezier(x1: float, y1: float, x2: float, y2: float):
    """构造 WinUI 风格的 cubic-bezier 缓动函数（入参 t∈[0,1] → 进度）

    按 CSS / WinUI 语义先对 x 轴反解 t，再取 y 轴进度。用**二分法**而不是牛顿
    迭代：``cubic-bezier(0.55, 0.55, 0, 1)`` 这类曲线在个别区间会让牛顿法发散，
    一旦发散就会出现「进度回退」的抖动；二分 24 次精度已到 1e-7，单帧开销可忽略。
    """
    def ease(progress: float) -> float:
        target = 0.0 if progress < 0.0 else (1.0 if progress > 1.0 else float(progress))
        if target <= 0.0:
            return 0.0
        if target >= 1.0:
            return 1.0
        low, high = 0.0, 1.0
        for _ in range(24):
            middle = (low + high) / 2.0
            if _bezier_component(middle, x1, x2) < target:
                low = middle
            else:
                high = middle
        return _bezier_component((low + high) / 2.0, y1, y2)
    return ease


def _curve(x1: float, y1: float, x2: float, y2: float) -> QEasingCurve:
    """把 cubic-bezier 控制点包装成 Qt 缓动曲线"""
    curve = QEasingCurve()
    curve.setCustomType(cubic_bezier(x1, y1, x2, y2))
    return curve


#: 进场：Fast Out, Slow In（cubic-bezier(0, 0, 0, 1)）
EASE_ENTER = _curve(0.0, 0.0, 0.0, 1.0)
#: 退场：Slow Out, Fast In（cubic-bezier(1, 0, 1, 1)）
EASE_EXIT = _curve(1.0, 0.0, 1.0, 1.0)
#: 既有元素点到点移动（cubic-bezier(0.55, 0.55, 0, 1)）
EASE_MOVE = _curve(0.55, 0.55, 0.0, 1.0)
#: 纯透明度：线性（Bare Minimum）
EASE_FADE = QEasingCurve.Type.Linear
#: 旧代码引用的别名：进场缓动
EASE = EASE_ENTER

#: 允许动画的系统总开关（None = 跟随系统设置）
_MOTION_OVERRIDE = None
_REDUCE_ENV = 'MEDIACONVERTER_REDUCE_MOTION'


def motion_enabled() -> bool:
    """当前是否允许播放动画（对应 WinUI 的 ``UISettings.AnimationsEnabled``）

    优先级：代码覆盖 > 环境变量 ``MEDIACONVERTER_REDUCE_MOTION=1`` > 系统设置
    （Windows 读「设置 → 辅助功能 → 动画效果」）。
    """
    if _MOTION_OVERRIDE is not None:
        return bool(_MOTION_OVERRIDE)
    if os.environ.get(_REDUCE_ENV, '').strip().lower() in ('1', 'true', 'yes', 'on'):
        return False
    return pc.animations_enabled()


def set_motion_enabled(enabled) -> None:
    """覆盖动画总开关（``None`` 恢复跟随系统设置）；主要供测试使用。"""
    global _MOTION_OVERRIDE
    _MOTION_OVERRIDE = None if enabled is None else bool(enabled)


def _run(widget: QWidget, key: str, anim, on_finished=None, on_cancel=None):
    """启动动画并保证结束后释放。

    同一属性上已有动画时：停掉旧动画并**立即执行它的 on_cancel**，
    否则 `stop()` 不会触发 `finished`，被中断的淡入会把控件留在半透明状态。
    """
    holder = getattr(widget, '_anim_holder', None)
    if holder is None:
        holder = {}
        setattr(widget, '_anim_holder', holder)
    old = holder.pop(key, None)
    if old is not None:
        old_anim, old_cancel = old
        try:
            old_anim.stop()
            old_anim.deleteLater()
        except RuntimeError:
            pass
        if old_cancel:
            try:
                old_cancel()
            except RuntimeError:
                pass
    holder[key] = (anim, on_cancel)

    def _cleanup():
        try:
            anim.deleteLater()
        except RuntimeError:
            pass
        if holder.get(key) is not None and holder[key][0] is anim:
            holder.pop(key, None)
        if on_finished:
            try:
                on_finished()
            except RuntimeError:
                pass

    anim.finished.connect(_cleanup)
    anim.start()
    return anim


def _clear_effect(widget: QWidget):
    """移除透明度特效并恢复完全不透明（用于中断/收尾）。"""
    try:
        widget.setGraphicsEffect(None)
    except RuntimeError:
        pass


def _finish_immediately(on_finished):
    """不播动画时的收尾：同步回调，保持调用方状态机继续推进。"""
    if on_finished:
        try:
            on_finished()
        except RuntimeError:
            pass


def fade_in(widget: QWidget, duration: int = DURATION_FASTER, on_finished=None):
    """淡入（纯透明度，WinUI「Bare Minimum」= 线性 83ms）。

    常用于内容出现；需要「进场」感（位移 + 淡入）请用 :func:`page_enter`。
    结束后移除透明度特效以恢复普通绘制。
    """
    if not motion_enabled():
        _clear_effect(widget)
        _finish_immediately(on_finished)
        return None
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity")
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(EASE_FADE)

    def _done():
        _clear_effect(widget)
        if on_finished:
            on_finished()

    return _run(widget, 'opacity', anim, _done, on_cancel=lambda: _clear_effect(widget))


def fade_out(widget: QWidget, duration: int = DURATION_FAST, on_finished=None):
    """淡出（退出场景用 167ms 线性；结束后由回调决定是否 hide()）。"""
    if not motion_enabled():
        _clear_effect(widget)
        _finish_immediately(on_finished)
        return None
    effect = widget.graphicsEffect()
    if not isinstance(effect, QGraphicsOpacityEffect):
        effect = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity")
    anim.setDuration(duration)
    anim.setStartValue(effect.opacity())
    anim.setEndValue(0.0)
    anim.setEasingCurve(EASE_FADE)

    def _done():
        _clear_effect(widget)
        if on_finished:
            on_finished()

    return _run(widget, 'opacity', anim, _done, on_cancel=lambda: _clear_effect(widget))


def page_enter(widget: QWidget, on_finished=None):
    """页面刷新过渡（WinUI ``EntranceNavigationTransitionInfo``）。

    上滑 24epx + 淡入：位移 400ms（Fast-Out-Slow-In），淡入 200ms（线性）。
    位移通过布局 ``contentsMargins`` 实现，结束时恢复原始边距——直接改
    widget 几何会被布局在下一帧覆盖。
    """
    layout = widget.layout()
    fade_in(widget, duration=PAGE_ENTER_FADE_DURATION, on_finished=on_finished)
    if layout is None or not motion_enabled():
        return None

    margins = layout.contentsMargins()
    origin = (margins.left(), margins.top(), margins.right(), margins.bottom())

    def _apply(progress: float):
        offset = round(PAGE_ENTER_OFFSET * (1.0 - progress))
        try:
            layout.setContentsMargins(origin[0], origin[1] + offset, origin[2], origin[3])
        except RuntimeError:
            pass

    anim = QVariantAnimation(widget)
    anim.setDuration(PAGE_ENTER_DURATION)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(EASE_ENTER)
    anim.valueChanged.connect(lambda value: _apply(float(value)))
    _apply(0.0)

    def _restore():
        _apply(1.0)

    return _run(widget, 'page_slide', anim, _restore, on_cancel=_restore)


def animate_height(widget: QWidget, start: int, end: int,
                   duration: int = DURATION_NORMAL, on_finished=None):
    """高度过渡（折叠面板 / 日志抽屉），用「点到点」缓动。调用方负责 show()/hide()。"""
    if not motion_enabled():
        try:
            widget.setMaximumHeight(int(end))
        except RuntimeError:
            pass
        _finish_immediately(on_finished)
        return None
    anim = QPropertyAnimation(widget, b"maximumHeight")
    anim.setDuration(duration)
    anim.setStartValue(int(start))
    anim.setEndValue(int(end))
    anim.setEasingCurve(EASE_MOVE)
    return _run(widget, 'maximumHeight', anim, on_finished)


def _cancel(widget: QWidget, key: str):
    """停掉某属性上正在跑的动画（并执行它的 on_cancel）。"""
    holder = getattr(widget, '_anim_holder', None)
    if not holder:
        return
    old = holder.pop(key, None)
    if old is None:
        return
    old_anim, old_cancel = old
    try:
        old_anim.stop()
        old_anim.deleteLater()
    except RuntimeError:
        pass
    if old_cancel:
        try:
            old_cancel()
        except RuntimeError:
            pass


def animate_fixed_width(widget: QWidget, target: int,
                        duration: int = DURATION_NORMAL, on_finished=None):
    """固定宽度过渡（侧边导航折叠 / 展开），用「点到点」缓动。"""
    # 先停掉进行中的过渡：否则「展开→立刻折叠」这类快速切换会被旧动画覆盖
    _cancel(widget, 'maximumWidth')
    _cancel(widget, 'minimumWidth')
    start = widget.width()
    if start == target or not motion_enabled():
        widget.setFixedWidth(target)
        _finish_immediately(on_finished)
        return None
    widget.setMinimumWidth(0)
    widget.setMaximumWidth(start)

    anim_max = QPropertyAnimation(widget, b"maximumWidth")
    anim_max.setDuration(duration)
    anim_max.setStartValue(start)
    anim_max.setEndValue(target)
    anim_max.setEasingCurve(EASE_MOVE)

    anim_min = QPropertyAnimation(widget, b"minimumWidth")
    anim_min.setDuration(duration)
    anim_min.setStartValue(start)
    anim_min.setEndValue(target)
    anim_min.setEasingCurve(EASE_MOVE)

    def _done():
        widget.setFixedWidth(target)
        if on_finished:
            on_finished()

    _run(widget, 'minimumWidth', anim_min)
    return _run(widget, 'maximumWidth', anim_max, _done)
