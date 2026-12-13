"""剪辑时间轴：缩略图轨道 + 时间刻度 + 播放游标 + 入/出点手柄。

用 ``QGraphicsView`` + ``QGraphicsScene``（不用自绘 QWidget：缩放、滚动、
坐标映射都交给 Qt），但**轨道内容用场景坐标直接绘制**而不是逐格建
``QGraphicsPixmapItem``：

* 雪碧图按 ``(图, 列, 行)`` 直接从整张 jpg 上取样绘制，300 格也只有一次
  贴图缓存，缩放时不需要重建图元对象；
* 选中区 / 游标 / 手柄在 ``drawForeground`` 里画，鼠标事件只改模型数字。

缩略图轨道（胶片条）渲染约定
----------------------------
* **等比分格**：每帧宽度 = 轨道高度 × 源宽高比（竖屏/超宽按
  ``TIMELINE_MIN_FRAME_W`` 兜底），不再把每格强制拉成细长条；
* **按缩放抽帧**：格子覆盖的时间跨度随缩放变化，取样时间取格子中心对应的
  雪碧图；放大到超过抽帧间隔时同一帧会重复（与 DaVinci Resolve 的
  Filmstrip 行为一致：帧数取决于缩放级别，不把几百张图硬塞进轨道）；
* **无缝连续**：帧与帧之间不画边框/分隔线，右边缘多画 1px 由下一帧覆盖，
  小数坐标缩放时也不会露出背景缝；
* 刻度线只画在刻度尺内，不穿过缩略图；轨道外框由 ``_paint_foreground`` 画。

颜色全部来自主题 token（``theme_manager.tokens``），无 token 时回退到
Qt 调色板角色，不在控件里写死色值；几何数值来自 :mod:`gui.design`。
"""
import json
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import QFrame, QGraphicsScene, QGraphicsView, QMenu

from core.sprites import SpriteIndex
from gui import design as D
from gui.theme import get_theme

#: 刻度候选步长（秒）
_TICK_STEPS = (0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600)


@dataclass
class TimelineClip:
    """时间轴上的一段素材（GUI 视图模型）

    页面把 ``core.sequence.SequenceClip`` 映射成它；``start`` / ``end`` 是**源内**
    入出点，``duration`` 是源总时长（未知 0）。时间轴总时长 = Σ(``end - start``)。
    """
    source: str = ''
    name: str = ''
    start: float = 0.0
    end: float = 0.0
    duration: float = 0.0
    sprites: Optional[SpriteIndex] = None

    @property
    def span(self) -> float:
        return max(0.0, self.end - self.start)


#: 视频池拖拽 MIME 的后备常量（正常从 gui.widgets.media_pool 取，避免循环 import）
_FALLBACK_CLIP_MIME = 'application/x-mediaconverter-clip'


def _clip_mime() -> str:
    """视频池拖拽 MIME 类型（media_pool 是独立模块，按需 import）"""
    try:
        from gui.widgets.media_pool import CLIP_MIME
    except ImportError:
        return _FALLBACK_CLIP_MIME
    return CLIP_MIME


def _format_tick(seconds: float) -> str:
    """刻度标签：超过 1 小时显示 ``H:MM:SS``，否则 ``MM:SS``"""
    value = max(0.0, float(seconds))
    total = int(round(value))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if value < 10 and abs(value - total) > 1e-6:
        return f"{value:.1f}s"
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


class _TimelineScene(QGraphicsScene):
    """把背景 / 前景绘制委托给视图（便于共享 theme token 与状态）"""

    def __init__(self, view):
        super().__init__(view)
        self._view = view

    def drawBackground(self, painter, rect):       # noqa: N802 (Qt 接口)
        self._view.paint_timeline(painter, rect, foreground=False)

    def drawForeground(self, painter, rect):       # noqa: N802 (Qt 接口)
        self._view.paint_timeline(painter, rect, foreground=True)


class TimelineView(QGraphicsView):
    """时间轴控件（单段胶片条 + 多段序列共用一套坐标系）。

    Signals:
        seek_requested: 用户点击 / 拖动游标，请求播放器定位到该秒（序列时间）
        range_changed: 入点或出点被拖动，携带当前选段的 ``(start, end)``（序列时间）
        clip_selected: 选中的是第几段（-1 = 无）
        clip_trim_changed: 选中段的入/出点被拖动，携带 ``(段序号, 源内入点, 源内出点)``
        clip_dropped: 从视频池拖入视频，携带 ``(源路径, 插入序号)``
        clip_delete_requested: 右键菜单里点了「删除片段」，携带段序号
        scrub_started / scrub_finished: 拖动开始 / 结束（其间可暂停预览刷新）
    """
    seek_requested = pyqtSignal(float)
    range_changed = pyqtSignal(float, float)
    clip_selected = pyqtSignal(int)
    clip_trim_changed = pyqtSignal(int, float, float)
    clip_dropped = pyqtSignal(str, int)
    clip_delete_requested = pyqtSignal(int)
    scrub_started = pyqtSignal()
    scrub_finished = pyqtSignal()
    zoom_changed = pyqtSignal(float)      # 每秒像素数变化（右下缩放条同步用）

    def __init__(self, parent=None):
        super().__init__(parent)
        self._duration = 0.0
        self._px_per_sec = 40.0
        self._start = 0.0
        self._end = 0.0
        self._playhead = 0.0
        self._sprites: Optional[SpriteIndex] = None
        self._keyframes: List[float] = []
        self._clips: List[TimelineClip] = []
        self._selected = -1
        self._pixmap_cache = {}
        self._drag_mode = ''
        self._scrubbing = False
        self.setScene(_TimelineScene(self))
        self.setObjectName("timelineView")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setMinimumHeight(D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H
                              + D.TIMELINE_MARGIN + D.SPACE_SM)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        # 方向键快捷键绑定在本控件上（WidgetWithChildrenShortcut），点击时取焦点
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip('滚轮缩放；拖动入/出点手柄；Shift 吸附关键帧；从视频池拖入素材')
        self._refresh_scene_rect()

    # ── 主题 ────────────────────────────────────────────
    def _token(self, key: str, role: QPalette.ColorRole) -> QColor:
        """主题 token 优先；没有 ThemeManager（单测）时回退调色板角色"""
        tm = get_theme()
        value = ''
        if tm is not None:
            value = tm.tokens.get(key, '') or ''
        if value:
            color = QColor(value)
            if color.isValid():
                return color
        return self.palette().color(role)

    def refresh_theme(self):
        """主题切换后重绘（颜色在绘制时实时取 token，无需缓存）"""
        self.viewport().update()

    # ── 模型 ────────────────────────────────────────────
    @property
    def duration(self) -> float:
        """序列总时长；没有序列时退回单段时长（兼容旧调用）"""
        if self._clips:
            return sum(clip.span for clip in self._clips)
        return self._duration

    @property
    def px_per_sec(self) -> float:
        return self._px_per_sec

    @property
    def selection(self) -> Tuple[float, float]:
        """当前选段的入/出点（序列时间）；无选中段时退回旧语义"""
        if self._clips and 0 <= self._selected < len(self._clips):
            clip = self._clips[self._selected]
            start = self._clip_global_start(self._selected)
            return (start + clip.start, start + clip.end)
        return (self._start, self._end)

    @property
    def playhead(self) -> float:
        return self._playhead

    # ── 多段序列 ────────────────────────────────────────
    @property
    def clips(self) -> List[TimelineClip]:
        return list(self._clips)

    @property
    def selected_index(self) -> int:
        return self._selected

    @property
    def selected_clip(self) -> Optional[TimelineClip]:
        if 0 <= self._selected < len(self._clips):
            return self._clips[self._selected]
        return None

    def _clip_global_start(self, index: int) -> float:
        total = 0.0
        for position, clip in enumerate(self._clips):
            if position == index:
                break
            total += clip.span
        return total

    def set_sequence(self, clips, selected: int = 0):
        """载入多段序列（空列表 = 清空轨道）

        Args:
            clips: :class:`TimelineClip` 列表（页面从 core 序列映射）
            selected: 载入后选中的段序号（-1 表示不选中）
        """
        self._clips = list(clips or [])
        if self._clips:
            self._selected = min(max(0, int(selected)),
                                 len(self._clips) - 1)
        else:
            self._selected = -1
        self._pixmap_cache.clear()
        total = self.duration
        self._start = 0.0
        self._end = total
        self._playhead = min(self._playhead, total)
        self._fit_zoom()
        self._refresh_scene_rect()
        self.viewport().update()
        self.zoom_changed.emit(self._px_per_sec)

    def set_clip_sprites(self, index: int, sprites: Optional[SpriteIndex]):
        """更新某段的雪碧图（页面异步生成完成后回填，避免重建整个控件）"""
        if 0 <= index < len(self._clips):
            self._clips[index].sprites = sprites
            if sprites is not None:
                self._pixmap_cache.pop('__cleared__', None)
            self.viewport().update()

    def update_clip(self, index: int, start: float, end: float):
        """回填某段的入/出点（不触发 ``clip_trim_changed``，避免信号回环）"""
        if not (0 <= index < len(self._clips)):
            return
        clip = self._clips[index]
        clip.start = max(0.0, min(float(start), float(end) - 0.01))
        clip.end = max(clip.start + 0.01, float(end))
        if clip.duration > 0:
            clip.end = min(clip.end, clip.duration)
        self._refresh_scene_rect()
        self.viewport().update()

    def set_selected_clip(self, index: int):
        """程序选中某段（不触发 ``clip_selected``）"""
        if not self._clips:
            self._selected = -1
        else:
            self._selected = min(max(0, int(index)), len(self._clips) - 1)
        self.viewport().update()

    def clear_sequence(self):
        self.set_sequence([])

    def set_duration(self, duration: float):
        self._clips = []
        self._selected = -1
        self._duration = max(0.0, float(duration or 0.0))
        self._start = 0.0
        self._end = self._duration
        self._playhead = 0.0
        self._sprites = None
        self._keyframes = []
        self._pixmap_cache.clear()
        self._fit_zoom()
        self._refresh_scene_rect()
        self.viewport().update()
        self.zoom_changed.emit(self._px_per_sec)

    def set_sprites(self, index: Optional[SpriteIndex]):
        self._sprites = index
        self._pixmap_cache.clear()
        self.viewport().update()

    def set_keyframes(self, keyframes):
        self._keyframes = sorted(float(value) for value in (keyframes or []))
        self.viewport().update()

    @property
    def keyframes(self) -> List[float]:
        return list(self._keyframes)

    def set_range(self, start: float, end: float):
        """设置选区（不触发 ``range_changed``，供程序回填）

        序列模式下把全局时间换算成当前选段的源内入/出点。
        """
        if self._clips and self._selected >= 0:
            clip = self._clips[self._selected]
            offset = self._clip_global_start(self._selected)
            local_start = max(0.0, float(start) - offset)
            local_end = max(local_start + 0.01, float(end) - offset)
            self.update_clip(self._selected, local_start, local_end)
            return
        self._start, self._end = self._clamp_range(start, end)
        self.viewport().update()

    def set_playhead(self, seconds: float):
        self._playhead = self._clamp_time(seconds)
        self._ensure_visible(self._playhead)
        self.viewport().update()

    def set_px_per_sec(self, value: float, anchor_time: Optional[float] = None,
                       anchor_viewport_x: Optional[float] = None):
        """设置缩放；给出锚点时尽量保持该时间停在原视口位置"""
        new_value = min(D.TIMELINE_MAX_PX_PER_SEC,
                        max(D.TIMELINE_MIN_PX_PER_SEC, float(value)))
        if abs(new_value - self._px_per_sec) < 1e-9:
            return
        if anchor_time is None:
            anchor_time = self._playhead
        if anchor_viewport_x is None:
            anchor_viewport_x = self.viewport().width() / 2.0
        self._px_per_sec = new_value
        self._refresh_scene_rect()
        self.horizontalScrollBar().setValue(
            int(anchor_time * self._px_per_sec - anchor_viewport_x))
        self.viewport().update()
        self.zoom_changed.emit(self._px_per_sec)

    def fit_to_width(self):
        """把整段视频缩放到恰好铺满可视宽度（右下「适应」按钮）"""
        available = max(80.0, self.viewport().width() - D.TIMELINE_MARGIN * 2)
        if self.duration <= 0:
            return
        self.set_px_per_sec(available / self.duration,
                            anchor_time=0.0, anchor_viewport_x=D.TIMELINE_MARGIN)

    def zoom_in(self):
        self.set_px_per_sec(self._px_per_sec * D.TIMELINE_ZOOM_STEP)

    def zoom_out(self):
        self.set_px_per_sec(self._px_per_sec / D.TIMELINE_ZOOM_STEP)

    # ── 坐标换算 ────────────────────────────────────────
    def time_to_x(self, seconds: float) -> float:
        return D.TIMELINE_MARGIN + self._clamp_time(seconds) * self._px_per_sec

    def x_to_time(self, x: float) -> float:
        if self._px_per_sec <= 0:
            return 0.0
        return self._clamp_time((float(x) - D.TIMELINE_MARGIN) / self._px_per_sec)

    def _content_width(self) -> float:
        return D.TIMELINE_MARGIN * 2 + self.duration * self._px_per_sec

    def _scene_height(self) -> float:
        return D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H

    def _refresh_scene_rect(self):
        width = max(self._content_width(), 1.0)
        self.setSceneRect(QRectF(0.0, 0.0, width, self._scene_height()))

    def _fit_zoom(self):
        """初始缩放：让整段视频正好铺满视口（太短/太长都被 clamp 到合法区间）"""
        available = max(80.0, self.viewport().width() - D.TIMELINE_MARGIN * 2)
        if self.duration > 0:
            self._px_per_sec = min(D.TIMELINE_MAX_PX_PER_SEC,
                                   max(D.TIMELINE_MIN_PX_PER_SEC,
                                       available / self.duration))
        self._refresh_scene_rect()

    def _ensure_visible(self, seconds: float):
        x = self.time_to_x(seconds)
        bar = self.horizontalScrollBar()
        left = bar.value()
        right = left + self.viewport().width()
        if x < left + 8:
            bar.setValue(int(max(0, x - self.viewport().width() * 0.25)))
        elif x > right - 8:
            bar.setValue(int(max(0, x - self.viewport().width() * 0.75)))

    # ── 钳制 / 吸附 ─────────────────────────────────────
    def _clamp_time(self, seconds: float) -> float:
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(value, self.duration))

    def _clamp_range(self, start: float, end: float) -> Tuple[float, float]:
        first = self._clamp_time(start)
        second = self._clamp_time(end)
        if second < first:
            first, second = second, first
        return (first, second)

    def snap_time(self, seconds: float, tolerance_px: float = 8.0) -> float:
        """把时间吸附到最近关键帧（阈值按像素换算）；无关键帧时原样返回"""
        value = self._clamp_time(seconds)
        if not self._keyframes or self._px_per_sec <= 0:
            return value
        tolerance = tolerance_px / self._px_per_sec
        nearest = min(self._keyframes, key=lambda item: abs(item - value))
        return nearest if abs(nearest - value) <= tolerance else value

    def next_keyframe(self, seconds: float, direction: int = 1) -> Optional[float]:
        """播放头前后最近的关键帧；没有则返回 ``None``"""
        value = self._clamp_time(seconds)
        if direction >= 0:
            for frame in self._keyframes:
                if frame > value + 1e-6:
                    return frame
            return None
        for frame in reversed(self._keyframes):
            if frame < value - 1e-6:
                return frame
        return None

    # ── 绘制 ────────────────────────────────────────────
    def paint_timeline(self, painter: QPainter, rect: QRectF,
                       foreground: bool):
        if not foreground:
            self._paint_background(painter, rect)
        else:
            self._paint_foreground(painter, rect)

    def _paint_background(self, painter: QPainter, rect: QRectF):
        painter.fillRect(rect, self._token('card', QPalette.ColorRole.Window))
        ruler_rect = QRectF(rect.left(), 0.0, rect.width(), D.TIMELINE_RULER_H)
        painter.fillRect(ruler_rect, self._token(
            'card_secondary', QPalette.ColorRole.AlternateBase))
        track_top = D.TIMELINE_RULER_H
        track_rect = QRectF(rect.left(), track_top, rect.width(),
                            D.TIMELINE_TRACK_H)
        painter.fillRect(track_rect, self._token('control', QPalette.ColorRole.Base))
        if self.duration <= 0:
            if not self._clips:
                self._paint_empty_hint(painter, rect, track_top)
            return
        self._paint_ticks(painter, rect, track_top)
        if self._clips:
            self._paint_sequence(painter, rect, track_top)
        else:
            self._paint_sprites(painter, rect, track_top)

    def _paint_empty_hint(self, painter: QPainter, rect: QRectF,
                          track_top: float):
        """空轨道提示：引导用户从视频池拖入素材"""
        painter.setPen(QPen(self._token(
            'text_tertiary', QPalette.ColorRole.PlaceholderText), 1))
        font = QFont(self.font())
        font.setPixelSize(D.FONT_CAPTION)
        painter.setFont(font)
        painter.drawText(
            QRectF(rect.left(), track_top, rect.width(), D.TIMELINE_TRACK_H),
            int(Qt.AlignmentFlag.AlignCenter),
            '从左侧视频池把视频拖到这里，可拖入多段')

    def _paint_ticks(self, painter: QPainter, rect: QRectF, track_top: float):
        """只画刻度尺：竖线不穿过缩略图，避免和胶片条叠加成「每帧都有边框」"""
        text_color = self._token('text_secondary', QPalette.ColorRole.Text)
        line_color = self._token('divider', QPalette.ColorRole.Mid)
        font = QFont(self.font())
        font.setPixelSize(D.FONT_CAPTION)
        painter.setFont(font)
        step = self._tick_step()
        first = max(0.0, (rect.left() - D.TIMELINE_MARGIN) / self._px_per_sec)
        index = int(first // step) * step
        while index <= self.duration + 1e-9:
            x = self.time_to_x(index)
            if x > rect.right():
                break
            painter.setPen(QPen(line_color, 1))
            painter.drawLine(QPointF(x, D.TIMELINE_RULER_H - 6),
                             QPointF(x, track_top - 1))
            painter.setPen(QPen(text_color, 1))
            painter.drawText(
                QRectF(x + 4, 2, 80, D.TIMELINE_RULER_H - 6),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                _format_tick(index))
            index += step

    def _tick_step(self) -> float:
        """按当前缩放选一个刻度步长，保证标签间距不小于 ``TIMELINE_MIN_TICK_PX``"""
        for step in _TICK_STEPS:
            if step * self._px_per_sec >= D.TIMELINE_MIN_TICK_PX:
                return step
        return _TICK_STEPS[-1]

    def _paint_sprites(self, painter: QPainter, rect: QRectF, track_top: float):
        index = self._sprites
        if index is None or not index.files:
            painter.setPen(QPen(self._token(
                'text_tertiary', QPalette.ColorRole.PlaceholderText), 1))
            font = QFont(self.font())
            font.setPixelSize(D.FONT_CAPTION)
            painter.setFont(font)
            painter.drawText(
                QRectF(rect.left(), track_top, rect.width(), D.TIMELINE_TRACK_H),
                int(Qt.AlignmentFlag.AlignCenter), '缩略图生成中…')
            return
        slots = self._filmstrip_slots(rect)
        if not slots:
            return
        frame = self.frame_width()
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.setPen(Qt.PenStyle.NoPen)
            for slot, x, width in slots:
                # 取样点取格子中心对应的时间：缩放变化时自动抽帧，格子数不随
                # 雪碧图总量暴涨（避免把 300 张缩略图硬塞成几百个细条）。
                center = (slot + 0.5) * frame / self._px_per_sec
                tile = index.tile_for_time(center)
                if tile is None:
                    continue
                sheet, col, row = tile
                if sheet >= len(index.files):
                    continue
                pixmap = self._sheet_pixmap(index.files[sheet])
                if pixmap.isNull():
                    continue
                painter.drawPixmap(
                    QRectF(x, track_top, width, D.TIMELINE_TRACK_H),
                    pixmap, QRectF(*index.tile_rect(sheet, col, row)))
        finally:
            painter.restore()

    # ── 胶片条几何 ──────────────────────────────────────
    def frame_width(self) -> int:
        """缩略图轨道每一帧的显示宽度（px）

        按「轨道高度 × 源宽高比」计算，保证单帧不被拉成细长条；竖屏 / 超宽
        比例用 :data:`gui.design.TIMELINE_MIN_FRAME_W` 兜底。雪碧图尚未生成
        时按 16:9 估算（占位文本不受影响）。
        """
        index = self._sprites
        aspect = 16.0 / 9.0
        if index is not None and index.thumb_w > 0 and index.thumb_h > 0:
            aspect = float(index.thumb_w) / float(index.thumb_h)
        natural = int(round(D.TIMELINE_TRACK_H * aspect))
        return max(D.TIMELINE_MIN_FRAME_W, natural)

    def _filmstrip_slots(self, rect: QRectF) -> List[Tuple[int, float, float]]:
        """可见范围内的胶片格 ``[(格子序号, 左边界 x, 绘制宽度)]``

        相邻格严格首尾相接（右边缘多画 1px 交给下一格覆盖，小数缩放时不会
        露背景缝），最后一格被视频时长截断。绘制与单测共用这一份几何。
        """
        if self._duration <= 0 or self._px_per_sec <= 0:
            return []
        frame = self.frame_width()
        stripe_end = self.time_to_x(self._duration)
        left = max(rect.left(), D.TIMELINE_MARGIN)
        right = min(rect.right(), stripe_end)
        if right <= left:
            return []
        first = max(0, int((left - D.TIMELINE_MARGIN) // frame))
        last = max(first, int((right - D.TIMELINE_MARGIN) // frame))
        slots = []
        for slot in range(first, last + 1):
            x = float(D.TIMELINE_MARGIN + slot * frame)
            width = float(frame + 1)
            if x + width > stripe_end:
                width = max(1.0, stripe_end - x)
            slots.append((slot, x, width))
        return slots

    def _sheet_pixmap(self, path: str) -> QPixmap:
        pixmap = self._pixmap_cache.get(path)
        if pixmap is None:
            pixmap = QPixmap(path)
            self._pixmap_cache[path] = pixmap
        return pixmap

    # ── 多段序列绘制 ────────────────────────────────────
    def _clip_frame_width(self, clip: TimelineClip) -> int:
        """某一段的胶片格宽度（按该段素材宽高比；无雪碧图按 16:9）"""
        index = clip.sprites
        aspect = 16.0 / 9.0
        if index is not None and index.thumb_w > 0 and index.thumb_h > 0:
            aspect = float(index.thumb_w) / float(index.thumb_h)
        return max(D.TIMELINE_MIN_FRAME_W,
                   int(round(D.TIMELINE_TRACK_H * aspect)))

    def _paint_sequence(self, painter: QPainter, rect: QRectF,
                        track_top: float):
        """逐段绘制缩略图胶片条 + 段间分隔（不是每帧边框）"""
        separator = self._token('card', QPalette.ColorRole.Window)
        for position, clip in enumerate(self._clips):
            start = self._clip_global_start(position)
            x0 = self.time_to_x(start)
            x1 = self.time_to_x(start + clip.span)
            if x1 < rect.left() or x0 > rect.right():
                continue
            visible_x0 = max(x0, rect.left())
            visible_x1 = min(x1, rect.right())
            if visible_x1 <= visible_x0:
                continue
            self._paint_clip_frames(painter, clip, x0, x1,
                                    visible_x0, visible_x1, track_top)
            # 段边界 2px 分隔线：让相邻素材块可辨认，避免整条轨道糊成一片
            if x0 >= rect.left() - 2:
                painter.fillRect(
                    QRectF(x0 - 1.0, track_top, 2.0, D.TIMELINE_TRACK_H),
                    separator)

    def _paint_clip_frames(self, painter: QPainter, clip: TimelineClip,
                           x0: float, x1: float, visible_x0: float,
                           visible_x1: float, track_top: float):
        index = clip.sprites
        if index is None or not index.files:
            painter.fillRect(
                QRectF(visible_x0, track_top, visible_x1 - visible_x0,
                       D.TIMELINE_TRACK_H),
                self._token('card_secondary', QPalette.ColorRole.AlternateBase))
            return
        frame = self._clip_frame_width(clip)
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.setPen(Qt.PenStyle.NoPen)
            slot = max(0, int((visible_x0 - x0) // frame))
            x = x0 + slot * frame
            while x < visible_x1 - 0.5:
                end = min(x + frame + 1.0, x1)
                if end > x:
                    local_center = ((x - x0) + (end - x) / 2.0) / self._px_per_sec
                    source_time = clip.start + min(max(0.0, local_center),
                                                   clip.span)
                    tile = index.tile_for_time(source_time)
                    if tile is not None:
                        sheet, col, row = tile
                        if sheet < len(index.files):
                            pixmap = self._sheet_pixmap(index.files[sheet])
                            if not pixmap.isNull():
                                painter.drawPixmap(
                                    QRectF(x, track_top, end - x,
                                           D.TIMELINE_TRACK_H),
                                    pixmap,
                                    QRectF(*index.tile_rect(sheet, col, row)))
                x += frame
        finally:
            painter.restore()

    def _clip_at(self, scene_x: float) -> int:
        """场景 x 落在第几段（按真实段区间判断，与时间轴绘制一致）

        段与段的边界归**后一段**（与 :meth:`core.sequence.Sequence.locate`
        相同）；序列左侧之外返回第 0 段、右侧之外返回最后一段。不能按段中点
        判断——那会让第一段后半段被误判成第二段（点击 seek 时就会错误切源）。
        """
        if not self._clips:
            return -1
        time = self.x_to_time(scene_x)
        total = 0.0
        last = len(self._clips) - 1
        for position, clip in enumerate(self._clips):
            if time < total + clip.span or position == last:
                return position
            total += clip.span
        return last

    def _insert_index(self, scene_x: float) -> int:
        """拖放插入序号：按段中点判断插入到哪一段之前"""
        if not self._clips:
            return 0
        time = self.x_to_time(scene_x)
        total = 0.0
        for position, clip in enumerate(self._clips):
            if time < total + clip.span / 2.0:
                return position
            total += clip.span
        return len(self._clips)

    def _paint_foreground(self, painter: QPainter, rect: QRectF):
        if self.duration <= 0:
            return
        track_top = D.TIMELINE_RULER_H
        track_rect = QRectF(0.0, track_top, self._content_width(),
                            D.TIMELINE_TRACK_H)
        accent = self._token('accent_fill', QPalette.ColorRole.Highlight)
        if self._clips:
            self._paint_sequence_overlay(painter, accent, track_top)
        else:
            self._paint_selection_range(painter, accent, track_top,
                                        self._start, self._end)
            self._paint_trim_handles(painter, accent, track_top,
                                     self.time_to_x(self._start),
                                     self.time_to_x(self._end))
        # 播放游标
        x = self.time_to_x(self._playhead)
        painter.setPen(QPen(accent, D.TIMELINE_PLAYHEAD_W))
        painter.drawLine(QPointF(x, 2.0),
                         QPointF(x, track_top + D.TIMELINE_TRACK_H))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(QPointF(x, 5.0), 4.0, 4.0)
        # 左右边界（只描边，不能带当前画刷——否则会把整个轨道填成强调色）
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self._token('stroke', QPalette.ColorRole.Mid), 1))
        painter.drawRect(track_rect)

    def _paint_selection_range(self, painter: QPainter, accent: QColor,
                               track_top: float, start: float, end: float):
        """选区高亮（单段模式 / 序列模式下选段的入出点范围都用它）"""
        start_x = self.time_to_x(start)
        end_x = self.time_to_x(end)
        selection = QColor(accent)
        selection.setAlpha(56)
        painter.fillRect(QRectF(start_x, track_top,
                                max(0.0, end_x - start_x),
                                D.TIMELINE_TRACK_H), selection)

    def _paint_trim_handles(self, painter: QPainter, accent: QColor,
                            track_top: float, start_x: float, end_x: float):
        """入/出点手柄（左右两个竖条 + 三根抓握线）"""
        for x in (start_x, end_x):
            handle = QRectF(x - D.TIMELINE_HANDLE_W / 2.0, track_top - 4,
                            D.TIMELINE_HANDLE_W, D.TIMELINE_TRACK_H + 8)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(handle, D.RADIUS_CONTROL, D.RADIUS_CONTROL)
            painter.setPen(QPen(self._token('text_on_accent',
                                            QPalette.ColorRole.BrightText), 1))
            for offset in (-2, 0, 2):
                painter.drawLine(QPointF(x + offset, track_top + 8),
                                 QPointF(x + offset,
                                         track_top + D.TIMELINE_TRACK_H - 8))

    def _paint_sequence_overlay(self, painter: QPainter, accent: QColor,
                                track_top: float):
        """多段序列前景：选中段描边、入出点高亮、段名、裁剪手柄"""
        mask = QColor(self._token('card', QPalette.ColorRole.Window))
        mask.setAlpha(150)
        font = QFont(self.font())
        font.setPixelSize(D.FONT_CAPTION)
        for position, clip in enumerate(self._clips):
            start = self._clip_global_start(position)
            x0 = self.time_to_x(start)
            x1 = self.time_to_x(start + clip.span)
            selected = position == self._selected
            if selected:
                trim_start = start + clip.start
                trim_end = start + clip.end
                trim_x0 = self.time_to_x(trim_start)
                trim_x1 = self.time_to_x(trim_end)
                # 裁掉的片头/片尾压暗，保留区间保持原亮度并叠加选区色
                if clip.start > 1e-6:
                    painter.fillRect(QRectF(x0, track_top,
                                            max(0.0, trim_x0 - x0),
                                            D.TIMELINE_TRACK_H), mask)
                if clip.end < clip.duration - 1e-6:
                    painter.fillRect(QRectF(trim_x1, track_top,
                                            max(0.0, x1 - trim_x1),
                                            D.TIMELINE_TRACK_H), mask)
                self._paint_selection_range(painter, accent, track_top,
                                            trim_start, trim_end)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(accent, 2))
                painter.drawRect(QRectF(x0 + 1, track_top + 1,
                                        max(0.0, x1 - x0 - 2),
                                        D.TIMELINE_TRACK_H - 2))
            # 段名（窄段不画，避免遮挡缩略图）
            if x1 - x0 >= 64:
                painter.setFont(font)
                width = min(x1 - x0 - 8, 140)
                text = clip.name or f'片段 {position + 1}'
                metrics = painter.fontMetrics()
                text = metrics.elidedText(text, Qt.TextElideMode.ElideRight,
                                          int(width - 8))
                chip = QRectF(x0 + 4, track_top + 4,
                              min(width, metrics.horizontalAdvance(text) + 10),
                              18)
                background = QColor(self._token(
                    'card', QPalette.ColorRole.Window))
                background.setAlpha(190)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(background)
                painter.drawRoundedRect(chip, D.RADIUS_CONTROL,
                                        D.RADIUS_CONTROL)
                painter.setPen(QPen(self._token(
                    'text_secondary', QPalette.ColorRole.Text), 1))
                painter.drawText(chip.adjusted(4, 0, -4, 0),
                                 int(Qt.AlignmentFlag.AlignLeft
                                     | Qt.AlignmentFlag.AlignVCenter), text)
        selected_clip = self.selected_clip
        if selected_clip is not None:
            start = self._clip_global_start(self._selected)
            self._paint_trim_handles(
                painter, accent, track_top,
                self.time_to_x(start + selected_clip.start),
                self.time_to_x(start + selected_clip.end))

    # ── 交互 ────────────────────────────────────────────
    def _hit_test(self, scene_x: float) -> str:
        if self.duration <= 0:
            return ''
        if self._clips:
            clip = self.selected_clip
            if clip is None:
                return 'playhead'
            offset = self._clip_global_start(self._selected)
            start_x = self.time_to_x(offset + clip.start)
            end_x = self.time_to_x(offset + clip.end)
        else:
            start_x = self.time_to_x(self._start)
            end_x = self.time_to_x(self._end)
        if abs(scene_x - start_x) <= D.TIMELINE_HIT_SLOP + D.TIMELINE_HANDLE_W / 2:
            return 'start'
        if abs(scene_x - end_x) <= D.TIMELINE_HIT_SLOP + D.TIMELINE_HANDLE_W / 2:
            return 'end'
        return 'playhead'

    # ── 右键菜单 ────────────────────────────────────────
    def build_clip_menu(self, index: int) -> QMenu:
        """某一段素材的右键菜单（当前只有「删除片段」）"""
        menu = QMenu(self)
        if 0 <= index < len(self._clips):
            name = self._clips[index].name or f'片段 {index + 1}'
            menu.setToolTipsVisible(True)
            delete_action = menu.addAction('删除片段')
            delete_action.setToolTip(f'从时间轴移除 {name}（Delete）')
            delete_action.triggered.connect(
                lambda _checked=False, position=index:
                self.clip_delete_requested.emit(position))
        return menu

    def contextMenuEvent(self, event):             # noqa: N802 (Qt 接口)
        """右键素材块：先选中它，再弹出删除菜单（空轨道交给默认处理）"""
        if not self._clips or self.duration <= 0:
            super().contextMenuEvent(event)
            return
        position = self.mapToScene(event.pos())
        index = self._clip_at(position.x())
        if index < 0:
            super().contextMenuEvent(event)
            return
        if index != self._selected:
            self.set_selected_clip(index)
            self.clip_selected.emit(index)
            self.viewport().update()
        self.build_clip_menu(index).exec(event.globalPos())
        event.accept()

    def mousePressEvent(self, event):              # noqa: N802 (Qt 接口)
        if event.button() != Qt.MouseButton.LeftButton or self.duration <= 0:
            super().mousePressEvent(event)
            return
        position = self.mapToScene(event.position().toPoint())
        mode = self._hit_test(position.x())
        if not mode:
            super().mousePressEvent(event)
            return
        if mode == 'playhead' and self._clips:
            index = self._clip_at(position.x())
            if index >= 0 and index != self._selected:
                # 选中交给 seek_requested 的接收方（页面）处理：页面需要把
                # 「切段 + 定位」合并成一次 loadfile(start=...)，否则 mpv 异步
                # 加载期间单独发的 seek 会被丢掉，点击其它段会停在片段开头。
                self._selected = index
                self.viewport().update()
        self._drag_mode = mode
        self._scrubbing = True
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.scrub_started.emit()
        self._apply_drag(position.x(), snap=event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        event.accept()

    def mouseMoveEvent(self, event):               # noqa: N802 (Qt 接口)
        if not self._drag_mode:
            position = self.mapToScene(event.position().toPoint())
            self.viewport().setCursor(
                Qt.CursorShape.SplitHCursor
                if self._hit_test(position.x()) in ('start', 'end')
                else Qt.CursorShape.PointingHandCursor)
            super().mouseMoveEvent(event)
            return
        position = self.mapToScene(event.position().toPoint())
        self._apply_drag(position.x(),
                         snap=event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        event.accept()

    def mouseReleaseEvent(self, event):            # noqa: N802 (Qt 接口)
        if not self._drag_mode:
            super().mouseReleaseEvent(event)
            return
        self._drag_mode = ''
        self._scrubbing = False
        self.scrub_finished.emit()
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        event.accept()

    def wheelEvent(self, event):                   # noqa: N802 (Qt 接口)
        if self.duration <= 0:
            super().wheelEvent(event)
            return
        position = self.mapToScene(event.position().toPoint())
        anchor_time = self.x_to_time(position.x())
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = D.TIMELINE_ZOOM_STEP if delta > 0 else 1.0 / D.TIMELINE_ZOOM_STEP
        self.set_px_per_sec(self._px_per_sec * factor,
                            anchor_time=anchor_time,
                            anchor_viewport_x=event.position().x())
        event.accept()

    def _apply_drag(self, scene_x: float, snap: bool = False):
        """按拖动位置更新游标或选区（``start``/``end``/``playhead`` 三态）"""
        time = self.x_to_time(scene_x)
        if snap:
            time = self.snap_time(time)
        if self._clips and self._selected >= 0:
            self._apply_sequence_drag(time)
        elif self._drag_mode == 'start':
            new_start = min(time, self._end - 0.01)
            self._start, self._end = self._clamp_range(new_start, self._end)
            self._playhead = self._start
            self.range_changed.emit(self._start, self._end)
        elif self._drag_mode == 'end':
            new_end = max(time, self._start + 0.01)
            self._start, self._end = self._clamp_range(self._start, new_end)
            self._playhead = self._end
            self.range_changed.emit(self._start, self._end)
        else:
            self._playhead = time
            self.seek_requested.emit(self._playhead)
        self.viewport().update()

    def _apply_sequence_drag(self, time: float):
        """序列模式：拖动选中段的入/出点手柄（源内时间）或移动播放游标"""
        clip = self.selected_clip
        if clip is None:
            return
        offset = self._clip_global_start(self._selected)
        if self._drag_mode == 'start':
            local = max(0.0, min(time - offset, clip.end - 0.01))
            clip.start = local
            self._playhead = offset + local
            self.clip_trim_changed.emit(self._selected, clip.start, clip.end)
            self.range_changed.emit(offset + clip.start, offset + clip.end)
        elif self._drag_mode == 'end':
            upper = clip.duration if clip.duration > 0 else clip.end
            local = min(max(time - offset, clip.start + 0.01), upper)
            clip.end = local
            self._playhead = offset + local
            self.clip_trim_changed.emit(self._selected, clip.start, clip.end)
            self.range_changed.emit(offset + clip.start, offset + clip.end)
        else:
            self._playhead = min(max(0.0, time), self.duration)
            self.seek_requested.emit(self._playhead)
        self._refresh_scene_rect()

    # ── 从视频池拖入 ────────────────────────────────────
    @staticmethod
    def _clip_payload(mime):
        """解析视频池拖拽数据；不是本应用的 MIME 返回 ``None``"""
        if mime is None or not mime.hasFormat(_clip_mime()):
            return None
        try:
            raw = bytes(mime.data(_clip_mime())).decode('utf-8')
        except (TypeError, UnicodeDecodeError, ValueError):
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        if not str(payload.get('source') or '').strip():
            return None
        return payload

    def dragEnterEvent(self, event):                # noqa: N802 (Qt 接口)
        if self._clip_payload(event.mimeData()) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):                 # noqa: N802 (Qt 接口)
        if self._clip_payload(event.mimeData()) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):                     # noqa: N802 (Qt 接口)
        payload = self._clip_payload(event.mimeData())
        if payload is None:
            event.ignore()
            return
        position = self.mapToScene(event.position().toPoint())
        self.clip_dropped.emit(str(payload['source']),
                               self._insert_index(position.x()))
        event.acceptProposedAction()

    def resizeEvent(self, event):                  # noqa: N802 (Qt 接口)
        super().resizeEvent(event)
        if self.duration > 0 and not self._scrubbing:
            # 窗口宽度变化后仍保证整段可见（用户手动缩放过的保留，不强制重置）
            self._ensure_visible(self._playhead)
