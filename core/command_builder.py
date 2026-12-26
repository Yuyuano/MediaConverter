import logging
import math
from typing import Optional, List

from .options import ConvertOptions
from .validators import validate_extra_args
from .constants import DEFAULT_AUDIO_BITRATE, DEFAULT_IMAGE_QUALITY

logger = logging.getLogger('MediaConverter')

_JPEG_EXT_SET = ('.jpg', '.jpeg')

# 视频质量（CRF / CQ / QP）的合法上界：x264/x265、NVENC、AMF 都是 0-51。
# 图片质量是 1-100 的另一套语义，由 build_image_opts 单独处理。
MAX_VIDEO_QUALITY = 51

#: 滤镜尺寸合法域：编码器要求宽高为偶数，过大尺寸会直接拖垮内存 / 编码器
MIN_FILTER_DIM = 2
MAX_FILTER_DIM = 8192


def _clamp_video_quality(value: Optional[int]) -> Optional[int]:
    """把视频质量收敛到 0-51（None 表示未设置）"""
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0, min(MAX_VIDEO_QUALITY, number))


def _safe_dimension(value, minimum: int = MIN_FILTER_DIM,
                    maximum: int = MAX_FILTER_DIM) -> Optional[int]:
    """把尺寸收敛到 ``[minimum, maximum]`` 内的**偶数**；非法 / 0 / 负数返回 ``None``

    构建期就保证 FFmpeg 收到的宽高是偶数且在安全上界内，避免把
    "width not divisible by 2" 留到运行期失败，也防止巨型尺寸直通 ``scale=``。
    向下取偶（1921 → 1920）保证裁剪 / 缩放结果不超出用户给定范围。
    """
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    number = int(number)
    if number <= 0:
        return None
    number = max(minimum, min(maximum, number))
    return number - (number % 2)


def _safe_offset(value) -> int:
    """把裁剪起点收敛成 ``[0, MAX_FILTER_DIM]`` 内的整数；非法值按 0 处理"""
    if value is None or isinstance(value, bool):
        return 0
    if not isinstance(value, (int, float)):
        return 0
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    return max(0, min(MAX_FILTER_DIM, int(number)))


def _safe_fps(value) -> Optional[float]:
    """把帧率收敛成有限正数；非法 / 0 / 负数 / NaN / inf 返回 ``None``"""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return value if isinstance(value, int) else number


# 支持硬件编码的容器（其它容器保持软件编码）
_GPU_VIDEO_EXT_SET = ('.mp4', '.mov', '.mkv', '.m4v', '.flv', '.avi')

# 旧版「厂商 → H.264 编码器」映射：仅在 manager 没有可用 GPUStatus 时兜底
_LEGACY_GPU_ENCODERS = {
    'nvidia': 'h264_nvenc',
    'amd': 'h264_amf',
    'intel': 'h264_qsv',
}

# 没有 x264 preset 语义的硬件编码家族：VideoToolbox / VAAPI
# （给它们传 -preset 会被 FFmpeg 忽略或直接报“option not found”）
_PRESETLESS_GPU_TYPES = ('apple', 'vaapi')

#: 各输出容器可安全流复制的音频编码器（``None`` 表示容器不限制）
#: 只收录封装层明确支持的常见编码；不在表内的保守走重编码，避免
#: ``-c:a copy`` 把不兼容音频塞进容器导致转码失败或生成异常文件。
_COPY_SAFE_AUDIO_CODECS = {
    '.mp4': frozenset({'aac', 'mp3', 'ac3', 'eac3', 'alac', 'flac'}),
    '.m4v': frozenset({'aac', 'mp3', 'ac3', 'eac3', 'alac', 'flac'}),
    '.mov': frozenset({
        'aac', 'mp3', 'ac3', 'eac3', 'alac', 'flac',
        'pcm_s16le', 'pcm_s16be', 'pcm_s24le', 'pcm_s24be',
        'pcm_s32le', 'pcm_s32be', 'pcm_f32le', 'pcm_f32be',
    }),
    '.mkv': None,
    '.webm': frozenset({'opus', 'vorbis'}),
    '.avi': frozenset({
        'mp3', 'mp2', 'ac3', 'eac3', 'aac',
        'pcm_s16le', 'pcm_u8', 'pcm_s24le',
    }),
    '.flv': frozenset({'aac', 'mp3'}),
    '.ts': frozenset({'aac', 'mp3', 'ac3', 'eac3', 'mp2'}),
    '.m2ts': frozenset({'aac', 'mp3', 'ac3', 'eac3', 'mp2'}),
    '.wmv': frozenset({'wmav2', 'wmapro', 'mp3'}),
}


def can_copy_audio(source_codec: Optional[str], output_ext: str) -> bool:
    """源音频编码能否在目标容器里直接流复制（``-c:a copy``）

    用于避免「只处理视频（裁剪/缩放/降噪/补帧…）却把音频重编码成 AAC
    192k」造成的世代损失与额外耗时。编码或容器未知 / 不在安全表内一律
    返回 ``False``，保守地走重编码。

    Args:
        source_codec: 源首个音频流的编码器名（如 ``aac`` / ``opus``）
        output_ext: 目标扩展名（含点，如 ``.mp4``）

    Returns:
        bool: 是否可以安全使用 ``-c:a copy``
    """
    codec = str(source_codec or '').strip().lower()
    if not codec:
        return False
    ext = str(output_ext or '').strip().lower()
    if ext not in _COPY_SAFE_AUDIO_CODECS:
        return False
    allowed = _COPY_SAFE_AUDIO_CODECS[ext]
    return allowed is None or codec in allowed

# 厂商无关的码率控制模式 → 各硬件编码器自己的取值
_RATE_CONTROL_MAP = {
    'nvidia': {'vbr': 'vbr', 'cbr': 'cbr', 'cq': 'vbr', 'cqp': 'constqp'},
    'amd': {'vbr': 'vbr_peak', 'cbr': 'cbr', 'cq': 'qvbr', 'cqp': 'cqp'},
    'vaapi': {'vbr': 'VBR', 'cbr': 'CBR', 'cq': 'ICQ', 'cqp': 'CQP'},
}

# 编码器名后缀 → 硬件家族（用户在下拉框显式选择时也能识别）
_GPU_CODEC_FAMILIES = (
    ('_nvenc', 'nvidia'),
    ('_amf', 'amd'),
    ('_qsv', 'intel'),
    ('_videotoolbox', 'apple'),
    ('_vaapi', 'vaapi'),
)


def build_transform_filters(opts: ConvertOptions) -> List[str]:
    """裁剪/旋转/翻转滤镜（裁剪基于原始分辨率，必须置于旋转与 scale 之前）。

    模块级纯函数：**预览（mpv vf）与导出（FFmpeg -vf）共用同一份实现**，
    保证「所见即所得」。``gui/pages/edit_page.py`` 与 ``core/edit.py``
    不得另写一套裁剪/旋转/翻转逻辑。

    Args:
        opts: 转换选项（读取 crop_* / rotate / flip_h / flip_v）

    Returns:
        List[str]: 滤镜片段，顺序固定为 crop → transpose → hflip → vflip
    """
    filters = []
    crop_w = _safe_dimension(opts.crop_w)
    crop_h = _safe_dimension(opts.crop_h)
    if crop_w is not None and crop_h is not None:
        x = _safe_offset(opts.crop_x)
        y = _safe_offset(opts.crop_y)
        filters.append(f"crop={crop_w}:{crop_h}:{x}:{y}")
    if opts.rotate == 90 or opts.rotate == 180 or opts.rotate == 270:
        if opts.rotate == 90:
            filters.append("transpose=1")
        elif opts.rotate == 270:
            filters.append("transpose=2")
        else:
            filters.append("transpose=2,transpose=2")
    if opts.flip_h:
        filters.append("hflip")
    if opts.flip_v:
        filters.append("vflip")
    return filters


def build_filter_chain(opts: ConvertOptions) -> List[str]:
    """完整滤镜链：crop → transpose → flip → scale → fps（不含 VAAPI 上传）。

    预览层直接把返回值拼成 mpv 的 ``vf`` 字符串；导出层在末尾追加
    ``format=nv12,hwupload``（VAAPI）后作为 ``-vf`` 参数。

    Args:
        opts: 转换选项

    Returns:
        List[str]: 滤镜片段列表（可能为空）
    """
    filters = build_transform_filters(opts)
    width = _safe_dimension(opts.width)
    height = _safe_dimension(opts.height)
    if width is not None or height is not None:
        w = width if width is not None else -1
        h = height if height is not None else -1
        # 未指定的一边用 -2 而不是 -1：-1 只保持宽高比、不保证偶数，libx264 /
        # libx265 要求宽高均为偶数，奇数会直接报 "height not divisible by 2"。
        # -2 会就近取偶数，同时仍保持宽高比。
        if w == -1:
            filters.append(f"scale=-2:{h}")
        elif h == -1:
            filters.append(f"scale={w}:-2")
        else:
            filters.append(f"scale={w}:{h}")
    fps = _safe_fps(opts.fps)
    if fps is not None:
        filters.append(f"fps={fps}")
    return filters


class CommandBuilder:
    """构建 FFmpeg 命令行参数（无状态，从 FFmpegManager 读取 GPU 状态）"""

    def __init__(self, ffmpeg_mgr):
        self._mgr = ffmpeg_mgr

    @property
    def _gpu_type(self) -> Optional[str]:
        return self._mgr.gpu_type

    def _build_transform_filters(self, opts: ConvertOptions) -> List[str]:
        """裁剪/旋转/翻转滤镜（模块级 :func:`build_transform_filters` 的委托）"""
        return build_transform_filters(opts)

    def _vaapi_upload_filters(self, codec: Optional[str] = None) -> List[str]:
        """
        VAAPI 编码所需的帧上传滤镜

        VAAPI 编码器只接受显存帧，滤镜链末尾必须 ``format=nv12,hwupload``
        （其它硬件编码器不需要，返回空列表）。

        Args:
            codec: 本次实际使用的编码器；给出时按编码器名判断（显式选择
                ``*_vaapi`` 时即使 manager 的 gpu_type 不是 vaapi 也要上传）

        Returns:
            List[str]: 需要追加的滤镜片段
        """
        if codec is not None:
            return (['format=nv12,hwupload']
                    if str(codec).lower().endswith('_vaapi') else [])
        if self._gpu_type == 'vaapi':
            return ['format=nv12,hwupload']
        return []

    def _filter_args(self, opts: ConvertOptions, upload: bool = False,
                     codec: Optional[str] = None) -> List[str]:
        """
        构建 ``-vf`` 参数（可选追加 VAAPI 帧上传）

        Args:
            opts: 转换选项
            upload: True 表示本次编码使用 VAAPI（需要 hwupload）
            codec: 本次实际使用的编码器（用于确认 VAAPI 上传）

        Returns:
            List[str]: ``['-vf', ...]`` 或空列表
        """
        filters = build_filter_chain(opts)
        if upload:
            filters.extend(self._vaapi_upload_filters(codec))
        if filters:
            return ['-vf', ','.join(filters)]
        return []

    def build_filter(self, opts: ConvertOptions) -> List[str]:
        return self._filter_args(opts)

    def _detected_encoder(self) -> Optional[str]:
        """从显卡检测结论里取实际可用的硬件编码器

        真实 :class:`core.ffmpeg.GPUStatus` 的 ``usable`` 是 bool；测试替身
        （MagicMock）的 ``usable`` 不是 bool，此时返回 None 走旧版厂商映射。

        Returns:
            Optional[str]: 实际检测到的编码器名；不可用/取不到返回 None
        """
        status = getattr(self._mgr, 'gpu_status', None)
        usable = getattr(status, 'usable', None)
        if not isinstance(usable, bool) or not usable:
            return None
        encoder = getattr(status, 'encoder', None)
        if isinstance(encoder, str) and encoder:
            return encoder
        return None

    def get_gpu_encoder(self, ext: str) -> Optional[str]:
        """返回实际检测到的硬件编码器（没有可用硬件/容器不支持时返回 None）

        Args:
            ext: 输出文件扩展名（小写，如 ``.mp4``）

        Returns:
            Optional[str]: 编码器名（如 ``h264_nvenc`` / ``h264_videotoolbox``）
        """
        suffix = (ext or '').lower()
        if suffix not in _GPU_VIDEO_EXT_SET:
            return None
        encoder = self._detected_encoder()
        if encoder is None:
            # 兼容只设置了 gpu_type 的旧调用方 / 测试替身
            encoder = _LEGACY_GPU_ENCODERS.get(self._gpu_type or '')
        return encoder or None

    def _gpu_family(self, codec: Optional[str] = None) -> Optional[str]:
        """返回硬件编码家族：优先按编码器名后缀判断，回退到 gpu_type。"""
        name = str(codec or '').lower()
        for suffix, family in _GPU_CODEC_FAMILIES:
            if name.endswith(suffix):
                return family
        return self._gpu_type

    def get_gpu_rate_control_args(
        self, codec: Optional[str], opts: ConvertOptions
    ) -> List[str]:
        """硬件编码的码率控制模式 / lookahead 参数。

        Args:
            codec: 本次实际使用的编码器（用于按后缀识别厂商）
            opts: 转换选项（``rate_control`` / ``lookahead``）

        Returns:
            List[str]: 追加到命令行的参数；无设置或该厂商不支持时为空
        """
        family = self._gpu_family(codec)
        args: List[str] = []
        mode = (opts.rate_control or '').strip().lower()
        if mode:
            mapped = _RATE_CONTROL_MAP.get(family or '', {}).get(mode)
            if mapped:
                if family == 'vaapi':
                    args.extend(['-rc_mode', mapped])
                else:
                    args.extend(['-rc', mapped])
        if opts.lookahead is not None:
            depth = max(0, min(250, int(opts.lookahead)))
            if family == 'nvidia':
                args.extend(['-rc-lookahead', str(depth)])
            elif family == 'intel':
                args.extend(['-look_ahead', '1', '-look_ahead_depth', str(depth)])
            elif family == 'amd':
                if depth > 0:
                    args.extend(['-preanalysis', 'true',
                                 '-preanalysis_depth', str(depth)])
                else:
                    args.extend(['-preanalysis', 'false'])
            # VideoToolbox / VAAPI 没有对应选项：静默忽略，避免命令失败
        return args

    def get_software_lookahead_args(
        self, codec: Optional[str], opts: ConvertOptions
    ) -> List[str]:
        """软件 x264/x265 的 lookahead（其它软件编码器不支持该选项）。"""
        if opts.lookahead is None:
            return []
        if str(codec or '').lower() not in ('libx264', 'libx265'):
            return []
        return ['-rc-lookahead', str(max(0, min(250, int(opts.lookahead))))]

    @staticmethod
    def _is_hardware_codec(codec: Optional[str]) -> bool:
        """编码器名是否属于硬件编码家族（``*_nvenc`` / ``*_amf`` …）。"""
        name = str(codec or '').lower()
        return any(name.endswith(suffix) for suffix, _family in _GPU_CODEC_FAMILIES)

    def get_gpu_quality_args(self, quality: int,
                             rate_control: Optional[str] = None,
                             codec: Optional[str] = None) -> List[str]:
        """硬件编码器的质量参数（各厂商选项名不同）

        Args:
            quality: CRF / QP 质量值
            rate_control: 可选的码率控制模式（仅影响 nvidia CQP 的选项名）
            codec: 可选的编码器名；用于显式选择硬件编码器时识别厂商
        """
        family = self._gpu_family(codec)
        quality = _clamp_video_quality(quality) or 0
        if family == 'nvidia':
            if (rate_control or '').lower() == 'cqp':
                return ['-qp', str(quality)]
            return ['-cq', str(quality)]
        elif family == 'amd':
            if (rate_control or '').lower() == 'cq':
                # AMF 的 QVBR 质量刻度与 CRF 同量级（1-51）
                return ['-qvbr_quality_level', str(quality)]
            return ['-qp_i', str(quality), '-qp_p', str(quality)]
        elif family == 'intel':
            return ['-global_quality', str(quality)]
        elif family == 'apple':
            # VideoToolbox 用 1-100 质量刻度（越高越好），把 CRF 0-51 反向映射
            scaled = max(1, min(100, round(100 - quality * 100 / 51)))
            return ['-q:v', str(scaled)]
        elif family == 'vaapi':
            # VAAPI：默认 / CQP 用 -qp；ICQ / VBR 等质量模式用 -global_quality
            if (rate_control or '').lower() in ('cq', 'vbr', 'cbr'):
                return ['-global_quality', str(quality)]
            return ['-qp', str(quality)]
        return ['-crf', str(quality)]

    def map_gpu_preset(self, preset: str,
                       codec: Optional[str] = None) -> Optional[str]:
        """把 x264 preset 名映射到硬件编码器自己的值

        VideoToolbox 与 VAAPI 没有 x264 preset 语义，返回 None（调用方据此
        不追加 ``-preset``，否则会报 "option not found" 或产生无意义参数）。

        Args:
            preset: x264 preset 名（如 ``medium``）
            codec: 本次实际使用的编码器（如 ``h264_amf``）；给出时按
                :meth:`_gpu_family` 的编码器家族分派，避免显式选择硬件编码器
                时套用 manager 的 ``gpu_type`` 对应的另一张 preset 表；
                ``None`` 时保持旧行为（按 ``gpu_type``）

        Returns:
            Optional[str]: 硬件编码器对应的 preset；该编码器不支持时返回 None
        """
        family = self._gpu_family(codec)
        if family in _PRESETLESS_GPU_TYPES:
            return None
        if family == 'nvidia':
            p_map = {
                'ultrafast': 'p1', 'superfast': 'p2', 'veryfast': 'p3',
                'faster': 'p4', 'fast': 'p4', 'medium': 'p5',
                'slow': 'p6', 'slower': 'p7', 'veryslow': 'p7'
            }
            return p_map.get(preset, 'p4')
        elif family == 'amd':
            p_map = {
                'ultrafast': 'speed', 'superfast': 'speed', 'veryfast': 'speed',
                'faster': 'speed', 'fast': 'balanced',
                'medium': 'balanced',
                'slow': 'quality', 'slower': 'quality', 'veryslow': 'quality'
            }
            return p_map.get(preset, 'balanced')
        elif family == 'intel':
            p_map = {
                'ultrafast': 'veryfast', 'superfast': 'veryfast', 'veryfast': 'veryfast',
                'faster': 'faster', 'fast': 'medium',
                'medium': 'medium',
                'slow': 'slow', 'slower': 'very_slow', 'veryslow': 'very_slow'
            }
            return p_map.get(preset, 'medium')
        return preset

    def build_video_opts(self, output_ext: str, opts: ConvertOptions,
                         source_audio_codec: Optional[str] = None) -> List[str]:
        args = []
        ext = output_ext.lower()

        if ext == '.gif':
            return self.build_gif_opts(opts)

        gpu_codec = None
        if opts.use_gpu and self._gpu_type:
            gpu_codec = self.get_gpu_encoder(ext)
        codec_map = {
            '.mp4': 'libx264', '.mov': 'libx264', '.m4v': 'libx264',
            '.avi': 'libxvid', '.mkv': 'libx264', '.webm': 'libvpx-vp9',
            '.wmv': 'wmv2', '.flv': 'libx264',
            '.ts': 'mpeg2video', '.m2ts': 'libx264',
        }
        if gpu_codec:
            for k in list(codec_map.keys()):
                if k not in ('.webm', '.wmv'):
                    codec_map[k] = gpu_codec
        selected_codec = opts.codec or codec_map.get(ext)
        # 未启用 GPU 时显式选择的硬件编码器按 CPU 回退处理（与 converter 的
        # _cpu_fallback_opts 语义一致）：硬件编码器缺少 -vaapi_device / hwupload
        # 等配置必然失败，改用容器默认软件编码器并告警。
        if self._is_hardware_codec(selected_codec) and not opts.use_gpu:
            software_codec = codec_map.get(ext)
            logger.warning(
                "未启用 GPU 加速，忽略硬件编码器 %s，改用 %s",
                selected_codec, software_codec or '软件编码')
            selected_codec = software_codec
        # VAAPI 需要先把帧上传到显存（format=nv12,hwupload）；按实际编码器判断，
        # 显式选择 h264_vaapi 时即使 manager 的 gpu_type 不是 vaapi 也要上传。
        upload = bool(opts.use_gpu and selected_codec
                      and str(selected_codec).lower().endswith('_vaapi'))
        args.extend(self._filter_args(opts, upload=upload, codec=selected_codec))
        if selected_codec:
            args.extend(['-c:v', selected_codec])
        hardware = bool(opts.use_gpu) and self._is_hardware_codec(selected_codec)
        if hardware:
            args.extend(self.get_gpu_rate_control_args(selected_codec, opts))
        else:
            args.extend(self.get_software_lookahead_args(selected_codec, opts))

        cbr_like = (opts.rate_control or '').lower() in ('cbr', 'vbr')
        quality = _clamp_video_quality(opts.quality)
        if hardware:
            if cbr_like and opts.bitrate:
                args.extend(['-b:v', opts.bitrate])
            elif quality is not None:
                args.extend(self.get_gpu_quality_args(
                    quality, opts.rate_control, selected_codec))
            elif opts.bitrate:
                args.extend(['-b:v', opts.bitrate])
        elif quality is not None:
            args.extend(['-crf', str(quality)])
        elif opts.bitrate:
            args.extend(['-b:v', opts.bitrate])

        if opts.preset:
            if hardware:
                mapped = self.map_gpu_preset(opts.preset, selected_codec)
                if mapped:
                    args.extend(['-preset', mapped])
            else:
                args.extend(['-preset', opts.preset])

        args.extend(self.build_audio_opts(
            ext, opts, source_audio_codec=source_audio_codec))
        if opts.extra_args:
            args.extend(validate_extra_args(opts.extra_args))
        return args

    def build_gif_opts(self, opts: ConvertOptions) -> List[str]:
        try:
            quality = int(opts.quality) if opts.quality is not None else 5
        except (TypeError, ValueError, OverflowError):
            quality = 5
        quality = max(0, min(100, quality))
        max_colors = min(256, max(32, 32 + quality * 24))
        filter_parts = self._build_transform_filters(opts)
        width = _safe_dimension(opts.width)
        height = _safe_dimension(opts.height)
        w = width if width is not None else -1
        h = height if height is not None else -1
        if w == -1 and h == -1:
            w = 480
        filter_parts.append(f"scale={w}:{h}:flags=lanczos")
        fps_val = _safe_fps(opts.fps) or 30
        filter_parts.append(f"fps={fps_val}")
        filter_parts.append(f"split[s0][s1];[s0]palettegen=max_colors={max_colors}[p];[s1][p]paletteuse")
        # GIF 容器没有音频：显式 -an，避免 FFmpeg 仍去映射/处理音轨
        args = ['-vf', ','.join(filter_parts), '-loop', '0', '-an']
        if opts.extra_args:
            args.extend(validate_extra_args(opts.extra_args))
        return args

    def build_audio_opts(self, ext: str, opts: ConvertOptions,
                         source_audio_codec: Optional[str] = None) -> List[str]:
        if opts.remove_audio:
            return ['-an']
        # 用户未指定音频编码 / 码率且源音频与目标容器兼容时直接流复制：
        # 避免只改视频（裁剪/缩放/降噪/补帧…）却把音频重编码造成世代损失。
        if (not opts.audio_codec and not opts.audio_bitrate
                and can_copy_audio(source_audio_codec, ext)):
            return ['-c:a', 'copy']
        audio_codec_map = {
            '.webm': 'libopus', '.wmv': 'wmav2',
            '.mp4': 'aac', '.mov': 'aac', '.m4v': 'aac',
            '.mkv': 'aac', '.avi': 'aac', '.flv': 'aac',
            '.mp3': 'libmp3lame', '.wav': 'pcm_s16le',
            '.aac': 'aac', '.flac': 'flac', '.ogg': 'libvorbis',
            '.m4a': 'aac', '.wma': 'wmav2',
        }
        codec = opts.audio_codec or audio_codec_map.get(ext, 'aac')
        if codec == 'copy':
            return ['-c:a', 'copy']
        # FLAC / PCM 是无损编码，没有码率语义（-b:a 会被静默忽略）
        if codec == 'flac' or str(codec).startswith('pcm_'):
            return ['-c:a', codec]
        br = opts.audio_bitrate or DEFAULT_AUDIO_BITRATE
        return ['-c:a', codec, '-b:a', br]

    def build_image_opts(self, output_ext: str, opts: ConvertOptions) -> List[str]:
        args = []
        # 裁剪 / 旋转 / 翻转与视频导出同源（build_transform_filters），且必须
        # 排在 scale 之前：裁剪坐标按原始分辨率计算。
        vf = build_transform_filters(opts)
        width = _safe_dimension(opts.width)
        height = _safe_dimension(opts.height)
        if width is not None or height is not None:
            w = width if width is not None else -1
            h = height if height is not None else -1
            vf.append(f"scale={w}:{h}:flags=lanczos")
        try:
            q = int(opts.quality) if opts.quality is not None else DEFAULT_IMAGE_QUALITY
        except (TypeError, ValueError, OverflowError):
            q = DEFAULT_IMAGE_QUALITY
        q = max(0, min(100, q))
        ext = output_ext.lower()
        if ext in _JPEG_EXT_SET:
            jpeg_q = max(2, min(31, 32 - int((q / 100) * 30)))
            args.extend(['-q:v', str(jpeg_q)])
        elif ext == '.png':
            compression = 9 - min(9, max(0, int((q / 100) * 9)))
            args.extend(['-compression_level', str(compression)])
        elif ext == '.webp':
            args.extend(['-q:v', str(min(max(q, 1), 100))])
        if vf:
            args.extend(['-vf', ','.join(vf)])
        return args

    def build_stream_copy_cmd(self, opts: ConvertOptions) -> List[str]:
        args = ['-map_metadata', '0']
        if opts.remove_audio:
            args.extend(['-c:v', 'copy', '-an'])
        else:
            args.extend(['-c:v', 'copy', '-c:a', 'copy'])
        return args

    def build_img_to_video_cmd(self, input_file: str, opts: ConvertOptions, prefix: List[str]) -> List[str]:
        duration = opts.trim_duration or "5"
        codec = opts.codec
        if not codec and opts.use_gpu:
            codec = self.get_gpu_encoder('.mp4')
        if self._is_hardware_codec(codec) and not opts.use_gpu:
            logger.warning(
                "未启用 GPU 加速，忽略硬件编码器 %s，改用 libx264", codec)
            codec = None
        if not codec:
            codec = 'libx264'
        # VAAPI 编码器要求输入为显存帧，不能固定系统内存的 yuv420p
        vaapi = bool(codec) and str(codec).endswith('_vaapi')
        hardware = bool(opts.use_gpu) and self._is_hardware_codec(codec)
        cmd = list(prefix)
        cmd.extend(['-loop', '1', '-i', input_file, '-c:v', codec])
        if vaapi:
            cmd.extend(['-t', str(duration)])
        else:
            cmd.extend(['-t', str(duration), '-pix_fmt', 'yuv420p'])
        cmd.extend(self._filter_args(opts, upload=vaapi, codec=codec))
        if hardware:
            cmd.extend(self.get_gpu_rate_control_args(codec, opts))
        else:
            cmd.extend(self.get_software_lookahead_args(codec, opts))
        quality = _clamp_video_quality(opts.quality)
        if quality is not None and not (
                hardware and (opts.rate_control or '').lower() in ('cbr', 'vbr')
                and opts.bitrate):
            if hardware:
                cmd.extend(self.get_gpu_quality_args(
                    quality, opts.rate_control, codec))
                if opts.preset:
                    mapped = self.map_gpu_preset(opts.preset, codec)
                    if mapped:
                        cmd.extend(['-preset', mapped])
            else:
                cmd.extend(['-crf', str(quality)])
        elif hardware and opts.bitrate:
            cmd.extend(['-b:v', opts.bitrate])
        return cmd
