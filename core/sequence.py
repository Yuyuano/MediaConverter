"""多段视频序列模型（剪辑页「视频池 → 时间轴 → 多段导出」的纯逻辑层）。

设计原则
--------
``EditModel`` 描述**单个文件的一次剪辑**（入点 / 出点 / 画面参数），
``Sequence`` 描述**多个文件的播放顺序**：每段是一个 :class:`SequenceClip`
（源文件 + 源内入出点 + ffprobe 元数据），序列总时长 = Σ 每段 span。

本模块只做纯逻辑与数据转换：零 Qt、零子进程、零文件写入。ffprobe 元数据
由调用方（UI 或 ``core/probe.py``）填进 ``SequenceClip``；导出命令的构建在
:mod:`core.sequence_export`。**不要**用 ``EditModel`` 的 start/end 承载多段
（``EditModel`` 仍是单文件一次剪辑的事实来源）。
"""
import math
import os
from dataclasses import dataclass, field, replace
from typing import List, Optional, Tuple

#: 秒 / 时长比较的浮点容差
_EPSILON = 1e-6

#: 裁断后每段至少保留的时长（秒）
MIN_CLIP_SPAN = 0.01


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


def _to_pixels(value) -> int:
    """把元数据里的宽 / 高收敛成非负整数（非法值一律 0）"""
    if value is None:
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, number)


def _to_rate(value) -> float:
    """把帧率收敛成正数（非法 / 非有限 / 非正数一律 0.0）"""
    if value is None:
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number <= 0:
        return 0.0
    return number


@dataclass
class SequenceClip:
    """时间轴上的一段素材（源文件 + 源内入出点 + ffprobe 元数据）。

    Attributes:
        source: 源视频路径
        duration: 源视频总时长（秒；ffprobe 未知为 0）
        start: 源内入点（秒）
        end: 源内出点（秒）；``None`` 表示到片尾
        width / height: 源分辨率（未知 0）
        fps: 源帧率（未知 0）
        has_audio: 源文件是否有音轨（ffprobe 结论；导出据此决定是否补静音，
            不允许用 ``[i:a]`` 猜流）
        audio_codec: 源音频编码（信息展示 / 诊断用；导出统一转目标编码）
    """
    source: str = ''
    duration: float = 0.0
    start: float = 0.0
    end: Optional[float] = None
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    audio_codec: str = ''

    def __post_init__(self) -> None:
        """把外部传入的数据（ffprobe dict / 拖拽 JSON / 历史记录）收敛成合法值"""
        self.source = '' if self.source is None else str(self.source)
        self.duration = _to_seconds(self.duration)
        self.start = _to_seconds(self.start)
        if self.end is not None:
            self.end = _to_seconds(self.end)
        self.width = _to_pixels(self.width)
        self.height = _to_pixels(self.height)
        self.fps = _to_rate(self.fps)
        self.has_audio = bool(self.has_audio)
        self.audio_codec = '' if self.audio_codec is None else str(self.audio_codec)

    # ── 查询 ────────────────────────────────────────────
    @property
    def out_point(self) -> float:
        """源内出点（秒）；``end`` 为 ``None`` 表示到片尾，超出源时长时钳制"""
        point = self.duration if self.end is None else self.end
        if self.duration > 0:
            point = min(point, self.duration)
        return max(0.0, point)

    @property
    def span(self) -> float:
        """本段在序列里的时长（秒）= 出点 - 入点（至少 0）"""
        return max(0.0, self.out_point - self.start)

    @property
    def trimmed(self) -> bool:
        """是否相对源文件做过入 / 出点裁剪（全片直出为 ``False``）"""
        if self.start > _EPSILON:
            return True
        return self.end is not None and (
            self.duration <= 0 or self.end < self.duration - _EPSILON)

    # ── 序列化（拖拽 MIME / 历史记录）─────────────────
    def as_dict(self) -> dict:
        """转成可 JSON 序列化的 dict（字段名与构造参数一致）"""
        return {
            'source': self.source,
            'duration': self.duration,
            'start': self.start,
            'end': self.end,
            'width': self.width,
            'height': self.height,
            'fps': self.fps,
            'has_audio': self.has_audio,
            'audio_codec': self.audio_codec,
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'SequenceClip':
        """从 :meth:`as_dict` 的结果恢复（容忍缺字段 / 未知字段 / 脏值）

        Args:
            data: 含 ``source`` / ``duration`` / ``start`` / ``end`` / ... 的 dict

        Returns:
            SequenceClip: 收敛后的片段

        Raises:
            TypeError: ``data`` 不是 dict
        """
        if not isinstance(data, dict):
            raise TypeError('SequenceClip 数据必须是 dict')
        return cls(
            source=data.get('source', ''),
            duration=data.get('duration', 0.0),
            start=data.get('start', 0.0),
            end=data.get('end'),
            width=data.get('width', 0),
            height=data.get('height', 0),
            fps=data.get('fps', 0.0),
            has_audio=data.get('has_audio', False),
            audio_codec=data.get('audio_codec', ''),
        )


@dataclass
class Sequence:
    """多段序列（播放顺序 + 每段源内入出点）。

    Attributes:
        clips: 按播放顺序排列的片段列表（索引 0 是时间轴最左段）
    """
    clips: List[SequenceClip] = field(default_factory=list)

    def __post_init__(self) -> None:
        """允许直接传 dict 列表（历史 / 剪贴板恢复），统一转成 SequenceClip"""
        if self.clips is None:
            self.clips = []
            return
        converted: List[SequenceClip] = []
        for item in self.clips:
            if isinstance(item, SequenceClip):
                converted.append(item)
            elif isinstance(item, dict):
                converted.append(SequenceClip.from_dict(item))
            else:
                raise TypeError('Sequence 只能包含 SequenceClip 或 dict')
        self.clips = converted

    def __len__(self) -> int:
        return len(self.clips)

    def __iter__(self):
        return iter(self.clips)

    def __getitem__(self, index):
        return self.clips[index]

    # ── 查询 ────────────────────────────────────────────
    def is_empty(self) -> bool:
        """是否没有任何片段"""
        return not self.clips

    def total_duration(self) -> float:
        """序列总时长（秒）= Σ 每段 span"""
        return sum(clip.span for clip in self.clips)

    def clip_start(self, index: int) -> float:
        """第 ``index`` 段在序列时间轴上的起点（秒）

        越界钳制：``index <= 0`` 返回 0，``index >= len`` 返回总时长。
        """
        try:
            position = int(index)
        except (TypeError, ValueError):
            return 0.0
        if position <= 0:
            return 0.0
        if position >= len(self.clips):
            return self.total_duration()
        return sum(clip.span for clip in self.clips[:position])

    def locate(self, seconds: float) -> Tuple[int, float]:
        """序列时间 → (段序号, 段内偏移)。

        语义：
        * 段与段的边界归属**后一段**（``local == 0``）；
        * 总时长处（最后一段末尾）归属最后一段，``local == 该段 span``；
        * 越界钳制：负数 → 第一段 0 秒，超过总时长 → 最后一段末尾；
        * 空序列返回 ``(-1, 0.0)``。

        Args:
            seconds: 序列时间（秒）

        Returns:
            Tuple[int, float]: ``(段序号, 段内偏移秒)``
        """
        if not self.clips:
            return -1, 0.0
        target = _to_seconds(seconds)
        last = len(self.clips) - 1
        offset = 0.0
        for index, clip in enumerate(self.clips):
            span = clip.span
            if target < offset + span or index == last:
                return index, min(max(0.0, target - offset), span)
            offset += span
        return last, self.clips[last].span

    # ── 编辑 ────────────────────────────────────────────
    def add(self, clip: SequenceClip, index: Optional[int] = None) -> int:
        """插入一段素材（``index`` 为 ``None`` 时追加到末尾）

        Args:
            clip: 待插入片段
            index: 插入位置；越界钳制到 ``[0, len]``

        Returns:
            int: 实际插入位置

        Raises:
            TypeError: ``clip`` 不是 :class:`SequenceClip`
            ValueError: ``index`` 不是整数
        """
        if not isinstance(clip, SequenceClip):
            raise TypeError('只能向 Sequence 添加 SequenceClip')
        if index is None:
            self.clips.append(clip)
            return len(self.clips) - 1
        try:
            position = int(index)
        except (TypeError, ValueError) as exc:
            raise ValueError('插入位置必须是整数') from exc
        position = max(0, min(position, len(self.clips)))
        self.clips.insert(position, clip)
        return position

    def remove(self, index: int) -> Optional[SequenceClip]:
        """移除第 ``index`` 段；越界返回 ``None``（序列不变）"""
        try:
            position = int(index)
        except (TypeError, ValueError):
            return None
        if position < 0 or position >= len(self.clips):
            return None
        return self.clips.pop(position)

    def move(self, from_index: int, to_index: int) -> bool:
        """把第 ``from_index`` 段移动到 ``to_index``（拖拽排序用）

        Args:
            from_index: 源位置
            to_index: 目标位置（移动后的最终下标）

        Returns:
            bool: 是否发生了移动；下标越界返回 ``False``（序列不变）
        """
        try:
            source = int(from_index)
            target = int(to_index)
        except (TypeError, ValueError):
            return False
        size = len(self.clips)
        if not (0 <= source < size and 0 <= target < size):
            return False
        if source == target:
            return True
        clip = self.clips.pop(source)
        self.clips.insert(target, clip)
        return True

    def split(self, index: int, at: float,
              min_span: float = MIN_CLIP_SPAN) -> Optional[int]:
        """在第 ``index`` 段内按源内时间 ``at`` 把片段裁成前后两段。

        前半段为 ``[原 start, at]``，后半段为 ``[at, 原 end]``；除入出点外
        全部元数据（源 / 时长 / 分辨率 / 帧率 / 音轨信息等）经
        ``dataclasses.replace`` 原样保留。原 ``end`` 为 ``None``（到片尾）时，
        前半段 ``end = at``，后半段继续保持 ``None``；原 ``end`` 非 ``None``
        时原样保留在后半段（即使它超出源时长、由 ``out_point`` 钳制）。

        Args:
            index: 要裁断的段序号（按列表下标，不接受负数 / 越界）
            at: 裁断点在**源文件内**的秒数（不是序列时间）
            min_span: 裁断后每段至少保留的时长（秒，必须为有限正数）

        Returns:
            Optional[int]: 成功后一段（新段）的索引（即 ``index + 1``）；
            空序列 / 非法 ``index`` / 非有限 ``at`` / ``at`` 距该段入点或出点
            不足 ``min_span`` / 非法 ``min_span`` 一律返回 ``None``，且
            **不改动序列**。
        """
        if not self.clips:
            return None
        # 与 remove / move 一致接受整数与可转整数的值，但不把 1.5 静默当成 1。
        if isinstance(index, float) and not index.is_integer():
            return None
        try:
            position = int(index)
        except (TypeError, ValueError, OverflowError):
            return None
        if position < 0 or position >= len(self.clips):
            return None

        try:
            target = float(at)
            threshold = float(min_span)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(target):
            return None
        if not math.isfinite(threshold) or threshold <= 0:
            return None

        clip = self.clips[position]
        left = target - clip.start
        right = clip.out_point - target
        # 两侧都先留出浮点安全余量，避免留下零长 / 负长片段。
        if left < _EPSILON or right < _EPSILON:
            return None
        # 距端点「恰好 min_span」时浮点差可能略小于 min_span
        # （如 2.01 - 2.0），按数学值放行这 _EPSILON 的误差。
        if left + _EPSILON < threshold or right + _EPSILON < threshold:
            return None

        head = replace(clip, end=target)
        tail = replace(clip, start=target)
        self.clips[position:position + 1] = [head, tail]
        return position + 1

    def split_at(self, seconds: float,
                 min_span: float = MIN_CLIP_SPAN) -> Optional[int]:
        """在序列时间 ``seconds`` 处把所在段裁成前后两段。

        用 :meth:`locate` 定位所在段与段内偏移 ``local``，再以
        ``clip.start + local`` 调 :meth:`split`。段边界由 ``locate`` 归后一段
        （``local == 0``），首尾（``0`` 与总时长）同理，均无法裁断并返回
        ``None``；负数 / 越界 / 非有限 ``seconds`` 同样返回 ``None`` 且不改动
        序列。成功后序列总时长不变，返回新段（后一段）的索引。

        Args:
            seconds: 裁断点在**序列时间轴**上的秒数
            min_span: 裁断后每段至少保留的时长（秒，必须为有限正数）

        Returns:
            Optional[int]: 成功后一段（新段）的索引；失败返回 ``None``
        """
        if not self.clips:
            return None
        try:
            target = float(seconds)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(target):
            return None
        index, local = self.locate(target)
        if index < 0:
            return None
        clip = self.clips[index]
        return self.split(index, clip.start + local, min_span)

    # ── 校验 ────────────────────────────────────────────
    def validate(self) -> List[str]:
        """返回人类可读的问题列表（空列表 = 可导出）"""
        if not self.clips:
            return ['序列为空：请先把视频拖到时间轴']
        problems: List[str] = []
        for index, clip in enumerate(self.clips):
            prefix = f'第 {index + 1} 段'
            if not clip.source:
                problems.append(f'{prefix}：未指定源文件')
            elif not os.path.isfile(clip.source):
                problems.append(f'{prefix}：源文件不存在: {clip.source}')
            if clip.end is not None and clip.end <= clip.start:
                problems.append(f'{prefix}：出点必须晚于入点')
            if clip.span <= 0:
                problems.append(f'{prefix}：片段时长必须大于 0 秒')
            if clip.duration <= 0:
                problems.append(f'{prefix}：无法读取源时长（ffprobe 失败）')
            elif clip.start > clip.duration + _EPSILON:
                problems.append(f'{prefix}：入点超出源时长')
            elif clip.end is not None and clip.end > clip.duration + _EPSILON:
                problems.append(f'{prefix}：出点超出源时长')
            if clip.width <= 0 or clip.height <= 0:
                problems.append(f'{prefix}：无法读取分辨率（宽高未知）')
            if clip.fps <= 0:
                problems.append(f'{prefix}：无法读取帧率')
        return problems
