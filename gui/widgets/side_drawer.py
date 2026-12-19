"""右侧滑出式设置抽屉。

转换页把完整参数表单放进抽屉，主页面只保留摘要与少量常用项；点「调整更多
参数」时抽屉从右侧覆盖页面，点遮罩、按 Esc 或右上角关闭按钮收起。
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QWidget

from gui import design as D


class SideDrawer(QWidget):
    """覆盖在宿主页面上、靠右显示的抽屉容器。

    参数 ``panel`` 是已经构建好的内容控件（这里是 ``Card`` 包装的
    ParamPanel）。抽屉只负责定位、遮罩点击、Esc 与关闭信号，不碰业务状态。
    """

    closed = pyqtSignal()

    def __init__(self, parent, panel: QWidget, *, width: int = 560):
        super().__init__(parent)
        self.setObjectName("sideDrawer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._panel = panel
        self._panel.setParent(self)
        self._panel_width = int(width)
        self._panel.setObjectName("card")
        self._panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.hide()

        shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self.close_drawer)
        self._esc_shortcut = shortcut

    @property
    def panel(self) -> QWidget:
        return self._panel

    def open_drawer(self):
        """铺满宿主并浮起；面板固定贴在右侧（窄宿主时自动收窄）。"""
        host = self.parentWidget()
        if host is None:
            return
        self.setGeometry(host.rect())
        self._layout_panel()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def close_drawer(self):
        if not self.isVisible():
            return
        self.hide()
        self.closed.emit()

    def resizeEvent(self, event):          # noqa: N802 (Qt 接口)
        super().resizeEvent(event)
        self._layout_panel()

    def _layout_panel(self):
        margin = D.SPACE_SM
        width = min(self._panel_width, max(320, self.width() - margin * 2))
        height = max(0, self.height() - margin * 2)
        self._panel.setGeometry(self.width() - width - margin, margin,
                                width, height)

    def mousePressEvent(self, event):      # noqa: N802 (Qt 接口)
        # 面板内部的点击不能关闭抽屉。QWidget 默认 mousePressEvent 会忽略
        # 事件，故需在事件冒泡到这里时按位置判断是否在面板内。
        if not self._panel.geometry().contains(event.position().toPoint()):
            self.close_drawer()
        event.accept()

    def wheelEvent(self, event):           # noqa: N802 (Qt 接口)
        # 遮罩层上的滚轮不应穿透到下面的页面；面板内部由各自控件处理。
        event.accept()
