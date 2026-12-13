"""侧边导航（MD3 Navigation Drawer / Rail）。

* 宽模式（208px）：图标 + 文案 + 分组标签，底部主题切换与版本号。
* 窄模式（64px rail）：仅图标，靠 tooltip 说明；窗口变窄时自动折叠。
* 选中态用主题图标色区分，主题切换后调用 `refresh_icons()` 重绘。
"""
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QSizePolicy,
)
from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtGui import QIcon

from core.constants import APP_VERSION
from gui import anim
from gui import design as D
from gui.theme import get_theme

# (索引, key, 图标名, 文案)
NAV_ITEMS = [
    (0, "video",   "video",    "视频转换"),
    (1, "image",   "image",    "图片转换"),
    (2, "audio",   "audio",    "音频转换"),
    (3, "edit",    "scissors", "视频剪辑"),
    (4, "history", "history",  "历史记录"),
]

# 分组标题：出现在该索引之前
_GROUPS = {0: "转换", 3: "剪辑", 4: "记录"}


class Sidebar(QWidget):
    page_changed = pyqtSignal(int)
    collapse_toggled = pyqtSignal(bool)
    theme_toggle_requested = pyqtSignal()
    settings_requested = pyqtSignal()
    about_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._buttons = {}
        self._group_labels = []
        self._current = 0
        self._collapsed = False
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(D.SIDEBAR_WIDE)
        self._init_ui()
        self._update_highlight(0)

    # ── 构建 ────────────────────────────────────────────
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, D.SPACE_MD, 0, D.SPACE_SM)
        layout.setSpacing(2)

        # 品牌区
        self._brand = QHBoxLayout()
        self._brand.setContentsMargins(D.SPACE_MD, 0, D.SPACE_XS, 0)
        self._brand.setSpacing(6)
        self._logo = QLabel()
        self._logo.setObjectName("typeIcon")
        self._logo.setFixedSize(28, 28)
        self._logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._logo.setText("M")
        self._brand.addWidget(self._logo)

        self._title = QLabel("MediaConverter")
        self._title.setObjectName("sidebarTitle")
        self._brand.addWidget(self._title, 1)

        self.btn_collapse = QPushButton()
        self.btn_collapse.setObjectName("iconBtn")
        self.btn_collapse.setFixedSize(28, 28)
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.setToolTip("折叠导航栏")
        self.btn_collapse.clicked.connect(self.toggle_collapsed)
        self._brand.addWidget(self.btn_collapse)
        layout.addLayout(self._brand)

        sep = QWidget()
        sep.setObjectName("sidebarSep")
        sep.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sep.setFixedHeight(1)
        layout.addWidget(sep)
        layout.addSpacing(D.SPACE_SM)

        # 导航项
        for idx, key, icon, text in NAV_ITEMS:
            group = _GROUPS.get(idx)
            if group:
                gl = QLabel(group)
                gl.setObjectName("sidebarGroup")
                gl.setFixedHeight(24)
                self._group_labels.append(gl)
                layout.addSpacing(D.SPACE_SM)
                layout.addWidget(gl)
            btn = QPushButton(text)
            btn.setObjectName("sidebarBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            D.apply_control_height(btn, D.H_NAV_ITEM)
            btn.setToolTip(text)
            btn.setProperty("nav_icon", icon)
            btn.setProperty("nav_text", text)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda checked, i=idx: self._on_click(i))
            self._buttons[key] = btn
            layout.addWidget(btn)

        layout.addStretch()

        # 底部固定入口：设置 / 关于（NavigationView 的 bottom item 模式，位于左下角）
        self.btn_settings = QPushButton("设置")
        self.btn_settings.setObjectName("sidebarBtn")
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        D.apply_control_height(self.btn_settings, D.H_NAV_ITEM)
        self.btn_settings.setToolTip("设置（Ctrl+,）")
        self.btn_settings.setProperty("nav_icon", "settings")
        self.btn_settings.setProperty("nav_text", "设置")
        self.btn_settings.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_settings.clicked.connect(self.settings_requested.emit)
        layout.addWidget(self.btn_settings)

        self.btn_about = QPushButton("关于")
        self.btn_about.setObjectName("sidebarBtn")
        self.btn_about.setCursor(Qt.CursorShape.PointingHandCursor)
        D.apply_control_height(self.btn_about, D.H_NAV_ITEM)
        self.btn_about.setToolTip("关于 MediaConverter（F1）")
        self.btn_about.setProperty("nav_icon", "info")
        self.btn_about.setProperty("nav_text", "关于")
        self.btn_about.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_about.clicked.connect(self.about_requested.emit)
        layout.addWidget(self.btn_about)

        # 底部：主题切换 + 版本
        sep2 = QWidget()
        sep2.setObjectName("sidebarSep")
        sep2.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sep2.setFixedHeight(1)
        layout.addWidget(sep2)
        layout.addSpacing(D.SPACE_XS)

        footer = QHBoxLayout()
        footer.setContentsMargins(D.SPACE_SM, 0, D.SPACE_SM, 0)
        footer.setSpacing(D.SPACE_SM)
        self.btn_theme = QPushButton()
        self.btn_theme.setObjectName("iconBtn")
        self.btn_theme.setFixedSize(30, 30)
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.setToolTip("切换明暗主题")
        self.btn_theme.clicked.connect(self.theme_toggle_requested.emit)
        footer.addWidget(self.btn_theme)

        self._ver = QLabel(f"v{APP_VERSION}")
        self._ver.setObjectName("sidebarVersion")
        footer.addWidget(self._ver, 1)
        layout.addLayout(footer)

        self.refresh_icons()

    # ── 图标 ────────────────────────────────────────────
    def _icon(self, name: str, variant: str) -> QIcon:
        tm = get_theme()
        if tm is None:
            return QIcon()
        path = tm.icon_path(name, variant)
        return QIcon(path) if path else QIcon()

    def refresh_icons(self):
        """主题切换后重取图标颜色。"""
        tm = get_theme()
        dark = tm is None or tm.current == 'dark'
        self.btn_collapse.setIcon(self._icon('sidebar', 'muted'))
        self.btn_settings.setIcon(self._icon('settings', 'muted'))
        self.btn_about.setIcon(self._icon('info', 'muted'))
        self.btn_theme.setIcon(self._icon('moon' if dark else 'sun', 'muted'))
        self.btn_theme.setToolTip("切换到浅色主题" if dark else "切换到深色主题")
        for key, btn in self._buttons.items():
            active = btn.isChecked()
            btn.setIcon(self._icon(btn.property("nav_icon"),
                                   'onsc' if active else 'muted'))
        self._update_highlight(self._current)

    # ── 交互 ────────────────────────────────────────────
    def _on_click(self, idx: int):
        if idx == self._current:
            return
        self._current = idx
        self._update_highlight(idx)
        self.page_changed.emit(idx)

    def _update_highlight(self, idx: int):
        for key, btn in self._buttons.items():
            btn.setChecked(False)
        if idx < 0 or idx >= len(NAV_ITEMS):
            # 设置页不属于导航项：清空所有导航选中态
            for key, btn in self._buttons.items():
                btn.setIcon(self._icon(btn.property("nav_icon"), 'muted'))
            return
        target_key = NAV_ITEMS[idx][1]
        target = self._buttons[target_key]
        target.setChecked(True)
        for key, btn in self._buttons.items():
            btn.setIcon(self._icon(btn.property("nav_icon"),
                                   'onsc' if btn is target else 'muted'))

    def set_active(self, idx: int):
        if idx != self._current:
            self._current = idx
            self._update_highlight(idx)
            self.page_changed.emit(idx)

    def clear_active(self):
        """清空导航选中态（打开设置页时用，设置页不是普通导航项）。"""
        self._current = -1
        self._update_highlight(-1)

    # ── 折叠 ────────────────────────────────────────────
    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool, emit: bool = True):
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        anim.animate_fixed_width(
            self, D.SIDEBAR_RAIL if collapsed else D.SIDEBAR_WIDE)
        self._title.setVisible(not collapsed)
        self._logo.setVisible(not collapsed)
        self._ver.setVisible(not collapsed)
        self._brand.setContentsMargins(
            D.SPACE_SM if collapsed else D.SPACE_MD, 0, D.SPACE_XS, 0)
        self.btn_collapse.setToolTip("展开导航栏" if collapsed else "折叠导航栏")
        for gl in self._group_labels:
            gl.setVisible(not collapsed)
        for btn in self._buttons.values():
            btn.setText("" if collapsed else btn.property("nav_text"))
            btn.setToolTip(btn.property("nav_text"))
            btn.setProperty("collapsed", collapsed)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.btn_settings.setText("" if collapsed else "设置")
        self.btn_settings.setToolTip("设置（Ctrl+,）")
        self.btn_settings.setProperty("collapsed", collapsed)
        self.btn_settings.style().unpolish(self.btn_settings)
        self.btn_settings.style().polish(self.btn_settings)
        self.btn_about.setText("" if collapsed else "关于")
        self.btn_about.setToolTip("关于 MediaConverter（F1）")
        self.btn_about.setProperty("collapsed", collapsed)
        self.btn_about.style().unpolish(self.btn_about)
        self.btn_about.style().polish(self.btn_about)
        if emit:
            # 自动折叠（窗口宽度断点）不能发这个信号：MainWindow 会把它当成
            # "用户手动折叠"，从而把 _user_collapsed 永久置 True。
            self.collapse_toggled.emit(collapsed)

    def toggle_collapsed(self):
        self.set_collapsed(not self._collapsed)
