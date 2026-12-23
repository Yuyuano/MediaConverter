"""GUI 共享标签表（GPU 厂商 / 码率控制）。

同一份枚举文案此前在 ``main_window.py``、``param_panel.py``、``edit_page.py``
各写了一遍；集中到这里，新增厂商 / 码率模式只改一处。
"""

#: 识别不到具体型号时的厂商展示名（macOS VideoToolbox / Linux VAAPI 也要认识）
GPU_VENDOR_LABELS = {
    'nvidia': 'NVIDIA',
    'amd': 'AMD',
    'intel': 'Intel',
    'apple': 'Apple (VideoToolbox)',
    'vaapi': 'Intel/AMD (VAAPI)',
}

#: 码率控制模式 → 中文标签（仅硬件编码生效）
RATE_CONTROL_LABELS = {
    'vbr': 'VBR（可变码率）',
    'cbr': 'CBR（固定码率）',
    'cq': 'CQ（恒定质量）',
    'cqp': 'CQP（恒定 QP）',
}


def rate_control_label(value: str) -> str:
    """码率控制值 → 中文标签；未知值回退大写形式。"""
    text = str(value or '')
    return RATE_CONTROL_LABELS.get(text, text.upper())
