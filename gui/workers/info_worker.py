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
            self.info_ready.emit(self.filepath, result if result and result.get('valid') else {})
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
            self.info_ready.emit(self.filepath, {})
        except Exception:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            self.info_ready.emit(self.filepath, {})
