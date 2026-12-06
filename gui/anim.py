"""动画工具 —— 统一时长与缓动，保证全应用过渡一致、不卡顿。

约定
----
* 时长只取 `DURATION_*` 三档，缓动统一 `OutCubic`（WinUI 动效以 ease-out 为主）。
* 动画对象必须通过 `_run()` 启动：同一个属性上的旧动画会被停掉并 `deleteLater()`，
  避免动画堆积造成的掉帧与内存泄漏；回调里统一 try/except RuntimeError，
  防止 C++ 对象已删除时崩溃。
* 只对「进出场 / 状态切换」做动画，不给高频刷新（进度条除外）加效果。
"""
from PyQt6.QtCore import QPropertyAnimation, QEasingCurve
from PyQt6.QtWidgets import QWidget, QGraphicsOpacityEffect

# ── 时长档位（ms）──
DURATION_FAST = 120     # 悬停 / 小状态切换
DURATION_BASE = 180     # 进出场、折叠展开
DURATION_SLOW = 260     # 大面积（页面切换）

EASE = QEasingCurve.Type.OutCubic


def _run(widget: QWidget, key: str, anim: QPropertyAnimation,
         on_finished=None, on_cancel=None):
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


def fade_in(widget: QWidget, duration: int = DURATION_BASE, on_finished=None):
    """淡入（常用于页面切换 / 内容出现）。结束后移除透明度特效以恢复普通绘制。"""
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity")
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(EASE)

    def _done():
        _clear_effect(widget)
        if on_finished:
            on_finished()

    return _run(widget, 'opacity', anim, _done, on_cancel=lambda: _clear_effect(widget))


def fade_out(widget: QWidget, duration: int = DURATION_FAST, on_finished=None):
    """淡出，结束后由回调决定是否 hide()。"""
    effect = widget.graphicsEffect()
    if not isinstance(effect, QGraphicsOpacityEffect):
        effect = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity")
    anim.setDuration(duration)
    anim.setStartValue(effect.opacity())
    anim.setEndValue(0.0)
    anim.setEasingCurve(EASE)

    def _done():
        _clear_effect(widget)
        if on_finished:
            on_finished()

    return _run(widget, 'opacity', anim, _done, on_cancel=lambda: _clear_effect(widget))


def animate_height(widget: QWidget, start: int, end: int,
                   duration: int = DURATION_BASE, on_finished=None):
    """高度过渡（折叠面板 / 日志抽屉）。调用方负责 show()/hide()。"""
    anim = QPropertyAnimation(widget, b"maximumHeight")
    anim.setDuration(duration)
    anim.setStartValue(start)
    anim.setEndValue(end)
    anim.setEasingCurve(EASE)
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
                        duration: int = DURATION_BASE, on_finished=None):
    """固定宽度过渡（侧边导航折叠 / 展开）。"""
    # 先停掉进行中的过渡：否则「展开→立刻折叠」这类快速切换会被旧动画覆盖
    _cancel(widget, 'maximumWidth')
    _cancel(widget, 'minimumWidth')
    start = widget.width()
    if start == target:
        widget.setFixedWidth(target)
        if on_finished:
            on_finished()
        return None
    widget.setMinimumWidth(0)
    widget.setMaximumWidth(start)

    anim_max = QPropertyAnimation(widget, b"maximumWidth")
    anim_max.setDuration(duration)
    anim_max.setStartValue(start)
    anim_max.setEndValue(target)
    anim_max.setEasingCurve(EASE)

    anim_min = QPropertyAnimation(widget, b"minimumWidth")
    anim_min.setDuration(duration)
    anim_min.setStartValue(start)
    anim_min.setEndValue(target)
    anim_min.setEasingCurve(EASE)

    def _done():
        widget.setFixedWidth(target)
        if on_finished:
            on_finished()

    _run(widget, 'minimumWidth', anim_min)
    return _run(widget, 'maximumWidth', anim_max, _done)
