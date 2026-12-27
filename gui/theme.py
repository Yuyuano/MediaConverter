"""WinUI 3 / Fluent 主题管理器 —— 双主题 token 体系 + QSS 渲染 + 图标生成。

设计约定
--------
* 颜色全部来自 WinUI 3 官方主题资源表（`Common_themeresources_any.xaml`），
  键名尽量沿用官方资源名（``card`` = CardBackgroundFillColorDefault、
  ``control`` = ControlFillColorDefault、``stroke`` = ControlStrokeColorDefault …），
  QSS 只写 `{token}` 占位符；**禁止**在 Python 控件里写死颜色。
* WinUI 的填充色都带 alpha（叠在 Mica / 上一层表面之上）。QSS 无法叠加多层背景，
  因此这里按官方层级顺序（base → layer → card → control）把每一层**预混合成实色**。
* 强调色用 Windows 默认蓝 `#0078D4` 的官方 ramp，并遵循 WinUI 的取用规则：
  浅色主题用深一档（AccentDark1 填充 / AccentDark2 文字），深色主题用浅一档
  （AccentLight2 填充 / AccentLight3 文字），强调色上的文字浅色为白、深色为黑。
* 图标是按主题着色的 SVG，由 `render_icons()` 写入缓存目录，
  QSS 通过 `{icons_dir}` 引用，Python 侧通过 `icon_path()` 取用。

参考
----
* Geometry（圆角 4 / 8）: learn.microsoft.com/windows/apps/design/style/rounded-corner
* Layering & elevation（卡片 8、控件 2、描边 1px）: …/design/signature-experiences/layering
* Typography（Segoe UI Variable，字阶 12/14/20）: …/design/style/typography
* 主题资源色值: github.com/microsoft/microsoft-ui-xaml → Common_themeresources_any.xaml
"""
import json
import logging
from pathlib import Path
from typing import Dict, Optional

from core import paths as app_paths
from core import platform_compat as pc
from gui import design as D

logger = logging.getLogger('MediaConverter')


# ── WinUI 3 主题资源（#AARRGGBB，取自 Common_themeresources_any.xaml）──
_WINUI_RESOURCES: Dict[str, Dict[str, str]] = {
    'light': {
        'SolidBackgroundFillColorBase':        '#F3F3F3',
        'SolidBackgroundFillColorBaseAlt':     '#DADADA',
        'SolidBackgroundFillColorSecondary':   '#EEEEEE',
        'SolidBackgroundFillColorTertiary':    '#F9F9F9',
        'SolidBackgroundFillColorQuarternary': '#FFFFFF',
        'LayerFillColorDefault':               '#80FFFFFF',
        'LayerFillColorAlt':                   '#FFFFFF',
        'CardBackgroundFillColorDefault':      '#B3FFFFFF',
        'CardBackgroundFillColorSecondary':    '#80F6F6F6',
        'ControlFillColorDefault':             '#B3FFFFFF',
        'ControlFillColorSecondary':           '#80F9F9F9',
        'ControlFillColorTertiary':            '#4DF9F9F9',
        'ControlFillColorDisabled':            '#4DF9F9F9',
        'ControlFillColorInputActive':         '#FFFFFF',
        'ControlAltFillColorSecondary':        '#06000000',
        'SubtleFillColorSecondary':            '#09000000',
        'SubtleFillColorTertiary':             '#06000000',
        'ControlStrokeColorDefault':           '#0F000000',
        'ControlStrokeColorSecondary':         '#29000000',
        'ControlStrongStrokeColorDefault':     '#72000000',
        'CardStrokeColorDefault':              '#0F000000',
        'SurfaceStrokeColorDefault':           '#66757575',
        'SurfaceStrokeColorFlyout':            '#0F000000',
        'DividerStrokeColorDefault':           '#0F000000',
        'TextFillColorPrimary':                '#E4000000',
        'TextFillColorSecondary':              '#9E000000',
        # 45% (#72) 叠在近白卡片上只有 ~3.3:1，12px 提示文字低于 WCAG AA 4.5:1；
        # 提到 54% (#8A) 后约 4.6:1，仍保持「三级文字」的层级观感。
        'TextFillColorTertiary':               '#8A000000',
        'TextFillColorDisabled':               '#5C000000',
        'TextOnAccentFillColorPrimary':        '#FFFFFF',
        'SystemFillColorSuccess':              '#0F7B0F',
        'SystemFillColorCaution':              '#9D5D00',
        'SystemFillColorCritical':             '#C42B1C',
        'SystemFillColorSuccessBackground':    '#DFF6DD',
        'SystemFillColorCautionBackground':    '#FFF4CE',
        'SystemFillColorCriticalBackground':   '#FDE7E9',
    },
    'dark': {
        'SolidBackgroundFillColorBase':        '#202020',
        'SolidBackgroundFillColorBaseAlt':     '#0A0A0A',
        'SolidBackgroundFillColorSecondary':   '#1C1C1C',
        'SolidBackgroundFillColorTertiary':    '#282828',
        'SolidBackgroundFillColorQuarternary': '#2C2C2C',
        'LayerFillColorDefault':               '#4C3A3A3A',
        'LayerFillColorAlt':                   '#0DFFFFFF',
        'CardBackgroundFillColorDefault':      '#0DFFFFFF',
        'CardBackgroundFillColorSecondary':    '#08FFFFFF',
        'ControlFillColorDefault':             '#0FFFFFFF',
        'ControlFillColorSecondary':           '#15FFFFFF',
        'ControlFillColorTertiary':            '#08FFFFFF',
        'ControlFillColorDisabled':            '#0BFFFFFF',
        'ControlFillColorInputActive':         '#B31E1E1E',
        'ControlAltFillColorSecondary':        '#19000000',
        'SubtleFillColorSecondary':            '#0FFFFFFF',
        'SubtleFillColorTertiary':             '#0AFFFFFF',
        'ControlStrokeColorDefault':           '#12FFFFFF',
        'ControlStrokeColorSecondary':         '#18FFFFFF',
        'ControlStrongStrokeColorDefault':     '#8BFFFFFF',
        'CardStrokeColorDefault':              '#19000000',
        'SurfaceStrokeColorDefault':           '#66757575',
        'SurfaceStrokeColorFlyout':            '#33000000',
        'DividerStrokeColorDefault':           '#15FFFFFF',
        'TextFillColorPrimary':                '#FFFFFF',
        'TextFillColorSecondary':              '#C5FFFFFF',
        'TextFillColorTertiary':               '#87FFFFFF',
        'TextFillColorDisabled':               '#5DFFFFFF',
        'TextOnAccentFillColorPrimary':        '#000000',
        'SystemFillColorSuccess':              '#6CCB5F',
        'SystemFillColorCaution':              '#FCE100',
        'SystemFillColorCritical':             '#FF99A4',
        'SystemFillColorSuccessBackground':    '#393D1B',
        'SystemFillColorCautionBackground':    '#433519',
        'SystemFillColorCriticalBackground':   '#442726',
    },
}

# Windows 默认强调色（蓝）官方 ramp
_ACCENT_RAMP = {
    'default': '#0078D4',
    'light1':  '#0091F8',
    'light2':  '#4CC2FF',
    'light3':  '#99EBFF',
    'dark1':   '#0067C0',
    'dark2':   '#003E92',
    'dark3':   '#001A68',
}


def _hex_to_rgb(hex_color: str) -> tuple:
    """#RRGGBB / #RGB / #AARRGGBB → (r, g, b)。"""
    h = hex_color.lstrip('#')
    if len(h) == 3:
        h = ''.join(c * 2 for c in h)
    if len(h) == 8:            # 丢掉 alpha
        h = h[2:]
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _alpha_of(value: str) -> float:
    """#AARRGGBB → alpha (0..1)；#RRGGBB → 1.0。"""
    h = value.lstrip('#')
    if len(h) == 8:
        return int(h[0:2], 16) / 255.0
    return 1.0


def _blend(fg_hex: str, bg_hex: str, alpha: float) -> str:
    """Blend fg over bg at given alpha → solid #RRGGBB（WinUI 填充色预混合）。"""
    fr, fg, fb = _hex_to_rgb(fg_hex)
    br, bg, bb = _hex_to_rgb(bg_hex)
    r = round(fr * alpha + br * (1 - alpha))
    g = round(fg * alpha + bg * (1 - alpha))
    b = round(fb * alpha + bb * (1 - alpha))
    return f"#{r:02X}{g:02X}{b:02X}"


def _over(value: str, bg: str) -> str:
    """把 WinUI 资源值（可能带 alpha）叠在 bg 上 → 实色。"""
    return _blend(value, bg, _alpha_of(value))


def _build_tokens(theme: str) -> Dict[str, str]:
    """按 WinUI 层级顺序把官方资源混合成 QSS 可用的实色 token。"""
    r = _WINUI_RESOURCES[theme]
    dark = theme == 'dark'
    ramp = _ACCENT_RAMP

    # ── 表面层级：base（Mica 兜底）→ layer → card → control ──
    base = r['SolidBackgroundFillColorBase']
    layer = _over(r['LayerFillColorDefault'], base)
    card = _over(r['CardBackgroundFillColorDefault'], layer)
    card_secondary = _over(r['CardBackgroundFillColorSecondary'], layer)
    control = _over(r['ControlFillColorDefault'], card)
    control_secondary = _over(r['ControlFillColorSecondary'], control)
    control_tertiary = _over(r['ControlFillColorTertiary'], control)
    control_disabled = _over(r['ControlFillColorDisabled'], control)
    input_active = _over(r['ControlFillColorInputActive'], card)
    popup = r['SolidBackgroundFillColorQuarternary']       # Acrylic 关闭透明度时的兜底

    # ── 强调色（浅色主题取深一档，深色主题取浅一档）──
    accent_default = ramp['light1'] if dark else ramp['default']
    accent_fill = ramp['light2'] if dark else ramp['dark1']
    accent_text = ramp['light3'] if dark else ramp['dark2']

    text = _over(r['TextFillColorPrimary'], card)
    text_secondary = _over(r['TextFillColorSecondary'], card)
    text_tertiary = _over(r['TextFillColorTertiary'], card)

    return {
        # 表面
        'base':                 base,
        'base_alt':             r['SolidBackgroundFillColorBaseAlt'],
        'base_secondary':       r['SolidBackgroundFillColorSecondary'],
        'base_tertiary':        r['SolidBackgroundFillColorTertiary'],
        'base_quarternary':     r['SolidBackgroundFillColorQuarternary'],
        'layer':                layer,
        'card':                 card,
        'card_secondary':       card_secondary,
        'control':              control,
        'control_secondary':    control_secondary,
        'control_tertiary':     control_tertiary,
        'control_disabled':     control_disabled,
        'input_active':         input_active,
        'control_alt':          _over(r['ControlAltFillColorSecondary'], card),
        'subtle_secondary':     _over(r['SubtleFillColorSecondary'], card),
        'subtle_tertiary':      _over(r['SubtleFillColorTertiary'], card),
        'popup':                popup,
        'dialog':               popup,
        'sunken':               r['SolidBackgroundFillColorSecondary'],
        # 描边（WinUI：全部 1px 发丝线）
        'stroke':               _over(r['ControlStrokeColorDefault'], control),
        'stroke_secondary':     _over(r['ControlStrokeColorSecondary'], control),
        'stroke_strong':        _over(r['ControlStrongStrokeColorDefault'], control),
        'card_stroke':          _over(r['CardStrokeColorDefault'], card),
        'divider':              _over(r['DividerStrokeColorDefault'], card),
        'surface_stroke':       _over(r['SurfaceStrokeColorDefault'], base),
        'flyout_stroke':        _over(r['SurfaceStrokeColorFlyout'], popup),
        # 文本
        'text':                 text,
        'text_secondary':       text_secondary,
        'text_tertiary':        text_tertiary,
        'text_disabled':        _over(r['TextFillColorDisabled'], control),
        'text_on_accent':       r['TextOnAccentFillColorPrimary'],
        # 强调色
        'accent':               accent_default,
        'accent_fill':          accent_fill,
        'accent_fill_secondary': _blend(accent_fill, card, 0.90),
        'accent_fill_tertiary':  _blend(accent_fill, card, 0.80),
        'accent_text':          accent_text,
        'accent_soft':          _blend(accent_default, card, 0.12),
        'accent_soft_hover':    _blend(accent_default, card, 0.20),
        'accent_border':        _blend(accent_default, card, 0.45),
        # 状态色
        'success':              r['SystemFillColorSuccess'],
        'caution':              r['SystemFillColorCaution'],
        'critical':             r['SystemFillColorCritical'],
        'success_bg':           _over(r['SystemFillColorSuccessBackground'], card),
        'caution_bg':           _over(r['SystemFillColorCautionBackground'], card),
        'critical_bg':          _over(r['SystemFillColorCriticalBackground'], card),
        # 控件派生
        'scrollbar':            _blend(text_secondary, base, 0.35),
        'scrollbar_hover':      _blend(text_secondary, base, 0.55),
        'slider_track':         _over(r['ControlStrokeColorSecondary'], card),
        'progress_track':       _over(r['ControlStrokeColorSecondary'], card),
        'progress_chunk':       accent_fill,
        'table_header':         card_secondary,
        'table_gridline':       _over(r['DividerStrokeColorDefault'], card),
        'table_selected':       _blend(accent_default, card, 0.16),
        'list_hover':           _over(r['SubtleFillColorSecondary'], card),
        'list_selected':        _blend(accent_default, card, 0.16),
        'log_bg':               input_active,
        'type_icon_bg':         _blend(accent_default, card, 0.16),
        'drop_drag_bg':         _blend(accent_default, card, 0.14),
        'drop_selected_bg':     _blend(accent_default, card, 0.06),
        # 视频画布：mpv 输出区域保持播放器黑底（不跟随明暗主题）
        'preview_bg':           '#000000',
        # 布局用语义别名
        'sidebar_bg':           base,
        'statusbar_bg':         base,
        'header_bg':            layer,
        'page_bg':              layer,
        # 侧抽屉遮罩：浅色更轻、深色略重；保持为纯 token，页面不写内联颜色。
        'drawer_scrim':         ('rgba(0, 0, 0, 0.42)' if dark
                                  else 'rgba(0, 0, 0, 0.16)'),
    }


DARK_TOKENS: Dict[str, str] = _build_tokens('dark')
LIGHT_TOKENS: Dict[str, str] = _build_tokens('light')


# 无主题管理器时的兜底日志配色（保持旧行为，避免测试环境报错）
LOG_COLORS = {'info': '#89b4fa', 'error': '#f38ba8', 'warning': '#f9e2af'}
LOG_DOT = {'info': '●', 'error': '●', 'warning': '●'}
LOG_COLORS_MD3 = {'info': '#4CC2FF', 'error': '#FF99A4', 'warning': '#FCE100'}
LOG_COLORS_MD3_LIGHT = {'info': '#0078D4', 'error': '#C42B1C', 'warning': '#9D5D00'}


# ── 字体栈（QSS token）──────────────────────────────────
# material.qss 的 ``font-family`` 不再写死 Windows 族名：由这里按平台生成，
# 通过 ``{font_family}`` / ``{font_mono}`` 注入模板。
#
# Windows 前缀逐字保留改造前的 QSS 族名顺序（Segoe UI Variable Text → … →
# Microsoft YaHei），因此 Windows 上首个可用字体完全不变，渲染结果与改造前
# 等价；追加的回退族只在原有族名全部缺失时才生效，用于 Linux / macOS。
_WINDOWS_FONT_STACK = (
    'Segoe UI Variable Text', 'Segoe UI Variable', 'Segoe UI',
    'Microsoft YaHei UI', 'Microsoft YaHei',
)
_WINDOWS_MONO_STACK = ('Cascadia Mono', 'Consolas', 'Courier New')

#: 跨平台无衬线回退（macOS CJK → Linux CJK → 通用西文）
_CROSS_PLATFORM_FONT_FALLBACKS = (
    'PingFang SC', 'Hiragino Sans GB', 'Noto Sans CJK SC',
    'Source Han Sans SC', 'WenQuanYi Micro Hei', 'Helvetica Neue', 'DejaVu Sans',
)
#: 等宽回退（macOS SF Mono / Menlo → Linux DejaVu / Noto / Liberation）
_CROSS_PLATFORM_MONO_FALLBACKS = (
    'SF Mono', 'Menlo', 'DejaVu Sans Mono', 'Noto Sans Mono', 'Liberation Mono',
)


#: 通用族名（必须排在字体栈最后，否则后面的真实字体会被忽略）
_GENERIC_FAMILIES = ('sans-serif', 'serif', 'monospace', 'system-ui')


def _split_families(value: str) -> list:
    """把 ``a, "b c", d`` 拆成族名列表（去掉引号与空白）。"""
    families = []
    for part in (value or '').split(','):
        name = part.strip().strip('"').strip("'")
        if name:
            families.append(name)
    return families


def _format_families(families) -> str:
    """族名列表 → QSS ``font-family`` 值（含空格的族名加双引号）。"""
    out = []
    for name in families:
        out.append(f'"{name}"' if ' ' in name else name)
    return ', '.join(out)


def _merged_stack(base: str, preferred, fallbacks, generic: str) -> str:
    """按「首选 → 平台栈 → 跨平台回退 → 通用族」合并字体栈（去重）。"""
    families = list(preferred)
    for name in _split_families(base):
        if name not in _GENERIC_FAMILIES and name not in families:
            families.append(name)
    for name in fallbacks:
        if name not in families:
            families.append(name)
    families.append(generic)
    return _format_families(families)


def gui_font_family_token() -> str:
    """QSS ``font-family`` 的跨平台字体栈

    Windows 保持既有族名顺序（渲染等价），Linux / macOS 使用
    :func:`core.platform_compat.gui_font_family` 提供的平台栈，并统一追加
    跨平台 CJK / 西文回退，避免缺字体时出现豆腐块。

    Returns:
        str: 逗号分隔的字体族列表（可直接写进 QSS）
    """
    if pc.IS_WINDOWS:
        return _merged_stack(pc.gui_font_family(), _WINDOWS_FONT_STACK,
                             _CROSS_PLATFORM_FONT_FALLBACKS, 'sans-serif')
    return _merged_stack(pc.gui_font_family(), (), _CROSS_PLATFORM_FONT_FALLBACKS,
                         'sans-serif')


def monospace_font_family_token() -> str:
    """QSS 等宽字体栈（日志面板 / 终端输出）

    Windows 仍以 Cascadia Mono / Consolas 开头（渲染等价），其它平台追加
    SF Mono / Menlo / DejaVu Sans Mono 等系统等宽字体。

    Returns:
        str: 逗号分隔的字体族列表
    """
    if pc.IS_WINDOWS:
        return _merged_stack(pc.monospace_font_family(), _WINDOWS_MONO_STACK,
                             _CROSS_PLATFORM_MONO_FALLBACKS, 'monospace')
    return _merged_stack(pc.monospace_font_family(), (),
                         _CROSS_PLATFORM_MONO_FALLBACKS, 'monospace')


def find_app_icon(root: Path) -> Optional[Path]:
    """应用图标路径：优先 PNG（Linux / macOS 高 DPI 与任务栏需要），回退 ICO

    Args:
        root: 程序根目录

    Returns:
        Optional[Path]: 图标文件路径；都不存在时返回 None
    """
    for name in ('MediaConverter.png', 'Miku.ico'):
        candidate = Path(root) / 'ico' / name
        if candidate.exists():
            return candidate
    return None


# ── 图标系统 ────────────────────────────────────────────
# 线性图标（24 网格、1.8 描边），按主题色渲染成 SVG 缓存。
_ICON_BODIES: Dict[str, str] = {
    'video':     '<rect x="3" y="5" width="13" height="14" rx="2.5"/>'
                 '<path d="M16 10.5l5-3v9l-5-3z"/>',
    'image':     '<rect x="3" y="4" width="18" height="16" rx="2.5"/>'
                 '<circle cx="8.5" cy="9.5" r="1.6"/>'
                 '<path d="M21 15.5l-4.5-4.5L8 20"/>',
    'audio':     '<path d="M9 18V6l10-2v12"/>'
                 '<circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/>',
    'history':   '<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1"/><path d="M3.5 4.5v4h4"/>'
                 '<path d="M12 7.5V12l3 2"/>',
    'check':     '<path d="M4.5 12.5l5 5L19.5 7"/>',
    'chevron-down':  '<path d="M6 9.5l6 6 6-6"/>',
    'chevron-up':    '<path d="M6 14.5l6-6 6 6"/>',
    'chevron-right': '<path d="M9.5 6l6 6-6 6"/>',
    'folder':    '<path d="M3 7a2 2 0 0 1 2-2h3.6l2 2H19a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5'
                 'a2 2 0 0 1-2-2z"/>',
    'upload':    '<path d="M12 15.5V4"/><path d="M7.5 8.5L12 4l4.5 4.5"/>'
                 '<path d="M4 16.5v2A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5v-2"/>',
    'info':      '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5"/>'
                 '<path d="M12 7.6v.4"/>',
    'close':     '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    'refresh':   '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4.5H15"/>',
    'trash':     '<path d="M4 7h16"/><path d="M9.5 7V5h5v2"/>'
                 '<path d="M6.5 7l.9 12h9.2l.9-12"/>',
    'external':  '<path d="M14 4h6v6"/><path d="M20 4l-8.5 8.5"/>'
                 '<path d="M18 13.5V18a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4.5"/>',
    'search':    '<circle cx="11" cy="11" r="6"/><path d="M19.5 19.5L15.5 15.5"/>',
    'sun':       '<circle cx="12" cy="12" r="4"/>'
                 '<path d="M12 2.5v2M12 19.5v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4'
                 'M2.5 12h2M19.5 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    'moon':      '<path d="M20 14.2A8.3 8.3 0 0 1 9.8 4 7.2 7.2 0 1 0 20 14.2z"/>',
    'sidebar':   '<rect x="3" y="4.5" width="18" height="15" rx="2.5"/><path d="M9 4.5v15"/>',
    'window':    '<rect x="3" y="4.5" width="18" height="15" rx="2.5"/><path d="M3 9h18"/>',
    'power':     '<path d="M12 4v8"/><path d="M7.8 6.2a7.5 7.5 0 1 0 8.4 0"/>',
    'play':      '<path d="M8 5.5l11 6.5-11 6.5z"/>',
    'pause':     '<path d="M9 5.5v13"/><path d="M15 5.5v13"/>',
    'scissors':  '<circle cx="6.5" cy="17.5" r="2.5"/><circle cx="17.5" cy="17.5" r="2.5"/>'
                 '<path d="M8.5 15.7L19 4"/><path d="M15.5 15.7L5 4"/>',
    'log':       '<path d="M5 7.5l4 4-4 4"/><path d="M12 15.5h7"/>',
    'warning':   '<path d="M12 4.5l8.5 15h-17z"/><path d="M12 10v4"/>'
                 '<path d="M12 17.2v.3"/>',
    'plus':      '<path d="M12 5v14M5 12h14"/>',
    'stack':     '<path d="M12 3.5l8.5 4.5-8.5 4.5-8.5-4.5z"/><path d="M3.5 12.5l8.5 4.5 8.5-4.5"/>',
    'link':      '<path d="M9.5 14.5l5-5"/>'
                 '<path d="M11 6.5l1-1a3.8 3.8 0 0 1 5.5 5.5l-1 1"/>'
                 '<path d="M13 17.5l-1 1a3.8 3.8 0 0 1-5.5-5.5l1-1"/>',
    'settings':  '<circle cx="12" cy="12" r="3"/>'
                 '<path d="M12 3.5v2.2M12 18.3v2.2M3.5 12h2.2M18.3 12h2.2'
                 'M6 6l1.6 1.6M16.4 16.4L18 18M6 18l1.6-1.6M16.4 7.6L18 6"/>',
}

# 图标配色变体：variant → token key
ICON_VARIANTS: Dict[str, str] = {
    'muted':    'text_secondary',
    'fg':       'text',
    'accent':   'accent_fill',
    'onaccent': 'text_on_accent',
    'onsc':     'text',
    'error':    'critical',
    'success':  'success',
}

_SVG_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
    'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
)


def render_icon_svgs(tokens: Dict[str, str]) -> Dict[str, str]:
    """按当前主题色在内存生成全部 SVG 图标（不落盘；供隔离模式 / 自检校验）。"""
    svgs: Dict[str, str] = {}
    for name, body in _ICON_BODIES.items():
        for variant, token_key in ICON_VARIANTS.items():
            color = tokens.get(token_key, '#888888')
            svgs[f'{name}-{variant}.svg'] = _SVG_TEMPLATE.format(
                color=color, body=body)
    return svgs


def render_icons(tokens: Dict[str, str], out_dir: Path) -> Path:
    """把图标集按当前主题色渲染成 SVG 缓存，返回目录。

    只在内容变化时写盘，主题切换的额外开销可忽略。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for filename, svg in render_icon_svgs(tokens).items():
        path = out_dir / filename
        try:
            if path.exists() and path.read_text(encoding='utf-8') == svg:
                continue
            path.write_text(svg, encoding='utf-8')
        except OSError as e:  # 缓存目录不可写时降级：图标缺失不影响功能
            logger.debug(f"icon cache write failed: {e}")
            return out_dir
    return out_dir


class ThemeManager:
    """WinUI 双主题管理器 —— 热切换、QSS 渲染、偏好持久化。"""

    THEMES = {'dark': DARK_TOKENS, 'light': LIGHT_TOKENS}
    _LOG_COLORS = {'dark': LOG_COLORS_MD3, 'light': LOG_COLORS_MD3_LIGHT}
    DEFAULT_THEME = 'light'      # 蓝白主色调：默认浅色

    def __init__(self, app, root: Path, *, isolated: bool = False):
        self._app = app
        self._root = Path(root)
        self._template_path = self._root / "gui" / "styles" / "material.qss"
        self._isolated = bool(isolated)
        self._pref_path: Optional[Path] = None
        self._icon_root: Optional[Path] = None
        self._icon_svgs: Dict[str, str] = {}
        self._current = self.DEFAULT_THEME
        if not self._isolated:
            # 偏好与图标缓存写在运行时数据目录（程序目录不可写时自动回落用户目录，
            # 见 core.paths）；Windows 上仍是 <程序目录>/history。
            data_dir = app_paths.history_dir()
            self._pref_path = data_dir / ".theme_pref"
            self._icon_root = data_dir / ".icons"
            self._current = self._load_pref()
        self._glass_background = False
        self._template = ""
        self._icon_dir: Optional[Path] = None
        if self._template_path.exists():
            self._template = self._template_path.read_text(encoding='utf-8')

    # ── 只读属性 ──
    @property
    def current(self) -> str:
        return self._current

    @property
    def tokens(self) -> Dict[str, str]:
        return self.THEMES[self._current]

    @property
    def log_colors(self) -> Dict[str, str]:
        return self._LOG_COLORS[self._current]

    @property
    def icon_dir(self) -> Optional[Path]:
        return self._icon_dir

    # ── 图标 ──
    def icon_path(self, name: str, variant: str = 'muted') -> str:
        """返回图标 SVG 的绝对路径（主题切换后需重新取用）。"""
        if self._icon_dir is None:
            return ''
        return str(self._icon_dir / f'{name}-{variant}.svg')

    def _ensure_icons(self):
        if self._isolated:
            # 隔离模式（打包自检）：只在内存渲染 SVG，不创建 history/.icons
            self._icon_svgs = render_icon_svgs(self.tokens)
            self._icon_dir = None
            return
        icon_root = self._icon_root
        if icon_root is None:
            return
        try:
            self._icon_dir = render_icons(self.tokens, icon_root / self._current)
        except OSError:
            # 图标根在 history/ 下（已按 paths 回落用户目录）；只有渲染/写入
            # 异常时才退到用户数据目录，绝不写系统临时目录。
            fallback = app_paths.user_data_dir() / 'icons' / self._current
            self._icon_dir = render_icons(self.tokens, fallback)

    def verify_icons(self) -> bool:
        """校验当前主题的 SVG 图标能被 Qt 解析（供打包自检；不写盘）。

        Returns:
            bool: True 表示全部图标有效；缺图标 / 无法渲染返回 False
        """
        if self._icon_svgs:
            svgs = dict(self._icon_svgs)
        elif self._icon_dir is not None:
            try:
                svgs = {
                    path.name: path.read_text(encoding='utf-8')
                    for path in self._icon_dir.glob('*.svg')
                }
            except OSError:
                return False
        else:
            return False
        if not svgs:
            return False
        try:
            from PyQt6.QtCore import QByteArray
            from PyQt6.QtSvg import QSvgRenderer
        except ImportError:
            return False
        for svg in svgs.values():
            if not svg:
                return False
            renderer = QSvgRenderer(QByteArray(svg.encode('utf-8')))
            if not renderer.isValid():
                return False
        return True

    # ── 主题切换 ──
    def qss_text(self) -> str:
        """渲染当前主题的 QSS 文本（**不**把它应用到整个应用上）。

        独立出来便于测试：用例可以只给某个控件 ``setStyleSheet(qss_text())``，
        避免影响同一进程里其它 GUI 用例的渲染结果。
        """
        if not self._template:
            return ''
        tokens = dict(self.tokens)
        icons_root = self._icon_dir or self._icon_root or (self._root / '.icons')
        tokens['icons_dir'] = icons_root.as_posix()
        # 字体栈按平台注入（Windows 前缀与改造前一致，Linux/macOS 追加 CJK 回退）
        tokens['font_family'] = gui_font_family_token()
        tokens['font_mono'] = monospace_font_family_token()
        # 控件最小高度同样按平台注入：QSS 的 min-height 会在 polish 时覆盖
        # setMinimumHeight，跨平台增高必须写进样式表（Windows 值不变）
        tokens.update(D.qss_min_heights())
        if self._glass_background:
            # 自定义壁纸开启时，页面 / 侧栏 / 卡片改成半透明，让壁纸透出；
            # 控件本身保持实色，确保输入与文字对比度。QSS 仍然只由 token 组成。
            def _alpha(key: str, alpha: float) -> str:
                r, g, b = _hex_to_rgb(tokens[key])
                return f"rgba({r},{g},{b},{alpha:.2f})"
            tokens['page_bg'] = 'rgba(0,0,0,0)'
            tokens['sidebar_bg'] = _alpha('sidebar_bg', 0.62)
            tokens['statusbar_bg'] = _alpha('statusbar_bg', 0.74)
            tokens['card'] = _alpha('card', 0.86)
            tokens['card_secondary'] = _alpha('card_secondary', 0.72)
        return self._template.format(**tokens)

    def set_glass_background(self, enabled: bool):
        """自定义壁纸的「玻璃」半透明表面模式（与主题一起保持生效）。"""
        enabled = bool(enabled)
        if enabled == self._glass_background:
            return
        self._glass_background = enabled
        self.load_theme(self._current)

    def load_theme(self, name: str):
        if name not in self.THEMES:
            logger.warning(f"Unknown theme: {name}")
            return
        self._current = name
        self._ensure_icons()
        qss = self.qss_text()
        if qss:
            self._app.setStyleSheet(qss)
        self._save_pref()

    def toggle(self):
        self.load_theme('light' if self._current == 'dark' else 'dark')

    def color(self, key: str) -> str:
        return self.tokens.get(key, '#000000')

    def rgba(self, color_key: str, alpha_key: str) -> str:
        """Build rgba(r,g,b,alpha) from hex color + alpha float token."""
        hex_color = self.tokens.get(color_key, '#FFFFFF')
        alpha = float(self.tokens.get(alpha_key, '1.0'))
        r, g, b = _hex_to_rgb(hex_color)
        return f"rgba({r},{g},{b},{alpha:.2f})"

    # ── 偏好持久化 ──
    def _load_pref(self) -> str:
        pref_path = self._pref_path
        if pref_path is None:
            return self.DEFAULT_THEME
        try:
            if pref_path.exists():
                data = json.loads(pref_path.read_text(encoding='utf-8'))
                name = data.get('theme', self.DEFAULT_THEME)
                if name in self.THEMES:
                    return name
        except (json.JSONDecodeError, OSError, TypeError, AttributeError):
            pass
        return self.DEFAULT_THEME

    def _save_pref(self):
        pref_path = self._pref_path
        if pref_path is None:
            return
        try:
            pref_path.parent.mkdir(parents=True, exist_ok=True)
            pref_path.write_text(
                json.dumps({'theme': self._current}), encoding='utf-8'
            )
        except OSError as e:
            logger.debug(f"Failed to save theme pref: {e}")


def format_log_html(level: str, message: str) -> str:
    import html
    tm = get_theme()
    if tm is not None:
        colors = tm.log_colors
        color = colors.get(level, tm.tokens.get('text_secondary', '#a6adc8'))
    else:
        color = LOG_COLORS.get(level, '#a6adc8')
    dot = LOG_DOT.get(level, '○')
    escaped_msg = html.escape(message)
    return f'<span style="color:{color}">{dot}</span> {escaped_msg}'


def format_log_html_md3(level: str, message: str, theme_manager: ThemeManager) -> str:
    import html
    colors = theme_manager.log_colors
    color = colors.get(level, theme_manager.tokens.get('text_secondary', '#a6adc8'))
    dot = LOG_DOT.get(level, '○')
    escaped_msg = html.escape(message)
    return f'<span style="color:{color}">{dot}</span> {escaped_msg}'


# singleton — set by main.py after ThemeManager created
_theme_manager: Optional[ThemeManager] = None


def get_theme() -> Optional[ThemeManager]:
    return _theme_manager


def set_theme(tm: ThemeManager):
    global _theme_manager
    _theme_manager = tm
