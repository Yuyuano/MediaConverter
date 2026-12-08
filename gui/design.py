"""设计规范常量 —— Python 侧所有布局数值集中在此。

数值来源（WinUI 3 / Windows 11 官方设计规范）
---------------------------------------------
* 圆角：``ControlCornerRadius = 4px``（页面内控件）、``OverlayCornerRadius = 8px``
  （窗口 / 弹出层 / 对话框）；条形控件（进度条 / 滚动条 / 滑块）同为 4px。
  见 learn.microsoft.com「Geometry in Windows」。
* 间距：按钮之间 8epx、控件与标签 12epx、内容区之间 12epx、表面到边缘文本 16epx。
  见 learn.microsoft.com「Content layout and spacing」。
* 控件高度：Button / TextBox / ComboBox 默认 32epx；NavigationView 导航项 36epx。
* 字阶：Caption 12、Body 14、Body Strong 14 Semibold、Subtitle 20 Semibold、
  Title 28 Semibold。见 learn.microsoft.com「Typography in Windows apps」。
* 动效：**不在本模块**——时长 / 缓动 / 页面过渡参数集中在 :mod:`gui.anim`
  （WinUI 3 ``Control*AnimationDuration`` 与 Fluent 缓动曲线），控件里禁止另写。

**禁止**在控件代码里散落 `setFixedHeight(30)` / `setContentsMargins(12, ...)`
这类魔法数字：所有间距、高度、断点都从这里取。

跨平台高度策略
--------------
WinUI 的 32 / 36epx 是给 Segoe UI 的度量。macOS / Linux 上 QSS 会回退到
PingFang SC / Noto Sans CJK 等中文字体，行高更大，写死 32px 会把中文裁掉。
因此控件高度一律走 :func:`apply_control_height`：Windows 仍是固定 32 / 36
（渲染结果与既往完全一致），其它平台改成「最小高度 + 按字体行高增长」。
"""
from core import platform_compat as pc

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
FONT_TITLE = 28          # WinUI Title（应用名 / 对话框主标题）
FONT_MONO = 12

# ── 其他 ────────────────────────────────────────────────
LOG_HEIGHT = 180
PROGRESS_HEIGHT = 4      # WinUI ProgressBar 细条
ICON_SIZE = 16           # Fluent 图标 16epx
ICON_SIZE_SM = 14

# ── 控件高度 / 快捷键的平台适配 ──────────────────────────
CONTROL_VPAD = 12        # 控件上下留白：字体行高 + 12 ≈ WinUI 32epx（14px 字体行高约 20）


def body_font_height() -> int:
    """按「平台 GUI 字体栈 + QSS 正文字号」计算字体行高

    构造控件时样式表字体可能还没 polish 到 widget 上，直接用
    ``widget.fontMetrics()`` 会量到系统默认字号；这里改用
    :func:`core.platform_compat.gui_font_family` + ``FONT_BODY`` 自己量，
    结果与 QSS 实际渲染字体一致。

    Returns:
        int: 字体行高（px）；没有 QApplication 时返回 0（调用方退回标称高度）
    """
    from PyQt6.QtGui import QFont, QFontMetrics
    from PyQt6.QtWidgets import QApplication

    if QApplication.instance() is None:
        return 0
    families = [name.strip().strip('"')
                for name in pc.gui_font_family().split(',')
                if name.strip() and name.strip() not in ('sans-serif', 'monospace')]
    font = QFont()
    if families:
        font.setFamilies(families)
    font.setPixelSize(FONT_BODY)
    return int(QFontMetrics(font).height())


def control_height(base: int, font_height: int = 0) -> int:
    """按字体度量计算控件高度

    Windows 返回 WinUI 标称值（32 / 36epx），保持既有渲染结果不变；其它平台
    的 CJK 回退字体行高更大，返回「字体行高 + 上下留白」与标称值中的较大者，
    避免固定高度把中文裁掉。

    Args:
        base: WinUI 标称高度（如 ``H_BUTTON``）
        font_height: 字体行高（px）；0 表示按平台字体栈实时测量

    Returns:
        int: 控件应使用的（最小）高度
    """
    if pc.IS_WINDOWS:
        return base
    height = font_height if font_height > 0 else body_font_height()
    if height <= 0:
        return base
    return max(base, int(height) + CONTROL_VPAD)


def apply_control_height(widget, base: int) -> None:
    """设置按钮 / 输入框高度（替代散落的 ``setFixedHeight``）

    Windows：沿用固定高度，像素结果与改造前一致（零回归）；
    其它平台：只设最小高度，控件可以随字体度量增长，CJK 字体不会裁字。

    注意：QSS 的 ``min-height`` 在 polish 时会重设控件最小尺寸（见
    :func:`qss_min_heights`），因此样式表里的 ``min-height`` token 必须同步
    改成跨平台值，否则这里的 ``setMinimumHeight`` 会被样式表覆盖。

    Args:
        widget: QWidget
        base: WinUI 标称高度
    """
    if pc.IS_WINDOWS:
        widget.setFixedHeight(base)
        return
    widget.setMinimumHeight(control_height(base))


#: material.qss 改造前的 ``min-height`` 基准值（Windows 必须逐字保持）
QSS_MIN_HEIGHT = {'control': 28, 'preset': 26, 'nav': 32}


def qss_min_heights(font_height: int = 0) -> dict:
    """生成 QSS ``min-height`` 的跨平台 token

    QStyleSheetStyle 在 polish 时用样式表里的 ``min-height`` 覆盖 Python
    侧设置的固定/最小高度，因此「允许按字体增长」必须落在样式表里：

    * Windows：原值 28 / 26 / 32，渲染结果与改造前逐字一致（零回归）；
    * 其它平台：``min-height`` = 字体行高 + 10（控件最小高 ≈ 行高 + 12，
      含 1px 上下边框），CJK 回退字体行高更大时按钮自动变高。

    Args:
        font_height: 字体行高（px）；0 表示按平台字体栈实时测量

    Returns:
        dict: ``{minh_control, minh_preset, minh_nav}`` 三个 QSS token 字符串
    """
    if pc.IS_WINDOWS:
        return {f'minh_{key}': str(value) for key, value in QSS_MIN_HEIGHT.items()}
    height = font_height if font_height > 0 else body_font_height()
    if height <= 0:
        height = FONT_BODY + 6       # 无 QApplication 时的保守估算
    return {
        'minh_control': str(max(QSS_MIN_HEIGHT['control'], height + 10)),
        'minh_preset': str(max(QSS_MIN_HEIGHT['preset'], height + 10)),
        'minh_nav': str(max(34, height + 10)),
    }


def shortcut_sequences(sequence: str) -> list:
    """返回快捷键需要注册的序列列表

    Qt 在 macOS 上把 ``Ctrl`` 映射为 Command 键，``Meta`` 才是物理 Control 键。
    这里额外注册 ``Meta`` 别名，保证 Ctrl+O / Cmd+O / Control+O 都能触发；
    其它平台原样返回单个序列。

    Args:
        sequence: Qt 快捷键字符串（如 ``"Ctrl+O"``）

    Returns:
        list: 需要注册的序列
    """
    if not pc.IS_MACOS or 'Ctrl+' not in sequence:
        return [sequence]
    alias = sequence.replace('Ctrl+', 'Meta+')
    return [sequence, alias]

