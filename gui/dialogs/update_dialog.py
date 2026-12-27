"""更新提醒窗口：版本对比、Release 说明、更新包下载进度与三个动作。

动作语义
--------
* **立即更新**：安装版直接运行 setup.exe；便携版调用 PowerShell 更新器
  等待本进程退出后解压覆盖并重启；浏览器模式 / 源码运行则打开 Release 页面。
* **下次再说**：本次会话不再提醒，下次启动仍会提醒。
* **不再提醒**：永久忽略该版本（更高版本仍会提醒）。

平台降级：应用内更新器只支持 Windows。Linux / macOS 上隐藏「立即更新」与
「不再提醒」，只保留「打开 Release 页面」和「关闭」，也不会自动下载更新包。
"""
import logging
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar,
    QPushButton, QVBoxLayout,
)

from core import updater
from core.constants import APP_VERSION
from gui import design as D
from gui.widgets.card import Card
from gui.workers.update_worker import UpdateCacheWorker, UpdateDownloadWorker, stop_worker

logger = logging.getLogger('MediaConverter')


class UpdateDialog(QDialog):
    """发现新版本时的提醒窗口。"""

    apply_requested = pyqtSignal(str)      # 更新包本地路径
    later_requested = pyqtSignal()
    never_requested = pyqtSignal(str)      # 被忽略的版本号

    def __init__(self, result, build_info=None, settings=None, parent=None):
        super().__init__(parent)
        self._result = result
        self._build_info = build_info or updater.detect_build_info('gui')
        self._settings = settings or updater.UpdateSettings.load()
        self._auto_update_supported = updater.auto_update_supported()
        self._asset = updater.update_asset_for(result, self._build_info)
        # 该 Release 的全部附件：下载时用它解析 SHA256SUMS 校验文件
        latest = getattr(result, 'latest', None)
        self._assets = tuple(getattr(latest, 'assets', ()) or ())
        self._version = result.latest_version
        self._package_path = None
        self._download_worker = None
        self._cache_worker = None
        self._auto_download_started = False
        self._apply_after_download = False
        self._applying = False
        self._decided = False

        self.setWindowTitle("发现新版本 - MediaConverter")
        self.setMinimumWidth(620)
        self.resize(660, 520)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self._init_ui()
        self._refresh_actions()

    # ══════════════════════════════════════════════════════
    #  UI
    # ══════════════════════════════════════════════════════
    def _init_ui(self):
        latest = self._result.latest
        layout = QVBoxLayout(self)
        layout.setContentsMargins(D.PAGE_MARGIN, D.PAGE_MARGIN,
                                  D.PAGE_MARGIN, D.PAGE_MARGIN)
        layout.setSpacing(D.SPACE_LG)

        header = QHBoxLayout()
        header.setSpacing(D.SPACE_MD)
        badge = QLabel(f"v{self._version}")
        badge.setObjectName("badge")
        badge.setFixedHeight(22)
        header.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.title_label = QLabel(f"发现新版本 v{self._version}")
        self.title_label.setObjectName("pageTitle")
        title_col.addWidget(self.title_label)
        published = ''
        if latest is not None and latest.published_at:
            published = latest.published_at[:10]
        detail = f"当前版本 v{self._result.current_version}"
        if published:
            detail += f" · 发布于 {published}"
        self.subtitle_label = QLabel(detail)
        self.subtitle_label.setObjectName("pageSubtitle")
        title_col.addWidget(self.subtitle_label)
        header.addLayout(title_col, 1)
        layout.addLayout(header)

        # ── 更新说明 ──
        notes_card = Card("更新内容", "来自 GitHub Release")
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setReadOnly(True)
        self.notes_edit.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.notes_edit.setMinimumHeight(120)
        self.notes_edit.setMaximumHeight(160)
        notes = (latest.notes if latest is not None else '').strip()
        self.notes_edit.setPlainText(notes or "该版本没有提供更新说明。")
        notes_card.add(self.notes_edit)
        layout.addWidget(notes_card, 1)

        # ── 更新包状态 / 进度 ──
        package_card = Card("更新包", self._package_hint())
        self.status_label = QLabel()
        self.status_label.setObjectName("dialogHint")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        package_card.add(self.status_label)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        package_card.add(self.progress)
        self.progress.setVisible(False)
        layout.addWidget(package_card)

        layout.addStretch()

        # ── 动作按钮 ──
        footer = QHBoxLayout()
        footer.setSpacing(D.SPACE_SM)
        self.btn_page = QPushButton("打开下载页")
        self.btn_page.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_page, D.H_BUTTON)
        self.btn_page.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_page.clicked.connect(self._open_page)
        footer.addWidget(self.btn_page)
        footer.addStretch()

        self.btn_later = QPushButton("下次再说")
        D.apply_control_height(self.btn_later, D.H_BUTTON)
        self.btn_later.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_later.clicked.connect(self._on_later)
        footer.addWidget(self.btn_later)

        self.btn_never = QPushButton("不再提醒")
        D.apply_control_height(self.btn_never, D.H_BUTTON)
        self.btn_never.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_never.clicked.connect(self._on_never)
        footer.addWidget(self.btn_never)

        self.btn_apply = QPushButton("立即更新")
        self.btn_apply.setObjectName("primaryBtn")
        D.apply_control_height(self.btn_apply, D.H_BUTTON)
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.clicked.connect(self._on_apply)
        footer.addWidget(self.btn_apply)
        layout.addLayout(footer)

        if not self._auto_update_supported:
            self._apply_platform_degradation()

    def _apply_platform_degradation(self):
        """非 Windows 平台：隐藏「立即更新 / 不再提醒」，只留下载页与关闭。"""
        self.btn_apply.setVisible(False)
        self.btn_apply.setEnabled(False)
        self.btn_never.setVisible(False)
        self.btn_later.setText("关闭")
        self.btn_page.setText("打开 Release 页面")
        self.status_label.setText(self._manual_status_text())

    def _manual_status_text(self) -> str:
        """非 Windows 手动下载提示：附上可核对的 SHA256 期望值（锚点）。"""
        text = (f"{updater.MANUAL_UPDATE_HINT}：程序内自动更新仅支持 Windows，"
                f"当前系统为 {updater.platform_display_name()}。")
        checksum = updater.manual_checksum_hint(self._result)
        if checksum:
            text += "\n" + checksum
        return text

    def _package_hint(self) -> str:
        if not self._auto_update_supported:
            return updater.MANUAL_UPDATE_HINT
        if self._build_info.is_source:
            return "源码运行"
        if self._asset is not None:
            return self._asset.name
        return "无匹配更新包"

    # ══════════════════════════════════════════════════════
    #  下载
    # ══════════════════════════════════════════════════════
    def showEvent(self, event):
        super().showEvent(event)
        if not self._auto_download_started:
            self._auto_download_started = True
            QTimer.singleShot(0, self._maybe_auto_download)

    def _maybe_auto_download(self):
        if self._applying or self._decided:
            return
        if not self._auto_update_supported:
            # 非 Windows：不下载任何更新包，只引导用户手动下载
            self.status_label.setText(self._manual_status_text())
            self._refresh_actions()
            return
        if self._build_info.is_source:
            self.status_label.setText("源码运行：请打开下载页手动更新，或使用 Git 拉取最新代码。")
            self._refresh_actions()
            return
        if self._settings.browser_on_update:
            self.status_label.setText("已设置为用浏览器打开下载页，不会自动下载更新包。")
            self._refresh_actions()
            return
        if self._asset is None:
            self.status_label.setText(
                "该版本未提供与当前程序匹配的更新包，请打开下载页手动下载。")
            self._refresh_actions()
            return
        if self._settings.downloaded_path:
            self._start_cache_check()
            return
        self._after_cache_check(None)

    def _start_cache_check(self):
        """后台复核已下载更新包（大文件哈希不能阻塞 GUI 线程）。"""
        if self._cache_worker is not None:
            return
        self.status_label.setText("正在校验已有更新包…")
        worker = UpdateCacheWorker(self._settings, self._version)
        worker.cached.connect(self._on_cache_checked)
        worker.missed.connect(self._on_cache_missed)
        worker.finished.connect(self._on_cache_finished)
        self._cache_worker = worker
        self._refresh_actions()
        worker.start()

    def _on_cache_checked(self, path: str):
        self._use_package(Path(path), already_saved=True)

    def _on_cache_missed(self):
        self._after_cache_check(None)

    def _on_cache_finished(self):
        worker = self._cache_worker
        self._cache_worker = None
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass
        self._refresh_actions()

    def _after_cache_check(self, existing):
        if existing is not None:
            self._use_package(Path(existing), already_saved=True)
            return
        if self._settings.auto_download:
            self._start_download()
        else:
            self.status_label.setText("点击「下载并更新」获取更新包。")
            self._refresh_actions()

    def _start_download(self):
        if self._asset is None or self._download_worker is not None:
            return
        self.status_label.setText("正在下载更新包…")
        self.progress.setRange(0, 0)      # 总大小未知时显示忙碌态
        self.progress.setVisible(True)
        worker = UpdateDownloadWorker(self._asset, assets=self._assets)
        worker.progress.connect(self._on_progress)
        worker.downloaded.connect(self._on_downloaded)
        worker.failed.connect(self._on_download_failed)
        worker.cancelled.connect(self._on_download_cancelled)
        worker.finished.connect(worker.deleteLater)
        self._download_worker = worker
        worker.start()
        self._refresh_actions()

    def _on_progress(self, done: int, total: int):
        if total > 0:
            self.progress.setRange(0, int(total))
            self.progress.setValue(min(int(done), int(total)))
            percent = int(done * 100 / total)
            text = (f"正在下载更新包… {percent}%"
                    f"（{updater.format_bytes(done)} / {updater.format_bytes(total)}）")
        else:
            self.progress.setRange(0, 0)
            text = f"正在下载更新包… {updater.format_bytes(done)}"
        self.status_label.setText(text)

    def _on_downloaded(self, path: str, sha256: str = ''):
        self._download_worker = None
        self.progress.setVisible(False)
        self._use_package(Path(path), already_saved=False, sha256=sha256)
        if self._apply_after_download:
            self._apply_after_download = False
            QTimer.singleShot(0, self._apply_now)

    def _use_package(self, path: Path, already_saved: bool, sha256: str = ''):
        self._package_path = Path(path)
        try:
            size = self._package_path.stat().st_size
        except OSError:
            size = 0
        if not already_saved:
            self._settings.remember_download(
                self._version, self._package_path, sha256)
        self.status_label.setText(
            f"更新包已就绪：{self._package_path.name}"
            + (f"（{updater.format_bytes(size)}）" if size else ''))
        self._refresh_actions()

    def _on_download_failed(self, message: str):
        self._download_worker = None
        self.progress.setVisible(False)
        self.status_label.setText(message)
        self._refresh_actions()
        self.btn_apply.setText("重试下载")
        self.btn_apply.setEnabled(True)

    def _on_download_cancelled(self):
        self._download_worker = None
        self.progress.setVisible(False)
        self.status_label.setText("已取消下载更新包。")
        self._refresh_actions()

    # ══════════════════════════════════════════════════════
    #  动作
    # ══════════════════════════════════════════════════════
    def _refresh_actions(self):
        if self._applying:
            return
        if not self._auto_update_supported:
            # 「立即更新」在非 Windows 平台保持隐藏
            self.btn_apply.setVisible(False)
            return
        browser_mode = (self._settings.browser_on_update
                        or self._build_info.is_source
                        or self._asset is None)
        if browser_mode:
            self.btn_apply.setText("打开下载页")
            self.btn_apply.setEnabled(True)
        elif self._package_path is not None:
            self.btn_apply.setText("立即更新")
            self.btn_apply.setEnabled(self._package_path.is_file())
        elif self._download_worker is not None:
            self.btn_apply.setText("下载中…")
            self.btn_apply.setEnabled(False)
        elif self._cache_worker is not None:
            self.btn_apply.setText("校验中…")
            self.btn_apply.setEnabled(False)
        else:
            self.btn_apply.setText("下载并更新")
            self.btn_apply.setEnabled(True)

    def _open_page(self):
        checksum = updater.manual_checksum_hint(self._result)
        if updater.open_url(self._result.page_url):
            text = "已用系统浏览器打开下载页。"
        else:
            text = f"无法打开浏览器，请手动访问：{self._result.page_url}"
        if checksum:
            text += "\n" + checksum
        self.status_label.setText(text)

    def _on_apply(self):
        if self._applying:
            return
        if not self._auto_update_supported:
            # 按钮已隐藏；兜底处理：直接打开 Release 页面，绝不启动更新器
            self._open_page()
            return
        browser_mode = (self._settings.browser_on_update
                        or self._build_info.is_source
                        or self._asset is None)
        if browser_mode:
            self._open_page()
            return
        if self._package_path is not None and self._package_path.is_file():
            self._apply_now()
            return
        self._apply_after_download = True
        self._start_download()
        if self._download_worker is None:
            self.status_label.setText("更新包尚未下载完成，请稍后重试。")
            self.btn_apply.setText("重试下载")
            self.btn_apply.setEnabled(True)

    def _apply_now(self):
        if self._applying or self._package_path is None:
            return
        self._applying = True
        self._decided = True
        for button in (self.btn_apply, self.btn_later, self.btn_never, self.btn_page):
            button.setEnabled(False)
        self.progress.setVisible(False)
        if self._build_info.installed:
            self.status_label.setText(
                "正在启动安装程序，请按安装向导完成更新；安装完成后程序会自动重启。")
        else:
            self.status_label.setText(
                "正在启动更新器，更新窗口会显示解压与覆盖进度；完成后程序会自动重启。")
        self.apply_requested.emit(str(self._package_path))

    def reset_after_apply_failure(self, message: str):
        """主窗口启动更新进程失败时恢复按钮，避免对话框卡在禁用态。"""
        self._applying = False
        self._decided = False
        self.status_label.setText(message)
        for button in (self.btn_later, self.btn_never, self.btn_page):
            button.setEnabled(True)
        self._refresh_actions()

    def _on_later(self):
        if self._decided:
            return
        self._decided = True
        self.later_requested.emit()
        self.accept()

    def _on_never(self):
        if self._decided:
            return
        self._decided = True
        self._settings.ignore_version(self._version)
        self.never_requested.emit(self._version)
        self.accept()

    # ══════════════════════════════════════════════════════
    #  生命周期
    # ══════════════════════════════════════════════════════
    def cleanup(self):
        """安全停止下载 / 缓存校验线程（关闭对话框 / 主窗口退出时调用）。"""
        cache_worker = self._cache_worker
        self._cache_worker = None
        if cache_worker is not None:
            for signal_name in ('cached', 'missed', 'finished'):
                try:
                    getattr(cache_worker, signal_name).disconnect()
                except (TypeError, RuntimeError):
                    pass
            stop_worker(cache_worker, wait_ms=2000)
        worker = self._download_worker
        self._download_worker = None
        if worker is None:
            self.progress.setVisible(False)
            return
        for signal_name in ('progress', 'downloaded', 'failed', 'cancelled'):
            try:
                getattr(worker, signal_name).disconnect()
            except (TypeError, RuntimeError):
                pass
        stop_worker(worker, wait_ms=2000, cancel=worker.cancel)
        self.progress.setVisible(False)

    def _handle_dismiss(self):
        if self._decided:
            return
        self._decided = True
        self.later_requested.emit()

    def reject(self):
        self._handle_dismiss()
        self.cleanup()
        super().reject()

    def accept(self):
        self.cleanup()
        super().accept()

    def closeEvent(self, event):
        """窗口 × / 系统关闭：按「下次再说」处理并发出 finished。

        与 :class:`AboutDialog` 同理，必须调用 ``super().closeEvent()``
        让 ``QDialog`` 走 ``reject()`` → ``finished``，否则主窗口会一直缓存
        这个已隐藏的对话框，之后再发现新版本也弹不出来（只会 ``raise_()``
        一个不可见的窗口）。
        """
        self.cleanup()
        self._handle_dismiss()
        super().closeEvent(event)
