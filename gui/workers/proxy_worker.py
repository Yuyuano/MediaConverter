"""720p 预览代理生成线程（后台执行 FFmpeg，可取消）。

行为约定
--------
* **只做预览代理**：导出永远用原片，本线程失败只影响预览，不影响任何转换任务；
* 命令由 :func:`core.proxy.build_proxy_command` 构建，输出路径由调用方（页面 /
  :mod:`core.proxy_cache`）决定，本线程不猜缓存位置；
* 用 ``-progress pipe:1`` 读取进度：``out_time_ms`` / ``out_time_us``（两者都是
  微秒，FFmpeg 的历史命名问题）换算百分比；源时长未知时只发 ``-1`` 表示
  「生成中」，界面按不确定进度显示；
* 成功要求「退出码 0 + 输出文件 > 0 字节」；失败 / 取消都会删除半成品，避免
  半截文件被 :func:`core.proxy_cache.is_cached` 误判为可用代理；
* 子进程不弹控制台窗口：统一走 :func:`core.platform_compat.no_window_kwargs`，
  并登记到 ``converter.register_process`` 供程序退出时统一终止。
"""
import logging
import os
import re
import subprocess
import threading
from collections import deque
from typing import List, Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core import platform_compat as pc
from core import proxy_cache
from core.proxy import build_proxy_command

logger = logging.getLogger('MediaConverter')

#: 等待 FFmpeg 退出的上限（秒）；输出管道 EOF 后进程仍不退出属于异常情况
_WAIT_TIMEOUT = 60.0
#: terminate 后等待退出的时间（秒），超时再 kill
_TERMINATE_TIMEOUT = 5.0
#: 失败诊断保留的最后输出行数
_TAIL_LINES = 40

#: FFmpeg ``-progress`` 的 time 字段（out_time_ms / out_time_us 单位都是微秒）
_OUT_TIME_RE = re.compile(r'^out_time_(?:ms|us)=(-?\d+)$')

#: 常见 FFmpeg 错误 → 面向用户的中文原因（代理失败提示必须能指导排查）
_FAILURE_HINTS = (
    (re.compile(r'no space left|disk full|not enough space', re.IGNORECASE),
     '磁盘空间不足'),
    (re.compile(r'permission denied|access is denied', re.IGNORECASE),
     '没有权限写入预览缓存目录'),
    (re.compile(r'invalid data found|could not find codec parameters|'
                r'moov atom not found|error opening input', re.IGNORECASE),
     '源文件损坏或格式不受支持'),
    (re.compile(r'unknown encoder|encoder .* not found|unknown codec', re.IGNORECASE),
     '当前 FFmpeg 不支持 H.264 编码器（libx264），请更新 FFmpeg'),
    (re.compile(r'not divisible by 2', re.IGNORECASE),
     '缩放后的分辨率不是偶数，无法用 H.264 编码'),
    (re.compile(r'error opening output|error initializing output|'
                r'error writing trailer', re.IGNORECASE),
     '代理文件无法写入（请检查路径、权限与磁盘空间）'),
)


class ProxyWorker(QThread):
    """在后台生成 720p 预览代理。

    Signals:
        progress: 生成进度；0-100，``-1`` 表示源时长未知（不确定进度）
        ready: ``(源文件, 代理文件)``，代理已生成且非空
        failed: ``(源文件, 中文原因)``，半成品已删除；用户取消时不发
    """
    progress = pyqtSignal(int)
    ready = pyqtSignal(str, str)
    failed = pyqtSignal(str, str)

    def __init__(self, converter, source, output, *, duration=0.0,
                 source_width=0, source_height=0, has_audio=True):
        """
        Args:
            converter: ``MediaConverter``（用到 ``ffmpeg_path`` /
                ``register_process`` / ``unregister_process``）
            source: 源视频路径
            output: 代理输出路径（通常来自 :func:`core.proxy_cache.proxy_path`）
            duration: 源视频时长（秒）；0 表示未知（进度发 -1）
            source_width: 源视频宽度（px）；0 表示未知
            source_height: 源视频高度（px）；0 表示未知
            has_audio: 源视频是否含音轨
        """
        super().__init__()
        self.converter = converter
        self.source = source
        self.output = output
        try:
            self.duration = max(0.0, float(duration or 0.0))
        except (TypeError, ValueError):
            self.duration = 0.0
        self.source_width = source_width
        self.source_height = source_height
        self.has_audio = bool(has_audio)
        self.command: List[str] = []
        self._process = None
        self._lock = threading.Lock()
        self._last_progress: Optional[int] = None
        # 与 Qt 中断标志并存的取消状态：QThread 尚未真正 start() 时
        # isInterruptionRequested() 恒为 False，单测直接调用 run() 时尤其明显
        self._cancel_event = threading.Event()

    # ── 执行 ────────────────────────────────────────────
    def run(self):
        """生成代理；所有异常收敛成 ``failed`` 信号，绝不把异常抛回 Qt"""
        if self.isInterruptionRequested():
            return
        source = self.source
        output = self.output
        ffmpeg_path = self._resolve_ffmpeg_path()
        if not ffmpeg_path:
            self.failed.emit(source, '未找到 FFmpeg，无法生成预览代理')
            return

        # 按缓存 key 串行化：GUI / TUI 双开或两个页面同时请求同一代理时，
        # 后来者等前一个生成完，避免互相覆盖半成品。
        lock = proxy_cache.cache_lock(source)
        try:
            lock.__enter__()
        except (OSError, ValueError) as exc:
            logger.warning("获取预览代理缓存锁失败: %s", exc)
            self.failed.emit(source, '另一个预览代理正在生成（缓存被占用），请稍后重试')
            return
        try:
            self._generate_locked(ffmpeg_path, source, output)
        finally:
            try:
                lock.__exit__(None, None, None)
            except (OSError, ValueError):
                pass

    def _generate_locked(self, ffmpeg_path, source, output):
        """持有缓存锁后生成代理：FFmpeg 先写随机临时文件，成功后原子发布。"""
        process = None
        part_output = proxy_cache.new_partial_path(output)
        try:
            self.command = build_proxy_command(
                ffmpeg_path, source, str(part_output),
                source_width=self.source_width,
                source_height=self.source_height,
                has_audio=self.has_audio)
            try:
                process = subprocess.Popen(
                    self.command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    **pc.no_window_kwargs())
            except (OSError, ValueError) as exc:
                logger.warning("启动预览代理 FFmpeg 失败: %s", exc)
                proxy_cache.discard_partial(part_output)
                self.failed.emit(source, '无法启动 FFmpeg 生成预览代理（请检查 FFmpeg 路径与文件权限）')
                return

            with self._lock:
                self._process = process
            self._register(process)
            if self.isInterruptionRequested():
                self._terminate(process)
                proxy_cache.discard_partial(part_output)
                return

            if self.duration <= 0:
                # 时长未知：界面按「生成中」显示，不假装 0%
                self._emit_progress(-1)
            tail_lines = self._consume_progress(process)

            if self.isInterruptionRequested():
                self._terminate(process)
                proxy_cache.discard_partial(part_output)
                return
            returncode = self._wait_return_code(process)
            if self.isInterruptionRequested():
                self._terminate(process)
                proxy_cache.discard_partial(part_output)
                return

            if returncode != 0:
                proxy_cache.discard_partial(part_output)
                self.failed.emit(source, self._failure_reason(returncode, tail_lines))
                logger.warning(
                    "预览代理生成失败（退出码 %s）: %s",
                    returncode, '\n'.join(tail_lines[-5:]) or '(无输出)')
                return
            if self._file_size(part_output) <= 0:
                proxy_cache.discard_partial(part_output)
                self.failed.emit(source, '生成预览代理失败：输出文件为空或未生成')
                return

            # 只有完整产物才发布为正式代理：is_cached 不会看到写了一半的文件，
            # 正式路径若是符号链接也会在这里被拒绝（不跟随覆盖）。
            try:
                proxy_cache.publish_output(part_output, output)
            except OSError as exc:
                logger.warning("发布预览代理失败: %s", exc)
                proxy_cache.discard_partial(part_output)
                self.failed.emit(source, f'保存预览代理失败：{exc}')
                return
            self._emit_progress(100)
            self.ready.emit(source, output)
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            logger.warning("生成预览代理异常: %s", exc)
            proxy_cache.discard_partial(part_output)
            self.failed.emit(source, f'生成预览代理失败：{exc}')
        finally:
            self._unregister(process)
            self._close_stdout(process)
            if process is not None and process.poll() is None:
                self._terminate(process)
            with self._lock:
                self._process = None
            proxy_cache.discard_partial(part_output)

    # ── 取消 ────────────────────────────────────────────
    def cancel(self):
        """请求取消并尽力终止正在运行的 FFmpeg（``run`` 负责 wait 与清理半成品）"""
        self._cancel_event.set()
        self.requestInterruption()
        with self._lock:
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except (OSError, ValueError):
                pass

    def isInterruptionRequested(self) -> bool:
        """是否已请求取消（``cancel()`` 在 QThread 尚未真正 start() 时也生效）"""
        return self._cancel_event.is_set() or super().isInterruptionRequested()

    # ── 进度 ────────────────────────────────────────────
    def _consume_progress(self, process) -> List[str]:
        """逐行读取 FFmpeg 输出，解析进度并返回最后若干行（失败诊断用）"""
        tail: deque = deque(maxlen=_TAIL_LINES)
        stdout = getattr(process, 'stdout', None)
        if stdout is None:
            return list(tail)
        try:
            for raw_line in stdout:
                if self.isInterruptionRequested():
                    break
                line = (raw_line or '').strip()
                if not line:
                    continue
                if line.startswith('progress='):
                    if line == 'progress=end':
                        self._emit_progress(100)
                    continue
                match = _OUT_TIME_RE.match(line)
                if match:
                    self._update_time_progress(match.group(1))
                    continue
                tail.append(line)
        except (OSError, ValueError) as exc:
            logger.debug("读取预览代理进度失败: %s", exc)
        return list(tail)

    def _update_time_progress(self, value: str):
        """把 ``out_time_*`` 微秒值换算成百分比（0-99，100 留给真正完成）"""
        try:
            microseconds = int(value)
        except (TypeError, ValueError):
            return
        if microseconds < 0 or self.duration <= 0:
            return
        percent = int(microseconds / 1_000_000.0 / self.duration * 100)
        self._emit_progress(max(0, min(99, percent)))

    def _emit_progress(self, percent: int):
        """去重后发出进度信号（Qt 信号只承载 0-100 与 -1）"""
        value = int(percent)
        if value == self._last_progress:
            return
        self._last_progress = value
        self.progress.emit(value)

    # ── 子进程辅助 ──────────────────────────────────────
    def _resolve_ffmpeg_path(self) -> Optional[str]:
        """取 FFmpeg 路径；converter 尚未初始化时尝试补一次 ``init()``"""
        path = getattr(self.converter, 'ffmpeg_path', None)
        if path:
            return path
        init = getattr(self.converter, 'init', None)
        if callable(init):
            try:
                init()
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("初始化 FFmpeg 失败: %s", exc)
            path = getattr(self.converter, 'ffmpeg_path', None)
        return path or None

    def _register(self, process) -> None:
        """把子进程登记到 converter 的活跃进程表（存在才调）"""
        register = getattr(self.converter, 'register_process', None)
        if callable(register):
            register(process)

    def _unregister(self, process) -> None:
        """从 converter 的活跃进程表注销（存在才调）"""
        if process is None:
            return
        unregister = getattr(self.converter, 'unregister_process', None)
        if callable(unregister):
            unregister(process)

    def _wait_return_code(self, process) -> Optional[int]:
        """等 FFmpeg 退出并取回返回码；长时间不退出则终止（返回码可能为 None）"""
        try:
            returncode = process.wait(timeout=_WAIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            logger.warning("预览代理输出已结束但进程未退出，强制终止")
            self._terminate(process)
            try:
                returncode = process.wait(timeout=_TERMINATE_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired):
                returncode = None
        except (OSError, ValueError):
            returncode = None
        if returncode is None:
            returncode = getattr(process, 'returncode', None)
        return returncode

    def _terminate(self, process) -> None:
        """终止子进程并回收（terminate → 超时后 kill），失败忽略"""
        if process is None:
            return
        try:
            if process.poll() is not None:
                return
            process.terminate()
            try:
                process.wait(timeout=_TERMINATE_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=_TERMINATE_TIMEOUT)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        except (OSError, ValueError):
            pass

    @staticmethod
    def _close_stdout(process) -> None:
        """关闭输出管道（读取循环异常退出时避免句柄泄漏）"""
        if process is None:
            return
        stdout = getattr(process, 'stdout', None)
        if stdout is not None and hasattr(stdout, 'close'):
            try:
                stdout.close()
            except (OSError, ValueError):
                pass

    # ── 文件 / 原因 ─────────────────────────────────────
    def _file_size(self, path) -> int:
        """输出文件大小；不存在 / 读不到返回 0"""
        try:
            return os.path.getsize(path)
        except (OSError, ValueError):
            return 0

    def _remove_partial(self, path) -> None:
        """删除失败 / 取消留下的半成品代理（删不掉只记日志）"""
        if not path:
            return
        try:
            if os.path.isfile(path):
                os.unlink(path)
                logger.info("已删除未完成的预览代理: %s", path)
        except (OSError, ValueError) as exc:
            logger.warning("删除未完成的预览代理失败: %s (%s)", path, exc)

    @staticmethod
    def _failure_reason(returncode: Optional[int], lines) -> str:
        """把 FFmpeg 输出里的关键字翻译成中文失败原因"""
        text = '\n'.join(lines or [])
        for pattern, hint in _FAILURE_HINTS:
            if pattern.search(text):
                return f'生成预览代理失败：{hint}'
        if returncode is None:
            return '生成预览代理失败：FFmpeg 未返回退出状态'
        return f'生成预览代理失败（FFmpeg 退出码 {returncode}）'
