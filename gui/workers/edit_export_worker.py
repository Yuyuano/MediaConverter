"""剪辑导出线程：执行 ``core.export_plan`` 构建的高级导出命令。

比 ``ConvertWorker`` 多两件事：
1. 内嵌字幕轨先抽取成临时 SRT 再烧录（``plan.extract_subtitle``）；
2. 分段导出时输出是 ``xxx_part_%03d.mp4`` 多个文件，结束后收集结果。

进度的 0-100% 仍由 ``MediaConverter._run_ffmpeg`` 基于源时长估算，取消 /
超时 / 失败诊断 / 半成品清理与普通转换完全一致。
"""
import logging
import os
from pathlib import Path

from PyQt6.QtCore import pyqtSignal

from core.export_plan import cleanup_plan
from gui.workers.base import MediaWorker

logger = logging.getLogger('MediaConverter')


class EditExportWorker(MediaWorker):
    """执行一条 ``ExportPlan``。"""

    segments_ready = pyqtSignal(object)   # List[str]：分段输出文件

    def __init__(self, converter, plan, input_file: str):
        super().__init__(converter)
        self.plan = plan
        self.input_file = input_file

    def run(self):
        success = False
        output = ''
        try:
            if not getattr(self.converter, 'ffmpeg_path', None):
                if not self.converter.init():
                    self.log.emit('error', 'FFmpeg 未找到或初始化失败')
                    self.done.emit(False, '')
                    return
            self.converter.reset_cancellation()
            self._bridge_callbacks()
            for note in self.plan.notes:
                self.log.emit('info', f'[高级处理] {note}')

            if self.plan.extract_subtitle is not None:
                track, target = self.plan.extract_subtitle
                if not self.converter.extract_subtitles(
                        self.input_file, track, target):
                    self.done.emit(False, '')
                    return

            check_path = self.plan.produce_check_path
            success = self.converter.run_command(
                self.plan.cmd, self.input_file, check_path,
                progress_duration=self.plan.duration)
            if success and self.plan.segment_pattern:
                pattern = self.plan.segment_pattern
                directory = Path(pattern).parent
                name_pattern = Path(pattern).name
                prefix, suffix = name_pattern.split('%03d', 1)
                files = sorted(
                    str(path) for path in directory.glob(f'{prefix}*{suffix}'))
                if files:
                    self.segments_ready.emit(files)
                    output = files[0]
                else:
                    success = False
            elif success:
                output = self.plan.output_file
            self.done.emit(success, output if success else '')
        except (OSError, RuntimeError, ValueError) as exc:
            logger.error("高级导出线程异常: %s", exc, exc_info=True)
            self.done.emit(False, '')
        finally:
            cleanup_plan(self.plan)
            self.converter.reset_callbacks(owner=self)

    def output_directory(self) -> str:
        """本次导出的输出目录（托盘「打开输出目录」用）"""
        target = self.plan.output_file
        return str(Path(target).parent) if target else ''
