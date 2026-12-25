"""多段序列导出命令构建（剪辑页「视频池 → 时间轴 → 导出成一个多段视频」）。

实现方式
--------
FFmpeg **多输入 + concat filter**（而不是 concat demuxer）：每段素材是一个
独立输入（输入侧 ``-ss`` / ``-t`` 帧精确裁剪），先各自缩放 / 补边 / 统一帧率，
再由 ``concat`` 滤镜拼成一条流。这样能合并分辨率、帧率、像素格式、音轨有无
都不一致的素材，而不要求它们编码参数完全相同。

* 视频：``[k:v]`` → 裁剪 / 旋转 / 翻转（与预览同源的
  :func:`core.command_builder.build_transform_filters`）→
  ``scale=W:H:force_original_aspect_ratio=decrease`` → ``pad=W:H:(ow-iw)/2:(oh-ih)/2``
  → ``setsar=1`` → ``setpts=PTS-STARTPTS`` → ``fps=FPS`` →
  ``format=yuv420p`` → ``[vN]``；
  ``-ss`` 非帧对齐时 FFmpeg 解码出的首帧 PTS 可能略大于 0（例如 0.813s
  切到 30fps 素材是 0.020s），不重置时间戳会让 ``fps`` 丢掉首帧并在段尾
  多停一帧；每段先 ``setpts=PTS-STARTPTS`` 再统一帧率，concat 的帧数才与
  Σ 段时长一致；输出侧再用 ``-t`` 封顶到 Σ 段时长，裁掉 AAC 尾帧填充；
* 音频：有音轨的段用 ``[k:a]``；没有音轨的段追加
  ``-f lavfi -t <span> -i anullsrc=r=48000:cl=stereo`` 作为它的音频输入
  （按 ``clip.has_audio`` 决定，不用 ``[k:a]`` 猜流）→
  ``aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo`` →
  ``aresample=async=1:first_pts=0`` → ``[aN]``；
* 末尾 ``concat=n=N:v=1:a=1``（移除音频时 ``a=0``）；编码参数复用
  ``CommandBuilder.build_video_opts()`` 并剔除它自带的 ``-vf``（避免与
  ``-filter_complex`` 重复）。

目标尺寸 / 帧率：``model.width`` + ``model.height`` 都有时用模型的，否则用
第一段的（``model.fps`` 优先，否则第一段 fps）；任一取不到返回 ``None``。

高级处理：变速 / 降噪 / 补帧 / 响度 / 静音切除 / 水印 / 字幕 / 封面 /
音轨选择在本模块**不实现**（多段场景下逐段语义未定义，UI 侧会提前拦截），
但仍会构建正常的多段命令，并在 ``ExportPlan.notes`` 里写明已忽略的参数。
元数据与分段导出按普通导出一致支持。
"""
import logging
import math
import os
from pathlib import Path
from typing import List, Optional, Tuple

from .command_builder import CommandBuilder, build_transform_filters
from .constants import VIDEO_EXTS
from .edit import EditModel, format_timecode
from .export_plan import ExportPlan, _same_file, _strip_filter_args
from .sequence import SequenceClip

logger = logging.getLogger('MediaConverter')

#: 多段导出的片段数上限（每段至少一个输入 + 一条滤镜链；防止突破 FFmpeg
#: 输入数限制 / 内存与滤镜图规模）
MAX_SEQUENCE_CLIPS = 64

#: 命令行字符数安全上限（Windows CreateProcess 上限 32767，留出余量；POSIX 也
#: 避免超长 argv）。超过时构建失败返回 ``None``，由调用方提示。
MAX_COMMAND_LINE_CHARS = 30000

#: 音频统一的采样格式 / 采样率 / 声道布局（concat 要求各段一致）
_AUDIO_FILTER = ('aformat=sample_fmts=fltp:sample_rates=48000:'
                 'channel_layouts=stereo,aresample=async=1:first_pts=0')

#: 没有音轨的段补的静音源（时长由输入侧 ``-t`` 限制为段时长）
_ANULLSRC = 'anullsrc=r=48000:cl=stereo'


def _format_number(value: float) -> str:
    """数字转滤镜参数文本（整数不带小数点，小数最多 6 位有效数字）"""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return '0'
    if not math.isfinite(number):
        return '0'
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f'{number:.6g}'


def _to_positive_int(value) -> Optional[int]:
    """把尺寸类字段收敛成正整数；非法 / 0 / 负数返回 ``None``"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 else None


def _to_positive_rate(value) -> Optional[float]:
    """把帧率类字段收敛成有限正数；非法 / 非有限 / 非正数返回 ``None``"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _resolve_frame_format(model: EditModel,
                          clips: List[SequenceClip]) -> Optional[Tuple[int, int, float]]:
    """目标画面参数 ``(宽, 高, 帧率)``；任一取不到返回 ``None``

    规则：``model.width`` + ``model.height`` 都有时用模型的，否则用第一段的
    分辨率；帧率 ``model.fps`` 优先，否则第一段的 fps。
    """
    if model.width and model.height:
        width = _to_positive_int(model.width)
        height = _to_positive_int(model.height)
    else:
        first = clips[0]
        width = _to_positive_int(first.width)
        height = _to_positive_int(first.height)
    fps = (_to_positive_rate(model.fps) if model.fps
           else _to_positive_rate(clips[0].fps))
    if width is None or height is None or fps is None:
        return None
    if width < 2 or height < 2:
        return None
    # 统一取偶数：pad / scale 在 4:2:0 编码下要求偶数尺寸，奇数会让
    # "Padded dimensions cannot be smaller than input dimensions" 之类的
    # 错误在导出阶段才暴露。
    if width % 2:
        width += 1
    if height % 2:
        height += 1
    return width, height, fps


def _ignored_advanced_params(model: EditModel) -> List[str]:
    """多段导出不实现的高级处理参数（中文说明 + 字段名）"""
    ignored: List[str] = []
    if abs(model.speed - 1.0) > 1e-9:
        ignored.append('变速(speed)')
    if model.denoise:
        ignored.append('降噪(denoise)')
    if model.interpolate:
        ignored.append('补帧(interpolate)')
    if model.loudnorm:
        ignored.append('响度归一化(loudnorm)')
    if model.silence_remove:
        ignored.append('静音切除(silence_remove)')
    if model.watermark_text:
        ignored.append('文字水印(watermark_text)')
    if model.watermark_image or model.watermark_video:
        ignored.append('水印/画中画(watermark_image/watermark_video)')
    if model.subtitle_file or model.subtitle_track is not None:
        ignored.append('字幕(subtitle_file/subtitle_track)')
    if model.cover_image:
        ignored.append('封面(cover_image)')
    if model.audio_track is not None:
        ignored.append('音轨选择(audio_track)')
    return ignored


def _needs_vaapi_upload(converter, output_ext: str, use_gpu: bool) -> bool:
    """是否需要在每段滤镜链末尾追加 VAAPI 的 ``format=nv12,hwupload``"""
    if not use_gpu:
        return False
    getter = getattr(getattr(converter, 'command_builder', None),
                     'get_gpu_encoder', None)
    if not callable(getter):
        return False
    try:
        encoder = str(getter(output_ext) or '')
    except (AttributeError, TypeError, ValueError):
        return False
    return encoder.endswith('_vaapi')


def sequence_notes(clips: List[SequenceClip], *,
                   remove_audio: bool = False) -> List[str]:
    """多段序列的说明行（拼接到 ``ExportPlan.notes`` 供日志展示）

    Args:
        clips: 片段列表
        remove_audio: 是否移除音频（决定是否提示补静音）

    Returns:
        List[str]: 中文说明；空序列返回 ``['序列为空']``
    """
    clip_list = list(clips or [])
    if not clip_list:
        return ['序列为空']
    notes = [f'共 {len(clip_list)} 段']
    sizes = {(clip.width, clip.height) for clip in clip_list
             if clip.width > 0 and clip.height > 0}
    if len(sizes) > 1:
        notes.append('片段分辨率不一致，将等比缩放并补边到目标尺寸')
    rates = {round(clip.fps, 3) for clip in clip_list if clip.fps > 0}
    if len(rates) > 1:
        notes.append('片段帧率不一致，将统一到目标帧率')
    if remove_audio:
        notes.append('已移除音频（输出不含音轨）')
    else:
        silent = sum(1 for clip in clip_list if not clip.has_audio)
        if silent:
            notes.append(f'{silent} 段素材没有音轨，已用静音音轨补齐')
    return notes


def build_sequence_plan(converter, clips: List[SequenceClip], output_file: str,
                        model: EditModel, *, quality: Optional[int] = None,
                        use_gpu: bool = False,
                        rate_control: Optional[str] = None,
                        lookahead: Optional[int] = None) -> Optional[ExportPlan]:
    """构建「多段素材 → 一条视频」的导出命令

    Args:
        converter: ``MediaConverter``（提供 ``ffmpeg_path`` / ``command_builder``）
        clips: 按播放顺序排列的片段（1 段也支持，但调用方单段应走原导出路径）
        output_file: 输出文件（扩展名决定容器；仅支持视频容器）
        model: 全局画面参数（crop / rotate / flip / width / height / fps）与
            元数据 / 分段；高级处理不实现，见模块 docstring
        quality: 视频质量（CRF / QP）
        use_gpu: 是否启用硬件编码（沿用 ``opts.use_gpu``）
        rate_control: 硬件编码码率控制模式（``vbr`` / ``cbr`` / ``cq`` / ``cqp``）
        lookahead: 前瞻帧数（硬件编码或软件 x264/x265）

    Returns:
        Optional[ExportPlan]: 计划；输入不合法（空序列 / 段时长非正 /
        缺少目标分辨率或帧率 / 非视频输出 / FFmpeg 未就绪）返回 ``None``。
        ``model.remove_audio`` 若存在且为真则输出 ``-an`` 且不构建音频链
        （``EditModel`` 目前没有该字段，调用方可动态设置，缺失视为 ``False``）。
    """
    if not getattr(converter, 'ffmpeg_path', None):
        return None
    clip_list = list(clips or [])
    if not clip_list:
        return None
    if any(not isinstance(clip, SequenceClip) for clip in clip_list):
        return None
    if len(clip_list) > MAX_SEQUENCE_CLIPS:
        logger.warning("多段导出片段过多（%d > %d），已拒绝",
                       len(clip_list), MAX_SEQUENCE_CLIPS)
        return None
    if any(not clip.source or clip.span <= 0 for clip in clip_list):
        return None
    for clip in clip_list:
        if not os.path.isfile(clip.source):
            logger.warning("多段导出源文件不存在: %s", clip.source)
            return None

    output_file = str(output_file or '')
    ext = Path(output_file).suffix.lower()
    if not output_file or ext not in VIDEO_EXTS:
        return None
    if any(_same_file(clip.source, output_file) for clip in clip_list):
        logger.warning("输出文件不能与输入文件相同，请换一个输出文件名")
        return None

    # ``remove_audio`` 从原始 model 读：normalized() 是 dataclasses.replace 的
    # 副本，动态属性会丢；若后续 EditModel 正式加字段，这里也无缝生效。
    remove_audio = bool(getattr(model, 'remove_audio', False))
    normalized = model.normalized()
    frame_format = _resolve_frame_format(normalized, clip_list)
    if frame_format is None:
        return None
    width, height, fps = frame_format
    total_duration = sum(clip.span for clip in clip_list)
    builder: CommandBuilder = converter.command_builder

    notes: List[str] = sequence_notes(clip_list, remove_audio=remove_audio)
    if not (normalized.width and normalized.height):
        notes.append(f'目标尺寸取自第一段素材：{width}×{height}')
    if not normalized.fps:
        notes.append(f'目标帧率取自第一段素材：{_format_number(fps)}fps')
    ignored = _ignored_advanced_params(normalized)
    if normalized.has_advanced_effects() and ignored:
        notes.append('多段序列暂不支持高级处理参数，已忽略：' + '、'.join(ignored))

    opts = normalized.to_options(ext, total_duration, stream_copy=False,
                                 quality=quality)
    # 多段各自裁剪：全局入/出点无意义，必须清空，否则会再切一次整条输出
    opts.start_time = None
    opts.trim_duration = None
    opts.stream_copy = False
    opts.width = width
    opts.height = height
    opts.fps = fps
    opts.remove_audio = remove_audio
    opts.use_gpu = bool(use_gpu)
    opts.rate_control = rate_control
    opts.lookahead = lookahead

    # ── 输入：每段一个 -ss/-t/-i；无音轨的段再追加静音输入 ──
    cmd: List[str] = [converter.ffmpeg_path, '-y']
    for clip in clip_list:
        cmd.extend(['-ss', format_timecode(clip.start),
                    '-t', format_timecode(clip.span), '-i', clip.source])
    audio_inputs: List[int] = []
    next_input = len(clip_list)
    if not remove_audio:
        for index, clip in enumerate(clip_list):
            if clip.has_audio:
                audio_inputs.append(index)
            else:
                cmd.extend(['-f', 'lavfi', '-t', format_timecode(clip.span),
                            '-i', _ANULLSRC])
                audio_inputs.append(next_input)
                next_input += 1

    # ── 复杂滤镜图：逐段统一画面 → 逐段音频 → concat ──
    vaapi = _needs_vaapi_upload(converter, ext, opts.use_gpu)
    if vaapi:
        # VAAPI 编码必须在第一个 -i 之前注入 -vaapi_device，否则 hwupload 会报
        # "A hardware device reference is required to upload frames to."。
        _device_getter = getattr(converter, '_vaapi_device', None)
        _device = _device_getter() if callable(_device_getter) else None
        if _device:
            _i_pos = cmd.index('-i') if '-i' in cmd else len(cmd)
            cmd[_i_pos:_i_pos] = ['-vaapi_device', _device]
    filters: List[str] = []
    for index in range(len(clip_list)):
        chain = build_transform_filters(opts)
        chain.extend([
            f'scale={width}:{height}:force_original_aspect_ratio=decrease',
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2',
            'setsar=1',
            'setpts=PTS-STARTPTS',
            f'fps={_format_number(fps)}',
            'format=yuv420p',
        ])
        filters.append(f'[{index}:v]{",".join(chain)}[v{index}]')
    if remove_audio:
        concat_inputs = ''.join(f'[v{index}]' for index in range(len(clip_list)))
        filters.append(
            f'{concat_inputs}concat=n={len(clip_list)}:v=1:a=0[outv]')
    else:
        for index, audio_input in enumerate(audio_inputs):
            filters.append(f'[{audio_input}:a]{_AUDIO_FILTER}[a{index}]')
        concat_inputs = ''.join(
            f'[v{index}][a{index}]' for index in range(len(clip_list)))
        filters.append(
            f'{concat_inputs}concat=n={len(clip_list)}:v=1:a=1[outv][outa]')
    video_out = '[outv]'
    if vaapi:
        # concat 在软件帧上完成后再上传显存；逐段 hwupload 会让 concat 吃到
        # 硬件帧（不支持），与 export_plan 的「上传放最后」保持一致。
        filters.append('[outv]format=nv12,hwupload[vout_hw]')
        video_out = '[vout_hw]'
    cmd.extend(['-filter_complex', ';'.join(filters), '-map', video_out])
    if not remove_audio:
        cmd.extend(['-map', '[outa]'])

    # ── 编码参数：复用既有构建器，但剔除它自带的 -vf（滤镜已在复杂图里）──
    codec_args = _strip_filter_args(builder.build_video_opts(ext, opts))
    cmd.extend(codec_args)
    if remove_audio and '-an' not in codec_args:
        cmd.append('-an')

    # ── 元数据 ──
    cmd.extend(['-map_metadata', '0'])
    if normalized.metadata_title:
        cmd.extend(['-metadata', f'title={normalized.metadata_title}'])
        notes.append(f'标题元数据：{normalized.metadata_title}')
    if normalized.metadata_artist:
        cmd.extend(['-metadata', f'artist={normalized.metadata_artist}'])
        notes.append(f'作者元数据：{normalized.metadata_artist}')

    # 输出侧封顶到 Σ span：AAC 尾帧填充可能让容器 / 音频比序列多约 20ms。
    # 视频已由 setpts + fps 量化到段时长，这里只裁掉多出的编码尾填。
    cmd.extend(['-t', format_timecode(total_duration)])

    # ── 输出 / 分段（与 core.export_plan 的分段参数保持一致）──
    segment_pattern = None
    segment_seconds = None
    if normalized.segment_seconds:
        segment_seconds = int(normalized.segment_seconds)
        target = Path(output_file)
        segment_pattern = str(
            target.with_name(f'{target.stem}_part_%03d{target.suffix}'))
        cmd.extend(['-f', 'segment',
                    '-segment_time', str(segment_seconds),
                    '-force_key_frames', f'expr:gte(t,n_forced*{segment_seconds})',
                    '-reset_timestamps', '1'])
        notes.append(f'分段导出：每 {segment_seconds}s 一段（单次编码直接切分）')
        cmd.append(segment_pattern)
    else:
        cmd.append(output_file)

    command_chars = sum(len(str(part)) + 1 for part in cmd)
    if command_chars > MAX_COMMAND_LINE_CHARS:
        logger.warning(
            "多段导出命令过长（%d > %d 字符），已拒绝；请减少片段数或缩短路径",
            command_chars, MAX_COMMAND_LINE_CHARS)
        return None

    return ExportPlan(cmd=cmd, output_file=output_file,
                      segment_pattern=segment_pattern,
                      segment_seconds=segment_seconds,
                      cleanup_files=[], notes=notes,
                      duration=total_duration)
