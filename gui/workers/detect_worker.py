from PyQt6.QtCore import QThread, pyqtSignal


class DetectWorker(QThread):
    """GPU 检测后台线程"""
    detected = pyqtSignal(str, str)   # gpu_type, gpu_name
    gpu_status = pyqtSignal(object)   # core.ffmpeg.GPUStatus；未检测到该属性时为 None

    def __init__(self, converter):
        super().__init__()
        self.converter = converter

    def run(self):
        try:
            if self.isInterruptionRequested():
                self.detected.emit('', '')
                return
            self.converter.init()
            if self.isInterruptionRequested():
                self.detected.emit('', '')
                return
            gpu = self.converter.gpu_type or ''
            name = self.converter.gpu_name
            self.detected.emit(gpu, name)
            self._emit_gpu_status()
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError) as e:
            import logging
            logging.getLogger('MediaConverter').error(f"GPU检测异常: {e}", exc_info=True)
            self.detected.emit('', '')
        except Exception as e:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            import logging
            logging.getLogger('MediaConverter').error(f"GPU检测异常: {e}", exc_info=True)
            self.detected.emit('', '')

    def _emit_gpu_status(self):
        """读取 converter.gpu_status 并发出；core 未提供该属性或读取异常时发出 None。

        单独的辅助方法保证「读取状态」永远不会影响 detected 信号的既有语义。
        """
        try:
            status = getattr(self.converter, 'gpu_status', None)
        except (AttributeError, TypeError, RuntimeError):
            status = None
        try:
            self.gpu_status.emit(status)
        except (RuntimeError, TypeError):
            pass
