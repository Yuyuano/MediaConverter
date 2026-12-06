"""设计规范常量 —— Python 侧所有布局数值集中在此。

数值来源（WinUI 3 / Windows 11 官方设计规范）
---------------------------------------------
* 圆角：``ControlCornerRadius = 4px``（页面内控件）、``OverlayCornerRadius = 8px``
  （窗口 / 弹出层 / 对话框）；条形控件（进度条 / 滚动条 / 滑块）同为 4px。
  见 learn.microsoft.com「Geometry in Windows」。
* 间距：按钮之间 8epx、控件与标签 12epx、内容区之间 12epx、表面到边缘文本 16epx。
  见 learn.microsoft.com「Content layout and spacing」。
* 控件高度：Button / TextBox / ComboBox 默认 32epx；NavigationView 导航项 36epx。
* 字阶：Caption 12、Body 14、Body Strong 14 Semibold、Subtitle 20 Semibold。
  见 learn.microsoft.com「Typography in Windows apps」。

**禁止**在控件代码里散落 `setFixedHeight(30)` / `setContentsMargins(12, ...)`
这类魔法数字：所有间距、高度、断点都从这里取。
"""

# ── 间距刻度（4 的倍数，epx）────────────────────────────
SPACE_XS = 4
SPACE_SM = 8          # 按钮之间
SPACE_MD = 12         # 控件与标签 / 内容区之间
SPACE_LG = 16         # 表面到边缘文本
SPACE_XL = 20
SPACE_2XL = 24
SPACE_3XL = 32

PAGE_MARGIN = SPACE_2XL          # 页面内容边距
CARD_PADDING = SPACE_LG          # 卡片内边距（WinUI settings card = 16）
CARD_SPACING = SPACE_MD          # 卡片之间
FORM_SPACING = SPACE_SM          # 表单控件之间
SECTION_SPACING = SPACE_MD       # 分组之间
INLINE_SPACING = SPACE_SM        # 同一行控件之间

# ── 圆角（WinUI：控件 4 / 覆盖层 8）──────────────────────
RADIUS_CONTROL = 4
RADIUS_CHIP = 4
RADIUS_CARD = 8
RADIUS_GROUP = 4
RADIUS_OVERLAY = 8

# ── 控件高度（WinUI 默认 32epx）──────────────────────────
H_BUTTON = 32
H_BUTTON_PRIMARY = 32
H_INPUT = 32
H_CHIP = 32
H_NAV_ITEM = 36
H_PAGE_HEADER = 56
H_STATUSBAR = 28
H_ACTION_BAR = 60

# ── 侧边栏 ──────────────────────────────────────────────
SIDEBAR_WIDE = 208
SIDEBAR_RAIL = 64

# ── 响应式断点（窗口宽度，px）───────────────────────────
BP_RAIL = 1040     # 窄于此：侧边栏折叠为图标 rail
BP_STACK = 940     # 窄于此：转换页左右分栏改为上下堆叠
MIN_WIDTH = 560        # 窄窗口（类移动端宽度）也能完整显示
MIN_HEIGHT = 520
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 820

# ── 字号（Windows 字阶，epx）────────────────────────────
FONT_CAPTION = 12
FONT_BODY = 14
FONT_BODY_STRONG = 14
FONT_SUBTITLE = 20
FONT_MONO = 12

# ── 其他 ────────────────────────────────────────────────
LOG_HEIGHT = 180
PROGRESS_HEIGHT = 4      # WinUI ProgressBar 细条
ICON_SIZE = 16           # Fluent 图标 16epx
ICON_SIZE_SM = 14
