import logging

from PyQt6.QtCore import QThread, pyqtSignal

logger = logging.getLogger('MediaConverter')


class CropWorker(QThread):
    crop_ready = pyqtSignal(dict)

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
            logger.warning("黑边检测失败: %s", exc)
            self.crop_ready.emit({})
