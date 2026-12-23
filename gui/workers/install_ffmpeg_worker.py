"""FFmpeg 自动安装的后台线程

GUI 与 TUI 共用 ``core.ffmpeg_setup`` 的探测/安装逻辑；这里只把安装过程中的
输出转发成 Qt 信号，避免阻塞界面。

平台差异：应用内自动安装目前仅 Windows（winget）可用；Linux / macOS 由
``MainWindow._maybe_prompt_install_ffmpeg()`` 给出包管理器安装命令，不会启动
本线程。
"""

import logging
import threading

from PyQt6.QtCore import QThread, pyqtSignal

from core import ffmpeg_setup

logger = logging.getLogger('MediaConverter')


class InstallFFmpegWorker(QThread):
    """通过包管理器自动安装 FFmpeg，并把输出实时送到界面

    Signals:
        log(str): 安装器输出的日志行
        done(bool): 安装是否成功（True 表示安装命令返回码为 0）
    """

    log = pyqtSignal(str)
    done = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        #: 置位后 winget 安装子进程会被终止（关闭窗口 / 取消安装时使用）
        self._cancel_event = threading.Event()
        #: 是否因取消而结束（MainWindow 据此不弹「安装失败」）
        self.was_cancelled = False

    def cancel(self):
        """请求取消自动安装：终止 winget 子进程并让 run() 正常收尾。"""
        self._cancel_event.set()

    def run(self):
        try:
            success = ffmpeg_setup.install_ffmpeg_via_winget(
                on_log=self.log.emit, cancel=self._cancel_event)
            self.was_cancelled = bool(
                not success and self._cancel_event.is_set())
        except (OSError, RuntimeError, ValueError) as exc:
            logger.error(f"FFmpeg 安装异常: {exc}", exc_info=True)
            self.log.emit(f'安装异常: {exc}')
            success = False
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.error(f"FFmpeg 安装未预期异常: {exc}", exc_info=True)
            self.log.emit(f'安装异常: {exc}')
            success = False
        self.done.emit(bool(success))
