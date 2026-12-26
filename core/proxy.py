"""720p 预览代理的命令构建与「是否需要代理」判定（纯逻辑，不启动进程）。

为什么需要代理
--------------
剪辑页用 libmpv 直接预览 4K / 高码率源文件时，解码与 seek 会明显卡顿，还会和
后台转码抢 CPU。常见做法（DaVinci Resolve / Premiere / Kdenlive 的 "proxy"）是
用低分辨率、低码率的 H.264 副本做预览，**导出永远用原片**——代理只是可再生
的中间产物，本模块不负责落盘位置（见 :mod:`core.proxy_cache`）。

代理参数（预览专用，不追求画质）
--------------------------------
* H.264 ``libx264`` + AAC，720p，``-crf 28``、``-preset veryfast``（编码快）；
* ``-threads 2``：给播放器 / 其它任务留 CPU，避免预览时代理编码把机器占满；
* ``-g 48 -keyint_min 48 -sc_threshold 0``：固定 2 秒（按 24fps 计）关键帧间隔，
  seek 时不必回退太远，拖动进度条更跟手；
* ``-movflags +faststart``：moov 前置，mpv 打开更快；
* ``-fps_mode vfr``：保持源时间戳，不按帧率复制 / 丢帧（预览音画同步依赖它）。
"""

from pathlib import Path
from typing import Tuple

from .preview_quality import smart_needs_proxy as _smart_needs_proxy

#: 代理目标高度（px）：横屏等比的短边、竖屏等比的长边都缩到该值
PROXY_HEIGHT = 720
#: 代理目标宽度（px）：只用于源分辨率未知时的兜底 scale 上限
PROXY_WIDTH = 1280
#: 精确缩放允许的最大目标宽度（px）：极宽源算出的宽度超过它时改用兜底
#: ``force_original_aspect_ratio=decrease``（宽高都被 1280×720 框住），
#: 避免生成超大 ``scale=`` 让 x264 失败。
MAX_PROXY_WIDTH = 4096
#: 代理视频质量（CRF 越大越糊、文件越小；28 是预览常用的「够看」档）
PROXY_CRF = 28
#: x264 编码预设（veryfast 在速度 / 体积间折中）
PROXY_PRESET = 'veryfast'
#: 固定关键帧间隔（帧）：配合 ``-keyint_min`` 与关闭场景切换，方便精确 seek
PROXY_GOP = 48
#: 代理编码线程数：刻意压低，避免和播放 / 其它转换任务抢 CPU
PROXY_THREADS = 2
#: 代理音轨码率（AAC 立体声 128k 足够预览）
PROXY_AUDIO_BITRATE = '128k'

#: 智能档阈值：像素 > 1920×1080、宽 > 1920、高 > 1080、码率 > 20 Mbps
#: 才值得生成代理（1080p 及以下的 H.264 源通常直接预览就够）
SMART_MAX_WIDTH = 1920
SMART_MAX_HEIGHT = 1080
SMART_MAX_PIXELS = SMART_MAX_WIDTH * SMART_MAX_HEIGHT
SMART_MAX_BITRATE = 20_000_000


def smart_needs_proxy(width, height, bitrate=0) -> bool:
    """
    按「智能档」阈值判断是否需要生成预览代理

    与页面一致的判定：像素数 > 1920×1080，或宽 > 1920，或高 > 1080，或码率
    > 20 Mbps 时返回 True。任一维度未知（``0`` / ``None`` / 非数字）不影响其它
    维度判断；全部未知时返回 False（宁可先直接预览，也别白转一遍）。

    Args:
        width: 视频宽度（px）；未知传 0
        height: 视频高度（px）；未知传 0
        bitrate: 视频码率（bit/s）；未知传 0

    Returns:
        bool: True 表示建议生成 720p 代理
    """
    # 阈值只在 core.preview_quality 维护一份，避免代理判定与页面画质判定漂移
    return _smart_needs_proxy(width, height, bitrate)


def target_size(width, height, max_height: int = PROXY_HEIGHT) -> Tuple[int, int]:
    """
    计算代理目标分辨率：保持宽高比缩到 720p 边界，不放大、宽高取偶数

    统一规则：把**高度**压到 ``max_height``（横屏时是短边、竖屏时是长边），宽度
    按比例缩放后取偶数。例：3840×2160 → 1280×720；1080×1920 → 404×720
    （≈405，取偶）；640×360 已是 720p 以内，原样返回（不放大）。

    Args:
        width: 源视频宽度（px）
        height: 源视频高度（px）
        max_height: 目标高度上限（px），默认 :data:`PROXY_HEIGHT`

    Returns:
        Tuple[int, int]: ``(宽, 高)``，宽高均为偶数且不小于 2；宽高异常（≤0 /
        非数字）、偶数化后小于 2，或极宽源算出的宽度超过
        :data:`MAX_PROXY_WIDTH` 时返回 ``(0, 0)``，表示无法安全计算
        （调用方改用有界的兜底 ``force_original_aspect_ratio=decrease`` 表达式）
    """
    source_width = _as_int(width)
    source_height = _as_int(height)
    limit = _as_int(max_height, PROXY_HEIGHT)
    if limit <= 0:
        limit = PROXY_HEIGHT
    if source_width <= 0 or source_height <= 0:
        return (0, 0)
    if source_height <= limit:
        # 已经不比 720p 高：不放大，只把奇数修正成偶数（x264 4:2:0 要求）
        even_width = _make_even(source_width)
        even_height = _make_even(source_height)
        if (even_width <= 0 or even_height <= 0
                or even_width > MAX_PROXY_WIDTH):
            return (0, 0)
        return (even_width, even_height)
    scaled_width = int(round(source_width * limit / source_height))
    even_width = _make_even(scaled_width)
    even_height = _make_even(limit)
    if even_width <= 0 or even_height <= 0 or even_width > MAX_PROXY_WIDTH:
        # 极宽 / 极窄源：让调用方走 force_original_aspect_ratio=decrease 兜底
        return (0, 0)
    return (even_width, even_height)


def build_proxy_command(ffmpeg_path, source, output, *,
                        source_width: int = 0, source_height: int = 0,
                        has_audio: bool = True,
                        threads: int = PROXY_THREADS) -> list:
    """
    构建生成 720p 预览代理的 FFmpeg 命令（不执行）

    参数顺序按 FFmpeg 习惯：全局参数 → 输入 → 流选择 → 滤镜 → 编码 → 音频 →
    封装 / 进度 → 输出。源分辨率已知时用 :func:`target_size` 算出精确偶数尺寸；
    未知时用 ``scale=1280:720:force_original_aspect_ratio=decrease`` 兜底。
    没有音轨时用 ``-an`` 而不是映射不存在的 ``0:a:0?``。

    Args:
        ffmpeg_path: FFmpeg 可执行文件路径（由调用方探测，禁止硬编码文件名）
        source: 源视频路径
        output: 代理输出路径（``.mp4``）
        source_width: 源视频宽度（px）；未知传 0
        source_height: 源视频高度（px）；未知传 0
        has_audio: 源文件是否含音轨；False 时输出纯视频（``-an``）
        threads: 编码线程数（默认 :data:`PROXY_THREADS`，非法值回退默认）

    Returns:
        list: 完整命令参数列表（首项为 ``ffmpeg_path``，末项为 ``output``）

    Raises:
        ValueError: ``output`` 是符号链接或已存在的目录（拒绝让 FFmpeg 的
            ``-y`` 跟随预置链接覆盖任意文件）
    """
    _ensure_safe_output(output)
    command = [
        str(ffmpeg_path),
        '-hide_banner', '-nostdin', '-y',
        '-i', str(source),
        '-map', '0:v:0',
    ]
    if has_audio:
        # 问号表示「有才映射」：容器里没有音轨也不会让命令失败
        command.extend(['-map', '0:a:0?'])
    else:
        command.append('-an')

    width, height = target_size(source_width, source_height)
    if width > 0 and height > 0:
        scale = f'scale={width}:{height}:flags=bicubic'
    else:
        scale = (f'scale={PROXY_WIDTH}:{PROXY_HEIGHT}:'
                 'force_original_aspect_ratio=decrease:force_divisible_by=2')
    command.extend(['-vf', f'{scale},format=yuv420p'])

    command.extend([
        '-c:v', 'libx264',
        '-preset', PROXY_PRESET,
        '-crf', str(PROXY_CRF),
        '-g', str(PROXY_GOP),
        '-keyint_min', str(PROXY_GOP),
        '-sc_threshold', '0',
        '-fps_mode', 'vfr',
        '-pix_fmt', 'yuv420p',
    ])
    if has_audio:
        command.extend(['-c:a', 'aac', '-b:a', PROXY_AUDIO_BITRATE, '-ac', '2'])

    command.extend([
        '-movflags', '+faststart',
        '-threads', str(_thread_count(threads)),
        '-progress', 'pipe:1',
        '-nostats',
        # worker 先写 ``.<key>.mp4.<随机>.part`` 临时文件再原子发布；FFmpeg 按
        # 扩展名推断容器会因 ``.part`` 报“Unable to choose an output format”，
        # 必须显式指定 mp4 muxer（输出代理固定为 MP4）。
        '-f', 'mp4',
        str(output),
    ])
    return command


# ---------------------------------------------------------------- 内部工具

def _as_int(value, default: int = 0) -> int:
    """把界面 / 探测值安全转成 int；``None`` / 空串 / 非数字返回 ``default``"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _make_even(value) -> int:
    """向下取偶数（x264 的 yuv420p 要求宽高为偶数）；小于 2 返回 0（交给兜底）"""
    number = _as_int(value)
    if number < 2:
        return 0
    return number - (number % 2)


def _ensure_safe_output(output) -> None:
    """写前检查：输出路径不能是符号链接或目录（防预置链接被 ``-y`` 跟随覆盖）"""
    path = Path(output)
    try:
        if path.is_symlink():
            raise ValueError(f'预览代理输出路径是符号链接，已拒绝写入: {path}')
        if path.is_dir():
            raise ValueError(f'预览代理输出路径是目录，已拒绝写入: {path}')
    except OSError as exc:
        raise ValueError(f'无法检查预览代理输出路径: {path} ({exc})') from exc


def _thread_count(value) -> int:
    """编码线程数：非数字 / 非正数回退 :data:`PROXY_THREADS`"""
    count = _as_int(value, PROXY_THREADS)
    return count if count > 0 else PROXY_THREADS
