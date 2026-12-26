"""时间轴雪碧图：抽帧计划、一条 FFmpeg 命令生成全部缩略图、时间 → 格子索引。

Web 播放器的标准做法（B 站 / 爱优腾）：``scale`` + ``tile`` 一次输出若干张
「雪碧图」，时间轴按 ``(时间 → 第几张图第几格)`` 的内存索引贴图，不落地 WebVTT。

生成策略（两条路径）
--------------------
快速路径（默认）：先用 ``ffprobe -skip_frame nokey`` 拿关键帧时间戳，再从关键帧
里均匀抽稀到 :data:`MAX_TILES` 以内，用 ``-skip_frame nokey`` + ``select`` 只解码
关键帧后拼接。长视频（2 万帧）通常只需解码几十~几百个 I 帧，比逐帧解码快一个
数量级。此时各 tile 的时间间隔并不均匀，真实时间戳存在
:attr:`SpriteIndex.times` 里，``interval`` 只作为名义间隔保留。

回退路径：关键帧探测失败 / 关键帧少于 :data:`MIN_KEYFRAMES` / 没有 ffprobe 时，
退回 ``fps`` + ``tile`` 均匀抽帧（``times`` 为空，行为与旧版完全一致）。

设计约束
--------
* 产物只落 ``tmp_dir()/sprites/<uuid>/``（项目「产物不出程序目录」约定），
  页面关闭时通过 :func:`cleanup_sprites` 清理；
* 子进程（含关键帧探测）可被取消（:meth:`SpriteGenerator.cancel`），并可选登记到
  ``MediaConverter`` 的活跃进程表（窗口退出时统一终止）；
* 本模块零 Qt 依赖，方便单测；JPEG 尺寸用自带的 SOF 解析，不引入 Pillow。
"""
import bisect
import logging
import math
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, Tuple

from . import platform_compat as pc
from .paths import tmp_dir
from .probe import parse_keyframe_times

logger = logging.getLogger('MediaConverter')

#: 雪碧图网格（列, 行）：每张 25 格，160×90 的缩略图 → 800×450 的 jpg
DEFAULT_GRID = (5, 5)
#: 单张缩略图宽度（px）
DEFAULT_THUMB_W = 160
#: 最多生成多少格缩略图（控制内存 / 生成时间）
MAX_TILES = 300

#: 候选抽帧间隔（秒），从密到疏依次尝试，取第一个不超过 MAX_TILES 的档位
NICE_INTERVALS = (1.0, 2.0, 5.0, 10.0, 15.0, 20.0, 30.0, 60.0, 120.0)

#: 快速路径至少要有多少关键帧；更少说明 I 帧太稀疏，缩略图会太空，回退均匀抽帧
MIN_KEYFRAMES = 8
#: 关键帧探测超时（秒）——只读 I 帧，正常远小于该值
_KEYFRAME_TIMEOUT = 120.0

#: 生成雪碧图的超时下限 / 上限（秒）
_MIN_TIMEOUT = 300.0
_MAX_TIMEOUT = 3600.0
#: 子进程取消 / 超时 / 异常路径的回收等待上限（秒）
_REAP_TIMEOUT = 5.0
#: 启动清理 ``tmp/sprites`` 残留的默认阈值（小时）
STALE_SPRITE_HOURS = 24.0

#: 可注入的关键帧探测函数：``video -> 关键帧时间戳（秒）``
KeyframeProvider = Callable[[str], Iterable[float]]


@dataclass(frozen=True)
class SpritePlan:
    """一次雪碧图生成的抽帧计划"""
    duration: float
    interval: float
    grid: Tuple[int, int] = DEFAULT_GRID
    thumb_w: int = DEFAULT_THUMB_W

    @property
    def tiles_per_sheet(self) -> int:
        return int(self.grid[0]) * int(self.grid[1])

    @property
    def tile_count(self) -> int:
        """计划生成的缩略图张数（至少 1 张）"""
        if self.duration <= 0:
            return 1
        return max(1, int(self.duration / self.interval) + 1)

    @property
    def sheet_count(self) -> int:
        return max(1, (self.tile_count + self.tiles_per_sheet - 1) // self.tiles_per_sheet)


def plan_sprites(duration: float, thumb_w: int = DEFAULT_THUMB_W,
                 grid: Tuple[int, int] = DEFAULT_GRID) -> SpritePlan:
    """按视频时长选择抽帧间隔（1s/帧 → 2s/帧 → … → 最长 120s/帧）

    Args:
        duration: 视频时长（秒）；探测失败传 0（按 1s/帧 处理）
        thumb_w: 单张缩略图宽度
        grid: 网格（列, 行）

    Returns:
        SpritePlan: 抽帧计划
    """
    total = max(0.0, float(duration or 0.0))
    interval = NICE_INTERVALS[-1]
    for candidate in NICE_INTERVALS:
        interval = candidate
        if total <= 0 or total / candidate <= MAX_TILES:
            break
    if total > 0 and total / interval > MAX_TILES:
        # 超长视频（>10 小时）：档位用尽后按总量均分
        interval = total / MAX_TILES
    return SpritePlan(duration=total, interval=float(interval),
                      grid=(int(grid[0]), int(grid[1])), thumb_w=int(thumb_w))


def _normalise_keyframes(values: Iterable[float]) -> Tuple[float, ...]:
    """归一化关键帧时间戳：丢弃非数值 / 负值 / 重复值，升序返回"""
    unique = set()
    for raw in values or ():
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number) or number < 0:
            continue
        unique.add(round(number, 6))
    return tuple(sorted(unique))


def plan_keyframe_samples(keyframes: Iterable[float],
                          max_tiles: int = MAX_TILES) -> Tuple[Tuple[float, ...], int]:
    """从关键帧时间戳里均匀抽稀出 tile 时间与 ``select`` 步长

    做法与 FFmpeg 命令严格对应：``step = ceil(总数 / max_tiles)``，取
    ``keyframes[::step]``，因此实际张数 ≤ ``max_tiles``；首帧一定保留，末帧落在
    最后一个 step 边界上（step 为 1 时就是真正的末帧）。生成命令用同一个 step：
    ``select='not(mod(n,step))'``，其中 ``n`` 是解码出的关键帧序号。

    Args:
        keyframes: 关键帧时间戳（秒，可乱序 / 含重复）
        max_tiles: 最多保留多少个 tile

    Returns:
        Tuple[Tuple[float, ...], int]: ``(tile 时间戳, select 步长)``；无关键帧返回 ``((), 1)``
    """
    samples = _normalise_keyframes(keyframes)
    total = len(samples)
    if total == 0:
        return (), 1
    budget = max(1, int(max_tiles))
    step = 1 if total <= budget else int(math.ceil(total / budget))
    return tuple(samples[::step]), step


def image_size(path: str) -> Optional[Tuple[int, int]]:
    """读取 JPEG 的 ``(宽, 高)``（解析 SOF 段，不依赖 Pillow）

    Args:
        path: jpg/jpeg 文件路径

    Returns:
        Optional[Tuple[int, int]]: 尺寸；文件缺失 / 非 JPEG 返回 ``None``
    """
    try:
        with open(path, 'rb') as fh:
            data = fh.read(262144)          # SOF 段必在文件头部
    except OSError:
        return None
    if len(data) < 4 or data[0] != 0xFF or data[1] != 0xD8:
        return None
    index = 2
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                   0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while index + 3 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9):          # SOI / EOI
            index += 2
            continue
        if marker == 0xDA:                  # SOS：之后是熵编码数据
            return None
        if index + 4 > len(data):
            return None
        seg_len = (data[index + 2] << 8) | data[index + 3]
        if seg_len < 2:
            return None
        if marker in sof_markers:
            if index + 9 > len(data):
                return None
            height = (data[index + 5] << 8) | data[index + 6]
            width = (data[index + 7] << 8) | data[index + 8]
            if width > 0 and height > 0:
                return (width, height)
            return None
        index += 2 + seg_len
    return None


@dataclass(frozen=True)
class SpriteIndex:
    """雪碧图索引：``时间 → (第几张图, 列, 行)``

    Attributes:
        files: 雪碧图文件（升序）
        duration: 视频时长（秒）
        interval: 名义抽帧间隔（秒）；非均匀采样时是 ``duration / tile 数``，
            仅供兼容旧字段 / 展示，查找以 :attr:`times` 为准
        grid: 网格（列, 行）
        thumb_w / thumb_h: 单格缩略图宽高
        source: 源视频绝对路径
        root: 雪碧图临时目录
        times: 每个 tile 实际对应的时间（秒，升序）；空元组表示均匀采样，
            按 :attr:`interval` 换算
    """
    files: Tuple[str, ...]
    duration: float
    interval: float
    grid: Tuple[int, int]
    thumb_w: int
    thumb_h: int
    source: str = ''
    root: str = ''
    times: Tuple[float, ...] = ()

    @property
    def tiles_per_sheet(self) -> int:
        return int(self.grid[0]) * int(self.grid[1])

    @property
    def tile_count(self) -> int:
        """实际可用的缩略图张数（非均匀采样时以 ``times`` 为准，忽略补黑格）"""
        if self.times:
            return len(self.times)
        return len(self.files) * self.tiles_per_sheet

    def tile_for_time(self, seconds: float) -> Optional[Tuple[int, int, int]]:
        """返回 ``(图索引, 列, 行)``；无缩略图 / 时间非法返回 ``None``"""
        if not self.files:
            return None
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return None
        if value < 0:
            value = 0.0
        if self.times:
            # 非均匀采样：取「时间 ≤ seconds」的最后一格；片头/片尾钳制到首/末张
            tile = bisect.bisect_right(self.times, value) - 1
            capacity = min(len(self.times),
                           len(self.files) * self.tiles_per_sheet)
            tile = max(0, min(tile, capacity - 1))
        else:
            if self.duration > 0:
                value = min(value, self.duration)
            tile = int(value / self.interval) if self.interval > 0 else 0
            sheet_count = len(self.files)
            tile = max(0, min(tile, sheet_count * self.tiles_per_sheet - 1))
        sheet, within = divmod(tile, self.tiles_per_sheet)
        cols = max(1, int(self.grid[0]))
        return (sheet, within % cols, within // cols)

    def path_for_time(self, seconds: float) -> str:
        """时间对应的雪碧图文件路径；无图返回空串"""
        tile = self.tile_for_time(seconds)
        if tile is None:
            return ''
        return self.files[tile[0]]

    def tile_rect(self, sheet: int, col: int, row: int) -> Tuple[int, int, int, int]:
        """雪碧图内的像素矩形 ``(x, y, w, h)``"""
        return (int(col) * self.thumb_w, int(row) * self.thumb_h,
                self.thumb_w, self.thumb_h)


class SpriteGenerator:
    """生成雪碧图（FFmpeg 子进程，支持取消 / 超时 / 子进程登记）

    默认先探测关键帧走「只解码 I 帧」的快速路径；探测不可用时自动回退到
    ``fps`` 均匀抽帧，快路径命令不被当前 FFmpeg 支持时也会重试回退路径。

    Args:
        ffmpeg_path: ffmpeg 路径；缺失时 :meth:`generate` 直接返回 ``None``
        ffprobe_path: ffprobe 路径；用于关键帧探测，缺失时回退均匀抽帧
        process_start / process_end: 活跃子进程登记 / 注销回调
        keyframe_provider: 可注入的关键帧探测函数（``video -> 时间戳列表``），
            默认走真实 ffprobe（:meth:`_probe_keyframes`）；单测注入假数据
    """

    def __init__(self, ffmpeg_path: Optional[str] = None,
                 ffprobe_path: Optional[str] = None,
                 process_start=None, process_end=None,
                 keyframe_provider: Optional[KeyframeProvider] = None):
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = ffprobe_path
        self._process_start = process_start
        self._process_end = process_end
        self._keyframe_provider = keyframe_provider
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen] = None
        self._cancelled = threading.Event()

    # ── 取消 ────────────────────────────────────────────
    def cancel(self):
        """请求取消：终止正在运行的 ffmpeg / ffprobe 并标记本次生成作废"""
        self._cancelled.set()
        with self._lock:
            process = self._process
        if process is not None and self._running(process):
            try:
                process.terminate()
            except (AttributeError, OSError, TypeError):
                try:
                    process.kill()
                except (AttributeError, OSError, TypeError):
                    pass

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    # ── 生成 ────────────────────────────────────────────
    def generate(self, video: str, duration: float = 0.0,
                 thumb_w: int = DEFAULT_THUMB_W,
                 grid: Tuple[int, int] = DEFAULT_GRID,
                 keyframe_provider: Optional[KeyframeProvider] = None
                 ) -> Optional[SpriteIndex]:
        """生成缩略图并返回索引；失败 / 取消返回 ``None``

        Args:
            video: 源视频路径
            duration: 视频时长（秒）；0 表示未知
            thumb_w: 缩略图宽度
            grid: 网格（列, 行）
            keyframe_provider: 本次生成使用的关键帧探测函数；``None`` 时用
                构造参数注入的函数，再退回真实 ffprobe

        Returns:
            Optional[SpriteIndex]: 产物索引；根目录在 ``tmp/sprites/<uuid>/``
        """
        if not self._ffmpeg_path or not os.path.isfile(video):
            return None
        if self._cancelled.is_set():
            return None
        plan = plan_sprites(duration, thumb_w, grid)
        started = time.monotonic()
        times, step = self._keyframe_plan(video, keyframe_provider)
        if self._cancelled.is_set():
            return None
        out_root = tmp_dir() / 'sprites'
        out_dir = out_root / uuid.uuid4().hex
        if not self._ensure_dir(out_dir):
            return None

        pattern = str(out_dir / 'sprite_%03d.jpg')
        cmd, mode, planned_tiles = self._build_command(
            video, plan, pattern, times, step)
        logger.debug("雪碧图生成开始: 模式=%s, 关键帧=%d, 计划格子=%d, 时长=%.1fs",
                     mode, len(times), planned_tiles, plan.duration)
        timeout = max(_MIN_TIMEOUT, min(_MAX_TIMEOUT, duration * 2 + 120))
        returncode, stderr = self._run(cmd, timeout)
        elapsed = time.monotonic() - started
        if not self._cancelled.is_set() and returncode != 0 and times:
            # 快路径失败（如旧版 FFmpeg 不认 -fps_mode）：清掉半成品，回退到
            # 最兼容的 fps 均匀抽帧，保证缩略图不因加速而缺失
            logger.warning("关键帧快路径生成失败（退出码 %s），回退 fps 均匀抽帧: %s",
                           returncode, (stderr or '').strip()[-500:])
            times, step = (), 1
            cleanup_sprites(out_dir)
            if not self._ensure_dir(out_dir):
                return None
            cmd, mode, planned_tiles = self._build_command(
                video, plan, pattern, times, step)
            returncode, stderr = self._run(cmd, timeout)
            elapsed = time.monotonic() - started
        if self._cancelled.is_set() or returncode != 0:
            if not self._cancelled.is_set():
                logger.warning("雪碧图生成失败（退出码 %s）: %s", returncode,
                               (stderr or '').strip()[-500:])
            cleanup_sprites(out_dir)
            return None

        files = tuple(str(path) for path in sorted(out_dir.glob('sprite_*.jpg')))
        if not files:
            cleanup_sprites(out_dir)
            return None
        size = image_size(files[0])
        # 雪碧图整体尺寸是 (thumb_w × 列数, thumb_h × 行数)，单格高度要除回行数
        rows = max(1, int(plan.grid[1]))
        thumb_h = (max(1, int(size[1]) // rows) if size
                   else max(1, int(round(plan.thumb_w * 9 / 16))))
        interval = plan.interval
        if times and plan.duration > 0:
            # 非均匀采样：名义间隔只用于兼容旧字段 / 展示，查找走 times
            interval = plan.duration / max(1, len(times))
        logger.info("雪碧图生成完成: 模式=%s, 关键帧=%d, 输出=%d张/%d格, 耗时=%.2fs",
                    mode, len(times), len(files), len(times) or planned_tiles,
                    elapsed)
        return SpriteIndex(
            files=files, duration=plan.duration, interval=interval,
            grid=plan.grid, thumb_w=plan.thumb_w, thumb_h=int(thumb_h),
            source=os.path.abspath(video), root=str(out_dir),
            times=tuple(times))

    # ── 命令构造 ────────────────────────────────────────
    def _build_command(self, video: str, plan: SpritePlan, pattern: str,
                       times: Tuple[float, ...], step: int
                       ) -> Tuple[list, str, int]:
        """构造生成命令；返回 ``(命令, 模式, 计划格子数)``

        快速路径要求输出端显式 ``-fps_mode passthrough``：不设置时 FFmpeg 会按
        源帧率做 CFR 复制帧（82 个关键帧会被复制成上万帧、上千张雪碧图）。
        """
        cols, rows = plan.grid
        if times:
            # 只解码关键帧 + 按关键帧序号抽稀：n 是解码出的关键帧序号
            filters = (f"select='not(mod(n,{step}))',"
                       f"scale={plan.thumb_w}:-1:flags=lanczos,"
                       f"tile={cols}x{rows}")
            cmd = [self._ffmpeg_path, '-hide_banner', '-loglevel', 'error', '-y',
                   '-skip_frame', 'nokey', '-i', video, '-vf', filters,
                   '-an', '-q:v', '5', '-fps_mode', 'passthrough', pattern]
            return cmd, f'keyframe(step={step})', len(times)
        filters = (f"fps=1/{plan.interval:g},"
                   f"scale={plan.thumb_w}:-1:flags=lanczos,"
                   f"tile={cols}x{rows}")
        cmd = [self._ffmpeg_path, '-hide_banner', '-loglevel', 'error', '-y',
               '-i', video, '-vf', filters, '-an', '-q:v', '5', pattern]
        return cmd, 'fps', plan.tile_count

    @staticmethod
    def _ensure_dir(path: Path) -> bool:
        """创建输出目录；失败记 warning 并返回 ``False``"""
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("创建雪碧图目录失败: %s", exc)
            return False
        return True

    # ── 关键帧快路径 ────────────────────────────────────
    def _keyframe_plan(self, video: str,
                       keyframe_provider: Optional[KeyframeProvider]
                       ) -> Tuple[Tuple[float, ...], int]:
        """探测关键帧并抽稀；不可用 / 太稀疏 / 取消时返回 ``((), 1)`` 走回退路径"""
        provider = keyframe_provider or self._keyframe_provider
        if provider is None:
            provider = self._probe_keyframes
        try:
            raw = provider(os.path.abspath(video))
            keyframes = _normalise_keyframes(raw)
        except Exception as exc:  # noqa: BLE001 - 可注入回调可能抛任意异常，统一回退
            logger.debug("关键帧探测失败，回退 fps 均匀抽帧: %s", exc)
            return (), 1
        if len(keyframes) < MIN_KEYFRAMES:
            logger.debug("关键帧不足（%d < %d），回退 fps 均匀抽帧",
                         len(keyframes), MIN_KEYFRAMES)
            return (), 1
        times, step = plan_keyframe_samples(keyframes)
        logger.debug("关键帧快路径: 探测 %d 个关键帧, 抽稀为 %d 个 tile（step=%d）",
                     len(keyframes), len(times), step)
        return times, step

    def _probe_keyframes(self, video: str) -> Tuple[float, ...]:
        """ffprobe ``-skip_frame nokey`` 取关键帧时间戳；失败返回空元组

        命令与 :meth:`MediaProbe.get_keyframes` 一致（这里不复用方法是为了让
        探测也走本类的取消 / 超时 / 子进程登记框架）；解析复用
        :func:`core.probe.parse_keyframe_times`。
        """
        if not self._ffprobe_path:
            return ()
        cmd = [self._ffprobe_path, '-v', 'error',
               '-select_streams', 'v:0',
               '-skip_frame', 'nokey',
               '-show_entries', 'frame=pts_time',
               '-of', 'json',
               os.path.abspath(video)]
        returncode, stdout, stderr = self._run_capture(cmd, _KEYFRAME_TIMEOUT)
        if returncode != 0:
            logger.debug("关键帧探测失败（退出码 %s）: %s", returncode,
                         (stderr or '').strip()[-300:])
            return ()
        return tuple(parse_keyframe_times(stdout))

    # ── 子进程 ──────────────────────────────────────────
    def _run(self, cmd, timeout: float) -> Tuple[Optional[int], str]:
        """执行 ffmpeg 并收集 stderr；异常统一转成 ``(None, 信息)``"""
        returncode, _stdout, stderr = self._execute(
            cmd, timeout, capture_stdout=False, label='雪碧图生成')
        return returncode, stderr

    def _run_capture(self, cmd, timeout: float) -> Tuple[Optional[int], str, str]:
        """执行 ffprobe 并收集 stdout；与 :meth:`_run` 共用取消 / 超时框架"""
        return self._execute(cmd, timeout, capture_stdout=True, label='关键帧探测')

    def _execute(self, cmd, timeout: float, capture_stdout: bool = False,
                 label: str = '雪碧图生成') -> Tuple[Optional[int], str, str]:
        """子进程统一入口：登记活跃进程、超时终止、异常收敛为 ``(None, ...)``"""
        process = None
        stdout = ''
        stderr = ''
        try:
            process = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True, encoding='utf-8', errors='replace',
                **pc.no_window_kwargs())
            with self._lock:
                self._process = process
                cancelled = self._cancelled.is_set()
            if cancelled:
                # cancel() 发生在 Popen 返回与登记之间：此时 cancel 看不到进程，
                # 由这里补做终止，避免子进程继续写盘 / 阻塞调用方。
                self._stop_process(process)
                return None, '', ''
            if self._process_start is not None:
                self._process_start(process)
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                stdout = _as_text(getattr(exc, 'output', ''))
                stderr = _as_text(getattr(exc, 'stderr', ''))
                try:
                    out, err = process.communicate(timeout=_REAP_TIMEOUT)
                except (subprocess.TimeoutExpired, OSError, ValueError) as reap_exc:
                    logger.warning("%s超时后回收子进程失败: %s", label, reap_exc)
                    self._close_pipes(process)
                else:
                    stdout = out or stdout
                    stderr = err or stderr
                logger.warning("%s超时（%.0fs），已终止", label, timeout)
                return None, stdout or '', stderr or ''
            return process.returncode, stdout or '', stderr or ''
        except Exception as exc:  # noqa: BLE001 - 子进程边界：任何异常都收敛为失败并回收
            logger.warning("%s异常: %s", label, exc)
            return None, stdout or '', stderr or str(exc)
        finally:
            with self._lock:
                if self._process is process:
                    self._process = None
            if process is not None:
                if self._running(process):
                    self._stop_process(process, kill=True)
                else:
                    self._close_pipes(process)
                if self._process_end is not None:
                    self._process_end(process)

    @staticmethod
    def _running(process) -> bool:
        """子进程是否仍在运行（替身对象缺少 poll 时按已结束处理）"""
        try:
            return process.poll() is None
        except (AttributeError, OSError, TypeError):
            return False

    @staticmethod
    def _close_pipes(process) -> None:
        """关闭子进程管道（已关闭 / 替身对象没有 close 时安静跳过）"""
        for stream in (getattr(process, 'stdin', None),
                       getattr(process, 'stdout', None),
                       getattr(process, 'stderr', None)):
            if stream is None:
                continue
            try:
                if getattr(stream, 'closed', False):
                    continue
                stream.close()
            except (AttributeError, OSError, TypeError, ValueError):
                pass

    def _stop_process(self, process, *, kill: bool = False) -> None:
        """终止并回收子进程（先 terminate，超时再 kill；最后关闭管道）"""
        try:
            if self._running(process):
                if kill:
                    process.kill()
                else:
                    process.terminate()
                try:
                    process.wait(timeout=_REAP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=_REAP_TIMEOUT)
                    except subprocess.TimeoutExpired as exc:
                        logger.warning("回收子进程超时: %s", exc)
        except (AttributeError, OSError, TypeError, ValueError) as exc:
            logger.debug("终止子进程失败: %s", exc)
        finally:
            self._close_pipes(process)


def cleanup_sprites(path) -> None:
    """删除雪碧图目录（只允许删 ``tmp/`` 之内、非符号链接 / 联接的内容）"""
    if not path:
        return
    target = Path(path)
    if _is_link_like(target):
        logger.warning("拒绝删除符号链接/联接: %s", target)
        return
    try:
        root = tmp_dir().resolve()
        resolved = target.resolve()
    except (OSError, ValueError):
        return
    if resolved == root:
        logger.warning("拒绝删除 tmp 根目录: %s", resolved)
        return
    try:
        resolved.relative_to(root)
    except ValueError:
        logger.warning("拒绝删除 tmp 之外的雪碧图目录: %s", resolved)
        return
    try:
        shutil.rmtree(resolved, ignore_errors=False)
    except OSError:
        pass


def _as_text(value) -> str:
    """把超时异常里捕获到的输出（可能是 bytes / None）收敛成文本"""
    if value is None:
        return ''
    if isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')
    return str(value)


def _is_link_like(path: Path) -> bool:
    """路径是否为符号链接 / Windows 目录联接（清理时一律跳过）"""
    try:
        if path.is_symlink():
            return True
        checker = getattr(path, 'is_junction', None)
        return bool(checker()) if callable(checker) else False
    except OSError:
        return True


def _normalize_max_age(max_age_hours) -> float:
    """清理阈值收敛：非法 / 非正 / 非有限值回退默认阈值"""
    if isinstance(max_age_hours, bool) or not isinstance(max_age_hours, (int, float)):
        return STALE_SPRITE_HOURS
    try:
        value = float(max_age_hours)
    except (OverflowError, TypeError, ValueError):
        return STALE_SPRITE_HOURS
    return value if math.isfinite(value) and value > 0 else STALE_SPRITE_HOURS


def cleanup_stale(max_age_hours: float = STALE_SPRITE_HOURS,
                  now: Optional[float] = None) -> int:
    """清理 ``tmp/sprites`` 下超龄的临时目录 / 文件（启动时调用）

    进程被强杀 / 断电后 ``tmp/sprites/<uuid>/`` 会残留；启动时删除 mtime 早于
    ``now - max_age_hours`` 的条目。安全约束：只处理 ``tmp_dir()/sprites`` 内、
    非符号链接 / 联接的条目，解析后仍在 ``tmp_dir()`` 之内；单条失败只告警。

    Args:
        max_age_hours: 超过多少小时视为残留（默认 :data:`STALE_SPRITE_HOURS`）
        now: 注入当前时间戳（测试用）；``None`` 取 ``time.time()``

    Returns:
        int: 实际删除的条目数量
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
    root = tmp_dir() / 'sprites'
    if _is_link_like(root):
        logger.warning("拒绝清理符号链接目录: %s", root)
        return 0
    try:
        if not root.is_dir():
            return 0
        tmp_root = tmp_dir().resolve()
        resolved_root = root.resolve()
        resolved_root.relative_to(tmp_root)
    except (OSError, ValueError):
        logger.warning("拒绝清理 tmp 之外的目录: %s", root)
        return 0
    try:
        entries = list(resolved_root.iterdir())
    except OSError as exc:
        logger.debug("列举雪碧图临时目录失败: %s (%s)", resolved_root, exc)
        return 0
    removed = 0
    for entry in entries:
        if _is_link_like(entry):
            logger.debug("跳过符号链接: %s", entry)
            continue
        try:
            resolved = entry.resolve()
            resolved.relative_to(tmp_root)
            mtime = entry.stat(follow_symlinks=False).st_mtime
        except (OSError, ValueError):
            continue
        if mtime > cutoff:
            continue
        try:
            if entry.is_dir():
                shutil.rmtree(resolved, ignore_errors=False)
                removed += 1
            elif entry.is_file():
                os.unlink(resolved)
                removed += 1
        except OSError as exc:
            logger.warning("清理过期雪碧图临时内容失败: %s (%s)", entry, exc)
    return removed
