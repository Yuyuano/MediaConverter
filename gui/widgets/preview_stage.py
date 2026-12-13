"""预览舞台：按视频显示比例摆放 mpv 原生窗口，消除预览框黑边。

为什么需要它
------------
mpv 默认 ``keepaspect=yes``：把视频按自身比例塞进传入的窗口句柄，
剩余区域画黑边。原来的 ``preview_surface`` 是一个被布局撑满的矩形，因此
16:9 预览框里放 2.39:1 素材、竖屏素材时都会出现大片黑边，裁剪坐标也难和
实际画面像素对应。

:class:`PreviewStage` 自己占据预览卡的全部可用区域，但内部只把
``video_widget``（传给 mpv 的 native window）摆成「显示比例」大小并居中；
周围露出的是卡片背景而不是黑边。显示比例由页面按「源尺寸 → 裁剪 → 旋转 →
输出尺寸」计算后通过 :meth:`set_frame_aspect` 传入。

使用::

    surface = QWidget()
    stage = PreviewStage(surface)
    stack.addWidget(stage)
    stage.set_frame_aspect(1920 / 1080)

线程 / 平台注意
---------------
* ``video_widget`` 必须保留 ``WA_NativeWindow``（mpv 需要 HWND），
  它在这里只做子控件几何变化，不创建顶层窗口；
* 比例未知（0）时隐藏视频层，由调用方切换到占位页；
* 只通过 ``set_frame_aspect`` / resize 改几何，不做动画（避免 mpv
  native window 在动画期间频繁重排）。
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QSizePolicy, QWidget

#: 允许的显示比例范围（防止异常宽高比把视频层压成 0 宽 / 0 高）
_MIN_ASPECT = 0.05
_MAX_ASPECT = 20.0


class PreviewStage(QWidget):
    """按显示比例居中摆放视频层；周围用卡片背景托底。"""

    #: 视频层几何变化（页面据此重算预览滤镜的缩放尺寸）
    video_resized = pyqtSignal()

    def __init__(self, video_widget: QWidget, parent=None):
        super().__init__(parent)
        self.setObjectName("previewStage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._aspect = 0.0
        self._video = video_widget
        self._video.setParent(self)
        self._video.hide()
        self._last_geometry = None

    # ── 查询 ──
    def video_widget(self) -> QWidget:
        """返回承载 mpv 的视频层控件（页面用它取 winId / 尺寸）。"""
        return self._video

    def frame_aspect(self) -> float:
        """当前显示比例（宽 / 高）；0 表示未知 / 未加载。"""
        return self._aspect

    # ── 比例 ──
    def set_frame_aspect(self, aspect: float) -> None:
        """设置当前画面的显示宽高比；``<=0`` 表示隐藏视频层。"""
        try:
            value = float(aspect)
        except (TypeError, ValueError):
            value = 0.0
        if value <= 0.0:
            self._aspect = 0.0
            self._video.hide()
            return
        self._aspect = max(_MIN_ASPECT, min(_MAX_ASPECT, value))
        self._layout_video()

    def clear(self) -> None:
        """回到「无画面」状态（隐藏视频层，保留舞台本身）。"""
        self.set_frame_aspect(0.0)

    # ── 几何 ──
    def _layout_video(self) -> None:
        if self._aspect <= 0.0:
            return
        available_w = max(0, self.width())
        available_h = max(0, self.height())
        if available_w <= 0 or available_h <= 0:
            return
        if available_w / available_h > self._aspect:
            # 舞台比视频更宽 → 高度受限
            height = available_h
            width = int(round(height * self._aspect))
        else:
            width = available_w
            height = int(round(width / self._aspect))
        width = max(1, min(width, available_w))
        height = max(1, min(height, available_h))
        left = (available_w - width) // 2
        top = (available_h - height) // 2
        geometry = (left, top, width, height)
        self._video.setGeometry(*geometry)
        if not self._video.isVisible():
            self._video.show()
        if geometry != self._last_geometry:
            self._last_geometry = geometry
            self.video_resized.emit()

    def resizeEvent(self, event):  # noqa: N802 - Qt 接口
        super().resizeEvent(event)
        self._layout_video()

    def showEvent(self, event):  # noqa: N802 - Qt 接口
        super().showEvent(event)
        self._layout_video()
