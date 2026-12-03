"""winget 安装 FFmpeg 的后台线程

GUI 与 TUI 共用 ``core.ffmpeg_setup`` 的探测/安装逻辑；这里只把安装过程中的
输出转发成 Qt 信号，避免阻塞界面。
"""

import logging

from PyQt6.QtCore import QThread, pyqtSignal

from core import ffmpeg_setup

logger = logging.getLogger('MediaConverter')


class InstallFFmpegWorker(QThread):
    """通过 winget 安装 FFmpeg，并把输出实时送到界面

    Signals:
        log(str): winget 输出的日志行
        done(bool): 安装是否成功（True 表示 winget 返回码为 0）
    """

    log = pyqtSignal(str)
    done = pyqtSignal(bool)

    def run(self):
        try:
            success = ffmpeg_setup.install_ffmpeg_via_winget(on_log=self.log.emit)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.error(f"FFmpeg 安装异常: {exc}", exc_info=True)
            self.log.emit(f'安装异常: {exc}')
            success = False
        self.done.emit(bool(success))
