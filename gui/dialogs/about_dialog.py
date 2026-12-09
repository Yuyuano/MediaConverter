"""关于对话框：作者信息、项目仓库、许可证、构建类型与检查更新设置。

布局遵循 WinUI 3 / Fluent 规范：24px 页面边距、16px 卡片间距、
1px 描边卡片（``Card``）、32epx 控件高度、强调色只用于主操作；
所有颜色来自 QSS token，不在控件里写死颜色。

平台降级：应用内自动更新只在 Windows 可用。Linux / macOS 上三个自动更新
开关置灰并给出「当前平台请手动下载更新包」提示，只保留「检查更新」与
「打开下载页」两个手动入口。
"""
import logging
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from core import updater
from core.app_settings import AppSettings
from core.constants import (
    APP_AUTHOR, APP_LICENSE, APP_RELEASES_URL, APP_REPO_URL, APP_VERSION,
)
from gui import design as D
from gui.widgets.card import Card
from gui.workers.update_worker import UpdateCheckWorker, stop_worker

logger = logging.getLogger('MediaConverter')

_ICON_PATH = Path(__file__).parent.parent.parent / "ico" / "Miku.ico"


class AboutDialog(QDialog):
    """关于 / 更新设置对话框。

    手动「检查更新」在本对话框内完成并就地显示结果；
    发现新版本时通过 :attr:`update_details_requested` 交给主窗口打开更新提醒窗口。
    """

    update_details_requested = pyqtSignal(object)   # updater.UpdateCheckResult
    tray_setting_changed = pyqtSignal(bool)         # 最小化到托盘开关

    def __init__(self, parent=None, current_version: str = APP_VERSION,
                 build_info=None, settings=None, app_settings=None):
        super().__init__(parent)
        self.setWindowTitle("关于 MediaConverter")
        self.setMinimumWidth(580)
        self.resize(620, 700)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        self._current_version = current_version
        self._build_info = build_info or updater.detect_build_info('gui')
        self._settings = settings or updater.UpdateSettings.load()
        self._app_settings = app_settings or AppSettings.load()
        self._auto_update_supported = updater.auto_update_supported()
        self._check_worker = None
        self._latest_result = None
        self._init_ui()
        self._refresh_update_status()

    # ══════════════════════════════════════════════════════
    #  UI
    # ══════════════════════════════════════════════════════
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(D.PAGE_MARGIN, D.PAGE_MARGIN,
                                  D.PAGE_MARGIN, D.PAGE_MARGIN)
        layout.setSpacing(D.SPACE_LG)

        # ── 头部：图标 + 名称 + 版本 / 构建类型 ──
        header = QHBoxLayout()
        header.setSpacing(D.SPACE_MD)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(56, 56)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if _ICON_PATH.exists():
            self.icon_label.setPixmap(QIcon(str(_ICON_PATH)).pixmap(56, 56))
        header.addWidget(self.icon_label)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.app_title = QLabel("MediaConverter")
        self.app_title.setObjectName("appTitle")
        title_col.addWidget(self.app_title)
        self.subtitle_label = QLabel(f"v{self._current_version} · {self._build_kind_text()}")
        self.subtitle_label.setObjectName("pageSubtitle")
        title_col.addWidget(self.subtitle_label)
        header.addLayout(title_col, 1)
        layout.addLayout(header)

        # ── 作者 / 仓库 / 许可 ──
        about_card = Card("关于作者", APP_LICENSE)
        self.author_value = self._add_info_row(about_card, "作者", APP_AUTHOR)
        self.repo_value = self._add_info_row(about_card, "项目仓库", APP_REPO_URL,
                                             selectable=True)
        self.license_value = self._add_info_row(about_card, "许可证", APP_LICENSE)
        self._add_info_row(about_card, "版权",
                           f"Copyright © 2026 {APP_AUTHOR} · {APP_LICENSE}")
        layout.addWidget(about_card)

        # ── 更新：状态 + 检查 + 设置 ──
        update_card = Card("更新", "GitHub Release")
        self.status_label = QLabel()
        self.status_label.setObjectName("dialogValue")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        update_card.add(self.status_label)

        self.last_check_label = QLabel()
        self.last_check_label.setObjectName("dialogHint")
        update_card.add(self.last_check_label)

        action_row = QHBoxLayout()
        action_row.setSpacing(D.SPACE_SM)
        self.btn_check = QPushButton("检查更新")
        self.btn_check.setObjectName("primaryBtn")
        D.apply_control_height(self.btn_check, D.H_BUTTON)
        self.btn_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check.clicked.connect(self._start_check)
        action_row.addWidget(self.btn_check)

        self.btn_view_update = QPushButton("查看更新")
        D.apply_control_height(self.btn_view_update, D.H_BUTTON)
        self.btn_view_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_update.clicked.connect(self._on_view_update)
        action_row.addWidget(self.btn_view_update)
        self.btn_view_update.setVisible(False)
        action_row.addStretch()
        update_card.add_layout(action_row)

        self.chk_auto_check = QCheckBox("启动时自动检查更新")
        self.chk_auto_check.setToolTip(
            "默认开启；每天第一次启动检查一次，之后 6 小时内不再重复检查")
        self.chk_auto_download = QCheckBox("发现新版本后自动下载更新包")
        self.chk_auto_download.setToolTip(
            "安装版下载 setup.exe，便携版下载 zip 更新包；下载完成后由更新器重启生效")
        self.chk_browser = QCheckBox("检测到更新时用浏览器打开下载页")
        self.chk_browser.setToolTip("开启后不再自动下载，点击「立即更新」时打开 Release 页面")
        for chk in (self.chk_auto_check, self.chk_auto_download, self.chk_browser):
            chk.setCursor(Qt.CursorShape.PointingHandCursor)
            update_card.add(chk)

        # 非 Windows 平台的降级提示（只有该平台可见）
        self.platform_hint = QLabel()
        self.platform_hint.setObjectName("dialogHint")
        self.platform_hint.setWordWrap(True)
        update_card.add(self.platform_hint)
        self.platform_hint.setVisible(False)

        self.ignored_row = QWidget()
        ignored_layout = QHBoxLayout(self.ignored_row)
        ignored_layout.setContentsMargins(0, 0, 0, 0)
        ignored_layout.setSpacing(D.SPACE_SM)
        self.ignored_label = QLabel()
        self.ignored_label.setObjectName("dialogHint")
        ignored_layout.addWidget(self.ignored_label, 1)
        self.btn_restore = QPushButton("恢复提醒")
        self.btn_restore.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_restore, D.H_BUTTON)
        self.btn_restore.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restore.clicked.connect(self._on_restore_ignored)
        ignored_layout.addWidget(self.btn_restore)
        update_card.add(self.ignored_row)
        self.ignored_row.setVisible(False)
        layout.addWidget(update_card)

        # ── 窗口：关闭到托盘 ──
        window_card = Card("窗口", "系统托盘")
        self.chk_close_to_tray = QCheckBox("关闭窗口时缩小到系统托盘")
        self.chk_close_to_tray.setToolTip(
            "默认开启：点窗口关闭按钮后程序收进托盘继续在后台运行，"
            "双击托盘图标恢复窗口；取消勾选则关闭窗口即退出程序。"
            "最小化行为不受此项影响。部分 Linux 桌面（如未装 AppIndicator "
            "扩展的 GNOME）没有托盘，此时关闭窗口会直接退出。")
        self.chk_close_to_tray.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_close_to_tray.setChecked(self._app_settings.close_to_tray)
        window_card.add(self.chk_close_to_tray)
        self.tray_hint = QLabel()
        self.tray_hint.setObjectName("dialogHint")
        self.tray_hint.setWordWrap(True)
        self.tray_hint.setText(
            "关闭时若尚未选择过，会先询问「缩小到托盘 / 直接关闭」并记住你的选择。")
        window_card.add(self.tray_hint)
        layout.addWidget(window_card)

        layout.addStretch()

        # ── 底部按钮 ──
        footer = QHBoxLayout()
        footer.setSpacing(D.SPACE_SM)
        self.btn_repo = QPushButton("打开仓库")
        self.btn_repo.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_repo, D.H_BUTTON)
        self.btn_repo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_repo.clicked.connect(lambda: updater.open_url(APP_REPO_URL))
        footer.addWidget(self.btn_repo)

        self.btn_releases = QPushButton("打开下载页")
        self.btn_releases.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_releases, D.H_BUTTON)
        self.btn_releases.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_releases.clicked.connect(lambda: updater.open_url(APP_RELEASES_URL))
        footer.addWidget(self.btn_releases)
        footer.addStretch()

        self.btn_close = QPushButton("关闭")
        self.btn_close.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_close, D.H_BUTTON)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)
        layout.addLayout(footer)

        # 初始化开关状态（先连接信号再赋值会写盘，这里先赋值后连接）
        self.chk_auto_check.setChecked(self._settings.auto_check)
        self.chk_auto_download.setChecked(self._settings.auto_download)
        self.chk_browser.setChecked(self._settings.browser_on_update)
        self.chk_auto_download.setEnabled(
            self._auto_update_supported and not self._settings.browser_on_update)
        if not self._auto_update_supported:
            # 非 Windows：自动检查 / 自动下载 / 浏览器模式均不可用，只保留
            # 「检查更新」与「打开下载页」；这里只改 UI，不写设置文件。
            self._apply_platform_degradation()
        self.chk_auto_check.toggled.connect(self._on_setting_changed)
        self.chk_auto_download.toggled.connect(self._on_setting_changed)
        self.chk_browser.toggled.connect(self._on_setting_changed)
        self.chk_close_to_tray.toggled.connect(self._on_tray_setting_changed)

    def _add_info_row(self, card: Card, label: str, value: str,
                      selectable: bool = False) -> QLabel:
        row = QHBoxLayout()
        row.setSpacing(D.SPACE_MD)
        key = QLabel(label)
        key.setObjectName("fieldLabel")
        key.setFixedWidth(80)
        key.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        row.addWidget(key)
        val = QLabel(value)
        val.setObjectName("dialogValue")
        val.setWordWrap(True)
        if selectable:
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            val.setCursor(Qt.CursorShape.IBeamCursor)
        row.addWidget(val, 1)
        card.add_layout(row)
        return val

    def _build_kind_text(self) -> str:
        """构建类型文案：安装版/便携版 · Full/Slim；非 Windows 再追加平台名。"""
        if self._build_info.is_source:
            text = "源码运行"
        else:
            kind = "安装版" if self._build_info.installed else "便携版"
            variant = "Full（内置 FFmpeg）" if self._build_info.variant == "full" \
                else "Slim（本机 FFmpeg）"
            text = f"{kind} · {variant}"
        if not self._auto_update_supported:
            # 让用户明确当前系统与对应平台的下载包，而不是 Windows 安装包
            text = f"{text} · {updater.platform_display_name()}"
        return text

    def _apply_platform_degradation(self):
        """非 Windows 平台：禁用自动更新设置，只提示手动下载更新包。"""
        hint = (f"{updater.MANUAL_UPDATE_HINT}（当前系统："
                f"{updater.platform_display_name()}，程序内自动更新仅支持 Windows）")
        for chk in (self.chk_auto_check, self.chk_auto_download, self.chk_browser):
            chk.blockSignals(True)
            chk.setChecked(False)
            chk.blockSignals(False)
            chk.setEnabled(False)
            chk.setToolTip(hint)
            chk.setStatusTip(hint)
        self.platform_hint.setText(hint)
        self.platform_hint.setVisible(True)

    # ══════════════════════════════════════════════════════
    #  设置
    # ══════════════════════════════════════════════════════
    def _on_setting_changed(self, _checked: bool = False):
        self._settings.auto_check = self.chk_auto_check.isChecked()
        self._settings.auto_download = self.chk_auto_download.isChecked()
        self._settings.browser_on_update = self.chk_browser.isChecked()
        # 浏览器模式不自动下载；非 Windows 平台自动下载永远不可用
        self.chk_auto_download.setEnabled(
            self._auto_update_supported and not self._settings.browser_on_update)
        self._settings.save()

    def _on_tray_setting_changed(self, checked: bool):
        """「关闭到托盘」开关：落盘到 history/settings.json 并通知主窗口。"""
        self._app_settings.set_close_to_tray(checked)
        self.tray_setting_changed.emit(bool(checked))

    def _on_restore_ignored(self):
        previous = self._settings.ignored_version
        self._settings.clear_ignored_version()
        self._refresh_ignored_row()
        if previous:
            self.status_label.setText(f"已恢复 v{previous} 的更新提醒")
        self.btn_view_update.setVisible(
            bool(self._latest_result is not None
                 and self._latest_result.update_available))

    # ══════════════════════════════════════════════════════
    #  检查更新
    # ══════════════════════════════════════════════════════
    def _start_check(self):
        if self._check_worker is not None and self._check_worker.isRunning():
            return
        self.btn_check.setEnabled(False)
        self.btn_check.setText("正在检查…")
        self.status_label.setText("正在检查更新…")
        worker = UpdateCheckWorker(self._current_version)
        worker.checked.connect(self._on_checked)
        worker.finished.connect(worker.deleteLater)
        self._check_worker = worker
        worker.start()

    def _on_checked(self, result):
        self._check_worker = None
        self.btn_check.setEnabled(True)
        self.btn_check.setText("检查更新")
        if not isinstance(result, updater.UpdateCheckResult):
            return
        self._latest_result = result
        if result.ok:
            # 只有成功检查才写节流时间：网络失败时下次启动会重试
            self._settings.mark_checked()
        self._refresh_update_status()

    def set_check_result(self, result):
        """主窗口自动检查完成后同步结果（避免关于窗显示过期状态）。"""
        if not isinstance(result, updater.UpdateCheckResult):
            return
        self._latest_result = result
        self._refresh_update_status()

    def _refresh_update_status(self):
        last = updater.format_check_time(self._settings.last_check)
        self.last_check_label.setText(
            f"上次检查：{last}" if last else "尚未检查过更新")
        result = self._latest_result
        if result is None:
            self.status_label.setText("检查 GitHub 上的最新版本。")
            self.btn_view_update.setVisible(False)
        elif not result.ok:
            self.status_label.setText(f"检查失败：{result.error}")
            self.btn_view_update.setVisible(False)
        elif result.update_available:
            version = result.latest_version
            if self._settings.is_ignored(version):
                self.status_label.setText(
                    f"发现新版本 v{version}（已忽略本次更新提醒）")
                self.btn_view_update.setVisible(False)
            else:
                self.status_label.setText(
                    f"发现新版本 v{version}，当前版本 v{self._current_version}")
                self.btn_view_update.setVisible(True)
        else:
            self.status_label.setText(f"已是最新版本（v{self._current_version}）")
            self.btn_view_update.setVisible(False)
        self._refresh_ignored_row()

    def _refresh_ignored_row(self):
        ignored = self._settings.ignored_version
        self.ignored_row.setVisible(bool(ignored))
        if ignored:
            self.ignored_label.setText(
                f"已忽略 v{ignored} 的更新提醒，更高版本仍会提醒。")

    def _on_view_update(self):
        if self._latest_result is not None and self._latest_result.update_available:
            self.update_details_requested.emit(self._latest_result)

    # ══════════════════════════════════════════════════════
    #  生命周期
    # ══════════════════════════════════════════════════════
    def cleanup(self):
        """关闭前安全停止检查线程（主窗口 closeEvent 也会调用）。"""
        worker = self._check_worker
        self._check_worker = None
        if worker is not None:
            try:
                worker.checked.disconnect()
            except (TypeError, RuntimeError):
                pass
            stop_worker(worker, wait_ms=800)

    def closeEvent(self, event):
        """窗口 × / 系统关闭：先停线程，再交给 QDialog 走 reject() 发 finished。

        必须调用 ``super().closeEvent()``：``QDialog`` 的默认实现会先
        ``reject()``（从而发出 :attr:`finished`），主窗口靠它清掉
        ``_about_dialog`` 缓存；只 ``event.accept()`` 会留下一个隐藏但仍存活的
        对话框，下次点「关于」只会 ``raise_()`` 一个不可见窗口，表现为
        「关于窗口只能打开一次」。
        """
        self.cleanup()
        super().closeEvent(event)

    def done(self, result: int):
        """按钮 / Esc / 关闭统一走这里：先停后台线程，再关闭窗口。"""
        self.cleanup()
        super().done(result)
