"""主窗口：导航 + 页面栈 + 状态栏。

v2 变化
-------
* 主题切换移到侧边栏底部，状态栏只留「状态文本 + 硬件徽标 + 版本」，不再挤三样东西。
* 状态栏文字改用 QSS 动态属性（level）着色，不再写内联 stylesheet。
* 新增窗口宽度断点：窄窗口自动折叠导航为图标 rail，并把转换页左右分栏改为上下堆叠。
* 新增页面切换快捷键 Ctrl+1~4。
"""
import os
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QStackedWidget, QMessageBox, QLabel, QApplication,
)
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon, QKeySequence, QShortcut

from core.converter import MediaConverter
from core.constants import APP_VERSION, APP_RELEASES_URL, VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS
from core import ffmpeg_setup
from core import platform_compat as pc
from core import updater
from gui import anim
from gui import design as D
from gui.theme import find_app_icon
from gui.widgets.sidebar import Sidebar
from gui.widgets.history_table import HistoryTable
from gui.pages.convert_page import ConvertPage
from gui.dialogs.about_dialog import AboutDialog
from gui.dialogs.update_dialog import UpdateDialog
from gui.workers.detect_worker import DetectWorker
from gui.workers.install_ffmpeg_worker import InstallFFmpegWorker
from gui.workers.update_worker import UpdateCheckWorker, stop_worker

logger = logging.getLogger('MediaConverter')


_PAGE_ORDER = ['video', 'image', 'audio']

# GPUStatus.reason → 状态栏用的简体中文短标签
_GPU_REASON_SHORT = {
    'driver_too_old': '驱动过旧',
    'driver_missing': '驱动未安装',
    'runtime_missing': '编码运行库缺失',
    'encoder_missing': 'FFmpeg 缺少该编码器',
    'verify_failed': '实测失败',
}

# 识别不到具体型号时的厂商展示名（macOS VideoToolbox / Linux VAAPI 也要认识）
_GPU_VENDOR_LABELS = {
    'nvidia': 'NVIDIA',
    'amd': 'AMD',
    'intel': 'Intel',
    'apple': 'Apple (VideoToolbox)',
    'vaapi': 'Intel/AMD (VAAPI)',
}


def _as_text(value) -> str:
    """只接受 str，其余（None / MagicMock 等）一律视为空串。"""
    return value if isinstance(value, str) else ''


def _fmt_to_media_type(fmt: str) -> str:
    ext = f".{fmt.lower()}"
    if ext in VIDEO_EXTS or fmt == 'gif':
        return 'video'
    if ext in IMAGE_EXTS:
        return 'image'
    if ext in AUDIO_EXTS:
        return 'audio'
    return 'video'


class MainWindow(QMainWindow):
    def __init__(self, theme_mgr=None, update_settings=None):
        super().__init__()
        self._theme_mgr = theme_mgr
        self.setWindowTitle(f"MediaConverter v{APP_VERSION} — 媒体格式转换工具")
        self.setMinimumSize(D.MIN_WIDTH, D.MIN_HEIGHT)
        self.resize(D.DEFAULT_WIDTH, D.DEFAULT_HEIGHT)

        icon_path = find_app_icon(Path(__file__).parent.parent)
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))

        self._converters = {}
        self._detect_worker = None
        self._install_worker = None
        self._gpu_status = None
        self._gpu_warning_logged = False   # 「硬件存在但不可用」警告只写一次
        self._gpu_advice_shown = False     # 建议逐行写入日志面板只写一次
        self._user_collapsed = False       # 用户手动折叠过导航就不自动展开
        # ── 关于 / 更新 ──
        self._update_settings = update_settings or updater.UpdateSettings.load()
        self._build_info = updater.detect_build_info('gui')
        self._update_check_worker = None
        self._about_dialog = None
        self._update_dialog = None
        self._session_skipped_versions = set()
        self._init_ui()
        self._connect_signals()
        self._install_shortcuts()
        self._start_gpu_detect()
        # 启动后稍等主界面稳定再静默检查更新（默认开启，每次启动检查一次）。
        # 用带父对象的 QTimer：窗口关闭后定时器随窗口销毁，不会回调已析构的窗口。
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setSingleShot(True)
        self._update_check_timer.timeout.connect(self._auto_check_updates)
        self._update_check_timer.start(2500)

    # ══════════════════════════════════════════════════════
    #  UI
    # ══════════════════════════════════════════════════════
    def _init_ui(self):
        central = QWidget()
        central.setObjectName("centralWidget")
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self.sidebar = Sidebar()
        self.stack = QStackedWidget()

        self.pages = {}
        for mt in _PAGE_ORDER:
            conv = MediaConverter()
            self._converters[mt] = conv
            page = ConvertPage(conv, mt)
            self.pages[mt] = page
            self.stack.addWidget(page)

        self.history_table = HistoryTable(self._converters['video'].history)
        self.stack.addWidget(self.history_table)

        main_layout.addWidget(self.sidebar, 0)
        main_layout.addWidget(self.stack, 1)

        # ── 状态栏：状态文本 | 硬件徽标 | 版本 ──
        self._status_label = QLabel("就绪")
        self._status_label.setObjectName("statusText")
        self.statusBar().addWidget(self._status_label, 1)

        self._gpu_badge = QLabel("硬件检测中…")
        self._gpu_badge.setObjectName("badge")
        self._gpu_badge.setToolTip("显卡硬件编码状态")
        self.statusBar().addPermanentWidget(self._gpu_badge)

        self._ver_label = QLabel(f"v{APP_VERSION}")
        self._ver_label.setObjectName("sidebarVersion")
        self.statusBar().addPermanentWidget(self._ver_label)

    def _connect_signals(self):
        self.sidebar.page_changed.connect(self._on_page_changed)
        self.sidebar.theme_toggle_requested.connect(self._toggle_theme)
        self.sidebar.collapse_toggled.connect(self._on_collapse_toggled)
        self.sidebar.about_requested.connect(self._open_about)
        for mt, page in self.pages.items():
            page.status_message.connect(self._set_status)
            page.conversion_done.connect(self.history_table.refresh)
        self.history_table.replay_requested.connect(self._on_replay)

    def _install_shortcuts(self):
        def bind(sequence: str, slot):
            # macOS 上 Ctrl 被 Qt 映射为 Command，额外注册 Meta 别名让物理 Control 也生效
            for seq in D.shortcut_sequences(sequence):
                sc = QShortcut(QKeySequence(seq), self)
                sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
                sc.activated.connect(slot)

        for i in range(4):
            bind(f"Ctrl+{i + 1}", lambda idx=i: self.sidebar.set_active(idx))
        bind("F1", self._open_about)

    # ── 状态栏 ──
    def _set_status(self, msg: str):
        level = ''
        for key, lvl in (('完成', 'success'), ('失败', 'error'), ('错误', 'error'),
                         ('取消', 'warning'), ('未启用', 'warning'), ('未找到', 'warning')):
            if key in msg:
                level = lvl
                break
        self._status_label.setProperty("level", level)
        self._status_label.style().unpolish(self._status_label)
        self._status_label.style().polish(self._status_label)
        self._status_label.setText(msg)

    def _set_gpu_badge(self, text: str, level: str = ''):
        obj = {'success': 'badgeSuccess', 'warning': 'badgeWarning',
               'error': 'badgeError'}.get(level, 'badge')
        self._gpu_badge.setObjectName(obj)
        self._gpu_badge.setText(text)
        self._gpu_badge.style().unpolish(self._gpu_badge)
        self._gpu_badge.style().polish(self._gpu_badge)

    def _toggle_theme(self):
        if not self._theme_mgr:
            return
        self._theme_mgr.toggle()
        self.sidebar.refresh_icons()
        for page in self.pages.values():
            page.refresh_theme()
        self.history_table.refresh_theme()

    # ── 响应式 ──
    def _on_collapse_toggled(self, collapsed: bool):
        self._user_collapsed = collapsed

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_responsive()

    def _apply_responsive(self):
        w = self.width()
        if not self._user_collapsed:
            self.sidebar.set_collapsed(w < D.BP_RAIL)
        stacked = w < D.BP_STACK
        for page in self.pages.values():
            page.set_stacked(stacked)

    # ══════════════════════════════════════════════════════
    #  硬件检测 / FFmpeg 安装
    # ══════════════════════════════════════════════════════
    def _start_gpu_detect(self):
        self._detect_worker = DetectWorker(self._converters['video'])
        self._detect_worker.detected.connect(self._on_gpu_detected)
        self._detect_worker.gpu_status.connect(self._on_gpu_status)
        self._detect_worker.finished.connect(self._detect_worker.deleteLater)
        self._detect_worker.start()

    def _on_gpu_detected(self, gpu_type, gpu_name):
        for page in self.pages.values():
            page.set_gpu_available(bool(gpu_type), gpu_name, gpu_type)
        if gpu_type:
            self._set_status(f"GPU: {gpu_name}")
        else:
            self._set_status("就绪（CPU 模式）")
            self._set_gpu_badge("CPU 模式", '')
        # 初始化同时会定位 FFmpeg：没有可用版本时按需询问一次 winget 安装
        self._maybe_prompt_install_ffmpeg()

    def _on_gpu_status(self, status):
        """显卡检测结论（可能为 None）：刷新状态栏文案/提示与视频页日志建议。

        硬件存在但编码不可用（如 NVIDIA 驱动过旧）时，不再静默回退 CPU，
        而是在状态栏写明型号与原因，并把可执行建议写进视频页日志面板。
        """
        if status is None:
            return
        usable = getattr(status, 'usable', False)
        if not isinstance(usable, bool):
            return  # 非 GPUStatus 对象，忽略（避免测试替身/MagicMock 误改界面）
        self._gpu_status = status
        hardware_type = _as_text(getattr(status, 'hardware_type', None)).lower()
        hardware_name = _as_text(getattr(status, 'hardware_name', ''))
        reason = _as_text(getattr(status, 'reason', ''))
        message = _as_text(getattr(status, 'message', ''))
        advice = _as_text(getattr(status, 'advice', ''))

        # 参数面板同步同一份结论（GPU 复选框 tooltip 展示型号/原因/建议首行）
        for page in self.pages.values():
            page.set_gpu_status(status)

        # 状态栏徽标：一行结论 + 多行建议
        vendor = _GPU_VENDOR_LABELS.get(hardware_type, hardware_type.upper())
        if usable:
            conv = self._converters.get('video')
            fallback = _as_text(getattr(conv, 'gpu_name', '')) if conv is not None else ''
            display = hardware_name or fallback or vendor
            self._set_gpu_badge(f"GPU · {display}", 'success')
            self._gpu_badge.setToolTip('\n'.join(p for p in (message, advice) if p))
            self._set_status(f"GPU 加速可用：{display}")
        elif hardware_type:
            display = hardware_name or vendor
            short = _GPU_REASON_SHORT.get(reason, '不可用')
            self._set_gpu_badge(f"GPU 未启用 · {short}", 'warning')
            self._gpu_badge.setToolTip('\n'.join(p for p in (message, advice) if p))
            self._set_status(f"GPU: {display}（未启用：{short}）")
        else:
            self._set_gpu_badge("CPU 模式", '')
            self._gpu_badge.setToolTip('')

        # 硬件存在但不可用：把原因与逐行建议写进视频页日志，避免用户误以为没识别到显卡
        if hardware_type and not usable:
            page = self.pages.get('video')
            if page is not None:
                if message and not self._gpu_warning_logged:
                    self._gpu_warning_logged = True
                    page.progress_panel.append_log('warning', message)
                if advice and not self._gpu_advice_shown:
                    self._gpu_advice_shown = True
                    for line in advice.splitlines():
                        text = line.strip()
                        if text:
                            page.progress_panel.append_log('warning', text)

    def _maybe_prompt_install_ffmpeg(self):
        """缺 FFmpeg 时提醒一次：Windows 可用 winget 自动安装，其它平台给安装命令"""
        if any(conv.ffmpeg_path for conv in self._converters.values()):
            return
        if not ffmpeg_setup.should_prompt_install():
            self._set_status("未找到 FFmpeg，转换不可用")
            return
        # 先落盘「已询问」，保证只提醒一次（即使用户直接关窗）
        ffmpeg_setup.mark_prompted('asked')
        if not pc.IS_WINDOWS:
            # macOS / Linux：应用内不代跑需要 sudo 交互的包管理器，给出可复制命令
            hint = ffmpeg_setup.install_hint('zh')
            QMessageBox.information(
                self, "未检测到 FFmpeg",
                "本机与程序内置都没有找到 FFmpeg。\n\n"
                f"{hint}\n\n"
                f"也可以把 {pc.FFMPEG_EXE} 放到程序目录（或 ffmpeg/ 子目录）。",
            )
            ffmpeg_setup.mark_prompted('skipped')
            self._set_status("未找到 FFmpeg，请按提示安装")
            return
        answer = QMessageBox.question(
            self, "未检测到 FFmpeg",
            "本机与程序内置都没有找到 FFmpeg。\n\n"
            "是否使用 winget 自动安装？（只询问一次）\n"
            f"也可以手动安装，或把 {pc.FFMPEG_EXE} 放到程序目录。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            ffmpeg_setup.mark_prompted('skipped')
            self._set_status("已跳过 FFmpeg 自动安装")
            return
        ffmpeg_setup.mark_prompted('install')
        self._start_install_ffmpeg()

    def _start_install_ffmpeg(self):
        """启动 winget 安装线程（仅 Windows 自动安装路径会走到这里）"""
        if self._install_worker is not None and self._install_worker.isRunning():
            return
        self._set_status("正在自动安装 FFmpeg…")
        worker = InstallFFmpegWorker()
        worker.log.connect(self._on_install_log)
        worker.done.connect(self._on_install_done)
        worker.finished.connect(worker.deleteLater)
        self._install_worker = worker
        worker.start()

    def _on_install_log(self, line: str):
        """安装器输出 → 状态栏 + 当前页面日志面板（不写死包管理器名）"""
        self._set_status(f"安装 FFmpeg: {line[:60]}")
        index = self.stack.currentIndex()
        if 0 <= index < len(_PAGE_ORDER):
            page = self.pages[_PAGE_ORDER[index]]
            page.progress_panel.append_log('info', f'[FFmpeg 安装] {line}')

    def _on_install_done(self, success: bool):
        """安装结束：成功则重新初始化所有转换器"""
        self._install_worker = None
        if not success:
            self._set_status("FFmpeg 安装失败")
            QMessageBox.warning(
                self, "安装失败",
                f"自动安装 FFmpeg 失败，请手动安装或把 {pc.FFMPEG_EXE} 放到程序目录。",
            )
            return
        initialized = False
        for converter in self._converters.values():
            if converter.init():
                initialized = True
        if initialized:
            self._set_status("FFmpeg 已就绪")
            QMessageBox.information(self, "完成", "FFmpeg 安装完成，可以开始转换了。")
        else:
            self._set_status("FFmpeg 安装后仍无法初始化")
            QMessageBox.warning(self, "提示", "FFmpeg 已安装但初始化失败，请重启程序。")

    # ══════════════════════════════════════════════════════
    #  关于 / 更新
    # ══════════════════════════════════════════════════════
    def _open_about(self):
        dialog = self._about_dialog
        if dialog is not None:
            try:
                dialog.raise_()
                dialog.activateWindow()
                return
            except RuntimeError:
                self._about_dialog = None
        dialog = AboutDialog(
            self, current_version=APP_VERSION,
            build_info=self._build_info, settings=self._update_settings)
        dialog.update_details_requested.connect(self._show_update_dialog)
        dialog.finished.connect(lambda _=0, d=dialog: self._clear_about_dialog(d))
        self._about_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _clear_about_dialog(self, dialog):
        if self._about_dialog is dialog:
            self._about_dialog = None
        try:
            dialog.deleteLater()
        except RuntimeError:
            pass

    def _auto_check_updates(self):
        """启动后静默检查更新：默认开启，每次启动检查一次，失败不打扰用户。"""
        if self._update_check_worker is not None and self._update_check_worker.isRunning():
            return
        if not updater.should_auto_check(self._update_settings):
            return
        worker = UpdateCheckWorker(APP_VERSION)
        worker.checked.connect(self._on_update_checked)
        worker.finished.connect(worker.deleteLater)
        self._update_check_worker = worker
        worker.start()

    def _on_update_checked(self, result):
        self._update_check_worker = None
        if not isinstance(result, updater.UpdateCheckResult):
            return
        if not result.ok:
            # 失败不写检查时间：下次启动会重新尝试，且不打扰用户
            logger.debug(f"自动检查更新失败: {result.error}")
            return
        self._update_settings.mark_checked()
        if self._about_dialog is not None:
            try:
                self._about_dialog.set_check_result(result)
            except RuntimeError:
                self._about_dialog = None
        if not result.update_available:
            return
        version = result.latest_version
        if self._update_settings.is_ignored(version):
            return
        if version in self._session_skipped_versions:
            return
        # 已有其它模态窗（FFmpeg 安装询问等）时不叠加弹窗，改为状态栏提示
        if QApplication.activeModalWidget() is not None:
            self._set_status(f"发现新版本 v{version}，可在「关于」中查看")
            return
        self._set_status(f"发现新版本 v{version}")
        self._show_update_dialog(result)

    def _show_update_dialog(self, result):
        if not isinstance(result, updater.UpdateCheckResult) or not result.update_available:
            return
        dialog = self._update_dialog
        if dialog is not None:
            try:
                dialog.raise_()
                dialog.activateWindow()
                return
            except RuntimeError:
                self._update_dialog = None
        dialog = UpdateDialog(
            result, build_info=self._build_info,
            settings=self._update_settings, parent=self)
        version = result.latest_version
        dialog.apply_requested.connect(self._apply_update)
        dialog.later_requested.connect(lambda v=version: self._on_update_later(v))
        dialog.never_requested.connect(self._on_update_never)
        dialog.finished.connect(lambda _=0, d=dialog: self._clear_update_dialog(d))
        self._update_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _clear_update_dialog(self, dialog):
        if self._update_dialog is dialog:
            self._update_dialog = None
        try:
            dialog.deleteLater()
        except RuntimeError:
            pass

    def _on_update_later(self, version: str):
        self._session_skipped_versions.add(version)
        self._set_status(f"已稍后提醒：v{version}")

    def _on_update_never(self, version: str):
        self._set_status(f"已忽略 v{version} 的更新提醒")

    def _apply_update(self, package_path: str):
        """启动更新器；安装版拉起可见安装向导，便携版显示覆盖进度后重启。"""
        if not pc.auto_update_supported():
            # 更新脚本依赖 PowerShell，只有 Windows 支持应用内自动更新；
            # Linux / macOS 引导用户去 Release 页手动下载。
            QMessageBox.information(
                self, "请手动更新",
                "当前平台请从 Release 页手动更新：\n"
                f"{APP_RELEASES_URL}",
            )
            self._set_status("当前平台需手动更新，请从 Release 页下载")
            return
        try:
            # 安装前再复核一次 SHA256（纵深防御：缓存文件可能在下载与安装之间被替换）
            settings = getattr(self, '_update_settings', None)
            expected = getattr(settings, 'downloaded_sha256', '')
            updater.apply_update(package_path, self._build_info, os.getpid(),
                                 expected_sha256=expected)
        except updater.UpdateError as exc:
            logger.warning(f"启动更新失败: {exc}")
            if self._update_dialog is not None:
                try:
                    self._update_dialog.reset_after_apply_failure(str(exc))
                except RuntimeError:
                    pass
            QMessageBox.warning(self, "更新失败", str(exc))
            return
        self._set_status("正在更新，程序即将重启…")
        QTimer.singleShot(400, self._quit_for_update)

    def _quit_for_update(self):
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _cleanup_update_ui(self):
        timer = getattr(self, '_update_check_timer', None)
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                pass
        about = self._about_dialog
        update = self._update_dialog
        self._about_dialog = None
        self._update_dialog = None
        for dialog in (about, update):
            if dialog is None:
                continue
            try:
                dialog.cleanup()
            except (RuntimeError, AttributeError):
                pass
            try:
                dialog.close()
            except RuntimeError:
                pass
        worker = self._update_check_worker
        self._update_check_worker = None
        if worker is not None:
            try:
                worker.checked.disconnect()
            except (TypeError, RuntimeError):
                pass
            stop_worker(worker, wait_ms=800)

    # ══════════════════════════════════════════════════════
    #  导航
    # ══════════════════════════════════════════════════════
    def _on_page_changed(self, idx: int):
        self.stack.setCurrentIndex(idx)
        page = self.stack.currentWidget()
        if page is not None and self.isVisible():
            anim.fade_in(page, duration=anim.DURATION_SLOW)   # 切页淡入
        if idx < 3:
            names = ['视频转换', '图片转换', '音频转换']
            self._set_status(f"当前：{names[idx]}")
        else:
            self.history_table.refresh()
            self._set_status("历史记录")

    def _on_replay(self, record: dict):
        filepath = record.get('file', '')
        if not filepath or not os.path.isfile(filepath):
            QMessageBox.warning(self, "提示", f"原文件已不存在:\n{filepath}")
            return
        fmt = record.get('format', '')
        mt = _fmt_to_media_type(fmt) if fmt else 'video'
        page_idx = _PAGE_ORDER.index(mt)
        self.sidebar.set_active(page_idx)
        page = self.pages[mt]
        page.load_file(filepath)
        if fmt:
            page.select_format(fmt)
        opts = record.get('options', {})
        if opts:
            page.param_panel.apply_options(opts)
        out = record.get('output', '') or (opts or {}).get('output_dir', '')
        if out:
            out_dir = str(Path(out).parent) if os.path.isfile(out) else str(out)
            if hasattr(page, 'combo_output'):
                page.combo_output.setCurrentText(out_dir)
        self._set_status(f"已加载历史文件: {Path(filepath).name}")

    def closeEvent(self, event):
        self._cleanup_update_ui()
        for conv in self._converters.values():
            conv.cleanup()
        try:
            if self._install_worker and self._install_worker.isRunning():
                # 安装线程不打断 winget，只等待其结束（最多 3s）并断开引用
                if not self._install_worker.wait(3000):
                    self._install_worker.finished.connect(self._install_worker.deleteLater)
                self._install_worker = None
        except RuntimeError:
            pass
        try:
            if self._detect_worker and self._detect_worker.isRunning():
                self._detect_worker.requestInterruption()
                if not self._detect_worker.wait(11000):
                    self._detect_worker.finished.connect(self._detect_worker.deleteLater)
                    self._detect_worker = None
        except RuntimeError:
            pass
        for page in self.pages.values():
            page.cleanup()
        event.accept()
