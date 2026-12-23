#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 后台业务层：ffmpeg 初始化、媒体探测、单文件/批量转换、命令预览

分层约定（照 ``D:\\局域网扫描\\src\\tui\\worker.py``）：

- 本模块**只做业务**：不 import ``textual``、不碰任何 widget、不调用
  ``call_from_thread``；UI 线程通过 :class:`Events` 回调拿到进度与日志，
  由 ``app.py`` 负责投递到界面。
- 所有函数都是阻塞实现，必须在 ``@work(thread=True)`` 工作线程中调用；
  唯一例外是纯字符串/路径计算（``output_path`` / ``build_options`` 等），
  UI 线程可安全直调。
- 复用 ``core/``：``MediaConverter`` / ``ConvertOptions`` / ``ConversionQueue``
  / ``validators``；``core/`` 一行不改。

UI 传入的原始值（``ConvertRequest.options``）键名见 :func:`build_options`。
"""

import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from core import platform_compat as pc
from core.constants import AUDIO_EXTS, IMAGE_EXTS, VIDEO_EXTS
from core.options import ConvertOptions, MAX_LOOKAHEAD, RATE_CONTROLS
from core.queue import ConversionQueue
from core.validators import parse_size, validate_output_dir

from .i18n import get_language, t

logger = logging.getLogger('MediaConverter')

# 媒体类型（与 GUI 的页面顺序一致）
MEDIA_TYPES = ('video', 'image', 'audio')

# 各媒体类型可选输出格式（扩展名，不带点）
FORMATS: Dict[str, Tuple[str, ...]] = {
    'video': ('mp4', 'avi', 'mkv', 'mov', 'webm', 'gif'),
    'image': ('jpg', 'png', 'webp', 'bmp'),
    'audio': ('mp3', 'wav', 'aac', 'flac', 'ogg', 'wma', 'm4a'),
}

# 分辨率预设：(取值, 中文, English)。像素尺寸统一由 core.validators.parse_size 解析，
# 不要在这里另建映射表（历史上同一个「4K→3840×2160」在 GUI 与 TUI 各写过一份）
RESOLUTION_CHOICES: Tuple[Tuple[str, str, str], ...] = (
    ('', '原始尺寸', 'Original size'),
    ('4K', '4K (3840×2160)', '4K (3840×2160)'),
    ('1080p', '1080p (1920×1080)', '1080p (1920×1080)'),
    ('720p', '720p (1280×720)', '720p (1280×720)'),
    ('480p', '480p (854×480)', '480p (854×480)'),
    ('custom', '自定义', 'Custom'),
)

# 码率控制：(取值, 中文, English)。**取值与顺序来自 core.options.RATE_CONTROLS**，
# 这里只补文案，不要在界面层再写死 {"vbr","cbr","cq","cqp"}。
RATE_CONTROL_LABELS: Dict[str, Tuple[str, str]] = {
    'vbr': ('VBR（可变码率）', 'VBR'),
    'cbr': ('CBR（恒定码率）', 'CBR'),
    'cq': ('CQ（恒定质量）', 'CQ'),
    'cqp': ('CQP（恒定 QP）', 'CQP'),
}

RATE_CONTROL_CHOICES: Tuple[Tuple[str, str, str], ...] = (
    ('', '自动', 'Auto'),
) + tuple(
    (value,) + RATE_CONTROL_LABELS.get(value, (value.upper(), value.upper()))
    for value in RATE_CONTROLS
)

# 视频编码器：(取值, 中文, English)；空值表示交给 FFmpeg 默认
CODEC_CHOICES: Tuple[Tuple[str, str, str], ...] = (
    ('', '自动', 'Auto'),
    ('libx264', 'H.264 (libx264)', 'H.264 (libx264)'),
    ('libx265', 'H.265 (libx265)', 'H.265 (libx265)'),
    ('libvpx-vp9', 'VP9 (libvpx-vp9)', 'VP9 (libvpx-vp9)'),
    ('libvpx', 'VP8 (libvpx)', 'VP8 (libvpx)'),
    ('libxvid', 'Xvid (libxvid)', 'Xvid (libxvid)'),
    ('mpeg2video', 'MPEG-2', 'MPEG-2'),
    ('wmv2', 'WMV2', 'WMV2'),
)

# 编码预设：(取值, 中文, English)
PRESET_CHOICES: Tuple[Tuple[str, str, str], ...] = (
    ('', '默认', 'Default'),
    ('ultrafast', 'ultrafast（最快）', 'ultrafast'),
    ('superfast', 'superfast', 'superfast'),
    ('veryfast', 'veryfast', 'veryfast'),
    ('faster', 'faster', 'faster'),
    ('fast', 'fast', 'fast'),
    ('medium', 'medium', 'medium'),
    ('slow', 'slow（更小体积）', 'slow'),
    ('slower', 'slower', 'slower'),
    ('veryslow', 'veryslow（最小体积）', 'veryslow'),
)

# 音频编码器：(取值, 中文, English)
AUDIO_CODEC_CHOICES: Tuple[Tuple[str, str, str], ...] = (
    ('', '自动', 'Auto'),
    ('aac', 'AAC', 'AAC'),
    ('libmp3lame', 'MP3 (libmp3lame)', 'MP3 (libmp3lame)'),
    ('libopus', 'Opus (libopus)', 'Opus (libopus)'),
    ('libvorbis', 'Vorbis (libvorbis)', 'Vorbis (libvorbis)'),
    ('flac', 'FLAC', 'FLAC'),
    ('pcm_s16le', 'PCM 16-bit', 'PCM 16-bit'),
    ('wmav2', 'WMA v2', 'WMA v2'),
    ('copy', '复制（不重编码）', 'Copy (no re-encode)'),
)

# 音频码率选项（空值表示自动）
AUDIO_BITRATE_CHOICES: Tuple[str, ...] = ('', '64k', '96k', '128k', '192k', '256k', '320k')

# 旋转选项：(取值, 中文, English)
ROTATE_CHOICES: Tuple[Tuple[str, str, str], ...] = (
    ('', '不旋转', 'No rotation'),
    ('90', '顺时针 90°', '90° clockwise'),
    ('270', '逆时针 90°（270°）', '90° counter-clockwise (270°)'),
)

# 阶段文案：(中文, English)；``install`` 阶段按平台单独生成（见 phase_label）
_PHASE_LABELS: Dict[str, Tuple[str, str]] = {
    'init': ('正在初始化 FFmpeg…', 'Initializing FFmpeg…'),
    'probe': ('正在读取文件信息…', 'Reading file info…'),
    'convert': ('正在转换…', 'Converting…'),
    'batch': ('批量转换中…', 'Batch converting…'),
    'crop': ('正在检测黑边…', 'Detecting crop area…'),
    'done': ('完成', 'Done'),
    'cancelled': ('已取消', 'Cancelled'),
    'failed': ('失败', 'Failed'),
    'idle': ('就绪', 'Ready'),
}


def phase_label(phase: str) -> str:
    """
    返回阶段文案（中英成对）

    Args:
        phase: 阶段标识（init / install / probe / convert / batch / crop …）

    Returns:
        str: 当前语言的阶段文案；未知阶段原样返回
    """
    key = str(phase or '')
    if key == 'install':
        # 只有 Windows 能应用内自动安装（winget）；其它平台不会进入该阶段，
        # 但文案仍按平台区分，避免英文/中文界面出现不存在的 winget 说法。
        if pc.IS_WINDOWS:
            return t('正在通过 winget 安装 FFmpeg…', 'Installing FFmpeg via winget…')
        return t('正在安装 FFmpeg…', 'Installing FFmpeg…')
    pair = _PHASE_LABELS.get(key)
    return t(pair[0], pair[1]) if pair else key


# ---------------------------------------------------------------- GPU 状态文案

# GPU 检测原因码 → (中文, English)；键与 ``core.ffmpeg.GPU_*`` 常量一致
_GPU_REASON_PAIRS: Dict[str, Tuple[str, str]] = {
    'ok': ('硬件编码可用', 'hardware encoding available'),
    'no_hardware': ('未检测到可用的显卡硬件编码',
                    'no usable GPU hardware encoding detected'),
    'encoder_missing': ('当前 FFmpeg 未包含对应的硬件编码器',
                        'the current FFmpeg build lacks the matching hardware encoder'),
    'driver_too_old': ('显卡驱动版本过旧', 'the graphics driver is too old'),
    'driver_missing': ('显卡驱动未安装或无法加载',
                       'the graphics driver is missing or cannot be loaded'),
    'runtime_missing': ('硬件编码运行库缺失',
                        'the hardware encoding runtime is missing'),
    'verify_failed': ('硬件编码实测失败',
                      'the hardware encoder failed a real test encode'),
}

# 未知原因码的兜底文案：(中文, English)
_GPU_UNKNOWN_REASON: Tuple[str, str] = ('原因未知', 'unknown reason')

# 没有硬件编码时的统一结论：(中文, English)
_GPU_SOFTWARE_MESSAGE: Tuple[str, str] = (
    '未检测到可用的显卡硬件编码，使用 CPU 编码',
    'No usable GPU encoding detected; using CPU',
)

# 厂商 / 硬件类型 → (硬件编码家族名, 中文展示名, English 展示名)
# core 的硬件探测会随平台扩展（macOS VideoToolbox、Linux VAAPI）；这里对
# 已知厂商给出专有名词与中英成对标签，未列出的类型由 encoder 推导 / ``GPU``
# 兜底，保证文案函数不会因为新硬件名而抛异常。
# Windows 三种厂商的中英标签完全相同，文案逐字不变。
_GPU_VENDORS: Dict[str, Tuple[str, str, str]] = {
    'nvidia': ('NVENC', 'NVIDIA', 'NVIDIA'),
    'amd': ('AMF', 'AMD', 'AMD'),
    'intel': ('QSV', 'Intel', 'Intel'),
    'apple': ('VideoToolbox', 'Apple (VideoToolbox)', 'Apple (VideoToolbox)'),
    'videotoolbox': ('VideoToolbox', 'Apple (VideoToolbox)', 'Apple (VideoToolbox)'),
    'vaapi': ('VAAPI', 'VAAPI 硬件编码', 'VAAPI hardware encoding'),
}

# 硬件编码器名 → 家族名与中英展示名（core.ffmpeg 的 encoder 字段）
# 用途：硬件类型未知时优先按实际编码器给出可读标签（encoder 优先）。
_GPU_ENCODER_FAMILIES: Dict[str, Tuple[str, str, str]] = {
    'h264_videotoolbox': ('VideoToolbox', 'Apple (VideoToolbox)', 'Apple (VideoToolbox)'),
    'hevc_videotoolbox': ('VideoToolbox', 'Apple (VideoToolbox)', 'Apple (VideoToolbox)'),
    'h264_vaapi': ('VAAPI', 'VAAPI 硬件编码', 'VAAPI hardware encoding'),
    'hevc_vaapi': ('VAAPI', 'VAAPI 硬件编码', 'VAAPI hardware encoding'),
    'av1_vaapi': ('VAAPI', 'VAAPI 硬件编码', 'VAAPI hardware encoding'),
    'h264_nvenc': ('NVENC', 'NVIDIA', 'NVIDIA'),
    'hevc_nvenc': ('NVENC', 'NVIDIA', 'NVIDIA'),
    'av1_nvenc': ('NVENC', 'NVIDIA', 'NVIDIA'),
    'h264_amf': ('AMF', 'AMD', 'AMD'),
    'hevc_amf': ('AMF', 'AMD', 'AMD'),
    'av1_amf': ('AMF', 'AMD', 'AMD'),
    'h264_qsv': ('QSV', 'Intel', 'Intel'),
    'hevc_qsv': ('QSV', 'Intel', 'Intel'),
    'av1_qsv': ('QSV', 'Intel', 'Intel'),
}

# 系统级硬件编码（macOS VideoToolbox / Linux VAAPI）：没有可单独更新的
# 「显卡驱动」，给用户的是系统升级 / 驱动栈安装建议。
_GPU_SYSTEM_HW_TYPES = ('apple', 'videotoolbox', 'vaapi')

# 识别不出具体厂商时的显卡展示名
_GPU_GENERIC_NAME = 'GPU'

# 修复前自动回退 CPU 的说明（各原因共用的最后一条建议）
_GPU_CPU_FALLBACK: Tuple[str, str] = (
    '修复前程序会自动使用 CPU 编码，转换仍可正常完成（只是速度较慢）',
    'Until then the app falls back to CPU encoding; conversions still work, just slower',
)


def _gpu_dict(status: object) -> Dict:
    """
    把 GPUStatus（或同名字典）安全地转成普通字典

    只接受 ``dict`` 或带 ``as_dict()`` 的 dataclass；其它输入（None / 字符串 /
    MagicMock / 缺字段）一律返回空字典，保证文案函数永不抛异常。

    Args:
        status: GPUStatus 实例、字典或任意其它值

    Returns:
        Dict: GPU 状态字典；无法识别时返回空字典
    """
    if isinstance(status, dict):
        return status
    to_dict = getattr(status, 'as_dict', None)
    if not callable(to_dict):
        return {}
    try:
        data = to_dict()
    except (AttributeError, TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _gpu_text(status: Dict, key: str) -> str:
    """
    读取 GPU 状态字典中的去空白字符串字段

    Args:
        status: GPU 状态字典
        key: 字段名

    Returns:
        str: 字段文本；None / 缺字段 / 非字符串时返回空串
    """
    value = status.get(key)
    if value is None:
        return ''
    return str(value).strip()


def _gpu_display_pair(status: Dict) -> Tuple[str, str]:
    """
    显卡展示名的中英成对文案：真实型号 → 厂商标签 → encoder 家族 → 'GPU'

    core 的 ``GPUStatus`` 会随平台给出新的 ``hardware_type``（macOS ``apple``、
    Linux ``vaapi``）。这里对已知厂商给出中英成对标签；硬件类型未知时优先
    按 ``encoder``（如 ``h264_videotoolbox`` / ``h264_vaapi``）推导，最后
    兜底 ``GPU``，保证新平台与未来硬件都不会出现空白或异常。

    Args:
        status: GPU 状态字典

    Returns:
        Tuple[str, str]: (中文展示名, English 展示名)
    """
    name = _gpu_text(status, 'hardware_name')
    if name:
        return (name, name)
    vendor = _GPU_VENDORS.get(_gpu_text(status, 'hardware_type').lower())
    if vendor is not None:
        return (vendor[1], vendor[2])
    # 硬件类型未知 / 未来平台：优先按实际编码器给标签（encoder 优先）
    family = _GPU_ENCODER_FAMILIES.get(_gpu_text(status, 'encoder').lower())
    if family is not None:
        return (family[1], family[2])
    return (_GPU_GENERIC_NAME, _GPU_GENERIC_NAME)


def gpu_display_label(status: Optional[Dict]) -> str:
    """
    当前界面语言的显卡展示名（供 App 的阶段文案复用）

    Args:
        status: GPU 状态字典（``GPUStatus.as_dict()``）

    Returns:
        str: 展示名；输入非法时返回 ``GPU``
    """
    zh, en = _gpu_display_pair(_gpu_dict(status))
    return t(zh, en)


def gpu_reason_pair(reason: str) -> Tuple[str, str]:
    """
    把 GPU 检测原因码转成中英成对文案

    Args:
        reason: 原因码（``ok`` / ``no_hardware`` / ``driver_too_old`` …）

    Returns:
        Tuple[str, str]: (中文, English)；未知原因时返回通用文案
    """
    key = str(reason or '').strip().lower()
    return _GPU_REASON_PAIRS.get(key, _GPU_UNKNOWN_REASON)


def gpu_status_message(status: Optional[Dict]) -> Tuple[str, str]:
    """
    把 GPU 检测结论整理成一行中英成对状态文案

    - 硬件编码可用 → ``GPU 加速: <名称>``
    - 检测到显卡但不可用 → ``检测到 <名称>，但硬件编码不可用：<原因>。已改用 CPU 编码``
    - 没有可用显卡 → ``未检测到可用的显卡硬件编码，使用 CPU 编码``
    - 输入为 None / 空 / 非字典 → 与「没有可用显卡」相同（安全兜底）

    Args:
        status: GPU 状态字典（``GPUStatus.as_dict()``）

    Returns:
        Tuple[str, str]: (中文, English)
    """
    data = _gpu_dict(status)
    if not data:
        return _GPU_SOFTWARE_MESSAGE

    name_zh, name_en = _gpu_display_pair(data)
    if bool(data.get('usable')):
        return (f'GPU 加速: {name_zh}', f'GPU acceleration: {name_en}')

    if _gpu_text(data, 'hardware_type'):
        reason_zh, reason_en = gpu_reason_pair(_gpu_text(data, 'reason'))
        return (
            f'检测到 {name_zh}，但硬件编码不可用：{reason_zh}。已改用 CPU 编码',
            f'Detected {name_en}, but hardware encoding is unavailable: {reason_en}. '
            f'Falling back to CPU encoding',
        )
    return _GPU_SOFTWARE_MESSAGE


def _gpu_system_advice(hardware_type: str, reason: str, driver: str) -> List[Tuple[str, str]]:
    """
    系统级硬件编码（macOS VideoToolbox / Linux VAAPI）的修复建议

    这类硬件编码由操作系统或驱动栈提供，没有可单独下载的「显卡驱动」，
    因此文案指向系统升级 / 驱动栈安装，而不是 Windows 的驱动更新。

    Args:
        hardware_type: 硬件类型标识（``apple`` / ``videotoolbox`` / ``vaapi``）
        reason: 检测原因码（字符串集合与 core 保持一致）
        driver: 当前驱动版本（可为空）

    Returns:
        List[Tuple[str, str]]: 1-2 条建议，(中文, English)
    """
    driver_note_zh = f'（当前驱动 {driver}）' if driver else ''
    driver_note_en = f' (current driver {driver})' if driver else ''

    if hardware_type == 'vaapi':
        if reason == 'encoder_missing':
            first = (
                '当前 FFmpeg 未包含 VAAPI 硬件编码器，请换用系统包管理器安装的 FFmpeg，'
                '或把 FFMPEG_PATH 指向它',
                'The current FFmpeg build has no VAAPI encoder; use the FFmpeg from your '
                'package manager, or point FFMPEG_PATH at it',
            )
        elif reason == 'runtime_missing':
            first = (
                '系统缺少 VAAPI 运行库（例如 intel-media-va-driver / mesa-va-drivers），'
                '安装后重启程序' + driver_note_zh,
                'The VAAPI runtime is missing (e.g. intel-media-va-driver / mesa-va-drivers); '
                'install it and restart the app' + driver_note_en,
            )
        else:
            first = (
                '请安装或更新系统的 VAAPI 驱动栈（libva 与显卡驱动）后重启程序'
                + driver_note_zh,
                'Install or update the system VAAPI stack (libva and the GPU driver), '
                'then restart the app' + driver_note_en,
            )
        return [first, _GPU_CPU_FALLBACK]

    # macOS VideoToolbox：由系统提供，升级 macOS 即升级编码实现
    if reason == 'encoder_missing':
        first = (
            '当前 FFmpeg 未包含 VideoToolbox 硬件编码器，请换用系统包管理器安装的 FFmpeg，'
            '或把 FFMPEG_PATH 指向它',
            'The current FFmpeg build has no VideoToolbox encoder; use the FFmpeg from '
            'your package manager, or point FFMPEG_PATH at it',
        )
    elif reason in ('driver_too_old', 'driver_missing', 'runtime_missing'):
        first = (
            '请升级 macOS 系统版本后重启程序（VideoToolbox 随系统更新）',
            'Upgrade macOS, then restart the app (VideoToolbox ships with the OS)',
        )
    else:
        first = (
            '请升级 macOS 系统版本后重启程序，或关闭「GPU 加速」改用 CPU 编码',
            'Upgrade macOS and restart the app, or turn off "GPU acceleration" '
            'and use CPU encoding',
        )
    return [first, _GPU_CPU_FALLBACK]


def gpu_advice_pairs(status: Optional[Dict]) -> List[Tuple[str, str]]:
    """
    由 GPU 检测结论生成 1-3 条可执行建议（中英成对）

    数字/名称一律取 ``status`` 里的实际值；``driver_version`` 为空时不会出现
    悬空的「驱动 」字样。没有显卡硬件、硬件编码可用或输入非法时返回空列表。

    Args:
        status: GPU 状态字典（``GPUStatus.as_dict()``）

    Returns:
        List[Tuple[str, str]]: 建议列表，(中文, English)
    """
    data = _gpu_dict(status)
    if not data or bool(data.get('usable')):
        return []

    reason = _gpu_text(data, 'reason').lower()
    if reason in ('', 'ok', 'no_hardware'):
        return []

    hardware_type = _gpu_text(data, 'hardware_type').lower()
    driver = _gpu_text(data, 'driver_version')
    required = _gpu_text(data, 'required_version')

    # macOS VideoToolbox / Linux VAAPI：系统级编码，建议与 Windows 驱动分开写
    if hardware_type in _GPU_SYSTEM_HW_TYPES:
        return _gpu_system_advice(hardware_type, reason, driver)

    vendor = _GPU_VENDORS.get(hardware_type)
    if vendor is not None:
        family, vendor_name_zh, vendor_name_en = vendor
        # 带前导空格：与中文/英文句子连写时自然分隔（'请安装或重装 NVIDIA 驱动'）
        zh_driver_phrase = f' {vendor_name_zh} 驱动'
        en_driver_phrase = f' {vendor_name_en} driver'
        zh_hw_phrase = f' {vendor_name_zh} 显卡驱动'
        en_hw_phrase = f' {vendor_name_en} graphics driver'
    else:
        # 未知厂商：先按 encoder 识别家族，仍识别不出时用通用「显卡驱动」措辞
        encoder_family = _GPU_ENCODER_FAMILIES.get(
            _gpu_text(data, 'encoder').lower())
        family = encoder_family[0] if encoder_family is not None else _GPU_GENERIC_NAME
        zh_driver_phrase = '显卡驱动'
        en_driver_phrase = ' graphics driver'
        zh_hw_phrase = '显卡驱动'
        en_hw_phrase = ' graphics driver'

    # 「（当前驱动 566.36）」这类补充说明只在有驱动版本时出现
    zh_driver_note = f'（当前驱动 {driver}）' if driver else ''
    en_driver_note = f' (current driver {driver})' if driver else ''

    if reason == 'driver_too_old':
        if required:
            first_zh = (f'{family} 需要{zh_driver_phrase} {required} 或更新版本，'
                        f'请更新显卡驱动后重启程序{zh_driver_note}')
            first_en = (f'{family} requires{en_driver_phrase} {required} or newer; '
                        f'update the driver and restart the app{en_driver_note}')
        else:
            first_zh = (f'{family} 需要更新版本的{zh_driver_phrase}，'
                        f'请更新显卡驱动后重启程序{zh_driver_note}')
            first_en = (f'{family} requires a newer{en_driver_phrase}; '
                        f'update the driver and restart the app{en_driver_note}')
        return [
            (first_zh, first_en),
            ('也可使用 7.x 及更早版本的 FFmpeg（设置 FFMPEG_PATH 指向它）以兼容当前驱动',
             'Alternatively use FFmpeg 7.x or older (point FFMPEG_PATH at it) for '
             'compatibility with the current driver'),
            _GPU_CPU_FALLBACK,
        ]

    if reason == 'driver_missing':
        return [
            (f'请安装或重装{zh_driver_phrase}后重启程序{zh_driver_note}',
             f'Install or reinstall the{en_driver_phrase}, '
             f'then restart the app{en_driver_note}'),
            _GPU_CPU_FALLBACK,
        ]

    if reason == 'runtime_missing':
        return [
            (f'请安装{zh_hw_phrase}运行库（更新显卡驱动即可）后重启程序{zh_driver_note}',
             f'Install the{en_hw_phrase} runtime (updating the driver is enough), '
             f'then restart the app{en_driver_note}'),
            _GPU_CPU_FALLBACK,
        ]

    if reason == 'encoder_missing':
        return [
            (f'当前 FFmpeg 未包含 {family} 硬件编码器，请换用带硬件编码器的 FFmpeg，'
             f'或把 FFMPEG_PATH 指向本机的 FFmpeg',
             f'The current FFmpeg build has no {family} encoder; use an FFmpeg build '
             f'with hardware encoders, or point FFMPEG_PATH at your local FFmpeg'),
            _GPU_CPU_FALLBACK,
        ]

    if reason == 'verify_failed':
        return [
            (f'请尝试更新{zh_driver_phrase}后重启程序{zh_driver_note}',
             f'Try updating the{en_driver_phrase}, then restart the app{en_driver_note}'),
            ('若仍然失败，可关闭「GPU 加速」开关，改用 CPU 编码',
             'If it still fails, turn off the "GPU acceleration" switch and use CPU encoding'),
            _GPU_CPU_FALLBACK,
        ]

    # 未知原因码：给出通用可执行建议（仍限定在 1-3 条内）
    return [
        (f'请更新{zh_driver_phrase}后重启程序{zh_driver_note}',
         f'Update the{en_driver_phrase}, then restart the app{en_driver_note}'),
        _GPU_CPU_FALLBACK,
    ]


# ---------------------------------------------------------------- core 日志过滤

# core 输出的中文 GPU 状态 / 建议日志前缀。TUI 在初始化后用中英成对文案重新
# 说明同一结论（见 app._write_gpu_report），所以这些行不再进日志面板：
# 界面只保留一段结论，英文界面也不会出现成段中文。
_CORE_GPU_DROP_PREFIXES: Tuple[str, ...] = (
    '未检测到可用的显卡硬件编码',
    'GPU 硬件编码可用',
    'GPU 状态:',
    'GPU 加速: ',
    '显卡: ',
    '已自动使用 CPU 软件编码',
    'GPU 硬件加速转换失败，自动改用 CPU 重试',
    '解决办法一',
    '解决办法二',
    '当前 FFmpeg 的 ',
    '本机识别到 ',
    '在修复前',
    '修复前',
    '也可使用 7.x',
    'FFmpeg 原始错误:',
    '请安装/重装显卡驱动后重启本程序',
    '请更新显卡驱动（AMD',
    '请换用包含 nvenc',
    '请更新显卡驱动后重启程序',
)

# core 的 GPU 结论行形如「检测到 <型号>，但…硬件编码不可用」：
# 前缀 + 关键词双重判定，避免误伤其它以「检测到」开头的中文日志。
_CORE_GPU_DETECT_PREFIX = '检测到 '
_CORE_GPU_DETECT_KEYWORDS = ('硬件编码', '显卡驱动')

# core 转换期的 GPU 回退警告 → (日志前缀, 中文, English)
_CORE_GPU_LOCALIZE: Tuple[Tuple[str, str, str], ...] = (
    (
        'GPU 加速不可用，本次将使用 CPU 编码',
        'GPU 加速不可用，本次将使用 CPU 编码',
        'GPU acceleration unavailable; using CPU encoding for this conversion',
    ),
    (
        'GPU 硬件加速转换失败，已自动改用 CPU 重新转换',
        'GPU 硬件加速转换失败，已自动改用 CPU 重新转换…',
        'GPU hardware encoding failed; retrying with CPU…',
    ),
)


def is_core_gpu_noise(message: str) -> bool:
    """
    判断一行日志是否为 core 的中文 GPU 状态 / 建议输出

    这类内容已由 TUI 用中英成对文案输出（初始化结论 + 可执行建议），
    重复转发会在面板里出现两段结论，并让英文界面出现成段中文。

    Args:
        message: core 的原始日志文本（可能是多行）

    Returns:
        bool: True 表示应丢弃（界面已用成对文案说明同一结论）
    """
    text = str(message or '').strip()
    if not text:
        return False
    if text.startswith(_CORE_GPU_DETECT_PREFIX):
        return any(word in text for word in _CORE_GPU_DETECT_KEYWORDS)
    return text.startswith(_CORE_GPU_DROP_PREFIXES)


def localize_core_gpu_log(message: str) -> Optional[Tuple[str, str]]:
    """
    把 core 转换期的 GPU 回退警告换成中英成对文案

    core 在 ``convert()`` 里会输出中文的「GPU 加速不可用…」/「硬件加速失败，
    已自动改用 CPU…」；TUI 需要按当前语言展示，因此替换而不是原样转发。
    警告后紧跟的中文建议行由 :func:`is_core_gpu_noise` 丢弃（初始化阶段已说过）。

    Args:
        message: core 的原始日志文本

    Returns:
        Optional[Tuple[str, str]]: (中文, English)；无需本地化时返回 None
    """
    text = str(message or '').strip()
    for prefix, zh, en in _CORE_GPU_LOCALIZE:
        if text.startswith(prefix):
            return (zh, en)
    return None


def is_core_gpu_log(message: str) -> bool:
    """
    是否为需要拦截的 core GPU 日志（含可本地化的转换期警告）

    Args:
        message: core 的原始日志文本

    Returns:
        bool: True 表示 TUI 不应原样转发
    """
    return (localize_core_gpu_log(message) is not None
            or is_core_gpu_noise(message))


_CHINESE_RE = re.compile(r'[\u4e00-\u9fff]')

# (中文前缀, English 前缀, 尾部含中文时是否放弃翻译)
# 路径类尾部（输出文件名）里的中文是用户数据，可以保留；原因类尾部若是中文
# 说明无法翻译，整行返回 None，由英文界面丢弃（避免「Conversion failed: 中文原因」）。
_CORE_LOG_EN_MAP = (
    ('转换成功: ', 'Conversion complete: ', False),
    ('转换失败: ', 'Conversion failed: ', True),
    ('FFmpeg 返回码: ', 'FFmpeg exit code: ', False),
    ('错误: ', 'Error: ', True),
    ('已删除未完成的输出文件: ', 'Removed incomplete output: ', False),
)


def _has_chinese(text: str) -> bool:
    """文本是否含中文字符（英文界面判定「半中半英」用）"""
    return bool(_CHINESE_RE.search(str(text or '')))


def _error_detail(exc: object) -> str:
    """异常详情：英文界面下中文原因直接丢弃（返回空串），避免半中半英"""
    text = str(exc)
    if get_language() == 'en' and _has_chinese(text):
        return ''
    return text


def localize_core_log(message: str) -> Optional[str]:
    """把 core 的常见中文运行时日志转成英文；英文界面下无法翻译的中文日志返回 None。

    core 的日志是中文单语（GUI 直接用，没问题）。TUI 选择英文界面时，
    若不处理就会出现"一半英文一半中文"；这里只翻译高频、用户可见的行，
    其余中文在英文界面丢弃（``history/converter.log`` 仍保留原文）。
    中文界面原样返回。
    """
    text = str(message or '')
    if get_language() != 'en':
        return text
    if not _has_chinese(text):
        return text
    for prefix, english, strict_tail in _CORE_LOG_EN_MAP:
        if text.startswith(prefix):
            tail = text[len(prefix):]
            if strict_tail and _has_chinese(tail):
                return None
            return english + tail
    if text == '转换已取消':
        return 'Conversion cancelled'
    if text.startswith('转换超时'):
        return 'Conversion timed out; FFmpeg was terminated'
    if text.startswith('流复制模式'):
        return 'Stream copy mode (no re-encode)'
    if text.startswith('替换音频模式'):
        return 'Replace audio mode'
    if text.startswith('图片转视频模式'):
        return 'Image to video mode'
    if text.startswith('视频转图片模式'):
        return 'Video to image mode (extract first frame)'
    if text.startswith('视频提取音频模式'):
        return 'Extract audio mode'
    if text.startswith('GPU 加速不可用'):
        return 'GPU acceleration unavailable; using CPU for this run'
    if text.startswith('已使用 CPU 编码完成转换'):
        return 'Conversion completed with CPU encoding'
    if text.startswith('CPU 编码重试同样失败'):
        return 'CPU retry also failed; see the FFmpeg output above'
    return None


@dataclass
class Events:
    """工作线程 → UI 的事件回调集合（全部可选，未设置时静默忽略）

    App 在构造时把这些回调包装成 ``call_from_thread`` 投递，因此工作线程
    只负责「报告发生了什么」，不接触任何 Textual 对象。
    """

    log: Optional[Callable[[str, str], None]] = None
    progress: Optional[Callable[[str], None]] = None
    progress_pct: Optional[Callable[[int], None]] = None
    eta: Optional[Callable[[str], None]] = None
    phase: Optional[Callable[[str], None]] = None
    task_done: Optional[Callable[[int, str, Optional[bool]], None]] = None
    all_done: Optional[Callable[[int, int], None]] = None

    def emit_log(self, level: str, message: str) -> None:
        """上报一行日志（level: info / warning / error）"""
        if self.log is not None:
            self.log(level, message)

    def emit_progress(self, line: str) -> None:
        """上报 FFmpeg 原始进度行"""
        if self.progress is not None:
            self.progress(line)

    def emit_pct(self, percent: int) -> None:
        """上报百分比进度（0-100）"""
        if self.progress_pct is not None:
            try:
                self.progress_pct(max(0, min(100, int(percent))))
            except (TypeError, ValueError):
                pass

    def emit_eta(self, text: str) -> None:
        """上报预计剩余时间"""
        if self.eta is not None:
            self.eta(text)

    def emit_phase(self, phase: str) -> None:
        """上报阶段标识（由 App 转成界面文案）"""
        if self.phase is not None:
            self.phase(phase)

    def emit_task_done(self, task_id: int, input_file: str,
                       success: Optional[bool]) -> None:
        """上报批量任务完成（success 三态：True 完成 / False 失败 / None 取消）"""
        if self.task_done is not None:
            self.task_done(task_id, input_file, success)

    def emit_all_done(self, success_count: int, total: int) -> None:
        """上报批量任务全部结束"""
        if self.all_done is not None:
            self.all_done(success_count, total)


@dataclass
class ConvertRequest:
    """一次转换请求（UI → 业务层的纯数据）

    Attributes:
        input_file: 输入文件绝对/相对路径
        media_type: video / image / audio
        output_format: 输出扩展名（不带点）
        options: UI 原始值字典（见 build_options）
        output_dir: 输出目录；空 = 与源文件同目录
        suffix: 输出文件后缀（converted / compressed）
        output_file: 已确定的输出路径（批量与覆盖确认后填充）；空则自动推导
    """

    input_file: str
    media_type: str = 'video'
    output_format: str = 'mp4'
    options: Dict[str, object] = field(default_factory=dict)
    output_dir: str = ''
    suffix: str = 'converted'
    output_file: str = ''


# ---------------------------------------------------------------- 路径与选项


def media_type_of(path: str) -> str:
    """
    按扩展名推断媒体类型

    Args:
        path: 文件路径

    Returns:
        str: ``video`` / ``image`` / ``audio``；未知扩展名返回空串
    """
    ext = Path(str(path)).suffix.lower()
    if ext in VIDEO_EXTS or ext == '.gif':
        return 'video'
    if ext in IMAGE_EXTS:
        return 'image'
    if ext in AUDIO_EXTS:
        return 'audio'
    return ''


def output_dir_for(request: ConvertRequest) -> str:
    """
    解析输出目录（非法目录回退到源文件目录）

    Args:
        request: 转换请求

    Returns:
        str: 实际使用的输出目录
    """
    source = Path(request.input_file)
    text = str(request.output_dir or '').strip()
    if not text:
        return str(source.parent)
    validated = validate_output_dir(text)
    return validated if validated else str(source.parent)


def output_path(request: ConvertRequest) -> str:
    """
    生成输出文件路径：``<目录>/<原名>_<suffix>.<格式>``

    与 GUI 的命名规则保持一致（``_converted`` / ``_compressed`` 后缀）。

    Args:
        request: 转换请求（``output_file`` 非空时直接返回）

    Returns:
        str: 输出文件路径
    """
    if request.output_file:
        return str(request.output_file)
    source = Path(request.input_file)
    directory = Path(output_dir_for(request))
    ext = str(request.output_format or source.suffix.lstrip('.')).lstrip('.').lower()
    return str(directory / f"{source.stem}_{request.suffix}.{ext}")


def unique_path(path: str) -> str:
    """
    文件已存在时生成不冲突的新路径（追加 _1、_2 …）

    Args:
        path: 目标路径

    Returns:
        str: 不存在的路径（极端情况下返回原路径）
    """
    target = Path(path)
    if not target.exists():
        return str(target)
    for index in range(1, 10000):
        candidate = target.with_name(f"{target.stem}_{index}{target.suffix}")
        if not candidate.exists():
            return str(candidate)
    return str(target)


def _output_key(path: str) -> str:
    """路径比较键（Windows 大小写不敏感；相对路径按 CWD 归一）"""
    return os.path.normcase(os.path.abspath(str(path)))


def unique_batch_output(path: str, seen_outputs: set[str]) -> str:
    """
    批量输出路径去重：既避开磁盘上已存在的文件，也避开本批已分配的输出

    同文件名、不同目录的素材 + 统一输出目录时，:func:`output_path` 会算出同
    一个目标路径，并发转换会互相覆盖。与 GUI 批量一致：冲突时追加
    ``_1`` / ``_2`` 后缀，并把最终路径记入 ``seen_outputs``。

    Args:
        path: 期望的输出路径
        seen_outputs: 本批已分配的输出路径集合（会被就地更新）

    Returns:
        str: 本批唯一的输出路径
    """
    target = Path(path)
    candidate = unique_path(path)
    index = 1
    while _output_key(candidate) in seen_outputs:
        candidate = unique_path(str(
            target.with_name(f"{target.stem}_{index}{target.suffix}")))
        index += 1
    seen_outputs.add(_output_key(candidate))
    return candidate


def _to_int(value: object) -> Optional[int]:
    """
    宽松转 int（失败或空值返回 None）

    Args:
        value: 原始值

    Returns:
        Optional[int]: 转换结果
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def _to_float(value: object) -> Optional[float]:
    """
    宽松转 float（失败或空值返回 None）

    Args:
        value: 原始值

    Returns:
        Optional[float]: 转换结果
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _to_text(value: object) -> str:
    """
    宽松转去空白字符串

    Args:
        value: 原始值

    Returns:
        str: 字符串（None → 空串）
    """
    return '' if value is None else str(value).strip()


def build_options(converter, request: ConvertRequest) -> ConvertOptions:
    """
    把 UI 原始值转换成 ``ConvertOptions``

    先取 ``converter.get_default_opts(format, media_type)`` 作为基线（与 GUI
    的默认参数一致），再用 UI 里有值的字段覆盖；非法/空值一律忽略，
    交由 FFmpeg 使用默认行为。

    支持的 options 键（全部为字符串或 bool，空串/None 表示不设置）：

    - 视频：``resolution`` / ``width`` / ``height`` / ``fps`` / ``quality`` /
      ``bitrate`` / ``codec`` / ``preset`` / ``rate_control`` / ``lookahead`` /
      ``use_gpu`` / ``start_time`` / ``trim_duration`` / ``audio_codec`` /
      ``audio_bitrate`` / ``stream_copy`` / ``remove_audio`` / ``rotate`` /
      ``flip_h`` / ``flip_v`` / ``crop_w`` / ``crop_h`` / ``crop_x`` / ``crop_y``
    - 图片：``img_quality`` / ``img_width`` / ``img_height``
    - 音频：``audio_codec`` / ``audio_bitrate``

    Args:
        converter: MediaConverter 实例（只用于读取默认参数）
        request: 转换请求

    Returns:
        ConvertOptions: 可直接交给 ``converter.convert`` 的参数对象
    """
    media_type = request.media_type if request.media_type in MEDIA_TYPES else 'video'
    try:
        opts = converter.get_default_opts(request.output_format, media_type)
    except (AttributeError, TypeError, ValueError):
        opts = ConvertOptions()

    raw = request.options or {}

    if media_type == 'video':
        resolution = _to_text(raw.get('resolution'))
        # 预设名（4K / 1080p …）与 "1920x1080" 都交给 core.parse_size，避免两边各维护一张表
        width_px, height_px = parse_size(resolution)
        if width_px is not None and height_px is not None:
            opts.width, opts.height = width_px, height_px
        elif resolution == 'custom':
            width = _to_int(raw.get('width'))
            height = _to_int(raw.get('height'))
            if width and width > 0:
                opts.width = width
            if height and height > 0:
                opts.height = height

        fps = _to_float(raw.get('fps'))
        if fps and fps > 0:
            opts.fps = int(fps) if fps == int(fps) else fps

        quality = _to_int(raw.get('quality'))
        if quality is not None and quality >= 0:
            opts.quality = quality

        bitrate = _to_text(raw.get('bitrate'))
        if bitrate:
            opts.bitrate = bitrate

        codec = _to_text(raw.get('codec'))
        if codec:
            opts.codec = codec

        preset = _to_text(raw.get('preset'))
        if preset:
            opts.preset = preset

        opts.use_gpu = bool(raw.get('use_gpu'))

        rate_control = _to_text(raw.get('rate_control')).lower()
        if rate_control in RATE_CONTROLS:
            opts.rate_control = rate_control
        lookahead = _to_int(raw.get('lookahead'))
        if lookahead is not None:
            opts.lookahead = max(0, min(MAX_LOOKAHEAD, lookahead))

        start = _to_text(raw.get('start_time'))
        if start:
            opts.start_time = start
        duration = _to_text(raw.get('trim_duration'))
        if duration:
            opts.trim_duration = duration

        audio_codec = _to_text(raw.get('audio_codec'))
        if audio_codec:
            opts.audio_codec = audio_codec
        audio_bitrate = _to_text(raw.get('audio_bitrate'))
        if audio_bitrate:
            opts.audio_bitrate = audio_bitrate

        opts.stream_copy = bool(raw.get('stream_copy'))
        opts.remove_audio = bool(raw.get('remove_audio'))

        rotate = _to_text(raw.get('rotate'))
        if rotate in ('90', '180', '270'):
            opts.rotate = int(rotate)

        opts.flip_h = bool(raw.get('flip_h'))
        opts.flip_v = bool(raw.get('flip_v'))

        crop_w = _to_int(raw.get('crop_w'))
        crop_h = _to_int(raw.get('crop_h'))
        if crop_w and crop_h and crop_w > 0 and crop_h > 0:
            opts.crop_w = crop_w
            opts.crop_h = crop_h
            opts.crop_x = _to_int(raw.get('crop_x')) or 0
            opts.crop_y = _to_int(raw.get('crop_y')) or 0

    elif media_type == 'image':
        quality = _to_int(raw.get('img_quality'))
        if quality is not None:
            opts.quality = max(1, min(100, quality))
        width = _to_int(raw.get('img_width'))
        height = _to_int(raw.get('img_height'))
        if width and width > 0:
            opts.width = width
        if height and height > 0:
            opts.height = height

    else:  # audio
        audio_codec = _to_text(raw.get('audio_codec'))
        if audio_codec:
            opts.audio_codec = audio_codec
        audio_bitrate = _to_text(raw.get('audio_bitrate'))
        if audio_bitrate:
            opts.audio_bitrate = audio_bitrate

    directory = str(request.output_dir or '').strip()
    if directory:
        # 输出目录必须先校验：非法目录（`..` / UNC / 保留设备名）不写进选项，
        # 让输出真正落回源文件目录（converter 也会再校验一次 allowed_root）。
        validated_dir = validate_output_dir(directory)
        if validated_dir:
            opts.output_dir = validated_dir

    return opts


# ---------------------------------------------------------------- 业务动作


def _set_callbacks(converter, events: Optional[Events]) -> None:
    """
    把业务事件接到 converter 的四个回调上

    Args:
        converter: MediaConverter 实例
        events: 事件集合；None 时接空回调
    """
    owner = _callbacks_owner(events)
    if events is None:
        converter.set_callbacks(
            on_log=lambda level, message: None,
            on_progress=lambda line: None,
            on_progress_pct=lambda percent: None,
            on_eta=lambda text: None,
            owner=owner,
        )
        return
    converter.set_callbacks(
        on_log=lambda level, message: events.emit_log(level, message),
        on_progress=lambda line: events.emit_progress(line),
        on_progress_pct=lambda percent: events.emit_pct(percent),
        on_eta=lambda text: events.emit_eta(text),
        owner=owner,
    )


def _callbacks_owner(events: Optional[Events]) -> Optional[int]:
    """回调代际 owner：以事件集合对象身份作为持有者标识（代际防护）"""
    return id(events) if events is not None else None


def _ensure_ffmpeg(converter, events: Optional[Events]) -> bool:
    """
    确保 FFmpeg 已初始化（未找到时上报错误）

    Args:
        converter: MediaConverter 实例
        events: 事件集合

    Returns:
        bool: True 表示可用
    """
    if converter.ffmpeg_path:
        return True
    if events is not None:
        events.emit_phase('init')
    try:
        return bool(converter.init())
    except (OSError, RuntimeError, ValueError):
        logger.error('FFmpeg 初始化异常', exc_info=True)
        if events is not None:
            events.emit_log('error', t('FFmpeg 初始化异常，请查看日志',
                                       'FFmpeg initialization failed, see the log'))
        return False


def _gpu_status_payload(converter) -> Optional[Dict]:
    """
    读取 ``converter.gpu_status`` 并转成字典

    core 新增的 ``GPUStatus`` 是较新的契约：本机 core 尚未落地时应静默跳过，
    而不是让整个初始化失败。

    Args:
        converter: MediaConverter 实例

    Returns:
        Optional[Dict]: ``GPUStatus.as_dict()``；取不到时返回 None
    """
    try:
        status = getattr(converter, 'gpu_status', None)
    except (AttributeError, TypeError, ValueError):
        return None
    data = _gpu_dict(status)
    return data or None


def _gpu_hint_text(converter) -> str:
    """
    读取 ``converter.gpu_hint``（core 尚未落地或非字符串时返回空串）

    Args:
        converter: MediaConverter 实例

    Returns:
        str: 一行 GPU 概要；取不到时返回 ''
    """
    try:
        hint = getattr(converter, 'gpu_hint', '')
    except (AttributeError, TypeError, ValueError):
        return ''
    return hint.strip() if isinstance(hint, str) else ''


class _BootstrapLogFilter:
    """``bootstrap()`` 期间的事件代理：滤掉 core 的中文 GPU 日志，其余原样转发

    ``core.init()`` 会用中文通过 ``on_log`` 输出「识别到显卡但硬件编码不可用」
    的结论 + 逐行建议（GUI 直接展示，是正确的）；TUI 随后由
    ``App._write_gpu_report()`` 用中英成对文案重新输出同一结论。因此在
    ``init()`` 这一段：

    - 丢弃 **warning** 级日志（当前只用于 GPU 不可用说明）；
    - 丢弃中文 GPU 结论行（例如「未检测到可用的显卡硬件编码…」）；
    - info 级的普通信息（如 ``FFmpeg: 9.1``）照旧转发。

    只代理 ``emit_log``，其余事件方法经 ``__getattr__`` 委托给真实 events，
    因此不复制 :class:`Events` 的其它语义；``init()`` 结束后由
    ``converter.reset_callbacks()`` 恢复，后续转换日志不受影响。
    """

    def __init__(self, events: Events):
        """
        初始化代理

        Args:
            events: 真实事件集合（App 构造的 events）
        """
        self._events = events

    def emit_log(self, level: str, message: str) -> None:
        """
        转发日志（warning 与中文 GPU 结论行被丢弃）

        Args:
            level: 日志级别
            message: 日志文本
        """
        if str(level or '').strip().lower() == 'warning':
            return
        text = '' if message is None else str(message)
        if is_core_gpu_log(text):
            return
        self._events.emit_log(level, message)

    def __getattr__(self, name: str):
        """其余事件方法（emit_phase / emit_progress …）委托给真实 events"""
        return getattr(self._events, name)


def bootstrap(converter, events: Optional[Events] = None) -> Dict:
    """
    启动初始化：定位 FFmpeg 并检测 GPU 加速能力（阻塞，需在工作线程调用）

    ``converter.init()`` 内部会写日志（FFmpeg 版本 / GPU / CPU 模式），
    这里临时挂上回调让这些日志进入 TUI 日志面板；中文 GPU 结论由
    :class:`_BootstrapLogFilter` 过滤掉（TUI 用中英成对文案另行输出）。

    Args:
        converter: MediaConverter 实例
        events: 事件集合

    Returns:
        Dict: ``ok`` / ``ffmpeg`` / ``source`` / ``gpu_type`` / ``gpu_name``
        / ``gpu_status``（``GPUStatus.as_dict()``，取不到时 None）
        / ``gpu_hint``（一行概要，取不到时 ''）
    """
    if events is not None:
        events.emit_phase('init')
    proxy = _BootstrapLogFilter(events) if events is not None else None
    owner = _callbacks_owner(proxy)
    error = ''
    try:
        _set_callbacks(converter, proxy)
        ok = bool(converter.init())
    except (OSError, RuntimeError, ValueError) as exc:
        logger.error('TUI 初始化 FFmpeg 失败', exc_info=True)
        ok = False
        error = str(exc) or 'init-failed'
        if events is not None:
            events.emit_log('error', t(
                'FFmpeg 初始化异常，请查看日志',
                'FFmpeg initialization failed; see the log',
            ))
    finally:
        converter.reset_callbacks(owner=owner)

    detected = detect_ffmpeg_info()
    return {
        'ok': ok,
        'error': error,
        'ffmpeg': converter.ffmpeg_path or detected.get('path'),
        'source': detected.get('source'),
        'gpu_type': converter.gpu_type,
        'gpu_name': converter.gpu_name,
        'gpu_status': _gpu_status_payload(converter),
        'gpu_hint': _gpu_hint_text(converter),
    }


def probe_file(converter, path: str) -> Dict:
    """
    读取媒体文件信息（阻塞，需在工作线程调用）

    Args:
        converter: MediaConverter 实例
        path: 文件路径

    Returns:
        Dict: ``get_file_summary`` 结果；文件不存在或类型未知时 ``valid=False``
    """
    if not path or not os.path.isfile(path):
        return {'valid': False, 'reason': 'missing'}
    if media_type_of(path) == '':
        return {'valid': False, 'reason': 'unsupported'}
    # 初始化阶段 ffprobe 可能尚未解析完成：明确回报「未就绪」而不是静默失败
    if getattr(converter, 'ffprobe_path', None) is None:
        return {'valid': False, 'reason': 'not-ready'}
    try:
        info = converter.get_file_summary(path)
    except (OSError, ValueError, RuntimeError, TypeError):
        logger.error('读取媒体信息失败: %s', path, exc_info=True)
        return {'valid': False, 'reason': 'probe-failed'}
    if not info or not info.get('valid'):
        return {'valid': False, 'reason': 'probe-failed'}
    return info


def run_conversion(
    converter,
    request: ConvertRequest,
    events: Optional[Events] = None,
) -> bool:
    """
    执行一次单文件转换（阻塞，需在工作线程调用）

    内部流程：确保 FFmpeg → 构建参数 → ``converter.convert``。
    取消（``converter.cleanup()``）会让本次转换返回 False。

    **不要在这里调用 ``reset_cancellation()``**：它在后台线程里 clear 取消
    标志，会把「任务刚启动、线程还没跑到这行」期间用户按下的取消吞掉。
    取消授权由 UI 线程在派发 worker **之前**完成（见 ``tui.app._start_convert``
    / ``_on_batch_text``）。

    Args:
        converter: MediaConverter 实例
        request: 转换请求
        events: 事件集合

    Returns:
        bool: 转换是否成功
    """
    if events is not None:
        events.emit_phase('convert')
    if not _ensure_ffmpeg(converter, events):
        return False

    try:
        _set_callbacks(converter, events)
        opts = build_options(converter, request)
        target = output_path(request)
        if events is not None:
            events.emit_log('info', t(
                f'开始转换: {Path(request.input_file).name} → {Path(target).name}',
                f'Converting: {Path(request.input_file).name} → {Path(target).name}',
            ))
        success = bool(converter.convert(request.input_file, target, opts))
    except (OSError, ValueError, RuntimeError) as exc:
        logger.error('转换异常: %s', exc, exc_info=True)
        if events is not None:
            detail = _error_detail(exc)
            if detail:
                events.emit_log('error', t(
                    f'转换异常: {detail}', f'Conversion failed: {detail}'))
            else:
                events.emit_log('error', t(
                    '转换异常，请查看日志', 'Conversion failed; see the log'))
        return False
    finally:
        converter.reset_callbacks(owner=_callbacks_owner(events))

    if events is not None:
        if success:
            events.emit_log('info', t('转换完成', 'Conversion complete'))
        else:
            events.emit_log('error', t('转换失败', 'Conversion failed'))
    return success


def run_batch(
    converter,
    requests: Sequence[ConvertRequest],
    events: Optional[Events] = None,
    max_workers: int = 2,
    on_queue: Optional[Callable[[ConversionQueue], None]] = None,
) -> Tuple[int, int]:
    """
    执行批量转换（阻塞，需在工作线程调用）

    批量默认 2 个 worker（与 GUI ``BatchWorker`` 对齐）共用同一个
    ``MediaConverter``：core 侧已用锁保护在途输出登记 / 进程登记 / GPU 提示，
    取消通过 ``ConversionQueue`` 的 owner 作用域（只终止本批的 ffmpeg）隔离。
    TUI 侧只把进度汇总到批量进度条，不在批量期间显示单任务的原始
    ``#ffmpeg-line`` / ``#eta``（多个任务会互相穿插）。

    Args:
        converter: MediaConverter 实例
        requests: 转换请求列表（输出路径由 :func:`output_path` 推导）
        events: 事件集合
        max_workers: 并发线程数
        on_queue: 队列创建后的回调（UI 用来暂停 / 恢复队列）

    Returns:
        Tuple[int, int]: (成功数, 总数)
    """
    tasks = list(requests)
    if not tasks:
        return (0, 0)
    if events is not None:
        events.emit_phase('batch')
    if not _ensure_ffmpeg(converter, events):
        return (0, len(tasks))

    queue = None
    try:
        _set_callbacks(converter, events)
        queue = ConversionQueue(
            converter,
            max_workers,
            on_task_done=(
                lambda task, ok: events.emit_task_done(task.id, task.input_file, ok)
            ) if events is not None else None,
            on_all_done=(
                lambda done, total: events.emit_all_done(done, total)
            ) if events is not None else None,
        )
        seen_outputs: set[str] = set()
        for request in tasks:
            # 与 GUI 批量一致：输出已存在时自动改名，绝不静默覆盖用户文件；
            # 同名素材 + 统一输出目录时还要避开本批已分配的输出（否则并发互覆盖）
            request.output_file = unique_batch_output(
                output_path(request), seen_outputs)
            queue.add_task(request.input_file, request.output_file,
                           build_options(converter, request))
        if on_queue is not None:
            on_queue(queue)
        results = queue.process()
    except (OSError, ValueError, RuntimeError) as exc:
        logger.error('批量转换异常: %s', exc, exc_info=True)
        if events is not None:
            detail = _error_detail(exc)
            if detail:
                events.emit_log('error', t(
                    f'批量转换异常: {detail}',
                    f'Batch conversion failed: {detail}'))
            else:
                events.emit_log('error', t(
                    '批量转换异常，请查看日志',
                    'Batch conversion failed; see the log'))
        return (0, len(tasks))
    finally:
        converter.reset_callbacks(owner=_callbacks_owner(events))

    success_count = sum(1 for result in results if result)
    return (success_count, len(results))


def command_preview(converter, request: ConvertRequest) -> Optional[List[str]]:
    """
    构建 FFmpeg 命令行（不执行）

    Args:
        converter: MediaConverter 实例
        request: 转换请求

    Returns:
        Optional[List[str]]: 命令行参数列表；参数非法时返回 None
    """
    try:
        opts = build_options(converter, request)
        return converter.build_command(request.input_file, output_path(request), opts)
    except (OSError, ValueError, RuntimeError, TypeError):
        logger.error('构建命令失败', exc_info=True)
        return None


def detect_crop(converter, path: str) -> Optional[Dict]:
    """
    自动检测黑边（阻塞，需在工作线程调用）

    Args:
        converter: MediaConverter 实例
        path: 视频文件路径

    Returns:
        Optional[Dict]: ``{'w','h','x','y'}``；检测失败返回 None
    """
    try:
        return converter.detect_crop(path)
    except (OSError, ValueError, RuntimeError, TypeError):
        logger.error('黑边检测失败', exc_info=True)
        return None


def history_rows(converter, count: int = 20) -> List[Dict]:
    """
    读取最近的转换历史（阻塞，通常很快，可在 UI 线程直调）

    Args:
        converter: MediaConverter 实例
        count: 记录条数

    Returns:
        List[Dict]: 历史记录列表
    """
    try:
        return converter.history.get_recent(count)
    except (OSError, ValueError, KeyError, TypeError):
        logger.error('读取历史记录失败', exc_info=True)
        return []


def batch_requests_from_text(
    text: str,
    media_type: str,
    output_format: str,
    options: Dict[str, object],
    output_dir: str = '',
) -> Tuple[List[ConvertRequest], List[str]]:
    """
    解析批量输入文本（每行一个文件路径）为请求列表

    Args:
        text: 多行文本，每行一个文件路径
        media_type: 媒体类型
        output_format: 输出扩展名
        options: UI 原始值字典
        output_dir: 输出目录

    Returns:
        Tuple[List[ConvertRequest], List[str]]: (有效请求, 无效路径列表)
    """
    requests: List[ConvertRequest] = []
    invalid: List[str] = []
    seen = set()
    for raw_line in str(text or '').splitlines():
        line = raw_line.strip().strip('"').strip("'")
        if not line:
            continue
        # 去重按平台路径规则（Windows 大小写不敏感）归一，避免同一文件写两遍
        key = os.path.normcase(os.path.abspath(line))
        if key in seen:
            continue
        seen.add(key)
        if not os.path.isfile(line):
            invalid.append(line)
            continue
        actual_type = media_type_of(line)
        if not actual_type or actual_type != media_type:
            # 与 GUI 批量对话框一致：输入类型与当前转换页不匹配时跳过，
            # 不能拿「视频页的 mp4」去硬转一张图片；未知扩展名同样不能放行。
            invalid.append(line)
            continue
        requests.append(ConvertRequest(
            input_file=line,
            media_type=media_type,
            output_format=output_format,
            options=dict(options),
            output_dir=output_dir,
            suffix='converted',
        ))
    return requests, invalid


def _install_failure_payload(converter) -> Dict:
    """
    安装失败时返回给 UI 的结果字典（与 :func:`bootstrap` 同结构）

    Args:
        converter: MediaConverter 实例

    Returns:
        Dict: ``ok=False`` / ``installed=False`` 以及当前 FFmpeg 与 GPU 状态
    """
    return {
        'ok': False,
        'installed': False,
        'cancelled': False,
        'ffmpeg': converter.ffmpeg_path,
        'source': None,
        'gpu_type': converter.gpu_type,
        'gpu_name': converter.gpu_name,
        'gpu_status': _gpu_status_payload(converter),
        'gpu_hint': _gpu_hint_text(converter),
    }


def install_ffmpeg(converter, events: Optional[Events] = None,
                   cancel: Optional[threading.Event] = None) -> Dict:
    """
    应用内自动安装 FFmpeg（Windows：winget）并重新初始化转换器（阻塞，需在工作线程调用）

    Linux / macOS 不代跑 ``brew`` / ``apt-get``（需要用户自己的终端与 sudo
    交互），因此直接返回失败并给出可复制的安装命令；UI 只展示命令，不启动
    任何安装子进程。

    安装过程中的 winget 输出会作为日志行送到 UI；完成后重新探测 FFmpeg
    （winget 装好的路径不必等新进程 PATH 刷新，探测函数会直接查 WinGet
    Links / 包目录）。

    Args:
        converter: MediaConverter 实例
        events: 事件集合（用于日志/阶段提示）
        cancel: 取消事件；置位后 core.ffmpeg_setup 终止 winget 进程树

    Returns:
        Dict: 与 :func:`bootstrap` 相同结构，另含 ``installed``（安装是否成功）
        与 ``cancelled``（是否被用户取消）
    """
    if not auto_install_supported():
        if events is not None:
            events.emit_log('error', t(
                '当前平台不支持应用内自动安装 FFmpeg，请用系统包管理器安装，'
                '或设置 FFMPEG_PATH 指向 ffmpeg 可执行文件',
                'In-app FFmpeg installation is not supported on this platform; use your '
                'system package manager or set FFMPEG_PATH to the ffmpeg binary',
            ))
            hint = manual_install_hint()
            if hint:
                events.emit_log('info', t('可手动安装: {cmd}',
                                           'Install manually: {cmd}', cmd=hint))
        return _install_failure_payload(converter)

    from core import ffmpeg_setup

    if events is not None:
        events.emit_phase('install')

    def _log(line: str) -> None:
        """把 winget 输出转成界面日志"""
        if events is not None:
            events.emit_log('info', line)

    installed = False
    try:
        installed = ffmpeg_setup.install_ffmpeg_via_winget(
            on_log=_log, cancel=cancel)
    except (OSError, RuntimeError, ValueError):
        logger.error('winget 安装 FFmpeg 异常', exc_info=True)
        installed = False

    if not installed:
        cancelled = bool(cancel is not None and cancel.is_set())
        if events is not None:
            if cancelled:
                events.emit_log('warning', t(
                    '已取消 FFmpeg 安装', 'FFmpeg installation cancelled'))
            else:
                events.emit_log('error', t(
                    '自动安装 FFmpeg 失败，请手动安装或把 {exe} 放到程序目录',
                    'Automatic FFmpeg installation failed; install manually or put '
                    '{exe} next to the program',
                    exe=pc.FFMPEG_EXE,
                ))
        payload = _install_failure_payload(converter)
        payload['cancelled'] = cancelled
        return payload

    # 安装成功后重新探测并初始化（本机优先、内置兜底）
    result = bootstrap(converter, events)
    result['installed'] = True
    return result


def ffmpeg_source_label(source: Optional[str]) -> str:
    """
    把 FFmpeg 来源标识转成界面文案

    Args:
        source: ``env`` / ``system`` / ``bundled`` / None

    Returns:
        str: 当前语言的来源说明
    """
    labels = {
        'env': t('环境变量 FFMPEG_PATH', 'FFMPEG_PATH environment variable'),
        'system': t('本机已安装', 'Installed on this PC'),
        'bundled': t('程序内置', 'Bundled with the app'),
    }
    return labels.get(str(source), t('未知来源', 'Unknown source'))


def detect_ffmpeg_info() -> Dict:
    """
    探测 FFmpeg 来源（env / 本机 / 内置），供 UI 展示状态

    Returns:
        Dict: ``path`` / ``source`` / ``winget``
    """
    try:
        from core import ffmpeg_setup

        return ffmpeg_setup.detect_ffmpeg()
    except (ImportError, OSError):
        logger.error('FFmpeg 探测失败', exc_info=True)
        return {'path': None, 'source': None, 'winget': False}


def should_prompt_install() -> bool:
    """
    是否需要弹一次「用 winget 安装 FFmpeg」的询问

    Returns:
        bool: True 表示本机/内置都没有 FFmpeg、winget 可用且从未询问过
    """
    try:
        from core import ffmpeg_setup

        return ffmpeg_setup.should_prompt_install()
    except (ImportError, OSError):
        return False


def mark_install_prompted(choice: str) -> None:
    """
    记录安装询问已发生（保证只提醒一次）

    Args:
        choice: ``asked`` / ``install`` / ``skipped``
    """
    try:
        from core import ffmpeg_setup

        ffmpeg_setup.mark_prompted(choice)
    except (ImportError, OSError):
        logger.warning('记录 FFmpeg 安装询问状态失败', exc_info=True)


def winget_available() -> bool:
    """
    本机是否可用 winget

    Returns:
        bool: True 表示可自动安装
    """
    try:
        from core import ffmpeg_setup

        return ffmpeg_setup.winget_available()
    except (ImportError, OSError):
        return False


def winget_install_hint() -> str:
    """
    winget 手动安装命令（给界面展示，便于用户在终端自行安装）

    Returns:
        str: 可直接复制的命令行
    """
    try:
        from core import ffmpeg_setup

        return 'winget install --id {} -e'.format(ffmpeg_setup.WINGET_PACKAGE_ID)
    except (ImportError, OSError):
        return 'winget install --id Gyan.FFmpeg -e'


def auto_install_supported() -> bool:
    """
    是否提供「应用内自动安装 FFmpeg」

    只有 Windows 的 winget 能在程序内静默完成安装；Linux / macOS 的
    ``brew`` / ``apt-get`` / ``dnf`` / ``pacman`` 需要用户自己的终端与 sudo
    交互，程序只展示可复制的命令。

    Returns:
        bool: True 表示可以一键自动安装
    """
    return bool(pc.IS_WINDOWS)


def install_command_text() -> str:
    """
    缺失 FFmpeg 时可复制的安装命令（按平台选包管理器）

    Returns:
        str: 形如 ``brew install ffmpeg`` / ``sudo apt-get install -y ffmpeg``；
        Windows 无 winget 或 POSIX 无包管理器时返回空串
    """
    try:
        command = pc.ffmpeg_install_command()
    except (AttributeError, OSError, ValueError):
        return ''
    return pc.shell_join(command) if command else ''


def install_hint_text() -> str:
    """
    缺失 FFmpeg 的完整安装提示（含命令或手动安装说明，当前界面语言）

    Returns:
        str: 一行提示文本（可直接展示给用户）
    """
    try:
        return pc.ffmpeg_install_hint(get_language())
    except (AttributeError, OSError, ValueError):
        return t('未找到 FFmpeg，请安装后重试',
                 'FFmpeg not found; install it and retry')


def manual_install_hint() -> str:
    """
    缺失 FFmpeg 时给用户的手动安装提示（写入日志面板）

    Windows 保持原有行为：只有 winget 可用时才返回 winget 命令（避免在
    没有 winget 的机器上给出无法执行的提示）；Linux / macOS 返回包管理器
    命令，没有包管理器时返回 ``FFMPEG_PATH`` 等手动安装说明。

    Returns:
        str: 可复制命令或安装说明；无可用提示时返回空串
    """
    if pc.IS_WINDOWS:
        return winget_install_hint() if winget_available() else ''
    return install_command_text() or install_hint_text()


def install_modal_command() -> str:
    """
    安装询问窗里展示的可复制命令

    Windows 固定展示 winget 命令（与旧行为一致，即使本机暂时没有 winget）；
    Linux / macOS 展示包管理器命令或手动安装说明。

    Returns:
        str: 命令 / 说明文本；无内容时返回空串
    """
    if pc.IS_WINDOWS:
        return winget_install_hint()
    return install_command_text() or install_hint_text()


def summary_lines(info: Dict) -> List[Tuple[str, str]]:
    """
    把探测结果整理成「键 → 值」展示对（仅格式化，不做本地化）

    Args:
        info: :func:`probe_file` 返回的信息字典

    Returns:
        List[Tuple[str, str]]: 键值对（键为固定英文标识，由 UI 本地化）
    """
    if not info or not info.get('valid'):
        return []

    def _round(value, digits=2):
        try:
            return round(float(value), digits)
        except (TypeError, ValueError):
            return 0

    width = int(info.get('width') or 0)
    height = int(info.get('height') or 0)
    duration = _round(info.get('duration') or 0, 1)
    size_mb = _round(info.get('size_mb') or 0, 2)
    bitrate = int(info.get('bitrate') or 0) // 1000
    fps = _round(info.get('fps') or 0, 2)
    return [
        ('codec', str(info.get('codec') or '?')),
        ('resolution', f'{width}×{height}' if width and height else '?'),
        ('fps', f'{fps}'),
        ('duration', str(duration)),
        ('size_mb', f'{size_mb}'),
        ('bitrate', f'{bitrate}'),
    ]
