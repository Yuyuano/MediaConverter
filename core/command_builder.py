from typing import Optional, List

from .options import ConvertOptions
from .validators import validate_extra_args
from .constants import DEFAULT_AUDIO_BITRATE, DEFAULT_IMAGE_QUALITY

_JPEG_EXT_SET = ('.jpg', '.jpeg')

# 视频质量（CRF / CQ / QP）的合法上界：x264/x265、NVENC、AMF 都是 0-51。
# 图片质量是 1-100 的另一套语义，由 build_image_opts 单独处理。
MAX_VIDEO_QUALITY = 51


def _clamp_video_quality(value: Optional[int]) -> Optional[int]:
    """把视频质量收敛到 0-51（None 表示未设置）"""
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, min(MAX_VIDEO_QUALITY, number))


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
    if opts.crop_w and opts.crop_h:
        x = opts.crop_x or 0
        y = opts.crop_y or 0
        filters.append(f"crop={opts.crop_w}:{opts.crop_h}:{x}:{y}")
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
    if opts.width or opts.height:
        w = opts.width or -1
        h = opts.height or -1
        if w == -1:
            filters.append(f"scale=-1:{h}")
        elif h == -1:
            filters.append(f"scale={w}:-1")
        else:
            filters.append(f"scale={w}:{h}")
    if opts.fps:
        filters.append(f"fps={opts.fps}")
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

    def _vaapi_upload_filters(self) -> List[str]:
        """
        VAAPI 编码所需的帧上传滤镜

        VAAPI 编码器只接受显存帧，滤镜链末尾必须 ``format=nv12,hwupload``
        （其它硬件编码器不需要，返回空列表）。

        Returns:
            List[str]: 需要追加的滤镜片段
        """
        if self._gpu_type == 'vaapi':
            return ['format=nv12,hwupload']
        return []

    def _filter_args(self, opts: ConvertOptions, upload: bool = False) -> List[str]:
        """
        构建 ``-vf`` 参数（可选追加 VAAPI 帧上传）

        Args:
            opts: 转换选项
            upload: True 表示本次编码使用 VAAPI（需要 hwupload）

        Returns:
            List[str]: ``['-vf', ...]`` 或空列表
        """
        filters = build_filter_chain(opts)
        if upload:
            filters.extend(self._vaapi_upload_filters())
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
            encoder = _LEGACY_GPU_ENCODERS.get(self._gpu_type)
        return encoder or None

    def _gpu_family(self, codec: Optional[str] = None) -> Optional[str]:
        """返回硬件编码家族：优先按编码器名后缀判断，回退到 gpu_type。"""
        name = (codec or '').lower()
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
        if (codec or '').lower() not in ('libx264', 'libx265'):
            return []
        return ['-rc-lookahead', str(max(0, min(250, int(opts.lookahead))))]

    @staticmethod
    def _is_hardware_codec(codec: Optional[str]) -> bool:
        """编码器名是否属于硬件编码家族（``*_nvenc`` / ``*_amf`` …）。"""
        name = (codec or '').lower()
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

    def map_gpu_preset(self, preset: str) -> Optional[str]:
        """把 x264 preset 名映射到硬件编码器自己的值

        VideoToolbox 与 VAAPI 没有 x264 preset 语义，返回 None（调用方据此
        不追加 ``-preset``，否则会报 "option not found" 或产生无意义参数）。

        Args:
            preset: x264 preset 名（如 ``medium``）

        Returns:
            Optional[str]: 硬件编码器对应的 preset；该编码器不支持时返回 None
        """
        if self._gpu_type in _PRESETLESS_GPU_TYPES:
            return None
        if self._gpu_type == 'nvidia':
            p_map = {
                'ultrafast': 'p1', 'superfast': 'p2', 'veryfast': 'p3',
                'faster': 'p4', 'fast': 'p4', 'medium': 'p5',
                'slow': 'p6', 'slower': 'p7', 'veryslow': 'p7'
            }
            return p_map.get(preset, 'p4')
        elif self._gpu_type == 'amd':
            p_map = {
                'ultrafast': 'speed', 'superfast': 'speed', 'veryfast': 'speed',
                'faster': 'speed', 'fast': 'balanced',
                'medium': 'balanced',
                'slow': 'quality', 'slower': 'quality', 'veryslow': 'quality'
            }
            return p_map.get(preset, 'balanced')
        elif self._gpu_type == 'intel':
            p_map = {
                'ultrafast': 'veryfast', 'superfast': 'veryfast', 'veryfast': 'veryfast',
                'faster': 'faster', 'fast': 'medium',
                'medium': 'medium',
                'slow': 'slow', 'slower': 'very_slow', 'veryslow': 'very_slow'
            }
            return p_map.get(preset, 'medium')
        return preset

    def build_video_opts(self, output_ext: str, opts: ConvertOptions) -> List[str]:
        args = []
        ext = output_ext.lower()

        if ext == '.gif':
            return self.build_gif_opts(opts)

        gpu_codec = None
        if opts.use_gpu and self._gpu_type:
            gpu_codec = self.get_gpu_encoder(ext)
        # VAAPI 需要先把帧上传到显存（format=nv12,hwupload）
        args.extend(self._filter_args(opts, upload=self._gpu_type == 'vaapi' and bool(gpu_codec)))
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
        if selected_codec:
            args.extend(['-c:v', selected_codec])
        hardware = self._is_hardware_codec(selected_codec)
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
                mapped = self.map_gpu_preset(opts.preset)
                if mapped:
                    args.extend(['-preset', mapped])
            else:
                args.extend(['-preset', opts.preset])

        args.extend(self.build_audio_opts(ext, opts))
        if opts.extra_args:
            args.extend(validate_extra_args(opts.extra_args))
        return args

    def build_gif_opts(self, opts: ConvertOptions) -> List[str]:
        quality = opts.quality if opts.quality is not None else 5
        max_colors = min(256, max(32, 32 + quality * 24))
        filter_parts = self._build_transform_filters(opts)
        w = opts.width or -1
        h = opts.height or -1
        if w == -1 and h == -1:
            w = 480
        filter_parts.append(f"scale={w}:{h}:flags=lanczos")
        fps_val = opts.fps or 30
        filter_parts.append(f"fps={fps_val}")
        filter_parts.append(f"split[s0][s1];[s0]palettegen=max_colors={max_colors}[p];[s1][p]paletteuse")
        args = ['-vf', ','.join(filter_parts), '-loop', '0']
        if opts.extra_args:
            args.extend(validate_extra_args(opts.extra_args))
        return args

    def build_audio_opts(self, ext: str, opts: ConvertOptions) -> List[str]:
        if opts.remove_audio:
            return ['-an']
        audio_codec_map = {
            '.webm': 'libopus', '.wmv': 'wmav2',
            '.mp4': 'aac', '.mov': 'aac', '.m4v': 'aac',
            '.mkv': 'aac', '.avi': 'aac', '.flv': 'aac',
            '.mp3': 'libmp3lame', '.wav': 'pcm_s16le',
            '.aac': 'aac', '.flac': 'flac', '.ogg': 'libvorbis',
            '.m4a': 'aac', '.wma': 'wmav2',
        }
        codec = opts.audio_codec or audio_codec_map.get(ext, 'aac')
        br = opts.audio_bitrate or DEFAULT_AUDIO_BITRATE
        return ['-c:a', codec, '-b:a', br]

    def build_image_opts(self, output_ext: str, opts: ConvertOptions) -> List[str]:
        args = []
        # 裁剪 / 旋转 / 翻转与视频导出同源（build_transform_filters），且必须
        # 排在 scale 之前：裁剪坐标按原始分辨率计算。
        vf = build_transform_filters(opts)
        if opts.width or opts.height:
            w = opts.width or -1
            h = opts.height or -1
            vf.append(f"scale={w}:{h}:flags=lanczos")
        q = opts.quality if opts.quality is not None else DEFAULT_IMAGE_QUALITY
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
        if not codec:
            codec = 'libx264'
        # VAAPI 编码器要求输入为显存帧，不能固定系统内存的 yuv420p
        vaapi = bool(codec) and codec.endswith('_vaapi')
        hardware = self._is_hardware_codec(codec)
        cmd = list(prefix)
        cmd.extend(['-loop', '1', '-i', input_file, '-c:v', codec])
        if vaapi:
            cmd.extend(['-t', str(duration)])
        else:
            cmd.extend(['-t', str(duration), '-pix_fmt', 'yuv420p'])
        cmd.extend(self._filter_args(opts, upload=vaapi))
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
                    mapped = self.map_gpu_preset(opts.preset)
                    if mapped:
                        cmd.extend(['-preset', mapped])
            else:
                cmd.extend(['-crf', str(quality)])
        elif hardware and opts.bitrate:
            cmd.extend(['-b:v', opts.bitrate])
        return cmd
