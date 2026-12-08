"""表单通用件：与具体业务参数无关的可复用控件与构造工具。

职责
----
本模块只收纳「谁都能用」的表单零件，不含任何转换参数语义：

* :class:`CollapsibleSection` —— 通用可折叠容器：标题按钮 + 带高度动画的
  内容区。任何需要「分组折叠」的界面（参数面板、设置页等）都可直接复用，
  它不感知也不引用任何业务控件。
* 私有构造工具 ``_make_btn_grid`` / ``_preset_btn`` / ``_hint`` /
  ``_field_label`` / ``_as_text`` / ``_first_line`` —— 用来批量生成统一风格的
  按钮栅格与预设按钮、提示文字、字段标签，以及把任意值收敛成字符串。
  这些函数保持下划线命名，调用方按原样使用，不做改名。

用法
----
::

    from gui.widgets.form_helpers import CollapsibleSection

    section = CollapsibleSection("基础参数", expanded=True)
    section.content_layout.addWidget(widget)

兼容性：``gui.widgets.param_panel`` 会 re-export 这里的全部名字，因此
``from gui.widgets.param_panel import CollapsibleSection`` 之类的既有写法继续有效。
"""
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QPushButton, QGridLayout, QSizePolicy,
)
from PyQt6.QtCore import Qt, QPropertyAnimation
from PyQt6.QtGui import QIcon

from gui import anim as motion
from gui import design as D
from gui.theme import get_theme


def _as_text(value) -> str:
    """只接受 str，其余（None / MagicMock 等）一律视为空串。"""
    return value if isinstance(value, str) else ''


def _first_line(text: str) -> str:
    """取多行文本里第一个非空行的去空白内容；全空时返回空串。"""
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ''


def _make_btn_grid(buttons: list, columns: int = 3) -> QGridLayout:
    """把 ``[(键, 按钮)]`` 列表按 ``columns`` 列铺成栅格（通用预设按钮排布）。"""
    grid = QGridLayout()
    grid.setSpacing(D.SPACE_SM)
    for i, (_label, btn) in enumerate(buttons):
        row, col = divmod(i, columns)
        grid.addWidget(btn, row, col)
    return grid


def _preset_btn(text: str, tooltip: str = "") -> QPushButton:
    """创建统一风格的「预设」按钮：可选中、固定高度、胶囊样式、撑满可用宽度。"""
    btn = QPushButton(text)
    btn.setCheckable(True)
    D.apply_control_height(btn, D.H_CHIP)
    btn.setMinimumWidth(48)
    btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    btn.setObjectName("presetBtn")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def _hint(text: str) -> QLabel:
    """创建自动换行的灰色提示文字标签（``dialogHint`` 样式）。"""
    lbl = QLabel(text)
    lbl.setObjectName("dialogHint")
    lbl.setWordWrap(True)
    return lbl


def _field_label(text: str) -> QLabel:
    """创建字段名标签（``fieldLabel`` 样式），用于控件左侧 / 上方的中文说明。"""
    lbl = QLabel(text)
    lbl.setObjectName("fieldLabel")
    return lbl


class CollapsibleSection(QWidget):
    """通用可折叠分区：标题按钮 + 内容区（带高度动画）。

    用法：``section = CollapsibleSection("基础参数", expanded=True)``，
    之后往 ``section.content_layout`` 里加控件，用 ``set_expanded(True/False)``
    以编程方式展开或收起，``refresh_icons()`` 在主题切换后刷新箭头图标。
    单个实例只管理自己的展开状态与动画，不持有任何业务数据。
    """

    def __init__(self, title: str, expanded: bool = True):
        super().__init__()
        self._title = title
        self._expanded = expanded
        self._animating = False
        self._current_anim = None
        self._pending = None
        self._init_ui(title)

    def _init_ui(self, title: str):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.toggle_btn = QPushButton(title)
        self.toggle_btn.setObjectName("sectionToggle")
        D.apply_control_height(self.toggle_btn, D.H_NAV_ITEM)
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(lambda: self._toggle())
        layout.addWidget(self.toggle_btn)

        self.content = QWidget()
        self._content_layout = QVBoxLayout(self.content)
        self._content_layout.setContentsMargins(0, D.SPACE_SM, 0, D.SPACE_SM)
        self._content_layout.setSpacing(D.SECTION_SPACING)

        self._target_height = 0
        # 先挂进布局（获得父控件）再 show/hide：无父控件的 QWidget 是顶层窗口，
        # 提前 show() 会闪出一个独立小窗口（启动时多个展开分区会连续闪窗）。
        layout.addWidget(self.content)
        if self._expanded:
            self.content.show()
        else:
            self.content.hide()
        self._update_arrow()

    @property
    def content_layout(self) -> QVBoxLayout:
        return self._content_layout

    def _icon(self) -> QIcon:
        tm = get_theme()
        if tm is None:
            return QIcon()
        name = 'chevron-down' if self._expanded else 'chevron-right'
        path = tm.icon_path(name, 'muted')
        return QIcon(path) if path else QIcon()

    def _update_arrow(self):
        self.toggle_btn.setIcon(self._icon())

    def refresh_icons(self):
        self._update_arrow()

    def _toggle(self, target=None):
        desired = (not self._expanded) if target is None else bool(target)
        if desired == self._expanded and not self._animating:
            return
        if self._animating:
            # 动画进行中再次触发：记下目标状态，等本轮结束再接着做，
            # 而不是把这次操作直接丢掉（否则快速连点会「卡住」不响应）
            self._pending = desired
            return
        self._pending = None
        self._animating = True
        if self._current_anim:
            try:
                self._current_anim.stop()
                self._current_anim.deleteLater()
            except RuntimeError:
                pass
            self._current_anim = None
        if not motion.motion_enabled():
            # 系统关闭动画（WinUI 行为一致）：直接切到终态，不留半透明/半高状态
            self.content.setMaximumHeight(16777215 if desired else 0)
            self.content.setVisible(desired)
            self._animating = False
            self._expanded = desired
            self._update_arrow()
            self._flush_pending()
            return
        animation = QPropertyAnimation(self.content, b"maximumHeight")
        # WinUI：折叠展开属于「既有元素点到点」，250ms + cubic-bezier(0.55,0.55,0,1)
        animation.setDuration(motion.DURATION_NORMAL)
        animation.setEasingCurve(motion.EASE_MOVE)

        if self._expanded:
            self._target_height = self.content.height()
            animation.setStartValue(self._target_height)
            animation.setEndValue(0)
            animation.finished.connect(self._on_collapse_end)
        else:
            self.content.show()
            self.content.setMaximumHeight(0)
            self.content.adjustSize()
            full = self.content.sizeHint().height()
            animation.setStartValue(0)
            animation.setEndValue(full)
            animation.finished.connect(self._on_expand_end)

        self._current_anim = animation
        animation.start()

    def _on_collapse_end(self):
        self._expanded = False
        self.content.hide()
        self.content.setMaximumHeight(self._target_height)
        self._update_arrow()
        self._animating = False
        if self._current_anim:
            try:
                self._current_anim.deleteLater()
            except RuntimeError:
                pass
            self._current_anim = None
        self._flush_pending()

    def _on_expand_end(self):
        self._expanded = True
        self.content.setMaximumHeight(16777215)
        self._update_arrow()
        self._animating = False
        if self._current_anim:
            try:
                self._current_anim.deleteLater()
            except RuntimeError:
                pass
            self._current_anim = None
        self._flush_pending()

    def _flush_pending(self):
        """动画期间排队的状态变更：结束后立即补做。"""
        pending, self._pending = self._pending, None
        if pending is not None and pending != self._expanded:
            self._toggle(pending)

    def set_expanded(self, expanded: bool):
        self._toggle(expanded)
