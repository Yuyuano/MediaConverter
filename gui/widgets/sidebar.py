"""侧边导航（可展开的模块 + 任务二级页）。

* 一级模块：视频 / 图片 / 音频 / 剪辑；点模块自动展开并进入它的子页面，
  子页面按任务命名（格式转换 / 压缩体积 / 批量处理 / 视频剪辑）。
* 同一时间只展开一组；展开状态由模块右侧的箭头按钮单独控制。选中某个
  二级页后，程序化切页（快捷键 / 历史回放）也会自动展开它所在的组。
* 宽模式（208px）：图标 + 文案；窄模式（64px rail）：仅一级图标，子页面
  隐藏，点击一级图标会自动展开导航栏并进入该模块。
* 选中 / 折叠状态只负责导航，不持有业务状态；页面由 MainWindow 的
  ``route_changed`` 路由处理。

路由键（``route_changed`` 的载荷）：
    video.convert / video.compress / video.batch / image.convert /
    audio.convert / edit.cut / history
"""
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QSizePolicy,
)
from PyQt6.QtCore import pyqtSignal, Qt, QSize
from PyQt6.QtGui import QIcon

from core.constants import APP_VERSION
from gui import anim
from gui import design as D
from gui.theme import get_theme

#: 二级任务树。``page`` 是旧的一级页面栈索引（也用于兼容
#: ``page_changed(int)`` 信号）；``video.batch`` 是新增的批量页（栈索引 6）。
BATCH_PAGE_INDEX = 6
NAV_TREE = (
    {
        "key": "video", "label": "视频", "icon": "video",
        "children": (
            {"route": "video.convert", "label": "格式转换", "page": 0},
            {"route": "video.compress", "label": "压缩体积", "page": 0},
            {"route": "video.batch", "label": "批量处理", "page": BATCH_PAGE_INDEX},
        ),
    },
    {
        "key": "image", "label": "图片", "icon": "image",
        "children": (
            {"route": "image.convert", "label": "格式转换", "page": 1},
        ),
    },
    {
        "key": "audio", "label": "音频", "icon": "audio",
        "children": (
            {"route": "audio.convert", "label": "格式转换", "page": 2},
        ),
    },
    {
        "key": "edit", "label": "剪辑", "icon": "scissors",
        "children": (
            {"route": "edit.cut", "label": "视频剪辑", "page": 3},
        ),
    },
)

HISTORY_ROUTE = {"route": "history", "label": "历史记录", "icon": "history", "page": 4}

#: 旧的一级页索引 → 默认任务（Ctrl+1..5 / 历史回放 / 旧测试入口用）。
_LEGACY_ROUTES = (
    "video.convert", "image.convert", "audio.convert", "edit.cut", "history",
)

#: route → (group_key, page_index, label, group)
_ROUTES = {}
for _group in NAV_TREE:
    for _child in _group["children"]:
        _ROUTES[_child["route"]] = {
            "group": _group["key"], "group_label": _group["label"],
            "page": _child["page"], "label": _child["label"],
        }
_ROUTES[HISTORY_ROUTE["route"]] = {
    "group": "", "group_label": "", "page": HISTORY_ROUTE["page"],
    "label": HISTORY_ROUTE["label"],
}


class Sidebar(QWidget):
    page_changed = pyqtSignal(int)       # 兼容旧调用方：旧页面栈索引
    route_changed = pyqtSignal(str)      # 新导航：任务路由键
    collapse_toggled = pyqtSignal(bool)
    theme_toggle_requested = pyqtSignal()
    settings_requested = pyqtSignal()
    about_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._buttons = {}
        self._group_buttons = {}
        self._group_arrows = {}
        self._child_containers = {}
        self._group_labels = []
        self._current = 0                    # 旧页面栈索引（兼容外部读取）
        self._active_route = "video.convert"
        self._expanded_group = "video"
        self._group_last_route = {
            group["key"]: group["children"][0]["route"] for group in NAV_TREE
        }
        self._collapsed = False
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(D.SIDEBAR_WIDE)
        self._init_ui()
        self._sync_group_visibility()
        self._update_highlight(self._active_route)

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
        # 允许收缩：侧栏折叠动画压窄时不至于把文字硬裁成半截
        self._title.setMinimumWidth(0)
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

        # 一级模块 + 二级任务
        for group in NAV_TREE:
            key = group["key"]
            group_wrap = QWidget()
            group_layout = QVBoxLayout(group_wrap)
            group_layout.setContentsMargins(0, 0, 0, 0)
            group_layout.setSpacing(0)

            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(4, 2, 4, 2)
            row_layout.setSpacing(0)

            btn_group = QPushButton(group["label"])
            btn_group.setObjectName("sidebarGroupBtn")
            btn_group.setCheckable(True)
            btn_group.setCursor(Qt.CursorShape.PointingHandCursor)
            D.apply_control_height(btn_group, D.H_NAV_ITEM)
            btn_group.setToolTip(f"展开 {group['label']} 并进入任务页")
            btn_group.setProperty("nav_icon", group["icon"])
            btn_group.setProperty("nav_text", group["label"])
            btn_group.setProperty("collapsed", False)
            btn_group.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn_group.setIconSize(QSize(D.ICON_SIZE, D.ICON_SIZE))
            btn_group.clicked.connect(
                lambda _checked=False, k=key: self._on_group_clicked(k))
            row_layout.addWidget(btn_group, 1)

            btn_arrow = QPushButton()
            btn_arrow.setObjectName("sidebarChevron")
            btn_arrow.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_arrow.setFixedSize(26, D.H_NAV_ITEM)
            btn_arrow.setIconSize(QSize(D.ICON_SIZE_SM, D.ICON_SIZE_SM))
            btn_arrow.setToolTip(f"展开 / 收起 {group['label']}")
            btn_arrow.clicked.connect(
                lambda _checked=False, k=key: self._toggle_group(k))
            row_layout.addWidget(btn_arrow, 0)

            group_layout.addWidget(row)

            children = QWidget()
            children_layout = QVBoxLayout(children)
            children_layout.setContentsMargins(D.SPACE_SM, 0, D.SPACE_XS, D.SPACE_XS)
            children_layout.setSpacing(0)
            for child in group["children"]:
                route = child["route"]
                btn = QPushButton(child["label"])
                btn.setObjectName("sidebarSubBtn")
                btn.setCheckable(True)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                D.apply_control_height(btn, D.H_NAV_ITEM)
                btn.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                btn.setToolTip(f"{group['label']} · {child['label']}")
                btn.clicked.connect(
                    lambda _checked=False, r=route: self._activate_route(r))
                self._buttons[route] = btn
                children_layout.addWidget(btn)
            group_layout.addWidget(children)
            layout.addWidget(group_wrap)
            if key != NAV_TREE[-1]["key"]:
                layout.addSpacing(D.SPACE_SM)

            self._group_buttons[key] = btn_group
            self._group_arrows[key] = btn_arrow
            self._child_containers[key] = children

        # 记录（历史）是独立一级入口，不属于可展开模块
        layout.addSpacing(D.SPACE_SM)
        gl = QLabel("记录")
        gl.setObjectName("sidebarGroup")
        gl.setFixedHeight(24)
        self._group_labels.append(gl)
        layout.addWidget(gl)

        self.btn_history = QPushButton(HISTORY_ROUTE["label"])
        self.btn_history.setObjectName("sidebarBtn")
        self.btn_history.setCheckable(True)
        self.btn_history.setCursor(Qt.CursorShape.PointingHandCursor)
        D.apply_control_height(self.btn_history, D.H_NAV_ITEM)
        self.btn_history.setToolTip(HISTORY_ROUTE["label"])
        self.btn_history.setProperty("nav_icon", HISTORY_ROUTE["icon"])
        self.btn_history.setProperty("nav_text", HISTORY_ROUTE["label"])
        self.btn_history.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_history.clicked.connect(
            lambda _checked=False: self._activate_route(HISTORY_ROUTE["route"]))
        self._buttons[HISTORY_ROUTE["route"]] = self.btn_history
        layout.addWidget(self.btn_history)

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
        self._update_highlight(self._active_route)
        self._refresh_arrows()

    def _refresh_arrows(self):
        for key, btn in self._group_arrows.items():
            expanded = key == self._expanded_group
            btn.setIcon(self._icon('chevron-up' if expanded else 'chevron-down',
                                   'muted'))

    # ── 展开 / 收起二级页 ───────────────────────────────
    def _sync_group_visibility(self):
        """让展开状态与折叠状态一致（只展开一个模块）。"""
        for key, children in self._child_containers.items():
            children.setVisible(
                not self._collapsed and key == self._expanded_group)
        for btn in self._group_arrows.values():
            btn.setVisible(not self._collapsed)
        for gl in self._group_labels:
            gl.setVisible(not self._collapsed)
        self._refresh_arrows()

    def _on_group_clicked(self, group_key: str):
        if self._collapsed:
            # 在 icon rail 中点击一级图标：展开侧栏再进入任务页，符合
            # 「点大板块自动展开二级页面」的预期。
            self.set_collapsed(False)
        route = self._group_last_route.get(group_key, '')
        if not route:
            return
        # 展开并进入该组上次使用的任务页（首次是第一个子页）。
        self._expanded_group = group_key
        self._sync_group_visibility()
        self._activate_route(route)
        self._update_highlight(self._active_route)

    def _toggle_group(self, group_key: str):
        if self._collapsed:
            self.set_collapsed(False)
        if self._expanded_group == group_key:
            self._expanded_group = ''
        else:
            self._expanded_group = group_key
        self._sync_group_visibility()
        self._update_highlight(self._active_route)

    # ── 路由 ────────────────────────────────────────────
    def _activate_route(self, route: str):
        info = _ROUTES.get(route)
        if info is None:
            return
        group = info.get('group', '')
        if group:
            self._group_last_route[group] = route
            self._expanded_group = group
        else:
            self._expanded_group = ''
        self._active_route = route
        self._current = info['page']
        self._sync_group_visibility()
        self._update_highlight(route)
        self.page_changed.emit(info['page'])
        self.route_changed.emit(route)

    def _update_highlight(self, route):
        """按当前任务更新组 / 子页的选中状态与图标（不发信号）。"""
        if isinstance(route, int):
            if 0 <= route < len(_LEGACY_ROUTES):
                route = _LEGACY_ROUTES[route]
            else:
                route = ''
        info = _ROUTES.get(route, {})
        active_group = info.get('group', '')
        for key, btn in self._group_buttons.items():
            btn.setChecked(key == active_group)
            variant = 'accent' if key == active_group else 'muted'
            btn.setIcon(self._icon(btn.property('nav_icon'), variant))
        for route_key, btn in self._buttons.items():
            if route_key == HISTORY_ROUTE['route']:
                checked = route == HISTORY_ROUTE['route']
                btn.setChecked(checked)
                btn.setIcon(self._icon(
                    btn.property('nav_icon'), 'accent' if checked else 'muted'))
                continue
            btn.setChecked(route_key == route)

    # ── 兼容旧导航入口 ──────────────────────────────────
    def _on_click(self, idx: int):
        """兼容旧调用：传入旧页面栈索引，映射到默认任务路由。"""
        if idx < 0 or idx >= len(_LEGACY_ROUTES):
            return
        self._activate_route(_LEGACY_ROUTES[idx])

    def set_active(self, idx: int):
        """程序化切页：快捷键 / 历史回放；自动展开所在模块。"""
        if idx < 0 or idx >= len(_LEGACY_ROUTES):
            self.clear_active()
            return
        self._activate_route(_LEGACY_ROUTES[idx])

    def clear_active(self):
        """清空导航选中态（打开设置页时用，设置页不是普通导航项）。"""
        self._current = -1
        self._active_route = ''
        self._update_highlight('')

    # ── 折叠 ────────────────────────────────────────────
    @property
    def collapsed(self) -> bool:
        return self._collapsed

    @property
    def active_route(self) -> str:
        return self._active_route

    @property
    def expanded_group(self) -> str:
        return self._expanded_group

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
        for key, btn in self._group_buttons.items():
            text = btn.property("nav_text")
            btn.setText("" if collapsed else text)
            btn.setToolTip(
                f"展开 {text} 并进入任务页" if not collapsed
                else f"{text}（点击展开导航）")
            btn.setProperty("collapsed", collapsed)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.btn_history.setText("" if collapsed else HISTORY_ROUTE["label"])
        self.btn_history.setToolTip(HISTORY_ROUTE["label"])
        self.btn_history.setProperty("collapsed", collapsed)
        self.btn_history.style().unpolish(self.btn_history)
        self.btn_history.style().polish(self.btn_history)
        self._sync_group_visibility()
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
