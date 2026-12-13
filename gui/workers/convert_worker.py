from PyQt6.QtCore import pyqtSignal

from core.options import ConvertOptions
from core.queue import ConversionQueue
from gui.workers.base import MediaWorker


class ConvertWorker(MediaWorker):

    def __init__(self, converter, input_file: str, output_file: str, opts: ConvertOptions):
        super().__init__(converter)
        self.input_file = input_file
        self.output_file = output_file
        self.opts = opts

    def run(self):
        try:
            if not self.converter.ffmpeg_path:
                if not self.converter.init():
                    self.log.emit('error', 'FFmpeg 未找到或初始化失败')
                    self.done.emit(False, '')
                    return

            self.converter.reset_cancellation()
            self._bridge_callbacks()
            success = self.converter.convert(self.input_file, self.output_file, self.opts)
            self.done.emit(success, self.output_file if success else '')
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError) as e:
            import logging
            logging.getLogger('MediaConverter').error(f"转换工作线程异常: {e}", exc_info=True)
            self.done.emit(False, '')
        except Exception as e:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            import logging
            logging.getLogger('MediaConverter').error(f"转换工作线程异常: {e}", exc_info=True)
            self.done.emit(False, '')
        finally:
            self.converter.reset_callbacks(owner=self)


class BatchWorker(MediaWorker):
    task_done = pyqtSignal(int, str, object)   # True / False / None(取消)
    all_done = pyqtSignal(int, int)

    def __init__(self, converter, tasks, max_workers: int = 2):
        super().__init__(converter)
        self.tasks = tasks
        self.max_workers = max_workers
        self._queue = None
        self._paused_requested = False
        self._cancel_requested = False

    def run(self):
        success = False
        try:
            self.converter.reset_cancellation()
            self._bridge_callbacks()

            self._queue = ConversionQueue(
                self.converter, self.max_workers,
                on_task_done=lambda task, result: self.task_done.emit(task.id, task.input_file, result),
                on_all_done=lambda sc, t: self.all_done.emit(sc, t)
            )
            for i, (inp, out, opts) in enumerate(self.tasks, 1):
                self._queue.add_task(inp, out, opts)
            if self._paused_requested:
                self._queue.pause()
            if self._cancel_requested:
                self._queue.cancel()
            self._queue.process()
            success = True
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError) as e:
            import logging
            logging.getLogger('MediaConverter').error(f"批量工作线程异常: {e}", exc_info=True)
            self.all_done.emit(0, len(self.tasks))
        except Exception as e:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            import logging
            logging.getLogger('MediaConverter').error(f"批量工作线程异常: {e}", exc_info=True)
            self.all_done.emit(0, len(self.tasks))
        finally:
            self.converter.reset_callbacks(owner=self)
            # 必须发 done：批量对话框靠它恢复按钮；线程生命周期仍由原生 finished 管。
            self.done.emit(success, '')

    def cancel(self):
        self._cancel_requested = True
        if self._queue:
            self._queue.cancel()

    def pause(self):
        """暂停队列：未开始的任务在启动前等待，正在转换的任务继续。"""
        self._paused_requested = True
        if self._queue:
            self._queue.pause()

    def resume(self):
        """恢复暂停的队列。"""
        self._paused_requested = False
        if self._queue:
            self._queue.resume()
