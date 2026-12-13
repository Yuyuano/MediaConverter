from PyQt6.QtCore import QThread, pyqtSignal


class MediaWorker(QThread):
    """转换类 worker 共享基类：统一信号定义与回调桥接。

    注意：**不要把自定义信号命名成 ``finished``**。``QThread`` 自带同名信号
    （无参数），子类覆盖后 ``deleteLater`` 会挂到"业务完成"信号上，而该信号
    在 ``run()`` 返回前就会发出；Qt 事件循环可能在 QThread 仍在收尾时析构它，
    实测会触发 ``QThread: Destroyed while thread is still running`` 并 abort。
    所以业务结果统一走 ``done``，线程生命周期只由原生 ``finished`` 驱动。

    子类覆写 `run()`，开始时调用 `_bridge_callbacks()` 将 converter 回调
    桥接到 Qt 信号（跨线程安全），结束前记得 `reset_callbacks()`。
    """
    progress = pyqtSignal(str)
    progress_pct = pyqtSignal(int)
    eta = pyqtSignal(str)
    log = pyqtSignal(str, str)
    done = pyqtSignal(bool, str)

    def __init__(self, converter, parent=None):
        super().__init__(parent)
        self.converter = converter

    def _bridge_callbacks(self):
        self.converter.set_callbacks(
            on_log=lambda lvl, msg: self.log.emit(lvl, msg),
            on_progress=lambda msg: self.progress.emit(msg),
            on_progress_pct=lambda pct: self.progress_pct.emit(pct),
            on_eta=lambda eta: self.eta.emit(eta),
            owner=self,
        )
