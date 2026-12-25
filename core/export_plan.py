"""高级导出命令构建（剪辑页专用）。

普通剪辑（剪切 / 裁剪 / 旋转 / 缩放 / 帧率）继续走 ``MediaConverter.convert()``；
本模块负责把「变速、降噪、补帧、响度、静音切除、字幕烧录、水印/画中画、元数据、
封面、多轨选择」编排成一条完整 FFmpeg 命令，再交给
``MediaConverter.run_command()`` 执行（复用进度 / 取消 / 失败诊断）。

设计取舍
--------
* 入点/出点仍用输入侧 ``-ss`` / ``-t``（帧精确且快）——与 ``build_command()`` 一致。
* 能放进 ``-vf`` / ``-af`` 的滤镜就不上 ``-filter_complex``；只有图片/视频水印
  需要第二条输入时才用复杂图（含音频链时一并放进去）。
* 预设 `-map` 规则：视频输出默认不写 map（让 FFmpeg 自动挑），只有用户显式选
  音轨或使用复杂图时才显式映射。
* 字幕：外部文件直接烧录；仅给「内嵌字幕轨」时先抽取到 ``tmp/subs/`` 再烧录，
  ``ExportPlan.cleanup_files`` 记录临时文件，导出结束由调用方清理。
"""
import logging
import math
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from .command_builder import CommandBuilder
from .constants import AUDIO_EXTS, VIDEO_EXTS
from .edit import EditModel, format_timecode
from .paths import tmp_dir

logger = logging.getLogger('MediaConverter')

#: 启动清理 ``tmp/subs`` 残留的默认阈值（小时）
STALE_TMP_HOURS = 24.0

#: 水印 / 画中画位置 → overlay / drawtext 坐标表达式
_POSITION_EXPR = {
    '左上': ('24', '24'),
    '右上': ('W-w-24', '24'),
    '左下': ('24', 'H-h-24'),
    '右下': ('W-w-24', 'H-h-24'),
    '居中': ('(W-w)/2', '(H-h)/2'),
}

#: drawtext 的位置变量名与 overlay 不同：main_w/main_h + 文本宽高 tw/th
_DRAWTEXT_POSITION = {
    '左上': ('24', '24'),
    '右上': ('main_w-tw-24', '24'),
    '左下': ('24', 'main_h-th-24'),
    '右下': ('main_w-tw-24', 'main_h-th-24'),
    '居中': ('(main_w-tw)/2', '(main_h-th)/2'),
}

#: atempo 单级只支持 0.5–2.0，超出时串联多级
_ATEMPO_MIN = 0.5
_ATEMPO_MAX = 2.0


@dataclass
class ExportPlan:
    """一条待执行的高级导出命令及其后续动作"""
    cmd: List[str]
    output_file: str
    segment_pattern: Optional[str] = None
    segment_seconds: Optional[int] = None
    extract_subtitle: Optional[Tuple[int, str]] = None
    cleanup_files: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    #: 真实输出时长（秒）：选区 span / 变速后时长；供进度基准（None = 未知）
    duration: Optional[float] = None

    @property
    def produce_check_path(self) -> str:
        """给 ``run_command`` 做「是否产出」判断的路径（分段时取第一段）"""
        if self.segment_pattern:
            return self.segment_pattern.replace('%03d', '000')
        return self.output_file


def _escape_filter_value(raw: str) -> str:
    """把任意文本转义成 FFmpeg 滤镜参数值（无引号形式，两级转义）

    FFmpeg 解析滤镜串有两级：

    1. filtergraph 级：``[]',;`` 是结构性字符，``\\`` 用于转义；
    2. 滤镜参数级：选项以 ``:`` 分隔，``'`` 用于引用、``\\`` 用于转义。

    因此每个特殊字符都要按「参数级先转义、filtergraph 级再转义」处理，
    且**不加引号**——单引号一旦进入值里就无法在引号内转义，会导致路径被
    提前截断（实测 ``it's.srt`` 变成 ``its.srt``）。百分号在
    ``expansion=none`` 的 drawtext 里按字面渲染，无需转义。
    """
    out: List[str] = []
    for char in str(raw):
        if char == '\\':
            second = '\\\\'
        elif char == "'":
            second = "\\'"
        elif char == ':':
            second = '\\:'
        else:
            second = char
        for item in second:
            if item == '\\':
                out.append('\\\\')
            elif item == "'":
                out.append("\\'")
            elif item in ',;[]':
                out.append('\\' + item)
            else:
                out.append(item)
    return ''.join(out)


def _escape_filter_path(path: str) -> str:
    """滤镜参数里的文件路径转义（无引号、两级转义；保留原始路径分隔符）"""
    return _escape_filter_value(path)


def _escape_drawtext(text: str) -> str:
    """drawtext 文本转义（配合 ``expansion=none`` 使用，无引号、两级转义）

    ``expansion=none`` 让 ``%``、``%{n}`` 等全部按字面渲染；文本开头的空格会被
    FFmpeg 的参数解析吞掉，这里单独转义保留（水印文本在
    :meth:`EditModel.normalized` 中已 strip，此处理只是让辅助函数本身健壮）。
    """
    raw = str(text)
    leading = ''
    index = 0
    while index < len(raw) and raw[index] == ' ':
        leading += '\\\\ '
        index += 1
    return leading + _escape_filter_value(raw[index:])


def _same_file(left: str, right: str) -> bool:
    """判断两个路径是否指向同一个文件（大小写 / 符号链接 / 硬链接安全）

    与 ``core.converter._same_file`` 语义一致：两个路径都存在时优先
    ``os.path.samefile``（按文件 ID 识别硬链接别名），否则退回
    ``realpath + normcase`` 比较。
    """
    if not left or not right:
        return False
    try:
        if os.path.exists(left) and os.path.exists(right):
            if os.path.samefile(left, right):
                return True
    except (OSError, ValueError):
        pass

    def _normalized(path: str) -> str:
        try:
            return os.path.normcase(os.path.realpath(os.path.abspath(path)))
        except (OSError, ValueError):
            return os.path.normcase(os.path.abspath(path))

    return _normalized(left) == _normalized(right)


def _find_font_file() -> str:
    """找一个可用的字体文件（drawtext 在 Windows 上默认 fontconfig 可能缺配置）"""
    candidates = (
        'C:/Windows/Fonts/msyh.ttc',
        'C:/Windows/Fonts/msyh.ttf',
        'C:/Windows/Fonts/arial.ttf',
        '/System/Library/Fonts/PingFang.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
    )
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return ''


def atempo_chain(speed: float) -> List[str]:
    """把任意速度拆成若干级 ``atempo``（单级范围 0.5–2.0）"""
    try:
        value = float(speed)
    except (TypeError, ValueError):
        return []
    if abs(value - 1.0) < 1e-9 or value <= 0:
        return []
    parts: List[str] = []
    while value > _ATEMPO_MAX + 1e-9:
        parts.append(f'atempo={_ATEMPO_MAX:g}')
        value /= _ATEMPO_MAX
    while value < _ATEMPO_MIN - 1e-9:
        parts.append(f'atempo={_ATEMPO_MIN:g}')
        value /= _ATEMPO_MIN
    if abs(value - 1.0) > 1e-9:
        parts.append(f'atempo={value:.6g}')
    return parts


def _watermark_overlay_filters(model: EditModel, input_index: int,
                               main_chain: List[str], *,
                               shortest: bool = False) -> Tuple[List[str], str]:
    """构造「主画面 + 水印」复杂滤镜图，返回 (滤镜列表, 输出标签)

    ``shortest=True`` 用于循环视频水印（``-stream_loop -1`` 的无限输入）：
    overlay 必须开启 ``shortest=1``，否则主画面结束后仍会反复输出最后一帧，
    输出永不结束（源时长未知时尤其致命）。
    """
    x_expr, y_expr = _POSITION_EXPR.get(
        model.watermark_position, _POSITION_EXPR['右下'])
    width = int(model.watermark_size or 200)
    chain = ','.join(main_chain) if main_chain else 'null'
    overlay = f'overlay={x_expr}:{y_expr}'
    if shortest:
        overlay += ':shortest=1'
    filters = [
        f'[{input_index}:v]scale={width}:-1[wm]',
        f'[0:v]{chain}[base]',
        f'[base][wm]{overlay}[vout]',
    ]
    return filters, '[vout]'


def build_export_plan(converter, input_file: str, output_file: str,
                      model: EditModel, *, source_duration: float = 0.0,
                      quality: Optional[int] = None,
                      use_gpu: bool = False,
                      rate_control: Optional[str] = None,
                      lookahead: Optional[int] = None,
                      stream_copy: bool = False) -> Optional[ExportPlan]:
    """构建高级导出计划

    Args:
        converter: ``MediaConverter``（提供 ``command_builder`` / 文件信息）
        input_file: 源文件
        output_file: 输出文件（扩展名决定容器）
        model: 剪辑模型（含高级处理参数）
        source_duration: 源时长（入/出点钳制用）
        quality: 视频质量（CRF/QP）
        use_gpu: 是否启用硬件编码
        rate_control: 硬件编码码率控制模式（``vbr`` / ``cbr`` / ``cq`` / ``cqp``）
        lookahead: 前瞻帧数（硬件编码或软件 x264/x265）
        stream_copy: 无损流复制（与高级处理互斥，只做剪切/改封装）

    Returns:
        Optional[ExportPlan]: 计划；无法构建（缺 FFmpeg / 无高级处理且命令构建失败）返回 None
    """
    if not getattr(converter, 'ffmpeg_path', None):
        return None
    if not input_file or not output_file:
        return None
    if _same_file(input_file, output_file):
        logger.warning("输出文件不能与输入文件相同，请换一个输出文件名")
        return None
    builder: CommandBuilder = converter.command_builder
    normalized = model.normalized(source_duration)
    ext = Path(output_file).suffix.lower()
    is_audio_output = ext in AUDIO_EXTS
    is_video_output = ext in VIDEO_EXTS or ext == '.gif'
    if not (is_audio_output or is_video_output):
        return None

    opts = normalized.to_options(ext, source_duration,
                                 stream_copy=stream_copy, quality=quality)
    opts.use_gpu = bool(use_gpu) and not stream_copy
    if not stream_copy:
        opts.rate_control = rate_control
        opts.lookahead = lookahead
    # 简单路径：没有高级处理且不需要多轨/字幕时，完全交给既有的 build_command()
    if stream_copy or (not normalized.has_advanced_effects()
                       and normalized.audio_track is None):
        cmd = converter.build_command(input_file, output_file, opts)
        if cmd is None:
            return None
        notes = []
        if stream_copy and normalized.has_advanced_effects():
            notes.append('流复制模式已忽略高级处理参数（无损切割优先）')
        return ExportPlan(cmd=cmd, output_file=output_file, notes=notes,
                          duration=_output_duration(normalized, source_duration))

    notes: List[str] = []
    cleanup: List[str] = []
    extract_subtitle: Optional[Tuple[int, str]] = None

    # ── 输入与剪切（输入侧 -ss / -t）──
    cmd: List[str] = [converter.ffmpeg_path, '-y']
    if opts.start_time:
        cmd.extend(['-ss', opts.start_time])
    if opts.trim_duration:
        cmd.extend(['-t', opts.trim_duration])
    cmd.extend(['-i', input_file])

    # ── 附加输入：水印 / 画中画 / 封面 ──
    watermark_index = None
    loop_watermark = False
    if is_video_output and (normalized.watermark_image
                            or normalized.watermark_video):
        watermark_source = normalized.watermark_video or normalized.watermark_image
        if normalized.watermark_video:
            cmd.extend(['-stream_loop', '-1'])
            loop_watermark = True
            notes.append('视频水印（画中画）循环播放')
        cmd.extend(['-i', watermark_source])
        watermark_index = 1
        notes.append(f'水印/画中画：{Path(watermark_source).name}')

    cover_index = None
    if is_audio_output and normalized.cover_image:
        cmd.extend(['-i', normalized.cover_image])
        cover_index = 1
        notes.append(f'嵌入专辑封面：{Path(normalized.cover_image).name}')

    # ── 视频滤镜链 ──
    base_opts = normalized.to_options(ext, source_duration)
    video_chain = _base_video_chain(builder, base_opts)
    # VAAPI 帧上传必须放在所有 CPU 滤镜之后（见下方 video_chain 末尾 /
    # 复杂图 overlay 之后），否则 denoise / interpolate / 字幕 / 水印
    # 这些 CPU 滤镜会拿到显存帧直接失败。
    vaapi_upload = bool(
        opts.use_gpu and getattr(converter, 'gpu_type', '') == 'vaapi')
    if vaapi_upload:
        # VAAPI 编码必须在 -i 之前注入 -vaapi_device <render node>，否则 FFmpeg
        # 报 "A hardware device reference is required to upload frames to."。
        # converter.build_command 会注入，但本模块自己拼 argv，需要在此补上。
        _device_getter = getattr(converter, '_vaapi_device', None)
        _device = _device_getter() if callable(_device_getter) else None
        if _device:
            _i_pos = cmd.index('-i') if '-i' in cmd else len(cmd)
            cmd[_i_pos:_i_pos] = ['-vaapi_device', _device]
    if normalized.denoise == 'hqdn3d':
        video_chain.append('hqdn3d')
        notes.append('降噪：hqdn3d（快速）')
    elif normalized.denoise == 'nlmeans':
        video_chain.append('nlmeans=s=1.0:p=7:r=15')
        notes.append('降噪：nlmeans（质量优先，较慢）')
    if normalized.interpolate:
        interpolate_mode = normalized.interpolate_mode
        libplacebo_ok = False
        if interpolate_mode == 'libplacebo':
            checker = getattr(converter, 'has_filter', None)
            if callable(checker):
                try:
                    libplacebo_ok = bool(checker('libplacebo'))
                except (OSError, ValueError, TypeError, RuntimeError):
                    libplacebo_ok = False
            else:
                libplacebo_ok = True
        if libplacebo_ok:
            # libplacebo 的 frame_mixer 是时间帧混合（非运动补偿）：GPU 快，
            # 但快速运动画面会有重影，作为用户显式选择的备选方式。
            video_chain.append('libplacebo=fps=60:frame_mixer=linear')
            notes.append('补帧到 60fps（libplacebo GPU 帧混合：快速，运动画面可能有重影）')
        else:
            # scd=fdiff 显式开启帧差场景切换检测：转场处直接复制/切换而不是做
            # 跨镜头运动补偿，避免转场产生鬼影（不同 FFmpeg 版本默认值可能变化）。
            video_chain.append(
                'minterpolate=fps=60:mi_mode=mci:mc_mode=aobmc:scd=fdiff')
            if interpolate_mode == 'libplacebo':
                notes.append('当前 FFmpeg 不含 libplacebo 滤镜，补帧已回退 minterpolate')
            else:
                notes.append('补帧到 60fps（minterpolate，实验性：显存/CPU 占用高）')
    if abs(normalized.speed - 1.0) > 1e-9:
        video_chain.append(f'setpts=PTS/{normalized.speed:.6g}')
        notes.append(f'变速 {normalized.speed:g}×（视频 setpts）')
    subtitle_for_burn = normalized.subtitle_file
    if not subtitle_for_burn and normalized.subtitle_track is not None:
        target = str(tmp_dir() / 'subs' / f'{uuid.uuid4().hex}.srt')
        try:
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            target = ''
        if target:
            subtitle_for_burn = target
            extract_subtitle = (int(normalized.subtitle_track), target)
            cleanup.append(target)
            notes.append(f'烧录内嵌字幕轨 #{normalized.subtitle_track}')
    if subtitle_for_burn:
        video_chain.append(
            f"subtitles=filename={_escape_filter_path(subtitle_for_burn)}")
        notes.append(f'烧录字幕：{Path(subtitle_for_burn).name}')
    if normalized.watermark_text:
        x_expr, y_expr = _DRAWTEXT_POSITION.get(
            normalized.watermark_position, _DRAWTEXT_POSITION['右下'])
        font = _find_font_file()
        font_arg = (f"fontfile={_escape_filter_path(font)}:" if font else '')
        video_chain.append(
            "drawtext={}expansion=none:text={}:fontcolor=white:fontsize=28:"
            "box=1:boxcolor=black@0.4:boxborderw=8:x={}:y={}".format(
                font_arg, _escape_drawtext(normalized.watermark_text),
                x_expr, y_expr))
        notes.append(f'文字水印：{normalized.watermark_text}')

    # ── 音频滤镜链 ──
    audio_chain: List[str] = []
    if not opts.remove_audio:
        if abs(normalized.speed - 1.0) > 1e-9:
            audio_chain.extend(atempo_chain(normalized.speed))
        if normalized.silence_remove:
            audio_chain.append(
                'silenceremove=start_periods=1:start_threshold=-40dB:'
                'stop_periods=-1:stop_threshold=-40dB:stop_duration=0.3')
            notes.append('静音切除（silenceremove）')
        if normalized.loudnorm:
            audio_chain.append('loudnorm=I=-16:TP=-1.5:LRA=11')
            notes.append('响度归一化 loudnorm（I=-16 LUFS / TP=-1.5 dBTP）')

    use_complex = watermark_index is not None
    audio_in = (f'[0:a:{int(normalized.audio_track)}]'
                if normalized.audio_track is not None else '[0:a]')
    if use_complex:
        filters, video_out = _watermark_overlay_filters(
            normalized, watermark_index, video_chain,
            shortest=loop_watermark)
        if vaapi_upload:
            hw_out = '[vout_hw]'
            filters.append(f'{video_out}format=nv12,hwupload{hw_out}')
            video_out = hw_out
        if audio_chain:
            filters.append(f'{audio_in}{",".join(audio_chain)}[aout]')
        cmd.extend(['-filter_complex', ';'.join(filters)])
        cmd.extend(['-map', video_out])
        if audio_chain:
            cmd.extend(['-map', '[aout]'])
        elif not opts.remove_audio:
            # 复杂图分支同样尊重音轨选择：只 map 选中的轨，而非全部音轨
            if normalized.audio_track is not None:
                cmd.extend(['-map', f'0:a:{int(normalized.audio_track)}'])
            else:
                cmd.extend(['-map', '0:a?'])
        if normalized.audio_track is not None:
            notes.append(f'音轨选择：第 {normalized.audio_track + 1} 条')
    else:
        if is_video_output and (video_chain or vaapi_upload):
            if vaapi_upload:
                video_chain.append('format=nv12,hwupload')
            cmd.extend(['-vf', ','.join(video_chain)])
        if audio_chain:
            cmd.extend(['-af', ','.join(audio_chain)])
        if normalized.audio_track is not None:
            if is_video_output:
                cmd.extend(['-map', '0:v:0',
                            '-map', f'0:a:{int(normalized.audio_track)}'])
            else:
                cmd.extend(['-map', f'0:a:{int(normalized.audio_track)}'])
            notes.append(f'音轨选择：第 {normalized.audio_track + 1} 条')

    # ── 编码参数 ──
    if is_audio_output:
        codec_args = builder.build_audio_opts(ext, opts)
        if cover_index is not None:
            codec_args = ['-c:a', opts.audio_codec or 'aac',
                          '-b:a', opts.audio_bitrate or '192k'] \
                if opts.audio_codec or opts.audio_bitrate else codec_args
        cmd.extend(codec_args)
        if cover_index is not None:
            cmd.extend(['-map', f'0:a:{normalized.audio_track or 0}',
                        '-map', f'{cover_index}:v:0',
                        '-c:v', 'mjpeg', '-disposition:v', 'attached_pic'])
            notes.append('专辑封面以 attached_pic 方式嵌入')
    else:
        source_audio_codec = ''
        if not audio_chain and not opts.remove_audio:
            getter = getattr(converter, 'get_cached_info', None)
            if callable(getter):
                try:
                    info = getter(input_file)
                except (OSError, ValueError, TypeError):
                    info = {}
                if isinstance(info, dict):
                    source_audio_codec = str(info.get('audio_codec') or '')
        codec_args = builder.build_video_opts(
            ext, opts, source_audio_codec=source_audio_codec)
        codec_args = _strip_filter_args(codec_args)
        cmd.extend(codec_args)
        if opts.remove_audio and '-an' not in cmd:
            cmd.extend(['-an'])

    # ── 元数据（覆盖 -map_metadata 0 中的同名项）──
    if loop_watermark:
        # 循环水印是无限输入，必须显式限制输出时长，否则 FFmpeg 永不结束：
        # * 已知输出时长（选区 span / 变速换算）→ 输出侧 -t 封顶；
        # * 源时长未知且选区到片尾 → 没有可用的有限 -t，改用输出侧 -shortest
        #   （overlay 滤镜同时带 shortest=1，双保险防止无限写盘）。
        limit = _watermark_time_limit(normalized, source_duration)
        if limit is not None:
            cmd.extend(['-t', limit])
        else:
            cmd.append('-shortest')
    cmd.extend(['-map_metadata', '0'])
    if normalized.metadata_title:
        cmd.extend(['-metadata', f'title={normalized.metadata_title}'])
        notes.append(f'标题元数据：{normalized.metadata_title}')
    if normalized.metadata_artist:
        cmd.extend(['-metadata', f'artist={normalized.metadata_artist}'])
        notes.append(f'作者元数据：{normalized.metadata_artist}')

    # ── 输出 / 分段 ──
    segment_pattern = None
    segment_seconds = None
    if normalized.segment_seconds and is_video_output:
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
    elif normalized.segment_seconds:
        notes.append('分段导出只对视频输出生效，已忽略')
        cmd.append(output_file)
    else:
        cmd.append(output_file)
    return ExportPlan(cmd=cmd, output_file=output_file,
                      segment_pattern=segment_pattern,
                      segment_seconds=segment_seconds,
                      extract_subtitle=extract_subtitle,
                      cleanup_files=cleanup, notes=notes,
                      duration=_output_duration(normalized, source_duration))


def _output_duration(normalized: EditModel, source_duration: float) -> Optional[float]:
    """输出时长 = 选区 span / 变速倍率；源时长与出点都未知时返回 None"""
    try:
        source = float(source_duration)
    except (TypeError, ValueError, OverflowError):
        source = 0.0
    if not math.isfinite(source) or source < 0:
        source = 0.0
    if source <= 0 and normalized.end is None:
        return None
    end = normalized.end if normalized.end is not None else source
    span = max(0.0, float(end) - float(normalized.start))
    speed = float(normalized.speed or 1.0)
    if not math.isfinite(speed) or speed <= 0:
        return None
    return span / speed if abs(speed - 1.0) > 1e-9 else span


def _watermark_time_limit(normalized: EditModel,
                          source_duration: float) -> Optional[str]:
    """循环视频水印的输出时长上限（``-t`` 值）；无法确定时返回 ``None``"""
    duration = _output_duration(normalized, source_duration)
    if duration is None or duration <= 0:
        return None
    return format_timecode(duration)


def _base_video_chain(builder: CommandBuilder, opts) -> List[str]:
    """基础视频链（裁剪/旋转/翻转/缩放/帧率；VAAPI 时补 hwupload）"""
    chain = list(builder.build_filter(opts))
    if chain and chain[0] == '-vf':
        chain = chain[1].split(',')
    elif not chain:
        chain = []
    codec = (opts.codec or '').lower()
    if codec.endswith('_vaapi') and chain:
        chain.append('format=nv12,hwupload')
    return chain


def _strip_filter_args(args: List[str]) -> List[str]:
    """从命令参数里去掉 ``-vf`` / ``-af`` 及其值（本模块自行构建滤镜）"""
    result: List[str] = []
    skip_next = False
    for item in args:
        if skip_next:
            skip_next = False
            continue
        if item in ('-vf', '-af'):
            skip_next = True
            continue
        result.append(item)
    return result


def _is_link_like(path: Path) -> bool:
    """路径是否为符号链接 / Windows 目录联接（清理时一律跳过）"""
    try:
        if path.is_symlink():
            return True
        checker = getattr(path, 'is_junction', None)
        return bool(checker()) if callable(checker) else False
    except OSError:
        return True


def _inside_tmp(path) -> Optional[Path]:
    """把清理路径解析成 ``tmp_dir()`` 内的真实路径；越界 / 符号链接返回 ``None``"""
    if not path:
        return None
    target = Path(path)
    if _is_link_like(target):
        logger.warning("拒绝清理符号链接/联接: %s", target)
        return None
    try:
        root = tmp_dir().resolve()
        resolved = target.resolve()
    except (OSError, ValueError) as exc:
        logger.debug("清理路径解析失败: %s (%s)", target, exc)
        return None
    try:
        resolved.relative_to(root)
    except ValueError:
        logger.warning("拒绝清理 tmp 之外的路径: %s", resolved)
        return None
    if resolved == root:
        logger.warning("拒绝清理 tmp 根目录: %s", resolved)
        return None
    return resolved


def _normalize_max_age(max_age_hours) -> float:
    """清理阈值收敛：非法 / 非正 / 非有限值回退默认阈值"""
    if isinstance(max_age_hours, bool) or not isinstance(max_age_hours, (int, float)):
        return STALE_TMP_HOURS
    try:
        value = float(max_age_hours)
    except (OverflowError, TypeError, ValueError):
        return STALE_TMP_HOURS
    return value if math.isfinite(value) and value > 0 else STALE_TMP_HOURS


def cleanup_plan(plan: ExportPlan) -> None:
    """清理计划产生的临时文件（内嵌字幕抽取结果等）

    安全约束：只删除位于 ``tmp_dir()`` 之内、非符号链接 / 联接的普通文件；
    计划里出现 tmp 之外的路径（被篡改 / 调用方误填）时跳过并告警，绝不删除
    用户文件。无论是否删除成功，``plan.cleanup_files`` 都会被清空。
    """
    for raw in list(getattr(plan, 'cleanup_files', None) or []):
        target = _inside_tmp(raw)
        if target is None:
            continue
        try:
            if target.is_file():
                os.unlink(target)
            elif target.exists():
                logger.warning("跳过非普通文件的临时清理项: %s", target)
        except OSError as exc:
            logger.warning("清理临时文件失败: %s (%s)", target, exc)
    plan.cleanup_files = []


def cleanup_stale(max_age_hours: float = STALE_TMP_HOURS,
                  now: Optional[float] = None) -> int:
    """清理 ``tmp/subs`` 下超龄的临时字幕文件（启动时调用）

    只删除 ``tmp_dir()/subs`` 内、非符号链接 / 联接的普通文件，且 mtime 早于
    ``now - max_age_hours``；越界路径与单文件失败只告警并继续。返回删除数量。

    Args:
        max_age_hours: 超过多少小时视为残留（默认 :data:`STALE_TMP_HOURS`）
        now: 注入当前时间戳（测试用）；``None`` 取 ``time.time()``
    """
    hours = _normalize_max_age(max_age_hours)
    current = time.time()
    if now is not None:
        try:
            candidate = float(now)
        except (TypeError, ValueError, OverflowError):
            candidate = current
        if math.isfinite(candidate):
            current = candidate
    cutoff = current - hours * 3600.0
    root = tmp_dir() / 'subs'
    if _is_link_like(root):
        logger.warning("拒绝清理符号链接目录: %s", root)
        return 0
    try:
        if not root.is_dir():
            return 0
        resolved_root = root.resolve()
        resolved_root.relative_to(tmp_dir().resolve())
    except (OSError, ValueError):
        logger.warning("拒绝清理 tmp 之外的目录: %s", root)
        return 0
    try:
        entries = list(resolved_root.iterdir())
    except OSError as exc:
        logger.debug("列举临时目录失败: %s (%s)", resolved_root, exc)
        return 0
    removed = 0
    for entry in entries:
        if _is_link_like(entry):
            logger.debug("跳过符号链接: %s", entry)
            continue
        try:
            if not entry.is_file():
                continue
            mtime = entry.stat(follow_symlinks=False).st_mtime
            if mtime > cutoff:
                continue
            os.unlink(entry)
            removed += 1
        except OSError as exc:
            logger.warning("清理过期临时文件失败: %s (%s)", entry, exc)
    return removed
