import os
import tempfile
import logging
from PyQt6.QtCore import QThread, pyqtSignal

from core.paths import tmp_dir

logger = logging.getLogger('MediaConverter')


class ThumbnailWorker(QThread):
    thumb_ready = pyqtSignal(str)

    def __init__(self, converter, input_file):
        super().__init__()
        self.converter = converter
        self.input_file = input_file

    def run(self):
        tmp = None
        try:
            if self.isInterruptionRequested():
                return
            tmp = tempfile.NamedTemporaryFile(
                suffix='.jpg', delete=False, dir=str(tmp_dir()))
            tmp.close()
            ok = self.converter.extract_thumbnail(self.input_file, tmp.name, 1.0)
            if ok and not self.isInterruptionRequested():
                self.thumb_ready.emit(tmp.name)
                tmp = None
            else:
                self._unlink(tmp.name)
                tmp = None
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError) as exc:
            logger.warning("生成缩略图失败（%s）: %s", self.input_file, exc)
            if tmp and os.path.exists(tmp.name):
                self._unlink(tmp.name)
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("生成缩略图异常（%s）: %s", self.input_file, exc)
            if tmp and os.path.exists(tmp.name):
                self._unlink(tmp.name)

    @staticmethod
    def _unlink(path: str):
        try:
            os.unlink(path)
        except OSError as exc:
            logger.debug("删除临时缩略图失败（%s）: %s", path, exc)
