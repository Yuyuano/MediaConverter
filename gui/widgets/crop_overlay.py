"""剪辑页交互式框选裁剪覆盖层（README「待定计划」落地）。

进入框选模式时页面用「源画面定格帧」替换 mpv 预览：滤镜链顺序是
crop → rotate，裁剪坐标保存在**源像素**坐标系，因此在源画面上框选才是
正确坐标空间（旋转 ≠ 0 时覆盖层显示未旋转源帧，提示文案会说明）。

能力（与 README 规格一一对应）：
* 空白处拖拽新建框、框内拖动整体移动、8 个手柄缩放；
* 框外暗化（``preview_bg`` token 半透明 veil，明暗主题都压暗）；
* 「锁定比例」复选框：缩放 / 新建时保持启用瞬间的宽高比；
* 顶栏实时显示 X/Y/W/H；回车应用 / Esc 取消（按钮同义）；
* 与数值框双向同步由页面负责：本控件只发 ``crop_changed`` / 提供
  :meth:`CropOverlay.set_crop`（程序化回填不发信号，避免回环）。

颜色全部来自主题 token，几何常量来自 :mod:`gui.design`；零 mpv 依赖，
缺运行库的降级环境也能框选（帧由 FFmpeg 截取）。
"""
from typing import Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from gui import design as D
from gui.theme import get_theme
from gui.widgets.responsive import ElidedLabel, ResponsiveRow

#: 8 个手柄 id（角 + 边中点）
_HANDLES = ('nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w')
_HINT = ('在画面上拖拽框选 / 拖边框缩放 · 回车应用 · Esc 取消'
         '（框选基于源画面坐标，裁剪先于旋转）')


def _token_color(widget: QWidget, key: str, role) -> QColor:
    """主题 token 优先；无 ThemeManager（单测）时回退调色板角色"""
    tm = get_theme()
    value = ''
    if tm is not None:
        value = tm.tokens.get(key, '') or ''
    if value:
        color = QColor(value)
        if color.isValid():
            return color
    return widget.palette().color(role)


class _CropCanvas(QWidget):
    """定格帧画布：框选 / 移动 / 8 手柄缩放的全部鼠标逻辑"""

    crop_changed = pyqtSignal(int, int, int, int)
    applied = pyqtSignal()
    cancelled = pyqtSignal()
    #: 一次拖拽 / 缩放结束（松手）后发出：控制条宽度变化只在此时重排，
    #: 避免拖拽中途重排改变画布高度、让 `_geom()` 比例换算漂移（P2 GUI #21）
    interaction_finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap: Optional[QPixmap] = None
        self._crop: Tuple[int, int, int, int] = (0, 0, 0, 0)
        self._hint = '正在截取当前画面…'
        self._mode = ''          # '' / 'new' / 'move' / 'resize'
        self._handle = ''
        self._anchor = QPointF()
        self._grab = QPointF()
        self._lock = False
        self._lock_ratio = 0.0
        # 覆盖层的提示栏现在按宽度自适应，画布只需保留一个能操作的最小高度；
        # 否则小窗下 QVBoxLayout 会按旧的最小高度把画布顶出容器并被裁掉。
        self.setMinimumHeight(120)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ── 模型 ────────────────────────────────────────────
    @property
    def crop(self) -> Tuple[int, int, int, int]:
        return self._crop

    def set_frame(self, pixmap: Optional[QPixmap],
                  crop: Optional[Tuple[int, int, int, int]]):
        self._pixmap = pixmap if pixmap is not None and not pixmap.isNull() \
            else None
        if self._pixmap is None:
            self._crop = (0, 0, 0, 0)
        elif crop is None:
            self._crop = (0, 0, self._pixmap.width(), self._pixmap.height())
        else:
            self.set_crop(crop)
        self.update()

    def set_crop(self, crop: Optional[Tuple[int, int, int, int]]):
        """程序化回填（不发消息）；None = 全幅"""
        if self._pixmap is None:
            return
        iw, ih = self._pixmap.width(), self._pixmap.height()
        if crop is None:
            self._crop = (0, 0, iw, ih)
        else:
            x, y, w, h = (int(round(v)) for v in crop)
            x = max(0, min(x, iw - 2))
            y = max(0, min(y, ih - 2))
            w = max(2, min(w, iw - x))
            h = max(2, min(h, ih - y))
            self._crop = (x, y, w, h)
        self.update()

    def set_busy(self, text: str):
        self._hint = text
        self.update()

    def set_aspect_lock(self, locked: bool):
        self._lock = bool(locked)
        if self._lock:
            _, _, w, h = self._crop
            if w > 1 and h > 1:
                self._lock_ratio = w / h
            elif self._pixmap is not None and self._pixmap.height() > 0:
                self._lock_ratio = self._pixmap.width() / self._pixmap.height()
            else:
                self._lock_ratio = 16.0 / 9.0

    # ── 坐标换算 ────────────────────────────────────────
    def _geom(self):
        """(scale, ox, oy)：源像素 → 控件像素的等比适配变换"""
        if self._pixmap is None:
            return None
        rect = QRectF(self.rect()).adjusted(
            D.SPACE_SM, D.SPACE_SM, -D.SPACE_SM, -D.SPACE_SM)
        iw, ih = self._pixmap.width(), self._pixmap.height()
        if rect.width() <= 4 or rect.height() <= 4 or iw <= 0 or ih <= 0:
            return None
        scale = min(rect.width() / iw, rect.height() / ih)
        ox = rect.left() + (rect.width() - iw * scale) / 2.0
        oy = rect.top() + (rect.height() - ih * scale) / 2.0
        return scale, ox, oy

    def _w2i(self, pos: QPointF) -> QPointF:
        geom = self._geom()
        if geom is None:
            return QPointF()
        scale, ox, oy = geom
        return QPointF((pos.x() - ox) / scale, (pos.y() - oy) / scale)

    def _i2w(self, x: float, y: float) -> QPointF:
        geom = self._geom()
        if geom is None:
            return QPointF()
        scale, ox, oy = geom
        return QPointF(ox + x * scale, oy + y * scale)

    def _crop_wrect(self) -> QRectF:
        x, y, w, h = self._crop
        top_left = self._i2w(x, y)
        return QRectF(top_left, self._i2w(x + w, y + h))

    def _handle_points(self):
        r = self._crop_wrect()
        cx, cy = r.center().x(), r.center().y()
        return {
            'nw': r.topLeft(), 'n': QPointF(cx, r.top()),
            'ne': r.topRight(), 'e': QPointF(r.right(), cy),
            'se': r.bottomRight(), 's': QPointF(cx, r.bottom()),
            'sw': r.bottomLeft(), 'w': QPointF(r.left(), cy),
        }

    def _hit(self, pos: QPointF) -> str:
        slop = D.CROP_HIT_SLOP + D.CROP_HANDLE_SIZE / 2.0
        for name, point in self._handle_points().items():
            if abs(pos.x() - point.x()) <= slop and abs(pos.y() - point.y()) <= slop:
                return name
        x, y, w, h = self._crop
        full = (self._pixmap is not None
                and w >= self._pixmap.width() and h >= self._pixmap.height())
        if self._crop_wrect().contains(pos) and not full:
            return 'move'
        return 'new'

    # ── 绘制 ────────────────────────────────────────────
    def paintEvent(self, event):              # noqa: N802 (Qt 接口)
        painter = QPainter(self)
        painter.fillRect(self.rect(), _token_color(
            self, 'preview_bg', QPalette.ColorRole.Window))
        geom = self._geom()
        if geom is None:
            painter.setPen(QPen(_token_color(
                self, 'text_tertiary', QPalette.ColorRole.PlaceholderText), 1))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter),
                             self._hint)
            painter.end()
            return
        scale, ox, oy = geom
        iw, ih = self._pixmap.width(), self._pixmap.height()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(QRectF(ox, oy, iw * scale, ih * scale),
                           self._pixmap, QRectF(0, 0, iw, ih))
        # 框外暗化：外矩形 + 内矩形奇偶填充
        veil = QColor(_token_color(self, 'preview_bg', QPalette.ColorRole.Window))
        veil.setAlpha(150)
        path = QPainterPath()
        path.addRect(QRectF(ox, oy, iw * scale, ih * scale))
        path.addRect(self._crop_wrect())
        painter.fillPath(path, veil)
        accent = _token_color(self, 'accent_fill', QPalette.ColorRole.Highlight)
        painter.setPen(QPen(accent, 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self._crop_wrect())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        half = D.CROP_HANDLE_SIZE / 2.0
        for point in self._handle_points().values():
            painter.drawRect(QRectF(point.x() - half, point.y() - half,
                                    D.CROP_HANDLE_SIZE, D.CROP_HANDLE_SIZE))
        painter.end()

    # ── 交互 ────────────────────────────────────────────
    def mousePressEvent(self, event):         # noqa: N802 (Qt 接口)
        if event.button() != Qt.MouseButton.LeftButton or self._geom() is None:
            super().mousePressEvent(event)
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        hit = self._hit(event.position())
        ip = self._w2i(event.position())
        if hit in _HANDLES:
            self._mode, self._handle = 'resize', hit
        elif hit == 'move':
            self._mode = 'move'
            self._grab = QPointF(ip.x() - self._crop[0], ip.y() - self._crop[1])
        else:
            self._mode = 'new'
            self._anchor = ip
        event.accept()

    def mouseMoveEvent(self, event):          # noqa: N802 (Qt 接口)
        if self._geom() is None:
            super().mouseMoveEvent(event)
            return
        if not self._mode:
            hit = self._hit(event.position())
            cursors = {
                'nw': Qt.CursorShape.SizeFDiagCursor,
                'se': Qt.CursorShape.SizeFDiagCursor,
                'ne': Qt.CursorShape.SizeBDiagCursor,
                'sw': Qt.CursorShape.SizeBDiagCursor,
                'e': Qt.CursorShape.SizeHorCursor,
                'w': Qt.CursorShape.SizeHorCursor,
                'n': Qt.CursorShape.SizeVerCursor,
                's': Qt.CursorShape.SizeVerCursor,
                'move': Qt.CursorShape.SizeAllCursor,
            }
            self.setCursor(cursors.get(hit, Qt.CursorShape.CrossCursor))
            super().mouseMoveEvent(event)
            return
        ip = self._w2i(event.position())
        iw, ih = self._pixmap.width(), self._pixmap.height()
        x, y, w, h = self._crop
        if self._mode == 'move':
            nx = max(0.0, min(ip.x() - self._grab.x(), iw - w))
            ny = max(0.0, min(ip.y() - self._grab.y(), ih - h))
            new = (int(round(nx)), int(round(ny)), w, h)
        elif self._mode == 'new':
            dx, dy = ip.x() - self._anchor.x(), ip.y() - self._anchor.y()
            nw, nh = abs(dx), abs(dy)
            if self._lock and self._lock_ratio > 0:
                nh = nw / self._lock_ratio
            nx = self._anchor.x() if dx >= 0 else self._anchor.x() - nw
            ny = self._anchor.y() if dy >= 0 else self._anchor.y() - nh
            new = self._clamped(nx, ny, nw, nh, iw, ih)
        else:
            left, top, right, bottom = float(x), float(y), x + w, y + h
            if 'w' in self._handle:
                left = ip.x()
            if 'e' in self._handle:
                right = ip.x()
            if 'n' in self._handle:
                top = ip.y()
            if 's' in self._handle:
                bottom = ip.y()
            nw, nh = right - left, bottom - top
            if self._lock and self._lock_ratio > 0:
                if self._handle in ('e', 'w'):
                    nh = nw / self._lock_ratio
                    cy = (top + bottom) / 2.0
                    top, bottom = cy - nh / 2.0, cy + nh / 2.0
                elif self._handle in ('n', 's'):
                    nw = nh * self._lock_ratio
                    cx = (left + right) / 2.0
                    left, right = cx - nw / 2.0, cx + nw / 2.0
                else:
                    nh = nw / self._lock_ratio
                    if 'n' in self._handle:
                        top = bottom - nh
                    else:
                        bottom = top + nh
            new = self._clamped(left, top, right - left, bottom - top, iw, ih)
        if new != self._crop:
            self._crop = new
            self.crop_changed.emit(*new)
            self.update()
        event.accept()

    @staticmethod
    def _clamped(x, y, w, h, iw, ih) -> Tuple[int, int, int, int]:
        x = max(0.0, min(x, iw - 2))
        y = max(0.0, min(y, ih - 2))
        w = max(2.0, min(w, iw - x))
        h = max(2.0, min(h, ih - y))
        return (int(round(x)), int(round(y)), int(round(w)), int(round(h)))

    def mouseReleaseEvent(self, event):       # noqa: N802 (Qt 接口)
        if not self._mode:
            super().mouseReleaseEvent(event)
            return
        self._mode = ''
        self._handle = ''
        self.unsetCursor()
        self.interaction_finished.emit()
        event.accept()

    def keyPressEvent(self, event):           # noqa: N802 (Qt 接口)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.applied.emit()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class CropOverlay(QWidget):
    """框选裁剪覆盖层：顶栏（提示 / 锁定比例 / 实时数值 / 应用 / 取消）+ 画布"""

    crop_changed = pyqtSignal(int, int, int, int)
    applied = pyqtSignal()
    cancelled = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("cropOverlay")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(D.SPACE_SM)
        # 提示语独占一行并在窄宽度下省略（完整文字仍在 tooltip）：
        # 旧布局把 5 行折行的提示与按钮放在同一行，小窗时会把画布挤出卡片。
        self.hint = ElidedLabel(_HINT)
        self.hint.setObjectName("dialogHint")
        layout.addWidget(self.hint)

        self.check_lock = QCheckBox("锁定比例")
        self.check_lock.setToolTip("缩放 / 新建框时保持启用瞬间的宽高比")
        self.label_value = QLabel("X 0 · Y 0 · W 0 · H 0")
        self.label_value.setObjectName("etaLabel")
        self.btn_apply = QPushButton("应用")
        self.btn_apply.setObjectName("primaryBtn")
        D.apply_control_height(self.btn_apply, D.H_BUTTON)
        self.btn_apply.setToolTip("应用裁剪框（回车）")
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_cancel, D.H_BUTTON)
        self.btn_cancel.setToolTip("放弃本次框选（Esc）")

        buttons = QWidget()
        buttons_layout = QHBoxLayout(buttons)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.setSpacing(D.SPACE_SM)
        buttons_layout.addWidget(self.btn_apply)
        buttons_layout.addWidget(self.btn_cancel)
        self.controls = ResponsiveRow(
            [self.check_lock, self.label_value, buttons],
            stretches=[0, 1, 0], spacing=D.SPACE_SM)
        layout.addWidget(self.controls)
        self.canvas = _CropCanvas()
        layout.addWidget(self.canvas, 1)
        self.canvas.crop_changed.connect(self._on_canvas_crop)
        self.canvas.applied.connect(self.applied)
        self.canvas.cancelled.connect(self.cancelled)
        # 只在松手 / 程序化回填时重排控制条；拖拽中的每次 mouseMove 不触发
        # 换行判断（旧实现每次移动都调私有 `_maybe_relayout()`）。
        self.canvas.interaction_finished.connect(self._relayout_controls)
        self.btn_apply.clicked.connect(self.applied)
        self.btn_cancel.clicked.connect(self.cancelled)
        self.check_lock.toggled.connect(self.canvas.set_aspect_lock)

    def _relayout_controls(self):
        """数值位数变化会改变期望宽度：让控制条重新判断是否换行。"""
        self.controls.relayout()

    def _on_canvas_crop(self, x: int, y: int, w: int, h: int):
        self.label_value.setText(f"X {x} · Y {y} · W {w} · H {h}")
        self.crop_changed.emit(x, y, w, h)

    def set_frame(self, pixmap: Optional[QPixmap],
                  crop: Optional[Tuple[int, int, int, int]]):
        self.canvas.set_frame(pixmap, crop)
        self._on_canvas_crop(*self.canvas.crop)
        self._relayout_controls()

    def set_busy(self, text: str):
        self.canvas.set_frame(None, None)
        self.canvas.set_busy(text)

    def set_crop(self, crop: Optional[Tuple[int, int, int, int]]):
        """数值框 → 覆盖层（程序化，不发消息）"""
        self.canvas.set_crop(crop)
        self.label_value.setText(
            f"X {self.canvas.crop[0]} · Y {self.canvas.crop[1]} · "
            f"W {self.canvas.crop[2]} · H {self.canvas.crop[3]}")
        self._relayout_controls()

    def crop(self) -> Tuple[int, int, int, int]:
        return self.canvas.crop

    def showEvent(self, event):               # noqa: N802 (Qt 接口)
        super().showEvent(event)
        self.canvas.setFocus(Qt.FocusReason.OtherFocusReason)
