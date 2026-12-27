"""更新检查 / 更新包下载后台线程。

GUI 线程只负责渲染，网络与磁盘 IO 都在这里执行：

* :class:`UpdateCheckWorker` —— 调 ``core.updater.check_for_update``，
  通过 ``checked`` 信号把 ``UpdateCheckResult`` 交给主线程；
* :class:`UpdateDownloadWorker` —— 下载更新包，支持取消与进度回调；
* :func:`stop_worker` —— 统一的安全收尾（requestInterruption + wait，
  超时后挂起到后台等它自然结束，**绝不 terminate**）。
"""
import logging
import threading
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core import updater
from core.constants import APP_VERSION

logger = logging.getLogger('MediaConverter')

# 已关闭对话框但线程仍未结束的 worker：保持引用，等 finished 后再 deleteLater
_PARKED_WORKERS = set()


def stop_worker(worker: Optional[QThread], wait_ms: int = 1000,
                cancel: Optional[object] = None) -> None:
    """安全停止 worker：先取消（可选），再请求中断并限时等待。"""
    if worker is None:
        return
    try:
        if cancel is not None:
            cancel()
        if worker.isRunning():
            worker.requestInterruption()
            if not worker.wait(wait_ms):
                _PARKED_WORKERS.add(worker)
                worker.finished.connect(lambda: _release_parked(worker))
                logger.debug(f"{type(worker).__name__} 未在 {wait_ms}ms 内退出，转后台等待")
                return
        worker.deleteLater()
    except RuntimeError:
        # C++ 对象已销毁（信号滞后投递），忽略即可
        pass


def _release_parked(worker: QThread) -> None:
    _PARKED_WORKERS.discard(worker)
    try:
        worker.deleteLater()
    except RuntimeError:
        pass


class UpdateCheckWorker(QThread):
    """后台检查 GitHub 最新 Release。"""

    checked = pyqtSignal(object)      # core.updater.UpdateCheckResult

    def __init__(self, current_version: str = APP_VERSION,
                 timeout: float = 15.0, parent=None):
        super().__init__(parent)
        self._current_version = current_version
        self._timeout = timeout

    def run(self):
        result = None
        try:
            if self.isInterruptionRequested():
                return
            result = updater.check_for_update(
                self._current_version, timeout=self._timeout)
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            logger.error(f"检查更新异常: {exc}", exc_info=True)
            result = updater.UpdateCheckResult(
                False, self._current_version, error=f'检查更新失败：{exc}')
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.error(f"检查更新未预期异常: {exc}", exc_info=True)
            result = updater.UpdateCheckResult(
                False, self._current_version, error=f'检查更新失败：{exc}')
        if result is None or self.isInterruptionRequested():
            return
        try:
            self.checked.emit(result)
        except (RuntimeError, TypeError):
            pass


class UpdateCacheWorker(QThread):
    """后台复核已下载更新包（SHA256 可能涉及上百 MB，不能放 GUI 线程）。"""

    cached = pyqtSignal(str)     # 校验通过、可复用的本地路径
    missed = pyqtSignal()        # 无缓存 / 版本不符 / 哈希不匹配

    def __init__(self, settings, version: str, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._version = version

    def run(self):
        path = None
        try:
            path = self._settings.existing_download(self._version)
        except Exception as exc:  # noqa: BLE001 - 后台线程不能把异常抛给 Qt
            logger.warning(f"校验更新包缓存异常: {exc}", exc_info=True)
        if path is not None:
            try:
                self.cached.emit(str(path))
            except (RuntimeError, TypeError):
                pass
        else:
            try:
                self.missed.emit()
            except (RuntimeError, TypeError):
                pass


class UpdateDownloadWorker(QThread):
    """后台下载更新包（可取消）。"""

    progress = pyqtSignal(int, int)   # 已下载字节, 总字节（未知为 0）
    downloaded = pyqtSignal(str, str)  # 本地路径, 整包 SHA256（后台线程计算）
    failed = pyqtSignal(str)          # 失败原因
    cancelled = pyqtSignal()

    def __init__(self, asset: updater.ReleaseAsset,
                 dest_dir=None, timeout: float = 90.0, parent=None,
                 assets=None):
        super().__init__(parent)
        self._asset = asset
        self._dest_dir = dest_dir
        self._timeout = timeout
        self._assets = tuple(assets or ())
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self):
        if not updater.auto_update_supported():
            # 非 Windows 没有可安装的更新包：拒绝下载，UI 只引导手动下载
            logger.info('当前平台不支持应用内自动更新，跳过更新包下载')
            self._emit_failed(updater.AUTO_UPDATE_UNSUPPORTED_MESSAGE)
            return
        try:
            path = updater.download_update(
                self._asset,
                dest_dir=self._dest_dir,
                timeout=self._timeout,
                progress=self._emit_progress,
                cancel=self._cancel_event,
                assets=self._assets,
            )
        except updater.UpdateCancelled:
            try:
                self.cancelled.emit()
            except (RuntimeError, TypeError):
                pass
        except updater.UpdateError as exc:
            self._emit_failed(str(exc))
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            logger.error(f"下载更新包异常: {exc}", exc_info=True)
            self._emit_failed(f'下载失败：{exc}')
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.error(f"下载更新包未预期异常: {exc}", exc_info=True)
            self._emit_failed(f'下载失败：{exc}')
        else:
            # 整包 SHA256 在后台线程计算（包常上百 MB），UI 线程只落盘记录，
            # 避免下载完成时阻塞界面（与 TUI 行为一致）。
            sha256 = ''
            try:
                sha256 = updater.file_sha256(Path(path))
            except OSError:
                logger.warning('计算更新包 SHA256 失败', exc_info=True)
            try:
                self.downloaded.emit(str(path), sha256)
            except (RuntimeError, TypeError):
                pass

    def _emit_progress(self, done: int, total: int) -> None:
        try:
            self.progress.emit(int(done), int(total))
        except (RuntimeError, TypeError):
            pass

    def _emit_failed(self, message: str) -> None:
        try:
            self.failed.emit(message)
        except (RuntimeError, TypeError):
            pass
