import logging
import subprocess
import threading
from typing import List, Optional, Callable
from concurrent.futures import ThreadPoolExecutor, as_completed

from .options import ConvertOptions

logger = logging.getLogger('MediaConverter')


class ConversionTask:
    def __init__(self, task_id: int, input_file: str, output_file: str, opts: ConvertOptions):
        self.id = task_id
        self.input_file = input_file
        self.output_file = output_file
        self.opts = opts
        self.status: str = 'waiting'
        self.result: Optional[bool] = None


class ConversionQueue:

    def __init__(self, converter, max_workers: int = 2,
                 on_task_done: Optional[Callable] = None,
                 on_all_done: Optional[Callable] = None):
        self.converter = converter
        self.max_workers = max_workers
        self.tasks: List[ConversionTask] = []
        self._tasks_lock = threading.Lock()
        self._cancel_event = threading.Event()
        # 置位 = 运行；clear = 暂停。已开始的任务不会中断，未开始的任务会等待。
        self._resume_event = threading.Event()
        self._resume_event.set()
        self._on_task_done = on_task_done
        self._on_all_done = on_all_done
        #: 本次 process() 中被取消的任务数（由 process() 写入，供 UI 展示）
        self.cancelled_count = 0

    def add_task(self, input_file: str, output_file: str, opts: ConvertOptions) -> int:
        with self._tasks_lock:
            task_id = len(self.tasks) + 1
            task = ConversionTask(task_id, input_file, output_file, opts)
            self.tasks.append(task)
            return task_id

    def cancel(self):
        self._cancel_event.set()
        self._resume_event.set()      # 取消时唤醒等待中的任务，让它们尽快退出
        self.converter.cleanup()

    def pause(self):
        """暂停队列：正在转换的任务继续跑完，未开始的任务在启动前等待。"""
        self._resume_event.clear()

    def resume(self):
        """恢复队列：唤醒所有等待中的任务。"""
        self._resume_event.set()

    def is_paused(self) -> bool:
        return not self._resume_event.is_set()

    def move_task(self, task_id: int, offset: int) -> bool:
        """把任务在队列中上移 / 下移 ``offset`` 位（进程启动前有效）。

        Args:
            task_id: ``add_task`` 返回的任务 id
            offset: 负数上移、正数下移

        Returns:
            bool: 是否真的移动（找不到任务或已在边界时返回 False）
        """
        with self._tasks_lock:
            index = next(
                (i for i, task in enumerate(self.tasks) if task.id == task_id), -1)
            if index < 0 or not offset:
                return False
            target = max(0, min(len(self.tasks) - 1, index + int(offset)))
            if target == index:
                return False
            task = self.tasks.pop(index)
            self.tasks.insert(target, task)
            return True

    def set_order(self, ordered_ids: List[int]) -> bool:
        """按给定 task_id 顺序重排队列；id 不完整 / 有重复时拒绝。"""
        with self._tasks_lock:
            current = {task.id: task for task in self.tasks}
            if len(ordered_ids) != len(current) or set(ordered_ids) != set(current):
                return False
            self.tasks = [current[task_id] for task_id in ordered_ids]
            return True

    def reset(self):
        with self._tasks_lock:
            self.tasks.clear()
        self._cancel_event.clear()
        self._resume_event.set()
        self.converter.reset_cancellation()

    def process(self) -> List[Optional[bool]]:
        with self._tasks_lock:
            tasks = list(self.tasks)
        total = len(tasks)
        if total == 0:
            return []
        if not self.converter.ffmpeg_path:
            self.converter.init()

        def _wait_until_resumed(task: ConversionTask) -> bool:
            """暂停期间阻塞；取消时返回 False。"""
            while not self._resume_event.wait(0.1):
                if self._cancel_event.is_set():
                    task.status = 'cancelled'
                    return False
            return not self._cancel_event.is_set()

        def _do_convert(task: ConversionTask) -> Optional[bool]:
            if self._cancel_event.is_set():
                task.status = 'cancelled'
                return None
            if not _wait_until_resumed(task):
                task.status = 'cancelled'
                return None
            task.status = 'running'
            try:
                success = self.converter.convert(
                    task.input_file, task.output_file, task.opts
                )
                # 运行中被取消：converter 会返回 False，但取消不是失败。
                # 结果保持三态（True / False / None），UI 据此显示「已取消」。
                if not success and self._cancel_event.is_set():
                    task.status = 'cancelled'
                    task.result = None
                    return None
                task.status = 'completed' if success else 'failed'
                task.result = success
                return success
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, TypeError, AttributeError) as e:
                if self._cancel_event.is_set():
                    task.status = 'cancelled'
                    task.result = None
                    logger.debug(f"任务 {task.id} 取消期间异常，按取消处理: {e}", exc_info=True)
                    return None
                task.status = 'failed'
                task.result = False
                logger.error(f"任务 {task.id} 异常: {e}", exc_info=True)
                return False

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_task = {}
            for task in tasks:
                if self._cancel_event.is_set():
                    task.status = 'cancelled'
                    task.result = None
                    if self._on_task_done:
                        self._on_task_done(task, None)
                    continue
                future = executor.submit(_do_convert, task)
                future_to_task[future] = task

            results_map = {}
            for future in as_completed(future_to_task):
                task = future_to_task[future]
                try:
                    success = future.result()
                    results_map[task.id] = success
                    if self._on_task_done:
                        self._on_task_done(task, success)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, TypeError, AttributeError) as e:
                    results_map[task.id] = False
                    logger.error(f"任务 {task.id} 异常: {e}")
                    if self._on_task_done:
                        self._on_task_done(task, False)

        results = [results_map.get(t.id) for t in tasks]
        success_count = sum(1 for r in results if r is True)
        cancelled_count = sum(1 for t in tasks if t.status == 'cancelled')
        self.cancelled_count = cancelled_count
        if self._on_all_done:
            self._on_all_done(success_count, total)
        return results
