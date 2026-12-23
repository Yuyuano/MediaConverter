"""码率控制 / lookahead 三元组的共享装配（P2 GUI #19）。

转换页（``ParamPanel``）、剪辑页导出设置、批量对话框此前各自复制一份
「自动 + RATE_CONTROLS 选项 + 前瞻帧范围 / 联动」；文案与取值来自
``core.options.RATE_CONTROLS`` 与 ``gui.labels``。这里只统一「填项 + 范围 +
联动」，布局仍由各页面按自己的表单结构摆放（避免改变既有控件层级）。
"""
from PyQt6.QtWidgets import QCheckBox, QComboBox, QSpinBox

from core.options import MAX_LOOKAHEAD, RATE_CONTROLS
from gui import design as D
from gui.labels import rate_control_label

#: 默认码率控制提示（仅硬件编码生效）
RATE_CONTROL_TOOLTIP = "仅硬件编码生效；CBR / VBR 优先使用码率，其余使用质量值"
#: 默认 lookahead 提示
LOOKAHEAD_TOOLTIP = "硬件编码的前瞻帧数（NVENC / QSV / AMF）；软件 x264/x265 同样支持"
#: lookahead 默认帧数
DEFAULT_LOOKAHEAD = 16


def configure_rate_control(combo: QComboBox, check_lookahead: QCheckBox,
                           spin_lookahead: QSpinBox, *,
                           tooltip: str = RATE_CONTROL_TOOLTIP,
                           lookahead_tooltip: str = LOOKAHEAD_TOOLTIP,
                           default_lookahead: int = DEFAULT_LOOKAHEAD):
    """给页面已建好的三个控件填项、设范围与联动（不改变所在布局）。"""
    combo.addItem("自动（跟随质量 / 码率）", "")
    for value in RATE_CONTROLS:
        combo.addItem(rate_control_label(value), value)
    if tooltip:
        combo.setToolTip(tooltip)
    if lookahead_tooltip:
        check_lookahead.setToolTip(lookahead_tooltip)
    spin_lookahead.setRange(0, MAX_LOOKAHEAD)
    spin_lookahead.setValue(default_lookahead)
    spin_lookahead.setSuffix(" 帧")
    spin_lookahead.setEnabled(False)
    D.apply_control_height(spin_lookahead, D.H_INPUT)
    check_lookahead.toggled.connect(spin_lookahead.setEnabled)
