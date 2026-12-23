"""主窗口内容区的可定制背景绘制层。

``MainWindow`` 把 ``centralWidget`` 设成 :class:`BackgroundHost`：没有启用自定义
背景时走 QSS 的普通 ``{base}`` 底色；启用后在所有子控件后面绘制壁纸、主题
柔化遮罩与可选模糊。卡片 / 侧栏 / 页面背景的半透明切换由 ``ThemeManager`` 的
glass 模式负责（见 ``gui/theme.py``），这里只管图片本身。

性能注意：
* 大图只读一次；改变透明度 / 遮罩不会重新缩放。
* 缩放、居中裁剪和模糊结果按 (窗口尺寸, 填充方式, 模糊半径) 缓存；窗口尺寸
  变化才重算。
"""
from __future__ import annotations

import os

from PyQt6.QtCore import QRect, QRectF, QSize, Qt
from PyQt6.QtGui import (
    QColor, QGuiApplication, QImage, QImageReader, QPainter, QPixmap,
)
from PyQt6.QtWidgets import (
    QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene, QWidget,
)

_DEFAULT_BASE = '#F3F3F3'
#: 壁纸解码上限（同时受「2× 屏幕」约束）：8K 壁纸全尺寸解码约 130MB 常驻，
#: 而背景层最终会被 cover/contain 缩到窗口大小，按显示上限解码无损观感。
_WALLPAPER_MAX = (3840, 2160)


def _max_wallpaper_size() -> tuple:
    """壁纸允许解码到的最大像素尺寸：2× 主屏，且不超过 ``_WALLPAPER_MAX``。"""
    width, height = _WALLPAPER_MAX
    try:
        app = QGuiApplication.instance()
        screen = app.primaryScreen() if app is not None else None
        if screen is not None:
            size = screen.size()
            if size.width() > 0 and size.height() > 0:
                width = min(width, size.width() * 2)
                height = min(height, size.height() * 2)
    except (AttributeError, RuntimeError):
        pass
    return max(1, width), max(1, height)


def _blur_pixmap(pixmap: QPixmap, radius: int) -> QPixmap:
    """用 QGraphicsBlurEffect 离线模糊；半径 0 直接原样返回。"""
    if radius <= 0 or pixmap.isNull():
        return pixmap
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(pixmap)
    effect = QGraphicsBlurEffect()
    effect.setBlurRadius(float(radius))
    # 大尺寸壁纸用 PerformanceHint 降级（结果仍按窗口尺寸缓存 + 滑条防抖，
    # 不再每 tick 重算）；小图保持 QualityHint。
    if pixmap.width() * pixmap.height() > 4_000_000:
        effect.setBlurHints(QGraphicsBlurEffect.BlurHint.PerformanceHint)
    else:
        effect.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(effect)
    scene.addItem(item)
    out = QImage(pixmap.size(), QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    try:
        scene.render(painter, QRectF(out.rect()), QRectF(pixmap.rect()))
    finally:
        painter.end()
    scene.removeItem(item)
    return QPixmap.fromImage(out)


class BackgroundHost(QWidget):
    """承载壁纸的 centralWidget 基类（子控件照旧叠在上面）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._enabled = False
        self._image_path = ''
        self._opacity = 35
        self._blur = 0
        self._dim = 20
        self._fit = 'cover'
        self._source = QPixmap()
        self._source_key = ''
        self._source_stamp = None
        self._error = ''
        self._base = QColor(_DEFAULT_BASE)
        self._cache = QPixmap()
        self._cache_rect = QRect()
        self._cache_key = None

    # ── 配置 ──────────────────────────────────────────
    def set_base_color(self, color: str):
        """主题切换时同步底色（用于遮罩 / contain 留边的背景）。"""
        color = str(color or '').strip()
        if not color:
            return
        value = QColor(color)
        if value.isValid() and value != self._base:
            self._base = value
            self.update()

    @property
    def base_color(self) -> str:
        return self._base.name()

    @property
    def image_path(self) -> str:
        return self._image_path

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def load_error(self) -> str:
        return self._error

    def set_background(self, path: str, *, enabled: bool, opacity: int = 35,
                       blur: int = 0, dim: int = 20, fit: str = 'cover') -> bool:
        """应用背景配置，返回是否成功读到图片（禁用 / 无图也算成功态 false）。

        同路径且文件未变化时不重新解码；只更新透明度 / 遮罩时缓存缩放图不重算。
        """
        path = str(path or '').strip()
        self._image_path = path
        self._enabled = bool(enabled) and bool(path)
        self._opacity = max(0, min(100, int(opacity)))
        self._blur = max(0, min(30, int(blur)))
        self._dim = max(0, min(80, int(dim)))
        self._fit = fit if fit in ('cover', 'contain', 'stretch') else 'cover'
        self._error = ''

        if not self._enabled:
            self._source = QPixmap()
            self._source_key = ''
            self._source_stamp = None
            self._cache = QPixmap()
            self._cache_key = None
            self.update()
            return False

        normalized = os.path.normcase(os.path.abspath(path))
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            stamp = None
        if normalized != self._source_key or stamp != self._source_stamp:
            self._source = self._load_source(path)
            self._source_key = normalized
            self._source_stamp = stamp
            self._cache_key = None
            if self._source.isNull():
                self._cache = QPixmap()
                self.update()
                return False

        # 只有 blur / fit 变化才需要重新做缩放缓存；opacity / dim 只触发重绘。
        self.update()
        return True

    def _load_source(self, path: str) -> QPixmap:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        # 限制解码尺寸：只在图片超过上限时等比缩小，小图保持原始像素
        size = reader.size()
        if size.isValid() and size.width() > 0 and size.height() > 0:
            max_w, max_h = _max_wallpaper_size()
            scale = min(1.0, max_w / float(size.width()),
                        max_h / float(size.height()))
            if scale < 1.0:
                reader.setScaledSize(QSize(
                    max(1, int(round(size.width() * scale))),
                    max(1, int(round(size.height() * scale)))))
        image = reader.read()
        if image.isNull():
            self._error = reader.errorString() or '无法读取图片'
            return QPixmap()
        return QPixmap.fromImage(image)

    # ── 绘制 ──────────────────────────────────────────
    def _make_cache_key(self) -> tuple:
        return (self.width(), self.height(), self._fit, self._blur,
                self._source_key, self._source_stamp)

    def _rebuild_cache(self):
        """按当前尺寸重建缩放 / 裁剪 / 模糊缓存。"""
        target = self.size()
        if self._source.isNull() or target.width() <= 0 or target.height() <= 0:
            self._cache = QPixmap()
            self._cache_rect = QRect()
            self._cache_key = self._make_cache_key()
            return

        w, h = target.width(), target.height()
        radius = self._blur
        margin = radius * 2 if radius > 0 else 0
        if self._fit == 'cover':
            # 先稍微放大再模糊，取中心 w×h，避免模糊的透明边露到窗口边缘。
            scaled = self._source.scaled(
                QSize(w + margin * 2, h + margin * 2),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation)
            blurred = _blur_pixmap(scaled, radius) if radius > 0 else scaled
            result = blurred.copy(
                max(0, (blurred.width() - w) // 2),
                max(0, (blurred.height() - h) // 2), w, h)
            rect = QRect(0, 0, w, h)
        elif self._fit == 'contain':
            box_w = max(1, w - margin * 2)
            box_h = max(1, h - margin * 2)
            scaled = self._source.scaled(
                QSize(box_w, box_h), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            result = _blur_pixmap(scaled, radius) if radius > 0 else scaled
            rect = QRect((w - result.width()) // 2, (h - result.height()) // 2,
                         result.width(), result.height())
        else:  # stretch
            big = self._source.scaled(
                QSize(w + margin * 2, h + margin * 2),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            blurred = _blur_pixmap(big, radius) if radius > 0 else big
            result = blurred.copy(max(0, (blurred.width() - w) // 2),
                                  max(0, (blurred.height() - h) // 2), w, h)
            rect = QRect(0, 0, w, h)

        self._cache = result
        self._cache_rect = rect
        self._cache_key = self._make_cache_key()

    def paintEvent(self, event):          # noqa: N802 (Qt 接口)
        if not self._enabled or self._source.isNull():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), self._base)
            if self._cache_key != self._make_cache_key() or self._cache.isNull():
                self._rebuild_cache()
            if not self._cache.isNull():
                painter.setOpacity(self._opacity / 100.0)
                painter.drawPixmap(self._cache_rect.topLeft(), self._cache)
                painter.setOpacity(1.0)
            if self._dim > 0:
                veil = QColor(self._base)
                veil.setAlphaF(self._dim / 100.0)
                painter.fillRect(self.rect(), veil)
        finally:
            painter.end()
