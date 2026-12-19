from PyQt6.QtCore import QThread, pyqtSignal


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
            if not getattr(self.converter, 'ffmpeg_path', None):
                init = getattr(self.converter, 'init', None)
                if callable(init):
                    init()
            result = self.converter.get_file_summary(self.filepath)
            if result and result.get('valid'):
                result = self._merge_streams(result)
            self.info_ready.emit(self.filepath, result if result and result.get('valid') else {})
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
            self.info_ready.emit(self.filepath, {})
        except Exception:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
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
        except Exception:  # noqa: BLE001 - 附加探测失败必须保留文件摘要
            return summary
        merged = dict(summary)
        merged['streams'] = streams
        audio = next((stream for stream in streams
                      if str(stream.get('type') or '') == 'audio'), None)
        merged['audio_codec'] = str(
            merged.get('audio_codec') or (audio or {}).get('codec') or '')
        return merged
