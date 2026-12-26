"""剪辑状态模型（单一事实来源）。

设计原则
--------
``EditModel`` 是一次剪辑会话的唯一状态：入点 / 出点、裁剪、旋转、翻转、缩放、
帧率。它同时能导出两种目标：

* :meth:`EditModel.to_options` → :class:`core.options.ConvertOptions`
  （喂给现有转换引擎，导出走与转换页完全相同的 FFmpeg 管线）；
* :meth:`EditModel.to_mpv_vf` → mpv 的 ``vf`` 滤镜串（实时预览）。

两条路径的滤镜片段来自同一个模块级纯函数
:func:`core.command_builder.build_filter_chain`，因此**预览与导出的裁剪、
旋转、翻转、缩放、帧率顺序与参数完全同源**（所见即所得）。

本模块保持零 Qt / 零 mpv 依赖，仅做纯逻辑与字符串转换，便于单测。
"""
import math
import os
from dataclasses import dataclass, replace
from typing import List, Optional, Tuple

from .options import ConvertOptions
from .command_builder import build_filter_chain
from .sequence import _to_pixels, _to_rate

#: 选区最短时长（秒）。小于一帧的选区没有意义，UI 层作钳制用。
MIN_CLIP_SECONDS = 0.05

#: 合法旋转角度
ROTATIONS = (0, 90, 180, 270)

#: 降噪算法（关闭 / 快速 / 高质量）
DENOISE_MODES = ('hqdn3d', 'nlmeans')

#: 补帧方式：minterpolate = CPU 运动补偿插帧（默认，质量优先）；
#: libplacebo = GPU 时间帧混合（快，但运动画面可能有重影，且需要 FFmpeg
#: 含 libplacebo 滤镜与可用 Vulkan 设备）
INTERPOLATE_MODES = ('minterpolate', 'libplacebo')

#: 水印 / 画中画位置
WATERMARK_POSITIONS = ('左上', '右上', '左下', '右下', '居中')

#: 变速范围（超出 FFmpeg atempo 单级 0.5-2 的能力，用多级串联处理）
SPEED_RANGE = (0.25, 4.0)

#: 分段导出最短时长（秒）
MIN_SEGMENT_SECONDS = 1

#: 音频 / 字幕轨选择与元数据的输入上限（防止明显误用）
MAX_TEXT_FIELD = 512

#: 预览缩放的安全尺寸（避免 0 / 负数进入滤镜串）
_MIN_PREVIEW_EDGE = 2


def format_timecode(seconds: Optional[float]) -> str:
    """秒 → ``HH:MM:SS.mmm``（FFmpeg 与 UI 都接受的精确时间码）

    Args:
        seconds: 秒；``None`` / 负数 / 非数字按 0 处理

    Returns:
        str: 形如 ``00:00:10.500``
    """
    value = _to_seconds(seconds)
    total_ms = int(round(max(0.0, value) * 1000))
    hours, rem = divmod(total_ms, 3600 * 1000)
    minutes, rem = divmod(rem, 60 * 1000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def parse_timecode(text: str) -> Optional[float]:
    """时间码 / 秒数文本 → 秒；无法解析返回 ``None``

    支持 ``10.5``、``10``、``1:02.5``、``01:02:03.250``；负数与非法输入返回
    ``None``（UI 据此回退到上一次有效值，而不是静默变成 0）。冒号形式按
    ``[小时:]分钟:秒`` 解析：除首段外每段必须落在 ``[0, 60)``，且结果必须是
    有限值（``nan`` / ``inf`` / ``1:-2`` / ``1:99`` 均返回 ``None``）。
    """
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    if ':' in raw:
        parts = raw.split(':')
        if len(parts) > 3:
            return None
        total = 0.0
        for index, part in enumerate(parts):
            if part == '':
                return None
            try:
                value = float(part)
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(value) or value < 0:
                return None
            # 除首段（小时 / 总分钟）外，分钟与秒必须在 [0, 60) 内
            if index > 0 and value >= 60:
                return None
            total = total * 60 + value
            if not math.isfinite(total):
                return None
        return total if total >= 0 else None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _to_seconds(value) -> float:
    """把 float / int / 数字字符串收敛成非负秒数（其它一律 0.0）"""
    if value is None:
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    return number


def _track_index(value) -> Optional[int]:
    """轨道序号收敛：``None`` / 负数 / 非数字 → ``None``（自动选择）"""
    if value is None:
        return None
    try:
        index = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return index if index >= 0 else None


def _optional_int(value) -> Optional[int]:
    """把值收敛成整数；``None`` / 布尔 / 非数字 / 非有限值返回 ``None``"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _optional_number(value) -> Optional[float]:
    """把值收敛成有限浮点数；``None`` / 布尔 / 非数字 / NaN / inf 返回 ``None``"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _text(value) -> str:
    """把字段值收敛成字符串（``None`` → 空串）"""
    return '' if value is None else str(value)


def _to_speed(value) -> float:
    """速度收敛：缺失 / 非数字 / 非有限 → 1.0；有限数值原样保留供校验与钳制"""
    if value is None or isinstance(value, bool):
        return 1.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 1.0
    if not math.isfinite(number):
        return 1.0
    return number


def _fit_preview(width: Optional[int], height: Optional[int],
                 max_width: int, max_height: int) -> Tuple[Optional[int], Optional[int]]:
    """按预览画布上限等比缩小用户设置的输出尺寸（只缩不放）"""
    if not width and not height:
        return None, None
    max_width = max(_MIN_PREVIEW_EDGE, int(max_width or 0))
    max_height = max(_MIN_PREVIEW_EDGE, int(max_height or 0))
    if width and height:
        scale = min(1.0, max_width / width, max_height / height)
        return (max(_MIN_PREVIEW_EDGE, int(round(width * scale))),
                max(_MIN_PREVIEW_EDGE, int(round(height * scale))))
    if width:
        return max(_MIN_PREVIEW_EDGE, min(int(width), max_width)), None
    if height:
        return None, max(_MIN_PREVIEW_EDGE, min(int(height), max_height))
    return None, None


@dataclass
class EditModel:
    """剪辑状态的单一事实来源（所有字段都可被 UI 修改）。

    Attributes:
        start: 入点（秒）
        end: 出点（秒）；``None`` 表示到片尾
        crop_x / crop_y / crop_w / crop_h: 裁剪框；``crop_w`` 或 ``crop_h``
            为 ``None`` 表示不裁剪
        rotate: 旋转角度（0 / 90 / 180 / 270）
        flip_h / flip_v: 水平 / 垂直翻转
        width / height: 输出缩放（``None`` 表示保持原始，单边 ``None`` 表示等比）
        fps: 输出帧率（``None`` 表示保持原始）
    """
    start: float = 0.0
    end: Optional[float] = None
    crop_x: int = 0
    crop_y: int = 0
    crop_w: Optional[int] = None
    crop_h: Optional[int] = None
    rotate: int = 0
    flip_h: bool = False
    flip_v: bool = False
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    # ── 高级处理（导出时生效；预览只反映裁剪/旋转/降噪等轻量项）──
    speed: float = 1.0                 # 变速不变调（视频 setpts + 音频 atempo）
    denoise: str = ''                  # '' / 'hqdn3d'（快） / 'nlmeans'（质量好）
    interpolate: bool = False          # 补帧到 60fps（实验性）
    interpolate_mode: str = 'minterpolate'  # 'minterpolate' / 'libplacebo'
    loudnorm: bool = False             # 响度归一化 loudnorm=I=-16:TP=-1.5:LRA=11
    silence_remove: bool = False       # 静音切除 silenceremove
    subtitle_file: str = ''            # 烧录字幕文件（.ass/.srt）
    watermark_text: str = ''           # 文字水印（drawtext）
    watermark_image: str = ''          # 图片水印 / 画中画
    watermark_video: str = ''          # 视频水印（画中画）
    watermark_position: str = '右下'
    watermark_size: int = 200          # 水印宽度（px）；视频水印缩放后的宽度
    audio_track: Optional[int] = None  # 多音轨选择（0 起）
    subtitle_track: Optional[int] = None   # 内嵌字幕轨（0 起；导出前抽取后烧录）
    metadata_title: str = ''           # 写入标题元数据
    metadata_artist: str = ''          # 写入作者元数据
    cover_image: str = ''              # 音频输出嵌入专辑封面
    segment_seconds: Optional[int] = None  # >0 时导出后按时长切分

    def __post_init__(self) -> None:
        """把外部输入的脏值收敛成合法类型（与 ``SequenceClip.__post_init__`` 同策略）

        只做**类型 / 数值收敛**，不做跨字段修正（start/end 顺序、裁剪宽高配对、
        未知旋转角度等仍由 :meth:`validate` 报告问题、由 :meth:`normalized`
        钳制），避免把「用户填错」静默吞掉。

        对「被收敛掉的原始非法值」（如 ``start='abc'``、``rotate='spin'``）记入
        ``_deferred_problems``：``validate()`` 在对应字段未被后续改成其它值时会把
        它们作为问题返回（字段被修正后自动失效），这样既完成清洗又保留校验语义。
        """
        deferred: List[Tuple[str, object, str]] = []

        raw_start = self.start
        self.start = _to_seconds(raw_start)
        if raw_start is not None:
            number = _optional_number(raw_start)
            if number is None:
                deferred.append(('start', self.start, '入点无效'))
            elif number < 0:
                deferred.append(('start', self.start, '入点不能是负数'))

        raw_end = self.end
        self.end = None if raw_end is None else _to_seconds(raw_end)
        if raw_end is not None:
            number = _optional_number(raw_end)
            if number is None:
                deferred.append(('end', self.end, '出点无效'))
            elif number < 0:
                deferred.append(('end', self.end, '出点不能是负数'))

        self.crop_x = _to_pixels(self.crop_x)
        self.crop_y = _to_pixels(self.crop_y)
        self.crop_w = None if self.crop_w is None else _to_pixels(self.crop_w)
        self.crop_h = None if self.crop_h is None else _to_pixels(self.crop_h)
        raw_rotate = self.rotate
        rotate = _optional_int(raw_rotate)
        self.rotate = 0 if rotate is None else rotate
        if raw_rotate is not None and rotate is None:
            deferred.append(('rotate', self.rotate,
                             '旋转角度只能是 0 / 90 / 180 / 270'))
        self.flip_h = bool(self.flip_h)
        self.flip_v = bool(self.flip_v)
        self.width = None if self.width is None else _to_pixels(self.width)
        self.height = None if self.height is None else _to_pixels(self.height)
        self.fps = None if self.fps is None else _to_rate(self.fps)
        self.speed = _to_speed(self.speed)
        self.denoise = _text(self.denoise)
        self.interpolate = bool(self.interpolate)
        self.interpolate_mode = _text(self.interpolate_mode)
        self.loudnorm = bool(self.loudnorm)
        self.silence_remove = bool(self.silence_remove)
        self.subtitle_file = _text(self.subtitle_file)
        self.watermark_text = _text(self.watermark_text)
        self.watermark_image = _text(self.watermark_image)
        self.watermark_video = _text(self.watermark_video)
        self.watermark_position = (
            '右下' if self.watermark_position is None
            else _text(self.watermark_position))
        size = _optional_int(self.watermark_size)
        self.watermark_size = 200 if size is None else max(16, min(4096, size))
        self.audio_track = _track_index(self.audio_track)
        self.subtitle_track = _track_index(self.subtitle_track)
        self.metadata_title = _text(self.metadata_title)
        self.metadata_artist = _text(self.metadata_artist)
        self.cover_image = _text(self.cover_image)
        raw_segment = self.segment_seconds
        self.segment_seconds = (
            None if raw_segment is None else _optional_int(raw_segment))
        if raw_segment is not None and self.segment_seconds is None:
            deferred.append(('segment_seconds', None, '分段时长无效'))
        self._deferred_problems = tuple(deferred)

    # ── 查询 ────────────────────────────────────────────
    def selection_duration(self, source_duration: Optional[float] = None) -> Optional[float]:
        """选区时长（秒）；出点为 ``None`` 时返回 ``None``（表示到底）"""
        model = self.normalized(source_duration)
        if model.end is None:
            return None
        return max(0.0, model.end - model.start)

    def crop(self) -> Optional[Tuple[int, int, int, int]]:
        """裁剪框 ``(宽, 高, x, y)``；未启用裁剪返回 ``None``"""
        crop_w = _optional_int(self.crop_w)
        crop_h = _optional_int(self.crop_h)
        if not crop_w or not crop_h or crop_w < 0 or crop_h < 0:
            return None
        return (crop_w, crop_h,
                max(0, _optional_int(self.crop_x) or 0),
                max(0, _optional_int(self.crop_y) or 0))

    # ── 校验 / 归一 ─────────────────────────────────────
    def validate(self, source_duration: Optional[float] = None) -> List[str]:
        """返回人类可读的问题列表（空列表 = 可导出）

        所有字段都经安全收敛：脏值（非数字 / NaN / 非字符串）只转成问题条目，
        不抛异常——即使字段在构造后被直接赋值。
        """
        problems: List[str] = []
        duration = _to_seconds(source_duration)

        raw_start = _optional_number(self.start)
        if raw_start is None:
            problems.append('入点无效')
            start = 0.0
        else:
            start = raw_start
            if start < 0:
                problems.append('入点不能是负数')
                start = 0.0
        if duration > 0 and start >= duration:
            problems.append('入点超出视频时长')

        if self.end is not None:
            raw_end = _optional_number(self.end)
            if raw_end is None:
                problems.append('出点无效')
            elif raw_end < 0:
                problems.append('出点不能是负数')
            elif raw_end <= start:
                problems.append('出点必须晚于入点')
            elif duration > 0 and raw_end > duration + 1e-6:
                problems.append('出点超出视频时长')

        crop_w = _optional_int(self.crop_w)
        crop_h = _optional_int(self.crop_h)
        if bool(crop_w) != bool(crop_h):
            problems.append('裁剪宽高必须同时填写')
        crop = self.crop()
        if crop is not None:
            cw, ch, cx, cy = crop
            if cw < 2 or ch < 2:
                problems.append('裁剪宽高至少为 2 像素')
            if cx < 0 or cy < 0:
                problems.append('裁剪起点不能是负数')

        rotate = _optional_int(self.rotate)
        if rotate is None or rotate not in ROTATIONS:
            problems.append('旋转角度只能是 0 / 90 / 180 / 270')

        for label, value in (('输出宽度', self.width), ('输出高度', self.height)):
            if value is None:
                continue
            dimension = _optional_int(value)
            if dimension is None:
                problems.append(f'{label}无效')
            elif dimension < 2:
                problems.append(f'{label}至少为 2 像素')

        if self.fps is not None:
            fps = _optional_number(self.fps)
            if fps is None:
                problems.append('帧率无效')
            elif fps <= 0:
                problems.append('帧率必须大于 0')

        raw_speed = self.speed
        speed_value: Optional[float] = 1.0
        if raw_speed is None:
            speed_value = 1.0
        elif raw_speed == 0:
            # 显式 0 是用户输入错误（SPEED_RANGE 为 0.25–4.0），不能静默当成
            # 1× 放过去；报错让界面提示，而不是「改了没反应」。
            speed_value = 1.0
            problems.append(f'速度必须在 {SPEED_RANGE[0]}–{SPEED_RANGE[1]} 之间')
        else:
            speed_value = _optional_number(raw_speed)
            if speed_value is None:
                problems.append('速度无效')
            elif not (SPEED_RANGE[0] <= speed_value <= SPEED_RANGE[1]):
                problems.append(f'速度必须在 {SPEED_RANGE[0]}–{SPEED_RANGE[1]} 之间')

        denoise = _text(self.denoise)
        if denoise and denoise not in DENOISE_MODES:
            problems.append('未知的降噪算法')
        interpolate_mode = _text(self.interpolate_mode)
        if (interpolate_mode
                and interpolate_mode not in INTERPOLATE_MODES):
            problems.append('未知的补帧方式')
        position = _text(self.watermark_position)
        if position not in WATERMARK_POSITIONS:
            problems.append('未知的水印位置')

        for label, raw_path in (('字幕文件', self.subtitle_file),
                                ('水印图片', self.watermark_image),
                                ('水印视频', self.watermark_video),
                                ('封面图片', self.cover_image)):
            path = _text(raw_path)
            if path and not os.path.isfile(path):
                problems.append(f'{label}不存在: {path}')

        if self.segment_seconds is not None:
            segment = _optional_int(self.segment_seconds)
            if segment is None:
                problems.append('分段时长无效')
            elif segment < MIN_SEGMENT_SECONDS:
                problems.append(f'分段时长至少 {MIN_SEGMENT_SECONDS} 秒')

        for label, raw_text in (('标题', self.metadata_title),
                                ('作者', self.metadata_artist),
                                ('水印文字', self.watermark_text)):
            if len(_text(raw_text)) > MAX_TEXT_FIELD:
                problems.append(f'{label}过长（最多 {MAX_TEXT_FIELD} 字符）')

        # 构造时被收敛掉的原始非法值（字段未被后续修正时继续报告）
        for field_name, expected, message in getattr(
                self, '_deferred_problems', ()):
            if getattr(self, field_name, None) == expected and message not in problems:
                problems.append(message)
        return problems

    def normalized(self, source_duration: Optional[float] = None) -> "EditModel":
        """钳制到合法范围后的副本（UI 直接用它渲染，避免非法中间态）"""
        duration = _to_seconds(source_duration)
        start = _to_seconds(self.start)
        end = None if self.end is None else _to_seconds(self.end)
        if duration > 0:
            start = min(start, max(0.0, duration - MIN_CLIP_SECONDS))
            if end is not None:
                end = min(max(end, start + MIN_CLIP_SECONDS), duration)
        elif end is not None:
            end = max(end, start + MIN_CLIP_SECONDS)

        crop_w = _optional_int(self.crop_w)
        crop_h = _optional_int(self.crop_h)
        if not (crop_w and crop_h and crop_w > 0 and crop_h > 0):
            crop_w = None
            crop_h = None
        crop_x = max(0, _optional_int(self.crop_x) or 0) if crop_w else 0
        crop_y = max(0, _optional_int(self.crop_y) or 0) if crop_w else 0
        rotate = _optional_int(self.rotate)
        rotate = rotate if rotate in ROTATIONS else 0
        width = _optional_int(self.width)
        width = width if width is not None and width >= 2 else None
        height = _optional_int(self.height)
        height = height if height is not None and height >= 2 else None
        fps = _optional_number(self.fps)
        fps = fps if fps is not None and fps > 0 else None
        raw_speed = self.speed
        if raw_speed is None or raw_speed == 0:
            speed_value = 1.0
        else:
            parsed_speed = _optional_number(raw_speed)
            speed_value = 1.0 if parsed_speed is None else parsed_speed
        speed = min(SPEED_RANGE[1], max(SPEED_RANGE[0], speed_value))
        denoise = _text(self.denoise)
        denoise = denoise if denoise in DENOISE_MODES else ''
        interpolate_mode = _text(self.interpolate_mode)
        if interpolate_mode not in INTERPOLATE_MODES:
            interpolate_mode = 'minterpolate'
        position = _text(self.watermark_position)
        position = position if position in WATERMARK_POSITIONS else '右下'
        size = _optional_int(self.watermark_size)
        watermark_size = 200 if size is None else max(16, min(4096, size))
        audio_track = _track_index(self.audio_track)
        subtitle_track = _track_index(self.subtitle_track)
        segment = None
        if self.segment_seconds is not None:
            value = _optional_int(self.segment_seconds)
            segment = (value if value is not None
                       and value >= MIN_SEGMENT_SECONDS else None)
        return replace(
            self, start=start, end=end, crop_w=crop_w, crop_h=crop_h,
            crop_x=crop_x, crop_y=crop_y, rotate=rotate, width=width,
            height=height, fps=fps,
            flip_h=bool(self.flip_h), flip_v=bool(self.flip_v),
            speed=speed, denoise=denoise, interpolate=bool(self.interpolate),
            interpolate_mode=interpolate_mode,
            loudnorm=bool(self.loudnorm),
            silence_remove=bool(self.silence_remove),
            subtitle_file=_text(self.subtitle_file).strip(),
            watermark_text=_text(self.watermark_text).strip(),
            watermark_image=_text(self.watermark_image).strip(),
            watermark_video=_text(self.watermark_video).strip(),
            watermark_position=position, watermark_size=watermark_size,
            audio_track=audio_track, subtitle_track=subtitle_track,
            metadata_title=_text(self.metadata_title).strip(),
            metadata_artist=_text(self.metadata_artist).strip(),
            cover_image=_text(self.cover_image).strip(),
            segment_seconds=segment)

    def has_advanced_effects(self) -> bool:
        """是否需要走「自定义导出命令」而不是现有 ``convert()`` 管线"""
        model = self.normalized()
        return bool(
            abs(model.speed - 1.0) > 1e-9 or model.denoise or model.interpolate
            or model.loudnorm or model.silence_remove or model.subtitle_file
            or model.watermark_text or model.watermark_image
            or model.watermark_video or model.metadata_title
            or model.metadata_artist or model.cover_image
            or model.segment_seconds or model.audio_track is not None
            or model.subtitle_track is not None)

    # ── 导出 / 预览 ─────────────────────────────────────
    def to_options(self, fmt: str = 'mp4',
                   source_duration: Optional[float] = None,
                   stream_copy: bool = False,
                   quality: Optional[int] = None) -> ConvertOptions:
        """转换为现有 ``ConvertOptions``（导出走既有转换管线）

        Args:
            fmt: 目标容器扩展名（不带点，如 ``mp4``）；保留给按格式差异化的
                后续扩展，当前不影响字段映射
            source_duration: 源视频时长（秒）；给出时入/出点会被钳制到片内
            stream_copy: 是否无损流复制（只能切在关键帧，调用方需自行校验）
            quality: 视频质量（CRF/QP）；``None`` 时用格式基线

        Returns:
            ConvertOptions: 可直接交给 ``MediaConverter.convert()``
        """
        del fmt  # 字段映射与容器无关；保留参数以稳定页面/预设调用约定
        model = self.normalized(source_duration)
        start = model.start
        end = model.end
        duration = _to_seconds(source_duration)
        trim_duration = None
        if end is not None:
            # 选区正好覆盖整片（入点 0、出点 ≥ 时长）时不加 -t，保持原片长度
            whole = start <= 0 and duration > 0 and end >= duration - 1e-6
            if not whole:
                trim_duration = format_timecode(end - start)
        crop = model.crop()
        opts = ConvertOptions(
            start_time=format_timecode(start) if start > 0 else None,
            trim_duration=trim_duration,
            crop_w=crop[0] if crop else None,
            crop_h=crop[1] if crop else None,
            crop_x=crop[2] if crop else None,
            crop_y=crop[3] if crop else None,
            rotate=model.rotate or None,
            flip_h=model.flip_h,
            flip_v=model.flip_v,
            width=model.width,
            height=model.height,
            fps=model.fps,
            stream_copy=bool(stream_copy),
        )
        if quality is not None:
            try:
                opts.quality = int(quality)
            except (TypeError, ValueError, OverflowError):
                pass
        return opts

    def to_mpv_vf(self, preview_width: int = 1280,
                  preview_height: int = 720) -> str:
        """生成 mpv 的 ``vf`` 滤镜串（与导出共用 :func:`build_filter_chain`）

        Args:
            preview_width / preview_height: 预览画布上限；用户设置的输出尺寸
                会等比缩到这个范围内（只缩不放），避免 4K 参数在预览里重建
                超大的滤镜链

        Returns:
            str: 形如 ``crop=800:600:100:50,transpose=1,scale=1280:-2``；
                无滤镜时返回空串
        """
        model = self.normalized()
        width, height = _fit_preview(
            model.width, model.height, preview_width, preview_height)
        preview_opts = ConvertOptions(
            crop_w=model.crop_w,
            crop_h=model.crop_h,
            crop_x=model.crop_x,
            crop_y=model.crop_y,
            rotate=model.rotate or None,
            flip_h=model.flip_h,
            flip_v=model.flip_v,
            width=width,
            height=height,
            fps=model.fps,
        )
        filters = build_filter_chain(preview_opts)
        # 降噪在预览里也应用（hqdn3d 轻量；nlmeans 太重，只在导出时生效）
        if model.denoise == 'hqdn3d':
            filters.append('hqdn3d')
        return ','.join(filters)

    def to_preview_chain(self, preview_width: int = 1280,
                         preview_height: int = 720) -> List[str]:
        """``to_mpv_vf`` 的列表形式（测试 / 诊断用）"""
        text = self.to_mpv_vf(preview_width, preview_height)
        return text.split(',') if text else []
