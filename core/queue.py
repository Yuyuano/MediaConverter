import logging
import os
import subprocess
import threading
from typing import List, Optional, Callable, Tuple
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
    """批量转换队列（ThreadPoolExecutor）。

    并发语义：
    - 任务 id 由单调自增计数器生成（``reset()`` 后也不复用旧 id）；
    - 同一 ``(输入, 输出)`` 组合只入队一次，重复添加返回已有任务 id；
    - ``process()`` 不可重入（重复调用返回 ``[]`` 并记 warning）；运行期间
      ``add_task()`` 返回 0 拒绝追加、``reset()`` 返回 False 拒绝清空；
    - 回调异常逐次隔离，不会打断 ``as_completed`` 循环或吞掉 ``on_all_done``；
    - ``cancel()`` 对真 ``MediaConverter`` 走按 owner 的取消作用域（只终止本队列
      的 ffmpeg，不波及其它任务的探测 / 导出）；对 MagicMock / FakeConverter
      等替身自动回退 ``converter.cleanup()``，保持既有调用方兼容。
    """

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
        self._next_task_id = 1
        self._task_keys: dict = {}
        self._running = False
        #: 当前 process() 的取消作用域（仅真 MediaConverter 使用）
        self._scope: Optional[object] = None

    # ── 能力探测 / 回调隔离 ──

    def _supports_scoped_cancel(self) -> bool:
        """真 MediaConverter 才按 owner 取消；替身 / MagicMock 回退 cleanup()。

        只看类属性（不 ``getattr`` 实例）：MagicMock 对任意属性名都返回真值，
        若按实例探测会被误判为具备取消作用域能力。
        """
        return bool(getattr(type(self.converter), 'supports_scoped_cancel', False))

    @staticmethod
    def _task_key(input_file: str, output_file: str) -> Tuple[str, str]:
        return (os.path.normcase(os.path.abspath(str(input_file or ''))),
                os.path.normcase(os.path.abspath(str(output_file or ''))))

    @staticmethod
    def _invoke_callback(callback: Optional[Callable], label: str, *args) -> None:
        """调用 UI 回调并隔离异常（只记日志，绝不中断队列）"""
        if callback is None:
            return
        try:
            callback(*args)
        except Exception as exc:  # noqa: BLE001 - 回调来自 UI 层，任何异常都不能中断队列
            logger.error("队列回调 %s 异常: %s", label, exc, exc_info=True)

    def _notify_task_done(self, task: ConversionTask, result: Optional[bool]) -> None:
        self._invoke_callback(self._on_task_done, 'on_task_done', task, result)

    def _notify_all_done(self, success_count: int, total: int) -> None:
        self._invoke_callback(self._on_all_done, 'on_all_done', success_count, total)

    # ── 任务管理 ──

    def add_task(self, input_file: str, output_file: str, opts: ConvertOptions) -> int:
        """追加任务并返回任务 id；重复任务返回已有 id，运行中追加返回 0"""
        key = self._task_key(input_file, output_file)
        with self._tasks_lock:
            if self._running:
                logger.warning("队列正在执行，拒绝追加任务: %s -> %s",
                               input_file, output_file)
                return 0
            existing = self._task_keys.get(key)
            if existing is not None:
                logger.warning("重复的输入/输出任务已忽略: %s -> %s",
                               input_file, output_file)
                return existing
            task_id = self._next_task_id
            self._next_task_id += 1
            task = ConversionTask(task_id, input_file, output_file, opts)
            self.tasks.append(task)
            self._task_keys[key] = task_id
            return task_id

    def cancel(self):
        """取消队列：置位取消标志、唤醒暂停线程，并只终止本队列作用域的 ffmpeg"""
        self._cancel_event.set()
        self._resume_event.set()      # 取消时唤醒等待中的任务，让它们尽快退出
        scoped = self._supports_scoped_cancel()
        scope = self._scope
        if scoped:
            if scope is None:
                # 队列还没开始执行：队列取消标志足以阻止任务启动，
                # 不调用全局 cleanup()，避免误杀同一 converter 上的其它任务。
                return
            cancel_owner = getattr(self.converter, 'cancel_owner', None)
            if callable(cancel_owner):
                cancel_owner(scope)
                return
        # 兼容 MagicMock / FakeConverter / 旧 converter：回退全局 cleanup()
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

    def reset(self) -> bool:
        """清空任务并恢复非取消状态；队列运行中拒绝（返回 False，不破坏在途任务）。

        Returns:
            bool: 是否成功清空
        """
        with self._tasks_lock:
            if self._running:
                logger.warning("队列正在执行，拒绝 reset()")
                return False
            self.tasks.clear()
            self._task_keys.clear()
        self._cancel_event.clear()
        self._resume_event.set()
        self.converter.reset_cancellation()
        return True

    # ── 执行 ──

    def process(self) -> List[Optional[bool]]:
        """执行队列任务，结果按提交顺序返回 ``True / False / None(取消)``。

        重入保护：同一队列的 ``process()`` 正在执行时再次调用会直接返回 ``[]``
        （不重复提交任务、不覆盖在途结果）。
        """
        with self._tasks_lock:
            if self._running:
                logger.warning("队列正在执行，忽略重复的 process() 调用")
                return []
            tasks = list(self.tasks)
            if not tasks:
                return []
            self._running = True
            scope = object()
            self._scope = scope
        try:
            return self._process_tasks(tasks, scope)
        finally:
            self._scope = None
            with self._tasks_lock:
                self._running = False
            if self._supports_scoped_cancel():
                release_owner = getattr(self.converter, 'release_owner', None)
                if callable(release_owner):
                    release_owner(scope)

    def _process_tasks(self, tasks: List[ConversionTask],
                       scope) -> List[Optional[bool]]:
        total = len(tasks)
        if not self.converter.ffmpeg_path:
            try:
                self.converter.init()
            except (OSError, ValueError, RuntimeError, TypeError,
                    subprocess.SubprocessError) as exc:
                logger.error("队列初始化 FFmpeg 失败: %s", exc)
        scoped = self._supports_scoped_cancel()

        def _wait_until_resumed(task: ConversionTask) -> bool:
            """暂停期间阻塞；取消时返回 False。"""
            while not self._resume_event.wait(0.1):
                if self._cancel_event.is_set():
                    task.status = 'cancelled'
                    return False
            return not self._cancel_event.is_set()

        def _mark_cancelled(task: ConversionTask) -> None:
            task.status = 'cancelled'
            task.result = None

        def _do_convert(task: ConversionTask) -> Optional[bool]:
            if self._cancel_event.is_set():
                _mark_cancelled(task)
                return None
            if not _wait_until_resumed(task):
                _mark_cancelled(task)
                return None
            task.status = 'running'
            try:
                if scoped:
                    success = self.converter.convert(
                        task.input_file, task.output_file, task.opts, owner=scope)
                else:
                    success = self.converter.convert(
                        task.input_file, task.output_file, task.opts)
                # 运行中被取消：converter 会返回 False，但取消不是失败。
                # 结果保持三态（True / False / None），UI 据此显示「已取消」。
                if not success and self._cancel_event.is_set():
                    _mark_cancelled(task)
                    return None
                task.status = 'completed' if success else 'failed'
                task.result = success
                return success
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
                    TypeError, AttributeError) as e:
                return self._handle_convert_exception(task, e)
            except Exception as e:  # noqa: BLE001 - 单个任务异常不能拖垮整批
                return self._handle_convert_exception(task, e)

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_task = {}
            for task in tasks:
                if self._cancel_event.is_set():
                    _mark_cancelled(task)
                    self._notify_task_done(task, None)
                    continue
                future = executor.submit(_do_convert, task)
                future_to_task[future] = task

            results_map = {}
            for future in as_completed(future_to_task):
                task = future_to_task[future]
                try:
                    success = future.result()
                except Exception as e:  # noqa: BLE001 - 任务结果异常不能中断其它任务回调
                    success = self._handle_convert_exception(task, e)
                results_map[task.id] = success
                self._notify_task_done(task, success)

        results = [results_map.get(t.id) for t in tasks]
        success_count = sum(1 for r in results if r is True)
        cancelled_count = sum(1 for t in tasks if t.status == 'cancelled')
        self.cancelled_count = cancelled_count
        self._notify_all_done(success_count, total)
        return results

    def _handle_convert_exception(self, task: ConversionTask, exc: Exception):
        """把任务异常归类为「取消」或「失败」（回调异常已另行隔离）"""
        if self._cancel_event.is_set():
            task.status = 'cancelled'
            task.result = None
            logger.debug("任务 %s 取消期间异常，按取消处理: %s", task.id, exc,
                         exc_info=True)
            return None
        task.status = 'failed'
        task.result = False
        logger.error("任务 %s 异常: %s", task.id, exc, exc_info=True)
        return False
