"""文件信息探测线程（ffprobe 摘要 + 轨道合并）。

首次导入多个文件时会同时起多个 ``InfoWorker``：``MediaConverter.init()``
（FFmpeg 定位 + GPU 实测 + 写共享状态）必须单飞，否则 N 个线程各跑一遍
实测并并发写 ``FFmpegManager``；失败路径统一写日志，不能静默变成「文件损坏」。
"""
import logging
import threading

from PyQt6.QtCore import QThread, pyqtSignal

logger = logging.getLogger('MediaConverter')

#: 按 converter 单飞 init 的协调状态（模块级：同一 converter 的所有 InfoWorker 共享）
_INIT_LOCK = threading.Lock()
_INIT_INFLIGHT = {}


def ensure_converter_initialized(converter) -> bool:
    """单飞初始化 converter；并发调用者等待首个调用者完成，不重复跑 init。

    Returns:
        bool: converter 是否已有可用的 ``ffmpeg_path``
    """
    if getattr(converter, 'ffmpeg_path', None):
        return True
    key = id(converter)
    with _INIT_LOCK:
        if getattr(converter, 'ffmpeg_path', None):
            return True
        event = _INIT_INFLIGHT.get(key)
        if event is None:
            event = threading.Event()
            _INIT_INFLIGHT[key] = event
            leader = True
        else:
            leader = False
    if not leader:
        # 等待首个调用者完成（init 内部自带子进程超时；这里再兜底 30s）
        event.wait(timeout=30.0)
        return bool(getattr(converter, 'ffmpeg_path', None))
    try:
        if getattr(converter, 'ffmpeg_path', None):
            return True
        init = getattr(converter, 'init', None)
        if not callable(init):
            return False
        try:
            init()
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            logger.warning("初始化转换器失败: %s", exc)
        return bool(getattr(converter, 'ffmpeg_path', None))
    finally:
        with _INIT_LOCK:
            _INIT_INFLIGHT.pop(key, None)
        event.set()


class InfoWorker(QThread):
    info_ready = pyqtSignal(str, dict)

    def __init__(self, converter, filepath: str):
        super().__init__()
        self.converter = converter
        self.filepath = filepath

    def run(self):
        try:
            if self.isInterruptionRequested():
                self.info_ready.emit(self.filepath, {})
                return
            # 每个页面持有独立 MediaConverter，可能还没有 init()（只有主窗口的
            # 检测线程初始化了视频页那个实例）。不初始化就拿不到 ffprobe_path，
            # get_file_summary() 会静默返回 {} → 页面显示「无法读取视频信息」。
            # 多文件并发导入时由 ensure_converter_initialized 单飞，避免 N 个
            # 线程各跑一遍 GPU 实测并并发写 FFmpegManager 状态。
            ensure_converter_initialized(self.converter)
            result = self.converter.get_file_summary(self.filepath)
            if result and result.get('valid'):
                result = self._merge_streams(result)
            self.info_ready.emit(self.filepath, result if result and result.get('valid') else {})
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError) as exc:
            logger.exception("读取文件信息失败（%s）: %s", self.filepath, exc)
            self.info_ready.emit(self.filepath, {})
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("读取文件信息异常（%s）: %s", self.filepath, exc)
            self.info_ready.emit(self.filepath, {})

    def _merge_streams(self, summary: dict) -> dict:
        """把轨道列表并入文件摘要，供剪辑页判定 ``has_audio``。

        ``get_file_summary`` 只查首个视频流，没有音轨信息；仅凭它创建
        ``SequenceClip`` 会把有音轨的素材标成静音，拆分后的多段导出因此用
        ``anullsrc`` 覆盖原音轨。这里补查一次 ``get_streams`` 并写入
        ``streams`` / ``audio_codec``。轨道探测失败不影响原摘要。
        """
        getter = getattr(self.converter, 'get_streams', None)
        if not callable(getter):
            return summary
        try:
            raw_streams = getter(self.filepath)
            streams = [dict(item) for item in (raw_streams or [])
                       if isinstance(item, dict)]
        except Exception as exc:  # noqa: BLE001 - 附加探测失败必须保留文件摘要
            logger.warning("合并媒体轨道失败（%s）: %s", self.filepath, exc)
            return summary
        merged = dict(summary)
        merged['streams'] = streams
        audio = next((stream for stream in streams
                      if str(stream.get('type') or '') == 'audio'), None)
        merged['audio_codec'] = str(
            merged.get('audio_codec') or (audio or {}).get('codec') or '')
        return merged
