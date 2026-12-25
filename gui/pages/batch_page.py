"""批量处理二级页：把现有 ``BatchDialog`` 作为嵌入页面复用。

`BatchDialog` 原本以模态对话框使用（顶栏「批量转换」入口仍保留）。把同一个
对话框放进 ``QStackedWidget`` 后 Qt 会清掉它的窗口标志，它就成为普通页面；
这里只补上页面生命周期需要的 ``is_converting`` / ``cleanup`` 与完成信号，
不改批量转换本身的业务逻辑。

注意：它和视频转换页共用同一个 ``MediaConverter``（与原模态入口一致，
历史记录也写进同一个 HistoryManager）。切换任务页不会自动取消正在跑的
任务，关闭窗口时会由 ``cleanup`` 走 ``BatchDialog.closeEvent`` 收尾。
"""
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QMessageBox

from gui.dialogs.batch_dialog import BatchDialog


class BatchPage(BatchDialog):
    """可嵌入主窗口页面栈的批量转换页。"""

    conversion_done = pyqtSignal()

    def __init__(self, converter, parent=None):
        super().__init__(converter, parent)
        self.shared_busy_checker = None
        # 模态对话框里的「关闭」会把控件 hide 掉；嵌成页面后没有窗口可关，
        # 留着它会把栈页变成空白。页面由左侧导航切换，不需要这个按钮。
        self.btn_close.setVisible(False)
        # 对话框形态的 780×600 最小尺寸在页面栈里会把「开始批量转换」按钮切掉
        # （窄窗口下页面只有 ~496px）。作为页面时解除最小尺寸，交给布局自适应。
        self.setMinimumSize(0, 0)

    def _start_batch(self):
        checker = getattr(self, 'shared_busy_checker', None)
        if callable(checker):
            try:
                busy = bool(checker())
            except (RuntimeError, TypeError):
                busy = False
            if busy:
                QMessageBox.warning(
                    self, "提示",
                    "视频转换任务正在使用转换器，请等待完成或取消后再开始批量转换")
                return
        super()._start_batch()

    def is_converting(self) -> bool:
        """当前是否仍有批量任务在跑（托盘退出确认 / 主窗口清理用）。"""
        if self._is_running:
            return True
        worker = getattr(self, '_worker', None)
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def cleanup(self):
        """主窗口退出时停止批量任务（复用对话框已有的 closeEvent 收尾）。"""
        try:
            self.close()
        except RuntimeError:
            pass

    def set_hardware_acceleration(self, enabled: bool):
        """设置页的 GPU 总开关；实际渲染由 ``BatchDialog`` 的隐藏复选框控制。"""
        self._hardware_acceleration = bool(enabled)

    def set_gpu_available(self, available: bool, _gpu_name: str = '',
                          gpu_type: str = ''):
        """主窗口检测完 GPU 后同步批量页的隐藏 GPU 复选框状态。"""
        self.check_gpu.setEnabled(bool(available))
        self._converter_gpu_type = gpu_type if available else ''
        self.check_gpu.setChecked(bool(available) and self._hardware_acceleration)

    def _on_all_done(self, success_count, total):
        super()._on_all_done(success_count, total)
        self.conversion_done.emit()
