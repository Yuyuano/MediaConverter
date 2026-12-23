"""框选裁剪对话框（转换页「画面裁剪」组入口，视频 / 图片共用）。

行为
----
* 图片：直接 ``QPixmap(source)`` 交给 :class:`CropOverlay`，立即可框选；
* 视频：用 :class:`FrameGrabWorker` 在 ``position`` 处截一帧（只落 ``tmp/crop/``），
  截帧完成前覆盖层显示「正在截取当前画面…」并禁用「应用」；失败时中文提示并
  保持「应用」禁用（Esc / 取消仍可退出）。

裁剪框坐标与 :class:`CropOverlay` 一致，是**源像素**系 ``(x, y, w, h)``。
滤镜链顺序固定为 crop → rotate，因此视频 / 图片都用同一套源坐标；页面拿到
:meth:`result_crop` 后按 ``(w, h, x, y)`` 回填数值框。

对话框只负责「取一帧 + 框选 + 返回裁剪框」，不写参数、不碰转换引擎。
颜色全部来自主题 token；间距 / 控件高度取自 :mod:`gui.design`，仅对话框整体
尺寸按规格固定（``gui/design.py`` 本轮不在改动范围）。
"""
import logging
import shutil
from pathlib import Path
from typing import Optional, Tuple

from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QDialog, QMessageBox, QVBoxLayout

from gui import design as D
from core.paths import tmp_dir
from gui.widgets.crop_overlay import CropOverlay
from gui.workers.edit_workers import FrameGrabWorker

logger = logging.getLogger('MediaConverter')

#: 对话框初始尺寸（约 1000×700，与整帧预览的可用画面成正比）
_DIALOG_SIZE = (1000, 700)
#: 最小尺寸：再小覆盖层会挤成一条，框选失去意义
_DIALOG_MIN_SIZE = (720, 480)

#: 裁剪框四元组 ``(x, y, w, h)``
CropBox = Tuple[int, int, int, int]


def _normalize_crop(crop) -> Optional[CropBox]:
    """把调用方传来的裁剪框收敛成合法 ``(x, y, w, h)``；非法返回 ``None``（全幅）。"""
    if crop is None:
        return None
    try:
        values = tuple(int(round(float(value))) for value in crop)
    except (TypeError, ValueError):
        return None
    if len(values) != 4 or values[2] <= 0 or values[3] <= 0:
        return None
    return (max(0, values[0]), max(0, values[1]), values[2], values[3])


class CropDialog(QDialog):
    """模态框选裁剪对话框：内嵌 :class:`CropOverlay`，只返回裁剪框。

    Args:
        converter: ``MediaConverter``（截帧用 ``ffmpeg_path``，可为替身）
        source: 源文件路径（视频或图片）
        media_type: ``'video'`` / ``'image'``；其它值按图片处理
        crop: 初始裁剪框 ``(x, y, w, h)``（源像素）；``None`` = 全幅
        position: 视频截帧时间点（秒）；图片忽略
        parent: 父控件
    """

    def __init__(self, converter, source: str, media_type: str,
                 crop: Optional[CropBox] = None, position: float = 0.0,
                 parent=None):
        super().__init__(parent)
        self._converter = converter
        self._source = source
        self._media_type = media_type if media_type in ('video', 'image') else 'image'
        self._crop = _normalize_crop(crop)
        self._position = float(position or 0.0)
        self._worker = None
        self._frame_path = ''
        #: 本对话框独占的截帧临时目录（关闭 / 取消时整目录清理）
        self._frame_dir = tmp_dir() / 'crop' / f'dialog-{id(self):x}'
        self._result: Optional[CropBox] = None
        self._init_ui()
        self._load_frame()

    # ── UI ──────────────────────────────────────────────
    def _init_ui(self):
        self.setWindowTitle("框选裁剪")
        self.setModal(True)
        self.resize(*_DIALOG_SIZE)
        self.setMinimumSize(*_DIALOG_MIN_SIZE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(D.PAGE_MARGIN, D.PAGE_MARGIN,
                                  D.PAGE_MARGIN, D.PAGE_MARGIN)
        layout.setSpacing(D.SPACE_MD)
        self.overlay = CropOverlay(self)
        layout.addWidget(self.overlay, 1)
        self.overlay.applied.connect(self._on_applied)
        self.overlay.cancelled.connect(self.reject)

    # ── 取帧 ────────────────────────────────────────────
    def _load_frame(self):
        """图片同步解码；视频异步截帧（覆盖层先进入 busy 态）。"""
        if self._media_type == 'image':
            pixmap = QPixmap(self._source)
            if pixmap.isNull():
                self._frame_failed("无法读取图片，框选裁剪不可用")
                return
            self.overlay.set_frame(pixmap, self._crop)
            return
        self.overlay.set_busy("正在截取当前画面…")
        self.overlay.btn_apply.setEnabled(False)
        worker = FrameGrabWorker(self._converter, self._source, self._position)
        setter = getattr(worker, 'set_output_dir', None)
        if callable(setter):
            setter(self._frame_dir)
        worker.frame_ready.connect(self._on_frame_ready)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda w=worker: self._forget_worker(w))
        self._worker = worker
        worker.start()

    def _on_frame_ready(self, source: str, path: str):
        """截帧结果 → 覆盖层；失败（空路径 / 与当前源不符）走中文提示。"""
        self._frame_path = path or ''
        try:
            if source != self._source:
                return
            pixmap = QPixmap(path) if path else QPixmap()
            if pixmap.isNull():
                self._frame_failed("截取视频画面失败，框选裁剪不可用")
                return
            self.overlay.set_frame(pixmap, self._crop)
            self.overlay.btn_apply.setEnabled(True)
        finally:
            # 截帧是 tmp/crop/ 下的唯一临时文件：已加载进像素图后立即删除
            self._cleanup_frame()

    def _cleanup_frame(self):
        """删除本对话框的截帧临时文件（关闭 / 加载后 / 截帧失败都清理）。"""
        path = self._frame_path
        self._frame_path = ''
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError as exc:
                logger.debug("删除框选截帧临时文件失败（%s）: %s", path, exc)

    def _cleanup_frame_dir(self):
        """删除本对话框的截帧临时目录（含未送达的截帧文件）。"""
        self._cleanup_frame()
        try:
            shutil.rmtree(self._frame_dir, ignore_errors=True)
        except OSError as exc:
            logger.debug("清理框选截帧目录失败（%s）: %s", self._frame_dir, exc)

    def _frame_failed(self, message: str):
        logger.warning("框选裁剪取帧失败（%s）: %s", self._source, message)
        self.overlay.set_busy(message)
        self.overlay.btn_apply.setEnabled(False)
        QMessageBox.warning(self, "提示", message)

    def _forget_worker(self, worker):
        """worker 自然结束后清引用，避免退出时对已销毁对象再操作。"""
        if self._worker is worker:
            self._worker = None

    def _shutdown_worker(self):
        """断开信号并请求取消截帧；超时未退出转后台等待（绝不 terminate）。"""
        self._cleanup_frame_dir()
        worker = self._worker
        self._worker = None
        if worker is None:
            return
        try:
            worker.frame_ready.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            running = worker.isRunning()
        except RuntimeError:
            return  # C++ 对象已销毁
        if not running:
            worker.deleteLater()
            return
        try:
            cancel = getattr(worker, 'cancel', None)
            if callable(cancel):
                cancel()
            else:
                worker.requestInterruption()
        except RuntimeError:
            pass
        try:
            if not worker.wait(2000):
                logger.warning("框选截帧线程未在 2s 内退出，转后台等待")
            else:
                worker.deleteLater()
        except RuntimeError:
            pass

    # ── 结果 ────────────────────────────────────────────
    def _on_applied(self):
        if not self.overlay.btn_apply.isEnabled():
            return
        self._result = tuple(int(value) for value in self.overlay.crop())
        self.accept()

    def result_crop(self) -> Optional[CropBox]:
        """已「应用」时返回裁剪框 ``(x, y, w, h)``；取消 / 截帧失败返回 ``None``。"""
        return self._result

    # ── 生命周期 ────────────────────────────────────────
    def accept(self):
        self._shutdown_worker()
        super().accept()

    def reject(self):
        self._shutdown_worker()
        super().reject()

    def closeEvent(self, event):              # noqa: N802 (Qt 接口)
        self._shutdown_worker()
        super().closeEvent(event)
