"""剪辑页后台线程：媒体分析、轨道探测（黑场 / 静音 / 场景 / 音量 / 响度）。"""
import logging
import subprocess

from PyQt6.QtCore import QThread, pyqtSignal

from core import analysis
from core import platform_compat as pc
from gui.workers.info_worker import ensure_converter_initialized

logger = logging.getLogger('MediaConverter')

#: 分析类型 → 解析函数
_PARSERS = {
    'black': analysis.parse_blackdetect,
    'silence': analysis.parse_silencedetect,
    'scene': analysis.parse_scdet,
    'volume': analysis.parse_volumedetect,
    'loudness': analysis.parse_loudnorm,
}


class AnalysisWorker(QThread):
    """顺序执行若干 FFmpeg 分析命令（``-f null -``，不产出文件）。

    Signals:
        analysis_done: ``(kind, result, report)``；``kind == 'auto_trim'`` 时
            result 为 ``(head, tail)`` 秒
        analysis_failed: ``(kind, 中文原因)``
    """
    analysis_done = pyqtSignal(str, object, object)
    analysis_failed = pyqtSignal(str, str)

    def __init__(self, converter, filepath: str, kinds, duration: float = 0.0):
        super().__init__()
        self.converter = converter
        self.filepath = filepath
        self.kinds = tuple(kinds)
        self.duration = float(duration or 0.0)
        self._process = None

    # ── 执行 ────────────────────────────────────────────
    def run(self):
        try:
            if not getattr(self.converter, 'ffmpeg_path', None):
                # 与 InfoWorker 共用单飞初始化，避免分析线程与信息探测并发跑
                # GPU 实测 / 写 FFmpegManager 状态。
                ensure_converter_initialized(self.converter)
            if not getattr(self.converter, 'ffmpeg_path', None):
                for kind in self.kinds:
                    self.analysis_failed.emit(kind, '未找到 FFmpeg')
                return
            if 'auto_trim' in self.kinds:
                self._run_auto_trim()
                return
            for kind in self.kinds:
                if self.isInterruptionRequested():
                    return
                self._run_kind(kind)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.exception("媒体分析线程异常: %s", exc)
            self.analysis_failed.emit('', str(exc))
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("媒体分析线程未预期异常: %s", exc)
            self.analysis_failed.emit('', str(exc))

    def _run_kind(self, kind: str):
        parser = _PARSERS.get(kind)
        if parser is None:
            self.analysis_failed.emit(kind, '不支持的分析类型')
            return
        stderr = self._capture(kind)
        if stderr is None:
            return
        try:
            result = parser(stderr)
            report = analysis.summarize(kind, result, self.duration)
            self.analysis_done.emit(kind, result, report)
        except (ValueError, TypeError, AttributeError) as exc:
            self.analysis_failed.emit(kind, f'解析分析结果失败: {exc}')

    def _run_auto_trim(self):
        """去黑场 + 去静音：只裁掉片头/片尾的空白段"""
        if self.duration <= 0:
            init = getattr(self.converter, 'get_duration', None)
            if callable(init):
                self.duration = float(init(self.filepath) or 0.0)
        black_text = self._capture('black')
        if black_text is None:
            return
        silence_text = self._capture('silence')
        if silence_text is None:
            return
        black = analysis.parse_blackdetect(black_text)
        silence = analysis.parse_silencedetect(silence_text)
        head, tail = analysis.suggest_trim_bounds(
            self.duration, black, silence)
        parts = [analysis.summarize('black', black, self.duration),
                 analysis.summarize('silence', silence, self.duration),
                 f'自动修剪建议：{head:.3f}s → {tail:.3f}s']
        self.analysis_done.emit('auto_trim', (head, tail), '\n'.join(parts))

    def _capture(self, kind: str):
        """执行一条分析命令；返回 stderr 文本，失败 / 取消返回 None"""
        command = analysis.build_analysis_command(
            kind, self.converter.ffmpeg_path, self.filepath)
        timeout = max(120.0, min(1800.0, self.duration * 2 + 120))
        process = None
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', errors='replace',
                **pc.no_window_kwargs())
            self._process = process
            register = getattr(self.converter, 'register_process', None)
            if callable(register):
                register(process)
            try:
                _out, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                _out, stderr = process.communicate()
                self.analysis_failed.emit(kind, '分析超时')
                return None
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            self.analysis_failed.emit(kind, str(exc))
            return None
        finally:
            unregister = getattr(self.converter, 'unregister_process', None)
            if process is not None and callable(unregister):
                unregister(process)
            self._process = None
        if self.isInterruptionRequested():
            return None
        if process.returncode != 0:
            self.analysis_failed.emit(kind, f'分析命令失败（退出码 {process.returncode}）')
            return None
        return stderr or ''

    def cancel(self):
        """请求取消并终止正在运行的 ffmpeg"""
        self.requestInterruption()
        process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass


class StreamsWorker(QThread):
    """探测音轨 / 字幕轨列表（多轨选择下拉框用）"""

    streams_ready = pyqtSignal(str, object)
    failed = pyqtSignal(str, str)

    def __init__(self, converter, filepath: str):
        super().__init__()
        self.converter = converter
        self.filepath = filepath

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            getter = getattr(self.converter, 'get_streams', None)
            streams = getter(self.filepath) if callable(getter) else []
            if not self.isInterruptionRequested():
                self.streams_ready.emit(self.filepath, list(streams or []))
        except (OSError, ValueError, RuntimeError) as exc:
            logger.exception("探测媒体轨道失败（%s）: %s", self.filepath, exc)
            self.failed.emit(self.filepath, str(exc))
            # 失败也要给出空结果：否则页面会一直认为「轨道尚未探测」并反复重试
            if not self.isInterruptionRequested():
                self.streams_ready.emit(self.filepath, [])
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("探测媒体轨道异常（%s）: %s", self.filepath, exc)
            self.failed.emit(self.filepath, str(exc))
            if not self.isInterruptionRequested():
                self.streams_ready.emit(self.filepath, [])
