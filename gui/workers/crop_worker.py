import logging

from PyQt6.QtCore import QThread, pyqtSignal

logger = logging.getLogger('MediaConverter')


class CropWorker(QThread):
    crop_ready = pyqtSignal(dict)
    failed = pyqtSignal(str, str)

    def __init__(self, converter, filepath: str):
        super().__init__()
        self.converter = converter
        self.filepath = filepath

    def run(self):
        try:
            if self.isInterruptionRequested():
                self.crop_ready.emit({})
                return
            result = self.converter.detect_crop(self.filepath)
            self.crop_ready.emit(result if result else {})
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as exc:
            logger.exception("黑边检测失败: %s", exc)
            self.failed.emit(self.filepath, str(exc))
            self.crop_ready.emit({})
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("黑边检测异常: %s", exc)
            self.failed.emit(self.filepath, str(exc))
            self.crop_ready.emit({})
