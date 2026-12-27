import re
import math
import logging
from dataclasses import dataclass
from typing import Optional, List, Tuple

logger = logging.getLogger('MediaConverter')


_VALID_CODECS = {
    'libx264', 'libx265', 'libxvid', 'libvpx-vp9', 'libvpx',
    'wmv2', 'mpeg2video', 'gif', 'mjpeg', 'rawvideo',
    'h264_nvenc', 'h264_amf', 'h264_qsv',
    'hevc_nvenc', 'hevc_amf', 'hevc_qsv',
    'av1_nvenc', 'av1_amf', 'av1_qsv',
    # macOS VideoToolbox（Apple Silicon / Intel Mac 通用）
    'h264_videotoolbox', 'hevc_videotoolbox',
    # Linux VAAPI（AMD / Intel 开源驱动栈；av1_vaapi 需 FFmpeg 构建支持）
    'h264_vaapi', 'hevc_vaapi', 'av1_vaapi',
}

_VALID_PRESETS = {
    'ultrafast', 'superfast', 'veryfast', 'faster', 'fast',
    'medium', 'slow', 'slower', 'veryslow',
    'p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7',
    'speed', 'balanced', 'quality',
    'very_slow',
}

_VALID_AUDIO_CODECS = {
    'aac', 'libmp3lame', 'libopus', 'libvorbis', 'flac',
    'pcm_s16le', 'wmav2', 'copy',
}

_BITRATE_RE = re.compile(r'^\d+[kKmM]?$')
_TIME_RE = re.compile(r'^(\d+:)?(\d+:)?\d+(\.\d+)?$')

# 码率控制模式（厂商无关的抽象名，CommandBuilder 负责映射到各硬件编码器）
#: 合法码率控制模式。元组顺序即 UI 下拉顺序，GUI / TUI **必须**从这里生成选项，
#: 不要在界面层再写一份字面量（历史上该集合被复制了 4 份）。
RATE_CONTROLS: Tuple[str, ...] = ('vbr', 'cbr', 'cq', 'cqp')

#: lookahead 帧数上限（UI 的 SpinBox / 输入框校验都取这个值）
MAX_LOOKAHEAD = 250

#: 合法旋转角度（度）。编辑模型与预设校验共用这份唯一定义。
ROTATIONS: Tuple[int, ...] = (0, 90, 180, 270)

_VALID_RATE_CONTROLS = frozenset(RATE_CONTROLS)
_VALID_ROTATIONS = frozenset(ROTATIONS)

# AV1 / H.265 的 lookahead 深度可配范围较宽，统一限制在 0-MAX_LOOKAHEAD 之间


def _finite_number(value) -> Optional[float]:
    """把 int / float 收敛成有限浮点数；布尔、非数字、NaN、inf 返回 ``None``"""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _sanitize_quality(value):
    if value is None:
        return None
    number = _finite_number(value)
    if number is None:
        logger.warning("无效 quality %r，已忽略", value)
        return None
    if number < 0:
        logger.warning("quality 不能为负数，已设为 0")
        return 0
    return int(number)


def _sanitize_fps(value):
    if value is None:
        return None
    number = _finite_number(value)
    if number is None:
        logger.warning("无效 fps %r，已忽略", value)
        return None
    if number <= 0:
        logger.warning("fps 必须为正数，已忽略: %r", value)
        return None
    return value if isinstance(value, int) else number


def _sanitize_dimension(label: str):
    def _sanitize(value):
        if value is None:
            return None
        number = _finite_number(value)
        if number is None:
            logger.warning("无效%s %r，已忽略", label, value)
            return None
        if number < 0:
            return None
        return int(number)
    return _sanitize


def _sanitize_choice(valid: set, label: str):
    def _sanitize(value):
        if value is None:
            return None
        if not isinstance(value, str):
            logger.warning("无效%s %r，已忽略", label, value)
            return None
        if value and value not in valid:
            logger.warning("未知%s '%s'，已忽略", label, value)
            return None
        return value
    return _sanitize


def _sanitize_pattern(pattern: re.Pattern, label: str):
    def _sanitize(value):
        if value is None:
            return None
        if not isinstance(value, str):
            logger.warning("无效%s %r，已忽略", label, value)
            return None
        if value and pattern.fullmatch(value) is None:
            logger.warning("无效%s格式 '%s'，已忽略", label, value)
            return None
        return value
    return _sanitize


_sanitize_codec = _sanitize_choice(_VALID_CODECS, '编码器')
_sanitize_preset = _sanitize_choice(_VALID_PRESETS, '预设')
_sanitize_audio_codec = _sanitize_choice(_VALID_AUDIO_CODECS, '音频编码器')
_sanitize_bitrate = _sanitize_pattern(_BITRATE_RE, '比特率')
_sanitize_time = _sanitize_pattern(_TIME_RE, '时间')


def _sanitize_rate_control(value):
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ('', 'auto'):
        return None
    if text not in _VALID_RATE_CONTROLS:
        logger.warning("未知码率控制模式 '%s'，已忽略", value)
        return None
    return text


def _sanitize_lookahead(value):
    if value is None:
        return None
    try:
        depth = int(value)
    except (TypeError, ValueError, OverflowError):
        logger.warning("无效 lookahead %r，已忽略", value)
        return None
    if depth < 0:
        logger.warning("lookahead 不能为负数，已设为 0")
        depth = 0
    return min(depth, MAX_LOOKAHEAD)


@dataclass
class ConvertOptions:
    """转换参数配置"""
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    quality: Optional[int] = None
    bitrate: Optional[str] = None
    audio_bitrate: Optional[str] = None
    audio_codec: Optional[str] = None
    codec: Optional[str] = None
    preset: Optional[str] = None
    extra_args: Optional[List[str]] = None
    output_dir: Optional[str] = None
    start_time: Optional[str] = None
    trim_duration: Optional[str] = None
    use_gpu: bool = False
    stream_copy: bool = False
    remove_audio: bool = False
    rotate: Optional[int] = None
    flip_h: bool = False
    flip_v: bool = False
    replace_audio_file: Optional[str] = None
    crop_w: Optional[int] = None
    crop_h: Optional[int] = None
    crop_x: Optional[int] = None
    crop_y: Optional[int] = None
    # 硬件编码高级参数：码率控制模式（vbr / cbr / cq / cqp）与 lookahead 深度。
    # 两者都只在启用 GPU（或软件 libx264/libx265 的 lookahead）时由命令构建器追加。
    rate_control: Optional[str] = None
    lookahead: Optional[int] = None

    def __setattr__(self, name, value):
        """所有字段赋值（构造 / 构造后赋值 / merge_options）统一经过收敛校验。"""
        sanitizer = _FIELD_SANITIZERS.get(name)
        if sanitizer is not None:
            value = sanitizer(value)
        object.__setattr__(self, name, value)

    def __post_init__(self):
        """字段已在 :meth:`__setattr__` 中逐个校验；保留空实现以兼容 dataclass 约定。"""


_FIELD_SANITIZERS = {
    'width': _sanitize_dimension('宽度'),
    'height': _sanitize_dimension('高度'),
    'fps': _sanitize_fps,
    'quality': _sanitize_quality,
    'bitrate': _sanitize_bitrate,
    'audio_bitrate': _sanitize_bitrate,
    'audio_codec': _sanitize_audio_codec,
    'codec': _sanitize_codec,
    'preset': _sanitize_preset,
    'start_time': _sanitize_time,
    'trim_duration': _sanitize_time,
    'crop_w': _sanitize_dimension('裁剪宽度'),
    'crop_h': _sanitize_dimension('裁剪高度'),
    'crop_x': _sanitize_dimension('裁剪起点 X'),
    'crop_y': _sanitize_dimension('裁剪起点 Y'),
    'rate_control': _sanitize_rate_control,
    'lookahead': _sanitize_lookahead,
}

_BOOL_FIELDS = frozenset({
    'use_gpu', 'stream_copy', 'remove_audio', 'flip_h', 'flip_v',
})
_STR_FIELDS = frozenset({'output_dir', 'replace_audio_file'})


def sanitize_option_value(name: str, value: object) -> object:
    """按 ``ConvertOptions`` 字段规则收敛单个字段值（非法 / 空值返回 ``None``）。

    供参数预设导入导出、历史回放等来自 JSON 的外部映射复用：

    * 已有 sanitizer 的数值 / 枚举 / 正则字段沿用 ``ConvertOptions`` 的收敛规则
      （例如 ``quality='high'`` → ``None``、``quality=23.5`` → ``23``）；
    * 布尔 / 字符串 / 字符串列表 / 旋转角度只接受明确类型的值，其余丢弃；
    * 未知字段返回 ``None``。
    """
    if name == 'codec':
        # 旧历史 / 预设把音频编码器也存在 codec 字段（见音频页回放兼容），
        # 因此这里接受视频或音频编码器；其余规则与 ConvertOptions 一致。
        if value is None:
            return None
        if not isinstance(value, str):
            logger.warning("无效编码器 %r，已忽略", value)
            return None
        text = value.strip()
        if not text:
            return None
        if text not in _VALID_CODECS and text not in _VALID_AUDIO_CODECS:
            logger.warning("未知编码器 '%s'，已忽略", text)
            return None
        return text
    sanitizer = _FIELD_SANITIZERS.get(name)
    if sanitizer is not None:
        return sanitizer(value)
    if value is None:
        return None
    if name in _BOOL_FIELDS:
        return value if isinstance(value, bool) else None
    if name in _STR_FIELDS:
        if not isinstance(value, str):
            return None
        text = value.strip()
        return text or None
    if name == 'extra_args':
        if not isinstance(value, (list, tuple)):
            return None
        items = [item.strip() for item in value
                 if isinstance(item, str) and item.strip()]
        return items or None
    if name == 'rotate':
        number = _finite_number(value)
        if number is None or not number.is_integer():
            return None
        rotate = int(number)
        return rotate if rotate in _VALID_ROTATIONS else None
    return None
