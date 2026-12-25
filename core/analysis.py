"""视频分析命令构建与 FFmpeg 日志解析（纯逻辑，零 Qt / Textual 依赖）。

本模块只做两件事，不启动任何子进程：

* :func:`build_analysis_command`：按分析类型拼出 ``ffmpeg -f null -`` 探测命令；
* ``parse_*`` 与 :func:`summarize`：解析 FFmpeg stderr 文本并生成中文报告。

覆盖视频剪辑页的五个分析功能：自动去黑场、去静音、场景检测、音量统计、
响度归一化分析。所有解析函数对残缺日志统一采取「宁可少报、不抛异常」的
策略，避免一次探测失败拖垮整个剪辑流程。
"""
import json
import math
import re
from typing import Dict, List, Optional, Tuple

#: 支持的分析类型（顺序与界面展示顺序一致）
ANALYSIS_KINDS = ('black', 'silence', 'scene', 'volume', 'loudness')

#: 分析类型 → (滤镜参数名, 滤镜串, 流开关)
_ANALYSIS_SPECS: Dict[str, Tuple[str, str, str]] = {
    'black': ('-vf', 'blackdetect=d=0.5:pix_th=0.10', '-an'),
    'silence': ('-af', 'silencedetect=noise=-35dB:d=0.5', '-vn'),
    'scene': ('-vf', 'scdet=threshold=10', '-an'),
    'volume': ('-af', 'volumedetect', '-vn'),
    'loudness': ('-af', 'loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json', '-vn'),
}

# 日志里的数字 token：一直取到空白 / 逗号 / 右方括号为止，再交给 float 校验
_BLACK_START_RE = re.compile(r'black_start:\s*([^\s,\]]+)')
_BLACK_END_RE = re.compile(r'black_end:\s*([^\s,\]]+)')
_SILENCE_START_RE = re.compile(r'silence_start:\s*([^\s,\]]+)')
_SILENCE_END_RE = re.compile(r'silence_end:\s*([^\s,\]]+)')
_SCD_TIME_RE = re.compile(r'(?:lavfi\.)?scd\.time:\s*([^\s,\]]+)')
_SCD_SCORE_RE = re.compile(r'(?:lavfi\.)?scd\.score:\s*([^\s,\]]+)')
_MEAN_VOLUME_RE = re.compile(r'mean_volume:\s*([^\s,\]]+)')
_MAX_VOLUME_RE = re.compile(r'max_volume:\s*([^\s,\]]+)')

#: loudnorm JSON 中始终返回的输入字段
_LOUDNESS_INPUT_KEYS = ('input_i', 'input_tp', 'input_lra', 'input_thresh')

#: loudnorm JSON 中「有则返回」的输出字段
_LOUDNESS_OUTPUT_KEYS = ('output_i', 'output_tp', 'output_lra', 'target_offset')

#: parse_loudnorm 接受的最大 stderr 文本长度（字符数）：loudnorm 的 JSON 块
#: 总在 stderr 末尾输出，超长日志只看末尾 1 MiB，避免被超长输入拖慢。
MAX_LOUDNORM_LOG_CHARS = 1024 * 1024
#: 最多尝试解析的候选 JSON 对象个数（从后向前）
_MAX_LOUDNORM_CANDIDATES = 64
_LOUDNORM_ALL_KEYS = _LOUDNESS_INPUT_KEYS + _LOUDNESS_OUTPUT_KEYS


def _to_float(value) -> Optional[float]:
    """把日志 / JSON 里的值转成有限浮点数；缺失、非法或非有限值返回 ``None``"""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def build_analysis_command(kind: str, ffmpeg_path: str,
                           input_file: str) -> List[str]:
    """构建某类分析所需的 FFmpeg 命令（只读探测，输出到 null muxer）。

    Args:
        kind: 分析类型，取值见 :data:`ANALYSIS_KINDS`
        ffmpeg_path: FFmpeg 可执行文件路径
        input_file: 待分析媒体文件路径

    Returns:
        List[str]: 可直接交给 ``subprocess.run`` 的参数列表（不经过 shell）

    Raises:
        ValueError: ``kind`` 不是受支持的分析类型
    """
    spec = _ANALYSIS_SPECS.get(kind)
    if spec is None:
        raise ValueError(f"不支持的分析类型: {kind!r}")
    filter_flag, filter_arg, stream_flag = spec
    return [
        ffmpeg_path,
        '-hide_banner', '-nostats', '-nostdin',
        '-i', input_file,
        filter_flag, filter_arg,
        stream_flag,
        '-f', 'null', '-',
    ]


def parse_blackdetect(text: str) -> List[Tuple[float, float]]:
    """解析 ``blackdetect`` 滤镜的 stderr 日志，返回黑场区间（秒）。

    同一 ``black_start`` 只保留一条（FFmpeg 重新配置滤镜时会重复打印）；
    缺少 ``black_end``、数值非法或与之不匹配的行直接跳过。结果按起点升序。

    Args:
        text: FFmpeg stderr 全文

    Returns:
        List[Tuple[float, float]]: 升序的 ``(start, end)`` 列表
    """
    if not text:
        return []
    ranges: Dict[float, float] = {}
    for line in text.splitlines():
        start_match = _BLACK_START_RE.search(line)
        if start_match is None:
            continue
        end_match = _BLACK_END_RE.search(line)
        if end_match is None:
            continue
        start = _to_float(start_match.group(1))
        end = _to_float(end_match.group(1))
        if start is None or end is None:
            continue
        ranges[start] = end
    return sorted(ranges.items())


def parse_silencedetect(text: str) -> List[Tuple[float, float]]:
    """解析 ``silencedetect`` 滤镜日志，返回静音区间 ``(start, end)``。

    FFmpeg 先打印 ``silence_start``，稍后才打印 ``silence_end``，因此按行
    顺序配对。日志结束时仍未闭合的起点用 ``-1.0`` 作 end（调用方按「到片尾」
    解释）；没有对应起点的 ``silence_end`` 直接忽略。结果按起点升序。

    Args:
        text: FFmpeg stderr 全文

    Returns:
        List[Tuple[float, float]]: ``(start, end)`` 列表，未闭合区间 end 为 ``-1.0``
    """
    if not text:
        return []
    ranges: List[Tuple[float, float]] = []
    pending_start: Optional[float] = None
    for line in text.splitlines():
        start_match = _SILENCE_START_RE.search(line)
        if start_match is not None:
            start = _to_float(start_match.group(1))
            if start is not None:
                pending_start = start
            continue
        end_match = _SILENCE_END_RE.search(line)
        if end_match is None:
            continue
        end = _to_float(end_match.group(1))
        if end is None or pending_start is None:
            continue
        ranges.append((pending_start, end))
        pending_start = None
    if pending_start is not None:
        ranges.append((pending_start, -1.0))
    return sorted(ranges, key=lambda item: item[0])


def parse_scdet(text: str) -> List[Tuple[float, float]]:
    """解析 ``scdet`` 滤镜日志，返回 ``(time, score)`` 场景切换点。

    兼容两种日志格式：带 ``lavfi.scd.score`` 的完整行，以及只有
    ``scd.time`` / ``lavfi.scd.time`` 的变体（score 缺失记 ``0.0``）。
    结果按时间升序。

    Args:
        text: FFmpeg stderr 全文

    Returns:
        List[Tuple[float, float]]: 升序的 ``(切换时间, 场景得分)`` 列表
    """
    if not text:
        return []
    switches: List[Tuple[float, float]] = []
    for line in text.splitlines():
        time_match = _SCD_TIME_RE.search(line)
        if time_match is None:
            continue
        time_value = _to_float(time_match.group(1))
        if time_value is None:
            continue
        score_value = 0.0
        score_match = _SCD_SCORE_RE.search(line)
        if score_match is not None:
            parsed_score = _to_float(score_match.group(1))
            if parsed_score is not None:
                score_value = parsed_score
        switches.append((time_value, score_value))
    return sorted(switches, key=lambda item: item[0])


def parse_volumedetect(text: str) -> Dict[str, Optional[float]]:
    """解析 ``volumedetect`` 日志，返回 ``mean_volume`` / ``max_volume``（dBFS）。

    字段缺失或数字非法时对应值为 ``None``；两个键始终存在，方便调用方直接
    取值而不必区分「没跑完」与「没有该字段」。

    Args:
        text: FFmpeg stderr 全文

    Returns:
        Dict[str, Optional[float]]: ``{'mean_volume': ..., 'max_volume': ...}``
    """
    result: Dict[str, Optional[float]] = {'mean_volume': None, 'max_volume': None}
    if not text:
        return result
    for line in text.splitlines():
        if result['mean_volume'] is None:
            match = _MEAN_VOLUME_RE.search(line)
            if match is not None:
                parsed = _to_float(match.group(1))
                if parsed is not None:
                    result['mean_volume'] = parsed
        if result['max_volume'] is None:
            match = _MAX_VOLUME_RE.search(line)
            if match is not None:
                parsed = _to_float(match.group(1))
                if parsed is not None:
                    result['max_volume'] = parsed
    return result


def _json_object_spans(text: str) -> List[Tuple[int, int]]:
    """扫描文本里所有配对完整的 ``{...}`` 区间（忽略 JSON 字符串内的括号）"""
    spans: List[Tuple[int, int]] = []
    stack: List[int] = []
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == '{':
            stack.append(index)
        elif char == '}' and stack:
            spans.append((stack.pop(), index))
    return spans


def _outermost_spans(spans: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """筛掉嵌套在其它完整对象内部的区间，只保留最外层对象（按起点升序）"""
    outermost: List[Tuple[int, int]] = []
    max_end = -1
    for start, end in sorted(spans):
        if start < max_end:
            continue
        outermost.append((start, end))
        max_end = end
    return outermost


def parse_loudnorm(text: str) -> Dict[str, Optional[float]]:
    """解析 ``loudnorm`` 打印的 JSON 统计块（FFmpeg 写到 stderr）。

    信任边界：stderr 会混入媒体元数据等用户可控文本，不能简单取「第一个 ``{``
    到最后一个 ``}``」（元数据可以拼出跨行的合法 JSON 从而伪造响度数值）。
    这里只取最后一个**完整的最外层 JSON 对象**，且要求至少包含一个 loudnorm
    字段；同时限制输入长度（只看末尾 1 MiB）。解析失败 / 没有可用 JSON 时返回
    四个输入字段且值全为 ``None`` 的字典，调用方无需区分「探测失败」与「格式
    损坏」。

    Args:
        text: FFmpeg stderr 全文

    Returns:
        Dict[str, Optional[float]]: 四个输入字段 + 存在的输出字段
    """
    result: Dict[str, Optional[float]] = {key: None for key in _LOUDNESS_INPUT_KEYS}
    if not isinstance(text, str) or not text:
        return result
    if len(text) > MAX_LOUDNORM_LOG_CHARS:
        text = text[-MAX_LOUDNORM_LOG_CHARS:]
    spans = _outermost_spans(_json_object_spans(text))
    candidates = [(start, end) for start, end in spans
                  if any(key in text[start:end + 1]
                         for key in _LOUDNORM_ALL_KEYS)]
    for start, end in reversed(candidates[-_MAX_LOUDNORM_CANDIDATES:]):
        try:
            payload = json.loads(text[start:end + 1])
        except (json.JSONDecodeError, ValueError, RecursionError):
            continue
        if not isinstance(payload, dict):
            continue
        if not any(key in payload for key in _LOUDNORM_ALL_KEYS):
            continue
        for key in _LOUDNESS_INPUT_KEYS:
            result[key] = _to_float(payload.get(key))
        for key in _LOUDNESS_OUTPUT_KEYS:
            if key in payload:
                result[key] = _to_float(payload.get(key))
        return result
    return result


def suggest_trim_bounds(duration: float,
                        black: Optional[List[Tuple[float, float]]] = None,
                        silence: Optional[List[Tuple[float, float]]] = None,
                        threshold: float = 0.5,
                        margin: float = 0.1) -> Tuple[float, float]:
    """根据黑场 / 静音区间计算片头片尾的裁剪点。

    只有长度不小于 ``threshold`` 的空白区间参与计算；起点不超过 ``margin``
    的区间决定 ``head``，终点不小于 ``duration - margin`` 的区间决定
    ``tail``。未闭合静音（end 为 ``-1``）视为一直持续到片尾。裁掉后若剩余
    不足 0.5 秒则放弃裁剪（返回整段），避免把整条素材裁没。

    Args:
        duration: 素材总时长（秒）
        black: ``parse_blackdetect`` 结果
        silence: ``parse_silencedetect`` 结果（end 可为 -1）
        threshold: 参与计算的最短空白时长（秒）
        margin: 判定「贴片头 / 贴片尾」的容差（秒）

    Returns:
        Tuple[float, float]: ``(head, tail)``，保留 3 位小数；无需裁剪时为整段
    """
    if duration <= 0:
        return (0.0, 0.0)
    head = 0.0
    tail = duration
    for raw_start, raw_end in list(black or []) + list(silence or []):
        start = _to_float(raw_start)
        end = _to_float(raw_end)
        if start is None or end is None:
            continue
        if end < 0:
            end = duration
        if end - start < threshold:
            continue
        if start <= margin:
            head = max(head, min(max(end, 0.0), duration))
        if end >= duration - margin:
            tail = min(tail, min(max(start, 0.0), duration))
    head = min(max(head, 0.0), duration)
    tail = min(max(tail, 0.0), duration)
    if tail - head < 0.5:
        return (0.0, duration)
    return (round(head, 3), round(tail, 3))


def _safe_seconds(value) -> float:
    """把任意输入收敛成有限、非负的秒数（负数 / NaN / 非法 → ``0.0``）"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    return number


def _format_time(seconds: float, digits: int = 1) -> str:
    """秒 → ``HH:MM:SS.s`` 时间文本（``digits`` 控制小数位，默认 1 位）。

    负数 / NaN / 无法转换的输入统一显示 ``00:00:00.0``，保证报告里不会出现
    ``nan`` 或负时间；``digits=2`` 时用于场景切换点等需要百分之一秒的场合。

    Args:
        seconds: 秒
        digits: 小数位数（默认 1）

    Returns:
        str: 形如 ``00:00:02.0``（或 ``00:00:02.00``）的时间文本
    """
    value = _safe_seconds(seconds)
    scale = 10 ** digits
    ticks = int(round(value * scale))
    hours, rem = divmod(ticks, 3600 * scale)
    minutes, rem = divmod(rem, 60 * scale)
    whole_seconds, fraction = divmod(rem, scale)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}.{fraction:0{digits}d}"


def _format_optional(value, unit: str = '', digits: int = 2) -> str:
    """浮点值 → 固定小数位文本；缺失 / 非法显示「未知」（单位随值一起省略）"""
    number = _to_float(value)
    if number is None:
        return '未知'
    return f"{number:.{digits}f}{unit}"


def _coerce_ranges(result) -> List[Tuple[float, float]]:
    """把 ``parse_*`` 的区间结果收敛成浮点对列表，跳过坏数据"""
    if not result:
        return []
    try:
        items = list(result)
    except TypeError:
        return []
    ranges: List[Tuple[float, float]] = []
    for item in items:
        try:
            raw_start, raw_end = item
        except (TypeError, ValueError):
            continue
        start = _to_float(raw_start)
        end = _to_float(raw_end)
        if start is None or end is None:
            continue
        ranges.append((start, end))
    return ranges


def _coerce_scene_points(result) -> List[Tuple[float, float]]:
    """把 ``parse_scdet`` 的结果收敛成 ``(time, score)`` 浮点对列表"""
    if not result:
        return []
    try:
        items = list(result)
    except TypeError:
        return []
    points: List[Tuple[float, float]] = []
    for item in items:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            time_value = _to_float(item)
            if time_value is not None:
                points.append((time_value, 0.0))
            continue
        try:
            raw_time, raw_score = item
        except (TypeError, ValueError):
            continue
        time_value = _to_float(raw_time)
        if time_value is None:
            continue
        parsed_score = _to_float(raw_score)
        points.append((time_value, 0.0 if parsed_score is None else parsed_score))
    return points


def _summarize_black(result) -> str:
    """黑场区间 → 中文报告"""
    ranges = _coerce_ranges(result)
    if not ranges:
        return '未检测到黑场'
    lines = [f'检测到 {len(ranges)} 段黑场']
    for index, (start, end) in enumerate(ranges, 1):
        duration = max(0.0, end - start)
        lines.append(
            f'  #{index} {_format_time(start)} → {_format_time(end)}（{duration:.1f}s）')
    return '\n'.join(lines)


def _summarize_silence(result, duration: float) -> str:
    """静音区间 → 中文报告（未闭合区间显示「片尾」）"""
    ranges = _coerce_ranges(result)
    if not ranges:
        return '未检测到静音'
    lines = [f'检测到 {len(ranges)} 段静音']
    for index, (start, end) in enumerate(ranges, 1):
        if end < 0:
            lines.append(f'  #{index} {_format_time(start)} → 片尾')
            continue
        duration_value = max(0.0, end - start)
        lines.append(
            f'  #{index} {_format_time(start)} → {_format_time(end)}（{duration_value:.1f}s）')
    return '\n'.join(lines)


def _summarize_scene(result) -> str:
    """场景切换点 → 中文报告（时间精确到 0.01 秒）"""
    points = _coerce_scene_points(result)
    if not points:
        return '未检测到场景切换点'
    lines = [f'检测到 {len(points)} 个场景切换点']
    for index, (time_value, score) in enumerate(points, 1):
        lines.append(f'  #{index} {_format_time(time_value, 2)}（score {score:.1f}）')
    return '\n'.join(lines)


def _summarize_volume(result) -> str:
    """音量统计字典 → 中文报告"""
    data = result if isinstance(result, dict) else {}
    mean = _format_optional(data.get('mean_volume'), ' dB', 1)
    peak = _format_optional(data.get('max_volume'), ' dB', 1)
    return f'平均音量: {mean} / 最大音量: {peak}'


def _summarize_loudness(result) -> str:
    """响度统计字典 → 中文报告"""
    data = result if isinstance(result, dict) else {}
    return (
        f'响度分析: 输入 {_format_optional(data.get("input_i"), " LUFS")} / '
        f'True Peak {_format_optional(data.get("input_tp"), " dBTP")} / '
        f'LRA {_format_optional(data.get("input_lra"))} / '
        f'阈值 {_format_optional(data.get("input_thresh"), " LUFS")}'
    )


def summarize(kind: str, result, duration: float = 0.0) -> str:
    """把解析结果汇总成中文多行报告（无结尾换行）。

    Args:
        kind: 分析类型，取值见 :data:`ANALYSIS_KINDS`
        result: 对应 ``parse_*`` 的返回值（区间列表 / 统计字典）
        duration: 素材总时长（秒），供需要区分片尾的文案参考

    Returns:
        str: 中文报告；未知类型返回空字符串
    """
    if kind == 'black':
        return _summarize_black(result)
    if kind == 'silence':
        return _summarize_silence(result, duration)
    if kind == 'scene':
        return _summarize_scene(result)
    if kind == 'volume':
        return _summarize_volume(result)
    if kind == 'loudness':
        return _summarize_loudness(result)
    return ''
