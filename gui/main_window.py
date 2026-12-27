"""主窗口：导航 + 页面栈 + 状态栏。

v2 变化
-------
* 主题切换移到侧边栏底部，状态栏只留「状态文本 + 硬件徽标 + 版本」，不再挤三样东西。
* 状态栏文字改用 QSS 动态属性（level）着色，不再写内联 stylesheet。
* 新增窗口宽度断点：窄窗口自动折叠导航为图标 rail，并把转换页左右分栏改为上下堆叠。
* 新增页面切换快捷键 Ctrl+1~5（转换 ×3、视频剪辑、历史记录）。
"""
import os
import logging
import threading
from pathlib import Path

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QStackedWidget, QMessageBox, QLabel, QApplication,
    QSystemTrayIcon, QMenu, QCheckBox,
)
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon, QKeySequence, QShortcut

from core.converter import MediaConverter
from core.constants import APP_VERSION, APP_RELEASES_URL, VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS
from core import ffmpeg_setup
from core import platform_compat as pc
from core import updater
from core.app_settings import AppSettings
from gui import anim
from gui import design as D
from gui.helpers import escape_rich_text
from gui.labels import GPU_VENDOR_LABELS
from gui.theme import find_app_icon
from gui.widgets.sidebar import Sidebar
from gui.widgets.history_table import HistoryTable
from gui.widgets.background import BackgroundHost
from gui.pages.batch_page import BatchPage
from gui.pages.convert_page import ConvertPage
from gui.pages.edit_page import EditPage
from gui.pages.settings_page import SettingsPage
from gui.dialogs.about_dialog import AboutDialog
from gui.dialogs.update_dialog import UpdateDialog
from gui.workers.detect_worker import DetectWorker
from gui.workers.install_ffmpeg_worker import InstallFFmpegWorker
from gui.workers.update_worker import UpdateCheckWorker, stop_worker

logger = logging.getLogger('MediaConverter')


_PAGE_ORDER = ['video', 'image', 'audio']

#: 页面栈索引：0-2 转换页，3 视频剪辑页，4 历史记录
_EDIT_INDEX = len(_PAGE_ORDER)
_HISTORY_INDEX = _EDIT_INDEX + 1

# GPUStatus.reason → 状态栏用的简体中文短标签
_GPU_REASON_SHORT = {
    'driver_too_old': '驱动过旧',
    'driver_missing': '驱动未安装',
    'runtime_missing': '编码运行库缺失',
    'encoder_missing': 'FFmpeg 缺少该编码器',
    'verify_failed': '实测失败',
}

# 兼容旧引用：厂商展示名已收敛到 gui.labels
_GPU_VENDOR_LABELS = GPU_VENDOR_LABELS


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
    def __init__(self, theme_mgr=None, update_settings=None, app_settings=None):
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
        # ── 界面偏好 / 系统托盘 ──
        self._app_settings = app_settings or AppSettings.load()
        self._tray = None
        self._tray_hint_shown = False      # 托盘气泡提示只弹一次
        self._force_quit = False           # True = 绕过「关闭到托盘」直接退出
        self._tray_show_action = None      # 托盘菜单动作（图标 / 可用性刷新用）
        self._tray_output_action = None
        self._tray_about_action = None
        self._tray_quit_action = None
        # ── 关于 / 更新 ──
        self._update_settings = update_settings or updater.UpdateSettings.load()
        self._build_info = updater.detect_build_info('gui')
        self._update_check_worker = None
        self._about_dialog = None
        self._update_dialog = None
        self._session_skipped_versions = set()
        self._init_ui()
        self._connect_signals()
        self._apply_startup_settings()
        self._install_shortcuts()
        self._setup_tray()
        self._start_gpu_detect()
        self._startup_cleanup_done = False
        # 启动后稍等主界面稳定再静默检查更新（默认开启：每天第一次启动检查一次，
        # 之后 6 小时内不再重复请求）。用带父对象的 QTimer：窗口关闭后定时器随
        # 窗口销毁，不会回调已析构的窗口。
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setSingleShot(True)
        self._update_check_timer.timeout.connect(self._auto_check_updates)
        self._update_check_timer.start(2500)

    # ══════════════════════════════════════════════════════
    #  UI
    # ══════════════════════════════════════════════════════
    def _init_ui(self):
        central = BackgroundHost()
        central.setObjectName("centralWidget")
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(central)
        self._background_host = central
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

        # 视频剪辑页有独立转换器：与转换页并发时互不干扰（各自 ffmpeg 进程）
        self._converters['edit'] = MediaConverter()
        self.edit_page = EditPage(self._converters['edit'])
        self.stack.addWidget(self.edit_page)

        self.history_table = HistoryTable(self._converters['video'].history)
        self.stack.addWidget(self.history_table)

        # 设置页（独立页面，左下角「设置」入口；不属于导航项）
        self.settings_page = SettingsPage(
            self._app_settings, theme_mgr=self._theme_mgr,
            history_manager=self._converters['video'].history)
        self.stack.addWidget(self.settings_page)
        self._settings_index = self.stack.indexOf(self.settings_page)

        # 批量处理二级页：复用视频页的 converter（历史记录同源），把原本的
        # BatchDialog 嵌进页面栈；旧顶栏「批量转换」按钮仍作为快捷入口保留。
        self.batch_page = BatchPage(self._converters['video'])
        self.stack.addWidget(self.batch_page)
        self._batch_index = self.stack.indexOf(self.batch_page)
        # 两者共用视频页 converter（历史 / GPU 状态同源），但 core 的
        # reset_cancellation 会互相作废在途任务；启动前必须互相拒绝并发。
        self.pages['video'].shared_busy_checker = self.batch_page.is_converting
        self.batch_page.shared_busy_checker = self.pages['video'].is_converting

        main_layout.addWidget(self.sidebar, 0)
        main_layout.addWidget(self.stack, 1)

        # ── 状态栏：状态文本 | 硬件徽标 | 版本 ──
        self._status_label = QLabel("就绪")
        self._status_label.setObjectName("statusText")
        # 状态栏会显示含文件名的状态消息：强制纯文本，避免 <...> 被当富文本
        self._status_label.setTextFormat(Qt.TextFormat.PlainText)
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
        self.sidebar.route_changed.connect(self._on_route_changed)
        self.sidebar.theme_toggle_requested.connect(self._toggle_theme)
        self.sidebar.settings_requested.connect(self._open_settings)
        self.sidebar.collapse_toggled.connect(self._on_collapse_toggled)
        self.sidebar.about_requested.connect(self._open_about)
        for mt, page in self.pages.items():
            page.status_message.connect(self._set_status)
            page.conversion_done.connect(self.history_table.refresh)
            page.conversion_done.connect(self._refresh_tray_menu)
        self.edit_page.status_message.connect(self._set_status)
        self.edit_page.conversion_done.connect(self.history_table.refresh)
        self.edit_page.conversion_done.connect(self._refresh_tray_menu)
        self.batch_page.conversion_done.connect(self.history_table.refresh)
        self.batch_page.conversion_done.connect(self._refresh_tray_menu)
        self.history_table.replay_requested.connect(self._on_replay)

        # 设置页只发信号，应用动作由主窗口统一处理
        self.settings_page.status_message.connect(self._set_status)
        self.settings_page.theme_selected.connect(self._apply_theme_name)
        self.settings_page.motion_changed.connect(self._apply_motion_mode)
        self.settings_page.tray_setting_changed.connect(self._set_close_to_tray)
        self.settings_page.hardware_acceleration_changed.connect(
            self._apply_hardware_acceleration)
        self.settings_page.preview_quality_changed.connect(
            self._set_preview_quality)
        self.settings_page.proxy_cache_mode_changed.connect(
            self._set_proxy_cache_mode)
        self.settings_page.default_output_dir_changed.connect(
            self._apply_default_output_dir)
        self.settings_page.history_limit_changed.connect(
            self._apply_history_limit)
        self.settings_page.history_cleared.connect(self.history_table.refresh)
        self.settings_page.background_changed.connect(
            self._apply_background_settings)

    def _install_shortcuts(self):
        def bind(sequence: str, slot):
            # macOS 上 Ctrl 被 Qt 映射为 Command，额外注册 Meta 别名让物理 Control 也生效
            for seq in D.shortcut_sequences(sequence):
                sc = QShortcut(QKeySequence(seq), self)
                sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
                sc.activated.connect(slot)

        for i in range(len(_PAGE_ORDER) + 2):
            bind(f"Ctrl+{i + 1}", lambda idx=i: self.sidebar.set_active(idx))
        bind("F1", self._open_about)
        bind("Ctrl+,", self._open_settings)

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
        self._refresh_theme_ui()

    def _apply_theme_name(self, name: str):
        """设置页选择主题：真正加载并刷新所有页面（不重复 toggle）。"""
        if not self._theme_mgr or name not in self._theme_mgr.THEMES:
            return
        if self._theme_mgr.current != name:
            self._theme_mgr.load_theme(name)
        self._refresh_theme_ui()

    def _refresh_theme_ui(self):
        self.sidebar.refresh_icons()
        for page in self.pages.values():
            page.refresh_theme()
        self.edit_page.refresh_theme()
        self.history_table.refresh_theme()
        self._apply_tray_icons()      # 托盘菜单图标按新主题重新渲染
        settings_page = getattr(self, 'settings_page', None)
        if settings_page is not None and self._theme_mgr is not None:
            settings_page.set_theme(self._theme_mgr.current)
        tokens = getattr(self._theme_mgr, 'tokens', None)
        if isinstance(tokens, dict) and tokens.get('base'):
            self._background_host.set_base_color(tokens['base'])
        self._background_host.update()

    # ══════════════════════════════════════════════════════
    #  设置页 / 全局偏好
    # ══════════════════════════════════════════════════════
    def showEvent(self, event):          # noqa: N802 (Qt 接口)
        """窗口首次显示后异步清理过期临时文件（不阻塞启动）。"""
        super().showEvent(event)
        if not getattr(self, '_startup_cleanup_done', False):
            self._startup_cleanup_done = True
            # 纯文件系统清理放到守护线程：既不阻塞启动，也不依赖 QTimer
            # （主窗口的 QTimer 被自动更新检查占用，测试也以单个替身替换）。
            threading.Thread(
                target=self._run_startup_cleanup,
                name='mc-startup-cleanup', daemon=True).start()

    def _run_startup_cleanup(self):
        """启动后台清理过期临时文件（editor 域 ``cleanup_stale``；失败只写日志）。

        接线点：``MainWindow.showEvent`` 首次显示时启动守护线程异步调用，
        窗口先显示再清理，不阻塞启动；只清理 ``tmp/subs`` / ``tmp/sprites``
        中超过保留期的内容，不碰用户输出目录。
        """
        for module_name, label in (('core.export_plan', 'export_plan'),
                                   ('core.sprites', 'sprites')):
            try:
                module = __import__(module_name, fromlist=['cleanup_stale'])
                cleaner = getattr(module, 'cleanup_stale', None)
            except (ImportError, AttributeError) as exc:
                logger.debug("启动清理 %s 不可用: %s", label, exc)
                continue
            if not callable(cleaner):
                continue
            try:
                cleaner()
            except (OSError, ValueError, RuntimeError, TypeError) as exc:
                logger.warning("启动清理 %s 失败: %s", label, exc)

    def _apply_startup_settings(self):
        """启动时把 history/settings.json 的偏好应用到各页面。"""
        settings = self._app_settings
        self._apply_motion_mode(settings.motion_mode)
        self._apply_hardware_acceleration(settings.hardware_acceleration)
        self._apply_default_output_dir(settings.default_output_dir)
        self._apply_history_limit(settings.history_limit)
        self._set_preview_quality(settings.preview_quality)
        self._set_proxy_cache_mode(settings.proxy_cache_mode)
        self._apply_background_settings()
        self.settings_page.refresh()

    def _apply_background_settings(self):
        """把 AppSettings 的背景配置应用到背景层，并切换玻璃表面 QSS。"""
        settings = self._app_settings
        host = self._background_host
        tokens = getattr(self._theme_mgr, 'tokens', None)
        if isinstance(tokens, dict) and tokens.get('base'):
            host.set_base_color(tokens['base'])
        loaded = host.set_background(
            settings.background_image,
            enabled=settings.background_enabled,
            opacity=settings.background_opacity,
            blur=settings.background_blur,
            dim=settings.background_dim,
            fit=settings.background_fit)
        glass = bool(settings.background_enabled and loaded)
        setter = getattr(self._theme_mgr, 'set_glass_background', None)
        if callable(setter):
            setter(glass)
        host.update()
        if settings.background_enabled and not loaded:
            self._set_status("自定义背景图片无法读取，已使用普通背景")

    def _open_settings(self):
        """打开独立设置页（不是导航项，进入时清空导航高亮）。"""
        self.stack.setCurrentWidget(self.settings_page)
        self.sidebar.clear_active()
        self.settings_page.refresh()
        if self.isVisible():
            anim.page_enter(self.settings_page)

    def _apply_motion_mode(self, mode: str):
        """``system`` 跟随系统；``on`` / ``off`` 强制覆盖。"""
        override = {'system': None, 'on': True, 'off': False}.get(mode, None)
        anim.set_motion_enabled(override)

    def _apply_hardware_acceleration(self, enabled: bool):
        """设置页「硬件加速」总开关 → 所有转换页 / 剪辑页 / 批量入口。"""
        enabled = bool(enabled)
        for page in self.pages.values():
            setter = getattr(page, 'set_hardware_acceleration', None)
            if callable(setter):
                setter(enabled)
        setter = getattr(self.edit_page, 'set_hardware_acceleration', None)
        if callable(setter):
            setter(enabled)
        self.batch_page.set_hardware_acceleration(enabled)

    def _set_preview_quality(self, quality: str):
        setter = getattr(self.edit_page, 'set_preview_quality', None)
        if callable(setter):
            setter(quality)

    def _set_proxy_cache_mode(self, mode: str):
        setter = getattr(self.edit_page, 'set_proxy_cache_mode', None)
        if callable(setter):
            setter(mode)

    def _apply_default_output_dir(self, directory: str):
        for page in self.pages.values():
            setter = getattr(page, 'set_default_output_dir', None)
            if callable(setter):
                setter(directory)
        setter = getattr(self.edit_page, 'set_default_output_dir', None)
        if callable(setter):
            setter(directory)

    def _apply_history_limit(self, limit: int):
        seen = set()
        for converter in self._converters.values():
            history = getattr(converter, 'history', None)
            if history is None or id(history) in seen:
                continue
            seen.add(id(history))
            history.set_max_records(limit)
        self.history_table.refresh()
        settings_page = getattr(self, 'settings_page', None)
        if settings_page is not None:
            settings_page.refresh()

    # ── 响应式 ──
    def _on_collapse_toggled(self, collapsed: bool):
        self._user_collapsed = collapsed

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_responsive()

    def _apply_responsive(self):
        w = self.width()
        if not self._user_collapsed:
            # emit=False：自动折叠不能写进 _user_collapsed，否则窗口再拉宽
            # 导航栏会永久停在 rail（用户只能手动点两次才能恢复）。
            self.sidebar.set_collapsed(w < D.BP_RAIL, emit=False)
        stacked = w < D.BP_STACK
        for page in self.pages.values():
            page.set_stacked(stacked)
        # 剪辑页按「扣掉侧栏与页面边距后的可用宽度」决定是否堆叠：只看窗口
        # 宽度会在侧栏折叠成 rail 时过早堆叠，反而把预览高度挤没。
        sidebar_width = (D.SIDEBAR_RAIL if self.sidebar.collapsed
                         else D.SIDEBAR_WIDE)
        edit_available = w - sidebar_width - 2 * D.PAGE_MARGIN
        self.edit_page.set_stacked(edit_available < D.EDIT_HORIZONTAL_MIN_W)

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
        self.edit_page.set_gpu_available(bool(gpu_type), gpu_name, gpu_type)
        self.batch_page.set_gpu_available(bool(gpu_type), gpu_name, gpu_type)
        settings_page = getattr(self, 'settings_page', None)
        if settings_page is not None:
            settings_page.set_gpu_available(
                bool(gpu_type), gpu_name, gpu_type)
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
        self.edit_page.set_gpu_status(status)
        settings_page = getattr(self, 'settings_page', None)
        if settings_page is not None:
            settings_page.set_gpu_status(status)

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

    def _cancel_install_worker(self):
        """退出 / 关闭时取消 FFmpeg 自动安装（终止 winget 子进程，不静默留后台）。"""
        worker = self._install_worker
        if worker is None:
            return
        cancel = getattr(worker, 'cancel', None)
        if callable(cancel):
            try:
                cancel()
            except RuntimeError:
                pass

    def _on_install_log(self, line: str):
        """安装器输出 → 状态栏 + 当前页面日志面板（不写死包管理器名）"""
        self._set_status(f"安装 FFmpeg: {line[:60]}")
        index = self.stack.currentIndex()
        if 0 <= index < len(_PAGE_ORDER):
            page = self.pages[_PAGE_ORDER[index]]
            page.progress_panel.append_log('info', f'[FFmpeg 安装] {line}')

    def _on_install_done(self, success: bool):
        """安装结束：成功则重新初始化所有转换器"""
        worker = self._install_worker
        self._install_worker = None
        if not success:
            # 严格判断 bool：测试替身 / MagicMock 的任意属性都是 truthy
            if getattr(worker, 'was_cancelled', False) is True:
                self._set_status("已取消 FFmpeg 自动安装")
                return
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
    #  系统托盘（关闭到托盘，默认开启；最小化行为保持不变）
    # ══════════════════════════════════════════════════════
    @staticmethod
    def _tray_available() -> bool:
        """当前桌面是否提供系统托盘（GNOME 需要 AppIndicator 扩展才有）。"""
        try:
            return bool(QSystemTrayIcon.isSystemTrayAvailable())
        except (RuntimeError, AttributeError):
            return False

    def _setup_tray(self):
        """按设置创建托盘图标；「关闭到托盘」关闭或当前桌面没有托盘时不创建。"""
        if not getattr(self._app_settings, 'close_to_tray', False):
            return
        if getattr(self, '_tray', None) is not None or not self._tray_available():
            return
        icon_path = find_app_icon(Path(__file__).parent.parent)
        icon = QIcon(str(icon_path)) if icon_path is not None else self.windowIcon()
        if icon.isNull():
            logger.debug("没有可用图标，跳过系统托盘")
            return
        try:
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip(f"MediaConverter v{APP_VERSION}")
            menu = QMenu(self)
            # 圆角 8（OverlayCornerRadius）必须让弹出层半透明，否则方形窗口
            # 会把 QSS 的 border-radius 裁掉；菜单底板颜色由 QSS 的 QMenu 规则给。
            menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self._tray_show_action = menu.addAction("显示主窗口")
            self._tray_show_action.triggered.connect(self._restore_from_tray)
            self._tray_output_action = menu.addAction("打开输出目录")
            self._tray_output_action.triggered.connect(self._open_tray_output_dir)
            self._tray_about_action = menu.addAction("关于")
            self._tray_about_action.triggered.connect(self._open_about)
            menu.addSeparator()
            self._tray_quit_action = menu.addAction("退出")
            self._tray_quit_action.triggered.connect(self._quit_from_tray)
            menu.aboutToShow.connect(self._refresh_tray_menu)
            self._apply_tray_icons()
            self._refresh_tray_menu()
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            tray.show()
        except (RuntimeError, AttributeError) as exc:
            logger.debug(f"创建系统托盘失败: {exc}")
            return
        self._tray = tray
        logger.info("系统托盘已启用：关闭窗口时缩小到托盘")

    def _teardown_tray(self):
        """移除托盘图标（真正退出程序 / 用户在「关于」里关掉开关时）。"""
        tray = getattr(self, '_tray', None)
        self._tray = None
        self._tray_show_action = None
        self._tray_output_action = None
        self._tray_about_action = None
        self._tray_quit_action = None
        if tray is None:
            return
        try:
            tray.hide()
            tray.setContextMenu(None)
            tray.deleteLater()
        except RuntimeError:
            pass

    def _set_close_to_tray(self, enabled: bool):
        """设置页切换「关闭到托盘」后立即生效（不需要重启程序）。"""
        self._app_settings.close_to_tray = bool(enabled)
        if enabled:
            self._setup_tray()
            if self._tray is None:
                self._set_status("当前桌面没有系统托盘，关闭窗口即退出程序")
            else:
                self._set_status("关闭到托盘：已开启")
            return
        self._teardown_tray()
        if not self.isVisible():
            self.showNormal()       # 之前收在托盘里：关掉开关就把窗口还回来
        self._set_status("关闭到托盘：已关闭")

    def _ask_close_action(self):
        """首次关闭窗口时询问：缩小到托盘还是直接关闭程序。

        Returns:
            Tuple[str, bool]: ``('tray' | 'quit' | 'cancel', 是否记住选择)``
        """
        box = QMessageBox(self)
        box.setWindowTitle("关闭 MediaConverter")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("要缩小到系统托盘，还是直接关闭程序？")
        box.setInformativeText(
            "缩小到托盘：程序继续在后台运行（正在进行的转换不会中断），"
            "双击托盘图标可恢复窗口。\n"
            "直接关闭：退出程序。")
        tray_button = box.addButton("缩小到托盘", QMessageBox.ButtonRole.AcceptRole)
        quit_button = box.addButton("直接关闭", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        remember = QCheckBox("记住我的选择（以后不再询问）")
        remember.setChecked(True)
        box.setCheckBox(remember)
        box.setDefaultButton(tray_button)
        box.exec()
        clicked = box.clickedButton()
        remember_checked = bool(remember.isChecked())
        try:
            box.deleteLater()
        except RuntimeError:
            pass
        if clicked is None or clicked is cancel_button:
            return 'cancel', False
        action = 'quit' if clicked is quit_button else 'tray'
        return action, remember_checked

    def _resolve_close_action(self) -> str:
        """决定这次关闭窗口的行为：``'tray'`` / ``'quit'`` / ``'cancel'``。"""
        if getattr(self, '_force_quit', False):
            return 'quit'
        if getattr(self, '_tray', None) is None:
            return 'quit'
        if not getattr(self._app_settings, 'close_to_tray', False):
            return 'quit'
        if not getattr(self._app_settings, 'close_tray_asked', False):
            action, remember = self._ask_close_action()
            if action == 'cancel':
                return 'cancel'
            if remember:
                # 记住选择：'tray' 之后关闭直接收进托盘，'quit' 则之后关闭直接退出
                self._app_settings.set_close_to_tray(action == 'tray')
            return action
        return 'tray'

    def _hide_to_tray(self) -> bool:
        """把窗口收进托盘并（首次）弹一次气泡提示；返回是否成功。"""
        if getattr(self, '_tray', None) is None:
            return False
        try:
            self.hide()
        except RuntimeError:
            return False
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            try:
                self._tray.showMessage(
                    "MediaConverter",
                    "已缩小到系统托盘，程序继续在后台运行；双击托盘图标可恢复窗口",
                    QSystemTrayIcon.MessageIcon.Information, 3000)
            except (RuntimeError, AttributeError):
                pass
        return True

    def _restore_from_tray(self):
        """从托盘恢复窗口（双击托盘图标 / 右键菜单「显示主窗口」）。"""
        try:
            self.showNormal()
            self.raise_()
            self.activateWindow()
        except RuntimeError:
            pass

    def _on_tray_activated(self, reason):
        reasons = QSystemTrayIcon.ActivationReason
        if reason in (reasons.Trigger, reasons.DoubleClick):
            self._restore_from_tray()

    # ── 托盘菜单：动作 / 图标 / 可用性 ──
    def _tray_icon(self, name: str) -> QIcon:
        """按当前主题取 Fluent 线性图标；主题管理器或图标缺失时返回空图标。"""
        manager = self._theme_mgr
        path = ''
        try:
            if manager is not None:
                path = manager.icon_path(name, 'fg')
        except (AttributeError, RuntimeError):
            return QIcon()
        if not isinstance(path, str) or not path or not os.path.isfile(path):
            return QIcon()
        return QIcon(path)

    def _apply_tray_icons(self):
        """给托盘菜单动作套上图标（主题切换后需重新调用）。"""
        for action, name in (
                (self._tray_show_action, 'window'),
                (self._tray_output_action, 'folder'),
                (self._tray_about_action, 'info'),
                (self._tray_quit_action, 'power')):
            if action is None:
                continue
            try:
                action.setIcon(self._tray_icon(name))
            except RuntimeError:
                pass

    def _tray_output_dir(self) -> str:
        """「打开输出目录」的目标：优先当前页，其次任一页最近一次输出。"""
        current = self.stack.currentWidget()
        candidates = [current] if current is not None else []
        candidates.extend(page for page in self.pages.values() if page is not current)
        candidates.append(self.edit_page)
        for page in candidates:
            getter = getattr(page, 'last_output_dir', None)
            if not callable(getter):
                continue
            try:
                folder = getter()
            except RuntimeError:
                continue
            if isinstance(folder, str) and folder and os.path.isdir(folder):
                return folder
        return ''

    def _refresh_tray_menu(self):
        """菜单弹出前刷新可用性：还没有输出目录时「打开输出目录」置灰。"""
        action = self._tray_output_action
        if action is None:
            return
        try:
            action.setEnabled(bool(self._tray_output_dir()))
        except RuntimeError:
            pass

    def _open_tray_output_dir(self):
        folder = self._tray_output_dir()
        if not folder:
            self._set_status("还没有输出目录")
            return
        if not pc.open_path(folder):
            self._set_status("无法打开输出目录")

    def _any_conversion_running(self) -> bool:
        """是否有页面正在转换（托盘「退出」前要确认，避免打断任务）。"""
        pages = list(self.pages.values()) + [self.edit_page, self.batch_page]
        for page in pages:
            checker = getattr(page, 'is_converting', None)
            if not callable(checker):
                continue
            try:
                if checker():
                    return True
            except RuntimeError:
                continue
        return False

    def _edit_has_unsaved_sequence(self) -> bool:
        """剪辑页是否有未导出的序列改动。"""
        checker = getattr(self.edit_page, 'has_unsaved_sequence', None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except (RuntimeError, TypeError):
            return False

    def _confirm_quit_with_pending_work(self) -> bool:
        """退出前确认：转换 / 导出进行中，或剪辑页有未导出的序列。"""
        reasons = []
        if self._any_conversion_running():
            reasons.append("还有转换 / 导出任务正在进行，退出会中断它们。")
        if self._edit_has_unsaved_sequence():
            reasons.append("剪辑页还有未导出的序列，退出后会丢失。")
        if not reasons:
            return True
        answer = QMessageBox.question(
            self, "确认退出",
            '\n'.join(reasons) + "\n确定要退出程序吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_quit_while_converting(self) -> bool:
        """转换进行中点「退出」时确认一次；返回 True 表示可以退出。"""
        answer = QMessageBox.question(
            self, "正在转换",
            "还有转换任务正在进行，退出会中断它。\n确定要退出程序吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _quit_from_tray(self):
        """托盘菜单「退出」：绕过「关闭到托盘」，走正常清理后退出程序。"""
        if not self._confirm_quit_with_pending_work():
            self._restore_from_tray()      # 取消退出：把窗口还给用户，别留在托盘里
            return
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # ══════════════════════════════════════════════════════
    #  关于 / 更新
    # ══════════════════════════════════════════════════════
    @staticmethod
    def _reopen_dialog(dialog) -> bool:
        """尝试把缓存里的对话框重新带到前台，返回是否已处理。

        只有**仍然可见**的对话框才能用 ``raise_()`` / ``activateWindow()``
        复用；已隐藏（关闭流程留下的僵尸实例）或已销毁（C++ 对象被删）时
        返回 False，由调用方丢弃缓存并重建——否则会出现「窗口打开一次、
        关掉后再也打不开」：``raise_()`` 对不可见窗口是空操作。
        """
        try:
            if not dialog.isVisible():
                return False
            if dialog.isMinimized():
                dialog.showNormal()
            dialog.raise_()
            dialog.activateWindow()
            return True
        except RuntimeError:
            return False

    @staticmethod
    def _discard_dialog(dialog) -> None:
        """丢弃一个不打算复用的对话框：先停后台线程，再 deleteLater。"""
        try:
            cleanup = getattr(dialog, 'cleanup', None)
            if callable(cleanup):
                cleanup()
        except (RuntimeError, AttributeError):
            pass
        try:
            dialog.deleteLater()
        except RuntimeError:
            pass

    def _open_about(self):
        dialog = self._about_dialog
        if dialog is not None:
            if self._reopen_dialog(dialog):
                return
            self._discard_dialog(dialog)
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
            # 失败也记一次「尝试」：6 小时节流据此生效，不会每次启动都重试；
            # last_check 只在成功时写，「关于」里的上次检查时间不被污染。
            self._update_settings.mark_attempted()
            if getattr(result, 'rate_limited', False):
                # GitHub API 限流：暂停一段时间的自动检查，避免每次启动都撞限流
                self._update_settings.defer_auto_check(updater.RATE_LIMIT_BACKOFF)
                logger.info(
                    f"自动检查更新被 GitHub 限流，已暂停自动检查 "
                    f"{updater.RATE_LIMIT_BACKOFF // 60} 分钟")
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
            if self._reopen_dialog(dialog):
                return
            self._discard_dialog(dialog)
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
        # 应用更新会重启程序：先确认没有会丢失的任务 / 未导出序列
        if not self._confirm_quit_with_pending_work():
            if self._update_dialog is not None:
                try:
                    self._update_dialog.reset_after_apply_failure(
                        "已取消更新：还有任务正在运行或有未导出的剪辑序列")
                except RuntimeError:
                    pass
            self._set_status("已取消更新（有任务正在运行）")
            return
        try:
            # 不在 UI 线程重复整包哈希（80-110 MB，会冻结界面）：expected 仍强制
            # 非空且格式合法，更新器脚本在解压 / 启动安装包前用 Get-FileHash 复核。
            settings = getattr(self, '_update_settings', None)
            expected = getattr(settings, 'downloaded_sha256', '')
            updater.apply_update(package_path, self._build_info, os.getpid(),
                                 expected_sha256=expected, verify_hash=False)
        except updater.UpdateError as exc:
            logger.warning(f"启动更新失败: {exc}")
            if self._update_dialog is not None:
                try:
                    self._update_dialog.reset_after_apply_failure(str(exc))
                except RuntimeError:
                    pass
            # 更新器异常文本可能含路径 / 服务端返回内容：按纯文本提示
            QMessageBox.warning(self, "更新失败", escape_rich_text(str(exc)))
            return
        self._set_status("正在更新，程序即将重启…")
        QTimer.singleShot(400, self._quit_for_update)

    def _quit_for_update(self):
        self._force_quit = True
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
            # WinUI 页面刷新过渡（上滑 24epx + 淡入），见 gui/anim.py
            anim.page_enter(page)
        if idx < len(_PAGE_ORDER):
            names = ['视频转换', '图片转换', '音频转换']
            self._set_status(f"当前：{names[idx]}")
        elif idx == _EDIT_INDEX:
            self._set_status("当前：视频剪辑")
        elif idx == _HISTORY_INDEX:
            self.history_table.refresh()
            self._set_status("历史记录")
        elif idx == self._batch_index:
            self._set_status("当前：批量处理")
        else:
            self._set_status("就绪")

    def _on_route_changed(self, route: str):
        """任务二级路由：同一视频页在「格式转换 / 压缩体积」之间切换。"""
        if route in ('video.convert', 'video.compress'):
            page = self.pages['video']
            setter = getattr(page, 'set_task_mode', None)
            if callable(setter):
                setter('compress' if route == 'video.compress' else 'convert')
            if route == 'video.compress':
                self._set_status("当前：压缩体积")
            else:
                self._set_status("当前：视频转换")

    def _on_replay(self, record: dict):
        filepath = record.get('file', '')
        if not filepath or not os.path.isfile(filepath):
            QMessageBox.warning(
                self, "提示",
                escape_rich_text(f"原文件已不存在:\n{filepath}"))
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
        """关闭窗口：默认收进托盘（首次询问），否则真正退出并清理。

        「关闭到托盘」只拦截用户点 × / Alt+F4 的关闭；托盘菜单「退出」、自动
        更新重启等路径会先置 ``_force_quit``，保证程序真的能退出。
        """
        action = self._resolve_close_action()
        if action == 'cancel':
            event.ignore()
            return
        if action == 'tray' and self._hide_to_tray():
            event.ignore()
            return
        # 真正退出（无托盘 / 用户选「直接关闭」/ 记住直接关闭）：有任务或
        # 未导出剪辑序列时先确认，不能无提示打断转换（P1 GUI #6）。
        # 托盘「退出」与更新重启已各自确认（_force_quit=True）。
        if action == 'quit' and not self._force_quit:
            if not self._confirm_quit_with_pending_work():
                event.ignore()
                return
        self._teardown_tray()
        self._cleanup_update_ui()
        self._cancel_install_worker()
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
        self.edit_page.cleanup()
        self.batch_page.cleanup()
        self.settings_page.cleanup()
        self._wait_pending_workers()
        event.accept()

    def _wait_pending_workers(self, budget_ms: int = 2000):
        """关闭时对各页仍挂起的 worker（超时未退出的）做有界等待（P2 GUI #9）。"""
        pages = list(self.pages.values()) + [self.edit_page, self.batch_page]
        for page in pages:
            waiter = getattr(page, 'wait_pending_workers', None)
            if not callable(waiter):
                continue
            try:
                remaining = waiter(budget_ms)
            except (RuntimeError, TypeError):
                continue
            if remaining:
                logger.warning("关闭时仍有 %s 个后台 worker 未退出", remaining)
