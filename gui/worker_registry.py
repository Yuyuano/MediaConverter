"""QThread 生命周期收尾的共享实现（转换页 / 剪辑页 / 对话框共用）。

约定（见 ``gui/Agent.md``）：

* 线程生命周期只由原生 ``finished`` 驱动，业务信号叫 ``done``；
* 禁止 ``QThread.terminate()``；超时未退出的 worker 挂到 ``pending``，等
  ``finished`` 后 ``deleteLater``；
* 正常退出（``wait()`` 成功）与未启动分支同样要 ``deleteLater``，否则 C++
  对象只能等 GC；
* 业务完成（``done`` 先于 ``finished`` 发出）必须走 :meth:`retire`，不能直接
  ``deleteLater``——否则可能在 ``run()`` 收尾时析构仍在运行的 QThread。
"""
import logging

logger = logging.getLogger('MediaConverter')


class WorkerRegistry:
    """某个页面 / 对话框持有的 worker 收尾器。"""

    def __init__(self, owner=None):
        self._owner = owner
        #: 超时未退出、等待原生 finished 后释放的 worker；页面通过
        #: ``_pending_workers = registry.pending`` 暴露同一个 list（兼容旧测试）。
        self.pending = []

    def stop(self, worker, wait_ms: int = 10000, *, disconnect=None):
        """请求中断并等待线程退出；返回仍存活的 worker 或 ``None``。

        Args:
            worker: QThread 实例
            wait_ms: 最长等待毫秒数
            disconnect: 可选回调 ``fn(worker)``，在停止前断开业务信号
        """
        if worker is None:
            return None
        if disconnect is not None:
            try:
                disconnect(worker)
            except (TypeError, RuntimeError):
                pass
        try:
            if worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(wait_ms):
                    logger.warning(
                        "worker 未在 %sms 内退出，转后台等待", wait_ms)
                    self.park(worker)
                    return worker
                worker.deleteLater()
            else:
                worker.deleteLater()
        except RuntimeError:
            pass
        return None

    def retire(self, worker):
        """业务完成：等原生 ``finished`` 后再 ``deleteLater``（不直接删）。"""
        if worker is None:
            return
        self.park(worker)

    def park(self, worker):
        """把（可能仍在运行的）worker 挂到 pending，等 finished 后释放。"""
        self.pending.append(worker)
        worker.finished.connect(lambda w=worker: self.release(w))
        worker.finished.connect(worker.deleteLater)

    def release(self, worker):
        """finished 后把 worker 从 pending 移除（幂等）。"""
        try:
            self.pending.remove(worker)
        except (ValueError, RuntimeError):
            pass

    def wait_pending(self, timeout_ms: int = 2000) -> int:
        """关闭窗口时对仍挂起的 worker 做有界等待；返回仍在运行的数量。"""
        still_running = 0
        for worker in list(self.pending):
            try:
                if worker.isRunning() and not worker.wait(max(0, int(timeout_ms))):
                    still_running += 1
            except RuntimeError:
                continue
        return still_running
