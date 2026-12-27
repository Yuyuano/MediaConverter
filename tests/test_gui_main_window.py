"""主窗口行为测试（offscreen）。

覆盖 ``gui/main_window.py`` 的初始化装配、侧栏折叠 / 响应式断点、GPU 徽章与
日志建议、更新检查与更新对话框流程、FFmpeg 缺失提示 / 自动安装流程、快捷键、
页面切换、历史回放与关闭清理。

外部依赖全部替身化：
* ``MediaConverter`` 换成记录调用的桩（不探测 FFmpeg、不读写真实历史）；
* ``DetectWorker`` / ``InstallFFmpegWorker`` / ``UpdateCheckWorker`` 换成 MagicMock，
  绝不启动真实 QThread；
* ``QTimer`` 换成 MagicMock（不触发真实启动检查更新）；
* ``QMessageBox`` / ``QFileDialog`` 与更新器安装动作全部 mock；
* 更新设置写到 ``tempfile.TemporaryDirectory()``。

必须在 ``QT_QPA_PLATFORM=offscreen`` 下运行，且全类共用一个 ``QApplication``。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QImage, QKeySequence, QResizeEvent, QShortcut  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox  # noqa: E402

from core import updater  # noqa: E402
from core.app_settings import AppSettings  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from gui import design as D  # noqa: E402
from gui.main_window import MainWindow, _as_text, _fmt_to_media_type  # noqa: E402
from gui.widgets.history_table import HistoryTable  # noqa: E402
from gui.widgets.sidebar import Sidebar  # noqa: E402
from platform_fixtures import posix_platform, windows_platform  # noqa: E402

# 比当前版本新，避免与 APP_VERSION 耦合
NEXT_VERSION = '9.9.9'


def _real(path) -> str:
    """归一化路径比较（Windows runner 的 %TEMP% 可能是 8.3 短路径）。"""
    return os.path.normcase(os.path.realpath(str(path)))


def _asset(name='MediaConverter-v9.9.9-full.zip'):
    return updater.ReleaseAsset(name=name, url=f'https://example.com/{name}', size=1024)


def _result(version=NEXT_VERSION, current=APP_VERSION, ok=True, error=''):
    """构造一次更新检查结果（默认「有更新」）。"""
    latest = updater.ReleaseInfo(
        version=version,
        tag=f'v{version}',
        title=f'MediaConverter v{version}',
        notes='## 更新内容\n- 修复若干问题',
        page_url=f'https://example.com/releases/tag/v{version}',
        published_at='2026-12-06T10:00:00Z',
        assets=(_asset(),),
    )
    return updater.UpdateCheckResult(ok, current, latest=latest, error=error)


def _gpu_status(**overrides):
    """构造一个 GPUStatus 形状的替身（只含 main_window 读取的字段）。"""
    data = dict(usable=False, hardware_type='', hardware_name='',
                reason='', required_version='', advice='', encoder='',
                message='')
    data.update(overrides)
    return SimpleNamespace(**data)


class _StubConverter:
    """MediaConverter 替身：不探测 FFmpeg、不启动进程、不读真实历史。"""

    def __init__(self, ffmpeg_path='/usr/bin/ffmpeg'):
        self.ffmpeg_path = ffmpeg_path
        self.history = MagicMock(name='HistoryManager')
        self.history.get_recent.return_value = []
        self.gpu_type = ''
        self.gpu_name = ''
        self.init = MagicMock(return_value=True)
        self.cleanup = MagicMock()
        self.reset_cancellation = MagicMock()
        self.get_default_opts = MagicMock(return_value=None)
        self.build_command = MagicMock(return_value=None)
        self.get_info = MagicMock(return_value={})


class _GuiTestBase(unittest.TestCase):
    """共用 QApplication + 临时目录 + 替身注入的基类。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.settings = updater.UpdateSettings.load(self.dir / 'update.json')
        self.app_settings = AppSettings.load(self.dir / 'settings.json')
        self.build_info = updater.BuildInfo(
            ui='gui', variant='source', frozen=False, installed=False,
            program_dir=self.dir / 'MediaConverter', exe_path=None)
        self.ffmpeg_path = '/usr/bin/ffmpeg'
        self._patches = []
        self._windows = []
        self._converters = []
        self.detect_worker = MagicMock(name='DetectWorker')
        self.detect_worker.isRunning.return_value = False
        self.qTimer = MagicMock(name='QTimer')
        self._patch('gui.main_window.MediaConverter', side_effect=self._make_converter)
        self._patch('gui.main_window.DetectWorker', return_value=self.detect_worker)
        self._patch_new('gui.main_window.QTimer', self.qTimer)
        self._patch_object(updater, 'detect_build_info', return_value=self.build_info)
        # 托盘默认不可用：除 TestTray 外，所有用例都跑「没有托盘」这条路径
        self.tray_cls = self._patch('gui.main_window.QSystemTrayIcon')
        self.tray_cls.isSystemTrayAvailable.return_value = False
        self.tray_cls.MessageIcon.Information = 'info'
        self.tray_cls.ActivationReason.Trigger = 'trigger'
        self.tray_cls.ActivationReason.DoubleClick = 'double'

    # ── 替身 / 生命周期 ──
    def _make_converter(self):
        conv = _StubConverter(ffmpeg_path=self.ffmpeg_path)
        self._converters.append(conv)
        return conv

    def _patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self._patches.append(patcher)
        return patcher.start()

    def _patch_new(self, target, new):
        """用给定对象整体替换目标（不经过 MagicMock 自动创建）。"""
        patcher = patch(target, new)
        self._patches.append(patcher)
        return patcher.start()

    def _patch_object(self, target, attribute, **kwargs):
        patcher = patch.object(target, attribute, **kwargs)
        self._patches.append(patcher)
        return patcher.start()

    def tearDown(self):
        # 先关窗（closeEvent 里的清理依赖仍生效的 patch），再撤 patch
        for window in reversed(self._windows):
            try:
                window.close()
            except RuntimeError:
                pass
        self._windows = []
        for patcher in reversed(self._patches):
            patcher.stop()
        self._patches = []

    def _window(self, theme_mgr=None):
        window = MainWindow(theme_mgr=theme_mgr, update_settings=self.settings,
                            app_settings=self.app_settings)
        self._windows.append(window)
        return window

    def _converter(self, media_type='video'):
        """取窗口里对应媒体类型的替身转换器。"""
        return self._windows[-1]._converters[media_type]

    def _resize(self, window, width, height=700):
        """改宽并显式投递 resize 事件（隐藏窗口的 resize 事件不会自动到达）。"""
        window.resize(width, height)
        self.app.sendEvent(window, QResizeEvent(window.size(), window.size()))

    def _shortcut(self, window, sequence):
        """按「D.shortcut_sequences 的第一个序列」找到窗口上的 QShortcut。"""
        expected = QKeySequence(D.shortcut_sequences(sequence)[0]).toString()
        for shortcut in window.findChildren(QShortcut):
            if shortcut.key().toString() == expected:
                return shortcut
        self.fail(f'未找到快捷键 {sequence}（解析为 {expected}）')


class _ModuleHelpersTest(unittest.TestCase):
    """模块级纯函数：格式 → 媒体类型、字符串兜底。"""

    def test_fmt_to_media_type(self):
        for fmt, expected in (('mp4', 'video'), ('gif', 'video'),
                              ('jpg', 'image'), ('png', 'image'),
                              ('mp3', 'audio'), ('flac', 'audio')):
            with self.subTest(fmt=fmt):
                self.assertEqual(_fmt_to_media_type(fmt), expected)

    def test_fmt_to_media_type_unknown_falls_back_to_video(self):
        self.assertEqual(_fmt_to_media_type('???'), 'video')
        self.assertEqual(_fmt_to_media_type(''), 'video')

    def test_as_text_only_accepts_str(self):
        self.assertEqual(_as_text('ok'), 'ok')
        self.assertEqual(_as_text(None), '')
        self.assertEqual(_as_text(123), '')
        self.assertEqual(_as_text(MagicMock()), '')


class TestMainWindowAssembly(_GuiTestBase):
    """初始化与页面装配。"""

    def test_title_status_and_pages(self):
        window = self._window()
        self.assertIn(APP_VERSION, window.windowTitle())
        self.assertIn('媒体格式转换工具', window.windowTitle())
        self.assertEqual(window._status_label.text(), '就绪')
        self.assertEqual(window._gpu_badge.text(), '硬件检测中…')
        self.assertEqual(window._ver_label.text(), f'v{APP_VERSION}')
        self.assertEqual(list(window.pages), ['video', 'image', 'audio'])
        self.assertIsInstance(window.sidebar, Sidebar)
        self.assertEqual(window.stack.count(), 7)
        self.assertEqual(window.stack.currentIndex(), 0)
        self.assertIs(window.stack.widget(0), window.pages['video'])
        self.assertIs(window.stack.widget(3), window.edit_page)
        self.assertIs(window.stack.widget(4), window.history_table)
        self.assertIs(window.stack.widget(5), window.settings_page)
        self.assertIs(window.stack.widget(6), window.batch_page)
        self.assertIsInstance(window.history_table, HistoryTable)

    def test_each_page_owns_its_converter(self):
        window = self._window()
        self.assertEqual(len(window._converters), 4)
        for media_type in ('video', 'image', 'audio'):
            self.assertIs(window.pages[media_type]._converter,
                          window._converters[media_type])
            self.assertEqual(window.pages[media_type]._media_type, media_type)
        self.assertIs(window.edit_page._converter, window._converters['edit'])
        # 每页独立实例（MainWindow 不共用同一个 converter）
        self.assertEqual(len({id(conv) for conv in window._converters.values()}), 4)

    def test_gpu_detect_worker_started_once(self):
        window = self._window()
        self.detect_worker.start.assert_called_once()
        self.detect_worker.detected.connect.assert_called_once()
        self.detect_worker.gpu_status.connect.assert_called_once()
        self.detect_worker.finished.connect.assert_called_once()
        self.assertIs(window._detect_worker, self.detect_worker)

    def test_startup_update_timer_scheduled(self):
        window = self._window()
        timer = window._update_check_timer
        timer.setSingleShot.assert_called_once_with(True)
        timer.timeout.connect.assert_called_once()
        timer.start.assert_called_once_with(2500)

    def test_page_status_signal_updates_status_bar(self):
        window = self._window()
        page = window.pages['video']
        cases = (('转换完成', 'success'), ('转换失败', 'error'),
                 ('发生错误', 'error'), ('已取消', 'warning'),
                 ('未启用硬件加速', 'warning'), ('未找到 FFmpeg', 'warning'),
                 ('正在转换', ''))
        for message, level in cases:
            with self.subTest(message=message):
                page.status_message.emit(message)
                self.assertEqual(window._status_label.text(), message)
                self.assertEqual(window._status_label.property('level'), level)

    def test_conversion_done_refreshes_history(self):
        window = self._window()
        calls_before = window._converters['video'].history.get_recent.call_count
        window.pages['image'].conversion_done.emit()
        self.assertEqual(
            window._converters['video'].history.get_recent.call_count,
            calls_before + 1)

    def test_history_selected_reveals_history_page(self):
        window = self._window()
        window.sidebar._on_click(3)
        self.assertEqual(window.stack.currentIndex(), 3)

    def test_settings_entry_opens_independent_page(self):
        window = self._window()
        window.sidebar.btn_settings.click()
        self.assertIs(window.stack.currentWidget(), window.settings_page)
        self.assertEqual(window.sidebar._current, -1)
        # 从设置页点任意导航项能回到普通页面
        window.sidebar._on_click(0)
        self.assertEqual(window.stack.currentIndex(), 0)
        self.assertEqual(window.sidebar._current, 0)

    def test_settings_page_applies_to_edit_and_convert_pages(self):
        window = self._window()
        settings_page = window.settings_page
        # 预览画质 → 编辑页
        index = settings_page.combo_quality.findData('smooth')
        settings_page.combo_quality.setCurrentIndex(index)
        self.assertEqual(window.edit_page._preview_quality, 'smooth')
        # 默认输出目录 → 转换页 / 剪辑页（仍只是默认值）
        output_dir = str(self.dir / 'outputs')
        settings_page.input_output_dir.setText(output_dir)
        settings_page.input_output_dir.editingFinished.emit()
        for page in window.pages.values():
            self.assertEqual(page.combo_output.currentText(), output_dir)
        self.assertEqual(window.edit_page.combo_output.currentText(), output_dir)
        # 历史上限 → 历史管理器
        settings_page.spin_history_limit.setValue(10)
        window._converters['video'].history.set_max_records.assert_called_with(10)

    def test_settings_hardware_switch_applies_globally(self):
        window = self._window()
        for page in window.pages.values():
            page.set_gpu_available(True, 'RTX 4090', 'nvidia')
        window.edit_page.set_gpu_available(True, 'RTX 4090', 'nvidia')
        settings_page = window.settings_page
        settings_page.chk_hardware.setChecked(False)
        for page in window.pages.values():
            self.assertFalse(page.param_panel.check_gpu.isChecked())
            self.assertFalse(page.param_panel.get_options().use_gpu)
        self.assertFalse(window.edit_page.check_gpu.isChecked())
        settings_page.chk_hardware.setChecked(True)
        for page in window.pages.values():
            self.assertTrue(page.param_panel.check_gpu.isChecked())
        self.assertTrue(window.edit_page.check_gpu.isChecked())

    def test_window_is_not_shown_during_construction(self):
        window = self._window()
        self.assertFalse(window.isVisible())


class TestResponsiveAndSidebar(_GuiTestBase):
    """侧栏折叠 / 响应式断点 / 主题切换。"""

    def test_wide_window_expands_sidebar_and_pages(self):
        window = self._window()
        self._resize(window, D.DEFAULT_WIDTH)
        self.assertFalse(window.sidebar.collapsed)
        for page in window.pages.values():
            self.assertFalse(page._stacked)

    def test_narrow_window_collapses_sidebar_and_stacks_pages(self):
        window = self._window()
        # 窗口最小宽度已提到 D.MIN_WIDTH（≥ 各页面堆叠态真实下限），
        # 因此「窄窗口」取最小宽度本身，而不是 BP_STACK-20（会被最小尺寸挡住）。
        self._resize(window, D.MIN_WIDTH)
        self.assertLess(window.width(), D.BP_RAIL)
        self.assertTrue(window.sidebar.collapsed)
        for page in window.pages.values():
            self.assertTrue(page._stacked)
            self.assertEqual(page.splitter.orientation().name, 'Vertical')
        self.assertEqual(window.sidebar._title.isHidden(), True)

    def test_edit_page_usable_at_minimum_window_size(self):
        """最小窗口下剪辑页仍保持可用：预览 / 参数 / 时间轴都不能被压没。"""
        from gui import anim
        anim.set_motion_enabled(False)
        self.addCleanup(anim.set_motion_enabled, None)
        window = self._window()
        window.stack.setCurrentWidget(window.edit_page)
        self._resize(window, D.MIN_WIDTH, D.MIN_HEIGHT)
        self.app.processEvents()
        edit = window.edit_page
        # 侧栏已折叠为 rail，可用宽度足够，剪辑页无需上下堆叠
        self.assertFalse(edit._stacked)
        self.assertEqual(edit.bottom_splitter.orientation().name, 'Horizontal')
        self.assertGreaterEqual(edit.preview_stack.height(), 120)
        self.assertGreaterEqual(edit.params_scroll.height(), 120)
        self.assertGreaterEqual(edit.timeline.height(), 100)

    def test_user_collapse_is_not_reverted_by_resize(self):
        window = self._window()
        self._resize(window, D.DEFAULT_WIDTH)
        window.sidebar.btn_collapse.click()          # 用户手动折叠
        self.assertTrue(window.sidebar.collapsed)
        self.assertTrue(window._user_collapsed)
        self._resize(window, D.DEFAULT_WIDTH)        # 再变宽也不自动展开
        self.assertTrue(window.sidebar.collapsed)

    def test_auto_collapse_does_not_lock_sidebar(self):
        """窗口变窄自动折叠后，再变宽必须能自动展开（不能写进 _user_collapsed）。"""
        window = self._window()
        self._resize(window, D.MIN_WIDTH)
        self.assertTrue(window.sidebar.collapsed)
        self.assertFalse(window._user_collapsed)
        self._resize(window, D.DEFAULT_WIDTH)
        self.assertFalse(window.sidebar.collapsed)

    def test_manual_expand_signal_updates_flag(self):
        window = self._window()
        window.sidebar.collapse_toggled.emit(True)
        self.assertTrue(window._user_collapsed)
        window.sidebar.collapse_toggled.emit(False)
        self.assertFalse(window._user_collapsed)

    def test_theme_toggle_refreshes_all_views(self):
        theme_mgr = MagicMock(name='ThemeManager')
        window = self._window(theme_mgr=theme_mgr)
        window.sidebar.refresh_icons = MagicMock()
        window.history_table.refresh_theme = MagicMock()
        for page in window.pages.values():
            page.refresh_theme = MagicMock()
        window._toggle_theme()
        theme_mgr.toggle.assert_called_once()
        window.sidebar.refresh_icons.assert_called_once()
        window.history_table.refresh_theme.assert_called_once()
        for page in window.pages.values():
            page.refresh_theme.assert_called_once()

    def test_theme_toggle_without_manager_is_noop(self):
        window = self._window()
        window.pages['video'].refresh_theme = MagicMock()
        window._toggle_theme()
        window.pages['video'].refresh_theme.assert_not_called()

    def test_status_and_badge_levels_map_to_object_names(self):
        window = self._window()
        for text, obj_name in (('x', 'badgeSuccess'), ('x', 'badgeWarning'),
                               ('x', 'badgeError'), ('x', 'badge')):
            with self.subTest(obj_name=obj_name):
                level = obj_name.replace('badge', '').lower()
                window._set_gpu_badge(text, level)
                self.assertEqual(window._gpu_badge.objectName(), obj_name)


class TestTaskNavigation(_GuiTestBase):
    """一级模块可展开，二级任务页（转换 / 压缩 / 批量）路由和状态。"""

    def test_sidebar_starts_with_video_group_and_convert_task(self):
        window = self._window()
        sidebar = window.sidebar
        self.assertEqual(sidebar.active_route, 'video.convert')
        self.assertEqual(sidebar.expanded_group, 'video')
        self.assertEqual(sidebar._current, 0)
        self.assertFalse(sidebar._child_containers['video'].isHidden())
        self.assertTrue(sidebar._child_containers['image'].isHidden())

    def test_group_click_expands_and_enters_remembered_task(self):
        window = self._window()
        sidebar = window.sidebar
        sidebar._group_buttons['image'].click()
        self.assertEqual(sidebar.expanded_group, 'image')
        self.assertEqual(sidebar.active_route, 'image.convert')
        self.assertEqual(window.stack.currentIndex(), 1)
        self.assertTrue(sidebar._child_containers['video'].isHidden())
        self.assertFalse(sidebar._child_containers['image'].isHidden())

        sidebar._group_buttons['video'].click()
        sidebar._buttons['video.compress'].click()
        self.assertEqual(sidebar.active_route, 'video.compress')
        self.assertEqual(window.pages['video']._task_mode, 'compress')

        sidebar._group_buttons['audio'].click()
        sidebar._group_buttons['video'].click()
        self.assertEqual(sidebar.active_route, 'video.compress')
        self.assertEqual(window.pages['video']._task_mode, 'compress')

    def test_arrow_collapses_group_without_changing_page(self):
        window = self._window()
        sidebar = window.sidebar
        sidebar._group_arrows['video'].click()
        self.assertEqual(sidebar.expanded_group, '')
        self.assertTrue(sidebar._child_containers['video'].isHidden())
        self.assertEqual(sidebar.active_route, 'video.convert')
        self.assertEqual(window.stack.currentIndex(), 0)

    def test_collapsed_rail_group_click_expands_and_enters_task(self):
        window = self._window()
        sidebar = window.sidebar
        sidebar.set_collapsed(True)
        self.assertTrue(sidebar._group_arrows['video'].isHidden())
        self.assertTrue(sidebar._child_containers['video'].isHidden())
        sidebar._group_buttons['audio'].click()
        self.assertFalse(sidebar.collapsed)
        self.assertEqual(sidebar.expanded_group, 'audio')
        self.assertEqual(sidebar.active_route, 'audio.convert')
        self.assertEqual(window.stack.currentIndex(), 2)
        self.assertEqual(window._status_label.text(), '当前：音频转换')

    def test_batch_route_opens_embedded_batch_page(self):
        window = self._window()
        window.sidebar._buttons['video.batch'].click()
        self.assertIs(window.stack.currentWidget(), window.batch_page)
        self.assertEqual(window._status_label.text(), '当前：批量处理')
        self.assertTrue(window.batch_page.btn_close.isHidden())

    def test_convert_shortcut_returns_from_compress_task(self):
        window = self._window()
        window.sidebar._buttons['video.compress'].click()
        self.assertEqual(window.pages['video']._task_mode, 'compress')
        self._shortcut(window, 'Ctrl+1').activated.emit()
        self.assertEqual(window.sidebar.active_route, 'video.convert')
        self.assertEqual(window.pages['video']._task_mode, 'convert')

    def test_shared_converter_guards_are_wired_both_ways(self):
        window = self._window()
        self.assertEqual(window.pages['video'].shared_busy_checker,
                         window.batch_page.is_converting)
        self.assertEqual(window.batch_page.shared_busy_checker,
                         window.pages['video'].is_converting)
        window.batch_page.shared_busy_checker = lambda: True
        with patch('gui.pages.batch_page.QMessageBox.warning') as warn:
            window.batch_page._start_batch()
        warn.assert_called_once()

    def test_batch_start_resets_cancellation_on_ui_thread(self):
        """批量对话框起 worker 前，UI 线程先做取消授权（P0-2 同类根因）。"""
        window = self._window()
        page = window.batch_page
        page._files = [str(self.dir / 'a.mp4')]
        (self.dir / 'a.mp4').write_bytes(b'x')
        page._format_combos = [MagicMock()]
        page._format_combos[0].currentText.return_value = 'mp4'
        page._batch_output_dir = ''
        worker_cls = MagicMock()
        converter = MagicMock()
        converter.get_default_opts.return_value = ConvertOptions()
        page._converter = converter
        with patch('gui.dialogs.batch_dialog.BatchWorker', worker_cls):
            page._start_batch()
        converter.reset_cancellation.assert_called_once()
        self.assertTrue(worker_cls.called)
        # 关窗确认会检查「批量任务是否在跑」：替身 worker 永不回调，测试结束前
        # 复位运行态，否则 tearDown 的 close() 会弹真实确认框。
        page._is_running = False
        page._worker = None


class TestCustomBackground(_GuiTestBase):
    """自定义背景：AppSettings → BackgroundHost / 玻璃 QSS 开关的接线。"""

    def _bg_image(self) -> str:
        path = self.dir / 'wall.png'
        image = QImage(80, 45, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        self.assertTrue(image.save(str(path)))
        return str(path)

    def test_startup_applies_background_to_central_host(self):
        path = self._bg_image()
        self.app_settings.set_background(
            enabled=True, image=path, opacity=42, blur=3, dim=25,
            fit='contain')
        window = self._window()
        host = window._background_host
        self.assertIs(window.centralWidget(), host)
        self.assertTrue(host.enabled)
        self.assertEqual(host.image_path, path)
        self.assertEqual((host._opacity, host._blur, host._dim, host._fit),
                         (42, 3, 25, 'contain'))

    def test_missing_image_reports_fallback_status(self):
        self.app_settings.set_background(
            enabled=True, image=str(self.dir / 'missing.jpg'))
        window = self._window()
        self.assertTrue(window._background_host.load_error)
        self.assertIn('无法读取', window._status_label.text())

    def test_settings_signal_updates_host_and_glass_flag(self):
        class _ThemeStub:
            current = 'light'
            tokens = {'base': '#ffffff'}

            def __init__(self):
                self.glass = []

            def set_glass_background(self, enabled):
                self.glass.append(bool(enabled))

        theme = _ThemeStub()
        window = self._window(theme_mgr=theme)
        self.assertEqual(theme.glass, [False])
        path = self._bg_image()
        window.settings_page._settings.set_background(
            enabled=True, image=path, opacity=63, blur=2, dim=31,
            fit='stretch')
        window.settings_page.background_changed.emit()
        self.assertTrue(window._background_host.enabled)
        self.assertEqual(window._background_host.image_path, path)
        self.assertEqual(theme.glass[-1], True)
        self.assertEqual(window._background_host.base_color, '#ffffff')

        window.settings_page._settings.set_background(enabled=False, image='')
        window.settings_page.background_changed.emit()
        self.assertFalse(window._background_host.enabled)
        self.assertEqual(theme.glass[-1], False)


class TestGpuBadgeAndStatus(_GuiTestBase):
    """GPU 检测结论 → 徽章 / 状态栏 / 视频页日志建议。"""

    def test_gpu_detected_with_hardware(self):
        window = self._window()
        window._maybe_prompt_install_ffmpeg = MagicMock()
        window._on_gpu_detected('nvidia', 'RTX 3060')
        self.assertEqual(window._status_label.text(), 'GPU: RTX 3060')
        video_panel = window.pages['video'].param_panel
        self.assertTrue(video_panel.check_gpu.isEnabled())
        self.assertTrue(video_panel.check_gpu.isChecked())
        window._maybe_prompt_install_ffmpeg.assert_called_once()

    def test_gpu_detected_without_hardware(self):
        window = self._window()
        window._maybe_prompt_install_ffmpeg = MagicMock()
        window._on_gpu_detected('', '')
        self.assertEqual(window._status_label.text(), '就绪（CPU 模式）')
        self.assertEqual(window._gpu_badge.text(), 'CPU 模式')
        video_panel = window.pages['video'].param_panel
        self.assertFalse(video_panel.check_gpu.isEnabled())
        self.assertIn('不可用', video_panel.check_gpu.text())
        window._maybe_prompt_install_ffmpeg.assert_called_once()

    def test_gpu_status_usable_sets_success_badge(self):
        window = self._window()
        status = _gpu_status(usable=True, hardware_type='nvidia',
                             hardware_name='RTX 3060', message='硬件编码可用',
                             encoder='h264_nvenc')
        window._on_gpu_status(status)
        self.assertIs(window._gpu_status, status)
        self.assertEqual(window._gpu_badge.objectName(), 'badgeSuccess')
        self.assertEqual(window._gpu_badge.text(), 'GPU · RTX 3060')
        self.assertIn('硬件编码可用', window._gpu_badge.toolTip())
        self.assertIn('GPU 加速可用', window._status_label.text())
        self.assertTrue(window.pages['video'].param_panel.check_gpu.isEnabled())

    def test_gpu_status_unusable_warns_once_in_video_log(self):
        window = self._window()
        status = _gpu_status(
            usable=False, hardware_type='nvidia', hardware_name='RTX 3050',
            reason='driver_too_old', message='显卡驱动版本过旧',
            advice='请更新驱动\n或关闭 GPU 加速')
        window._on_gpu_status(status)
        window._on_gpu_status(status)          # 第二次不应重复刷日志
        self.assertEqual(window._gpu_badge.objectName(), 'badgeWarning')
        self.assertEqual(window._gpu_badge.text(), 'GPU 未启用 · 驱动过旧')
        self.assertIn('未启用：驱动过旧', window._status_label.text())
        log_text = window.pages['video'].progress_panel.log_view.toPlainText()
        self.assertEqual(log_text.count('显卡驱动版本过旧'), 1)
        self.assertEqual(log_text.count('请更新驱动'), 1)
        self.assertEqual(log_text.count('或关闭 GPU 加速'), 1)
        # 出 warning 时日志抽屉自动展开
        self.assertTrue(window.pages['video'].progress_panel._log_visible)

    def test_gpu_status_no_hardware_falls_back_to_cpu_badge(self):
        window = self._window()
        window._on_gpu_status(_gpu_status(usable=False))
        self.assertEqual(window._gpu_badge.objectName(), 'badge')
        self.assertEqual(window._gpu_badge.text(), 'CPU 模式')
        self.assertEqual(window._gpu_badge.toolTip(), '')

    def test_gpu_status_none_and_foreign_object_ignored(self):
        window = self._window()
        window._on_gpu_status(None)
        self.assertIsNone(window._gpu_status)
        self.assertEqual(window._gpu_badge.text(), '硬件检测中…')
        # 非 GPUStatus（usable 不是 bool）的替身不得改界面
        window._on_gpu_status(MagicMock())
        self.assertIsNone(window._gpu_status)
        self.assertEqual(window._gpu_badge.text(), '硬件检测中…')


class TestFfmpegInstallPrompt(_GuiTestBase):
    """FFmpeg 缺失时的询问分支与安装线程收尾。"""

    def _missing_ffmpeg_window(self):
        self.ffmpeg_path = ''
        return self._window()

    def test_no_prompt_when_ffmpeg_available(self):
        window = self._window()
        should_prompt = self._patch(
            'gui.main_window.ffmpeg_setup.should_prompt_install', return_value=True)
        with patch('gui.main_window.QMessageBox.question') as question:
            window._maybe_prompt_install_ffmpeg()
        should_prompt.assert_not_called()
        question.assert_not_called()

    def test_no_prompt_when_already_asked(self):
        window = self._missing_ffmpeg_window()
        self._patch('gui.main_window.ffmpeg_setup.should_prompt_install',
                    return_value=False)
        with patch('gui.main_window.QMessageBox.question') as question:
            window._maybe_prompt_install_ffmpeg()
        question.assert_not_called()
        self.assertEqual(window._status_label.text(), '未找到 FFmpeg，转换不可用')

    def test_windows_yes_starts_winget_install(self):
        window = self._missing_ffmpeg_window()
        mark = self._patch('gui.main_window.ffmpeg_setup.mark_prompted')
        self._patch('gui.main_window.ffmpeg_setup.should_prompt_install',
                    return_value=True)
        window._start_install_ffmpeg = MagicMock()
        with windows_platform(), \
                patch('gui.main_window.QMessageBox.question',
                      return_value=QMessageBox.StandardButton.Yes) as question:
            window._maybe_prompt_install_ffmpeg()
        question.assert_called_once()
        self.assertEqual([call.args[0] for call in mark.call_args_list],
                         ['asked', 'install'])
        window._start_install_ffmpeg.assert_called_once()

    def test_windows_no_marks_skipped(self):
        window = self._missing_ffmpeg_window()
        mark = self._patch('gui.main_window.ffmpeg_setup.mark_prompted')
        self._patch('gui.main_window.ffmpeg_setup.should_prompt_install',
                    return_value=True)
        window._start_install_ffmpeg = MagicMock()
        with windows_platform(), \
                patch('gui.main_window.QMessageBox.question',
                      return_value=QMessageBox.StandardButton.No):
            window._maybe_prompt_install_ffmpeg()
        self.assertEqual([call.args[0] for call in mark.call_args_list],
                         ['asked', 'skipped'])
        self.assertEqual(window._status_label.text(), '已跳过 FFmpeg 自动安装')
        window._start_install_ffmpeg.assert_not_called()

    def test_posix_shows_install_hint_without_installer(self):
        window = self._missing_ffmpeg_window()
        mark = self._patch('gui.main_window.ffmpeg_setup.mark_prompted')
        self._patch('gui.main_window.ffmpeg_setup.should_prompt_install',
                    return_value=True)
        window._start_install_ffmpeg = MagicMock()
        with posix_platform(), \
                patch('gui.main_window.QMessageBox.information') as info:
            window._maybe_prompt_install_ffmpeg()
        info.assert_called_once()
        message = info.call_args[0][2]
        self.assertIn('FFmpeg', message)
        self.assertIn('程序目录', message)
        self.assertEqual([call.args[0] for call in mark.call_args_list],
                         ['asked', 'skipped'])
        window._start_install_ffmpeg.assert_not_called()

    def test_start_install_worker_sets_status_and_wires_signals(self):
        window = self._window()
        worker = MagicMock(name='InstallFFmpegWorker')
        worker.isRunning.return_value = False
        worker_cls = self._patch('gui.main_window.InstallFFmpegWorker',
                                 return_value=worker)
        window._start_install_ffmpeg()
        worker_cls.assert_called_once()
        worker.log.connect.assert_called_once()
        worker.done.connect.assert_called_once()
        worker.finished.connect.assert_called_once()
        worker.start.assert_called_once()
        self.assertIs(window._install_worker, worker)
        self.assertEqual(window._status_label.text(), '正在自动安装 FFmpeg…')

    def test_start_install_worker_skips_when_already_running(self):
        window = self._window()
        running = MagicMock(name='RunningInstallWorker')
        running.isRunning.return_value = True
        window._install_worker = running
        worker_cls = self._patch('gui.main_window.InstallFFmpegWorker')
        window._start_install_ffmpeg()
        worker_cls.assert_not_called()

    def test_install_log_goes_to_status_and_current_page(self):
        window = self._window()
        window._on_install_log('正在下载 FFmpeg')
        self.assertEqual(window._status_label.text(), '安装 FFmpeg: 正在下载 FFmpeg')
        video_log = window.pages['video'].progress_panel.log_view.toPlainText()
        self.assertIn('[FFmpeg 安装] 正在下载 FFmpeg', video_log)
        # 当前页是历史记录（索引 4）时只更新状态栏，不写任何转换页
        window.stack.setCurrentIndex(4)
        window._on_install_log('安装完成')
        self.assertEqual(window._status_label.text(), '安装 FFmpeg: 安装完成')
        self.assertNotIn('安装完成', window.pages['video'].progress_panel.log_view.toPlainText())

    def test_install_done_success_reinitializes_converters(self):
        window = self._window()
        window._install_worker = MagicMock()
        with patch('gui.main_window.QMessageBox.information') as info:
            window._on_install_done(True)
        for conv in window._converters.values():
            conv.init.assert_called_once()
        info.assert_called_once()
        self.assertIn('可以开始转换', info.call_args[0][2])
        self.assertEqual(window._status_label.text(), 'FFmpeg 已就绪')
        self.assertIsNone(window._install_worker)

    def test_install_done_success_but_init_failed(self):
        window = self._window()
        window._install_worker = MagicMock()
        for conv in window._converters.values():
            conv.init.return_value = False
        with patch('gui.main_window.QMessageBox.warning') as warning:
            window._on_install_done(True)
        warning.assert_called_once()
        self.assertEqual(window._status_label.text(), 'FFmpeg 安装后仍无法初始化')
        self.assertIsNone(window._install_worker)

    def test_install_done_failure(self):
        window = self._window()
        window._install_worker = MagicMock()
        with patch('gui.main_window.QMessageBox.warning') as warning:
            window._on_install_done(False)
        warning.assert_called_once()
        self.assertEqual(window._status_label.text(), 'FFmpeg 安装失败')
        self.assertIsNone(window._install_worker)


class TestAboutDialogFlow(_GuiTestBase):
    """「关于」对话框的创建、复用与清理。"""

    def test_open_about_creates_dialog_with_context(self):
        window = self._window()
        dialog_cls = self._patch('gui.main_window.AboutDialog')
        dialog = dialog_cls.return_value
        window._open_about()
        dialog_cls.assert_called_once()
        self.assertEqual(dialog_cls.call_args.kwargs['current_version'], APP_VERSION)
        self.assertIs(dialog_cls.call_args.kwargs['build_info'], self.build_info)
        self.assertIs(dialog_cls.call_args.kwargs['settings'], self.settings)
        # 「关闭到托盘」已挪到设置页，关于窗口不再接 app_settings
        self.assertNotIn('app_settings', dialog_cls.call_args.kwargs)
        dialog.show.assert_called_once()
        dialog.raise_.assert_called_once()
        dialog.activateWindow.assert_called_once()
        self.assertIs(window._about_dialog, dialog)

    def test_open_about_raises_existing_dialog(self):
        window = self._window()
        dialog_cls = self._patch('gui.main_window.AboutDialog')
        dialog = dialog_cls.return_value
        window._open_about()
        window._open_about()
        dialog_cls.assert_called_once()
        self.assertEqual(dialog.raise_.call_count, 2)

    def test_open_about_recreates_after_deleted_cpp_object(self):
        window = self._window()
        stale = MagicMock(name='StaleAboutDialog')
        stale.raise_.side_effect = RuntimeError('already deleted')
        window._about_dialog = stale
        dialog_cls = self._patch('gui.main_window.AboutDialog')
        window._open_about()
        dialog_cls.assert_called_once()
        self.assertIs(window._about_dialog, dialog_cls.return_value)

    def test_open_about_recreates_when_cached_dialog_hidden(self):
        """缓存里的对话框已隐藏（关闭流程留下的僵尸实例）时必须重建。

        回归：只 ``raise_()`` 一个不可见窗口等于什么都没发生，用户看到的是
        「关于窗口只能打开一次，关掉后再也打不开」。
        """
        window = self._window()
        stale = MagicMock(name='HiddenAboutDialog')
        stale.isVisible.return_value = False
        window._about_dialog = stale
        dialog_cls = self._patch('gui.main_window.AboutDialog')
        window._open_about()
        dialog_cls.assert_called_once()
        dialog_cls.return_value.show.assert_called_once()
        self.assertIs(window._about_dialog, dialog_cls.return_value)
        stale.raise_.assert_not_called()
        stale.cleanup.assert_called_once()
        stale.deleteLater.assert_called_once()

    def test_clear_about_dialog_only_clears_matching(self):
        window = self._window()
        dialog = MagicMock()
        window._about_dialog = dialog
        other = MagicMock()
        window._clear_about_dialog(other)
        self.assertIs(window._about_dialog, dialog)
        other.deleteLater.assert_called_once()
        window._clear_about_dialog(dialog)
        self.assertIsNone(window._about_dialog)
        dialog.deleteLater.assert_called_once()


class TestTray(_GuiTestBase):
    """关闭到系统托盘：默认开启，首次关闭询问，最小化行为不变。"""

    def setUp(self):
        super().setUp()
        # 关闭窗口可能会弹「缩小到托盘 / 直接关闭」询问框：默认按「直接关闭」处理，
        # 需要弹窗语义的用例自己覆盖返回值。
        self.ask = self._patch_object(MainWindow, '_ask_close_action',
                                      return_value=('quit', True))

    def _tray_window(self, theme_mgr=None, **settings):
        self.tray_cls.isSystemTrayAvailable.return_value = True
        for key, value in settings.items():
            setattr(self.app_settings, key, value)
        return self._window(theme_mgr=theme_mgr)

    def test_tray_created_by_default(self):
        window = self._tray_window()
        self.assertIsNotNone(window._tray)
        self.tray_cls.assert_called_once()
        tray = self.tray_cls.return_value
        tray.setContextMenu.assert_called_once()
        tray.show.assert_called_once()
        self.assertIn('MediaConverter', tray.setToolTip.call_args.args[0])

    def test_no_tray_when_setting_disabled(self):
        window = self._tray_window(close_to_tray=False)
        self.assertIsNone(window._tray)
        self.tray_cls.assert_not_called()

    def test_no_tray_when_desktop_has_no_tray(self):
        """GNOME 没装 AppIndicator 等场景：不能启用，否则窗口会被藏进不存在的地方。"""
        window = self._window()          # 基类默认 isSystemTrayAvailable=False
        self.assertIsNone(window._tray)
        self.tray_cls.assert_not_called()

    # ── 最小化：保持普通行为 ──
    def test_minimize_keeps_window_visible(self):
        window = self._tray_window(close_tray_asked=True)
        window.show()
        window.showMinimized()
        self.assertTrue(window.isVisible())
        self.qTimer.singleShot.assert_not_called()   # 不再有「最小化→托盘」的延迟隐藏

    # ── 关闭：首次询问 / 记住选择 ──
    def test_first_close_asks_and_hides_to_tray(self):
        window = self._tray_window(close_tray_asked=False)
        window.show()
        self.ask.return_value = ('tray', True)
        window.close()
        self.assertFalse(window.isVisible())          # 收进托盘而不是退出
        self.assertIsNotNone(window._tray)
        self.ask.assert_called_once()
        self.assertTrue(self.app_settings.close_to_tray)
        self.assertTrue(self.app_settings.close_tray_asked)
        window._tray.showMessage.assert_called_once()  # 首次收进托盘给气泡提示

    def test_first_close_quit_remembers_choice(self):
        window = self._tray_window(close_tray_asked=False)
        window.show()
        self.ask.return_value = ('quit', True)
        window.close()
        self.assertFalse(window.isVisible())
        self.assertIsNone(window._tray)                # 退出时托盘图标被清理
        self.assertFalse(self.app_settings.close_to_tray)
        self.assertTrue(self.app_settings.close_tray_asked)

    def test_first_close_without_remember_asks_next_time(self):
        window = self._tray_window(close_tray_asked=False)
        window.show()
        self.ask.return_value = ('tray', False)
        window.close()
        self.assertFalse(window.isVisible())
        self.assertFalse(self.app_settings.close_tray_asked)
        window.show()
        window.close()
        self.assertEqual(self.ask.call_count, 2)

    def test_close_cancel_keeps_window(self):
        window = self._tray_window(close_tray_asked=False)
        window.show()
        self.ask.return_value = ('cancel', False)
        window.close()
        self.assertTrue(window.isVisible())
        self.assertTrue(self.app_settings.close_to_tray)   # 未做任何改动

    def test_close_after_remembering_tray_hides_without_asking(self):
        window = self._tray_window(close_tray_asked=True, close_to_tray=True)
        window.show()
        window.close()
        self.assertFalse(window.isVisible())
        self.ask.assert_not_called()

    def test_close_after_remembering_quit_exits_without_asking(self):
        window = self._tray_window(close_tray_asked=True, close_to_tray=False)
        window.show()
        window.close()
        self.assertFalse(window.isVisible())
        self.assertIsNone(window._tray)
        self.ask.assert_not_called()

    # ── 托盘菜单 ──
    def test_tray_menu_quit_bypasses_close_to_tray(self):
        window = self._tray_window(close_tray_asked=True, close_to_tray=True)
        window.show()
        window._quit_from_tray()
        self.assertFalse(window.isVisible())
        self.assertIsNone(window._tray)
        self.ask.assert_not_called()

    def test_tray_restore_shows_window_again(self):
        window = self._tray_window(close_tray_asked=True)
        window.show()
        window.close()
        self.assertFalse(window.isVisible())
        window._on_tray_activated('double')
        self.assertTrue(window.isVisible())

    def test_quitting_tray_removes_icon(self):
        window = self._tray_window(close_tray_asked=True, close_to_tray=True)
        tray = window._tray
        window._quit_from_tray()
        self.assertIsNone(window._tray)
        tray.hide.assert_called_once()

    # ── 「关于」里的开关 ──
    def test_tray_menu_is_styled_popup(self):
        """托盘菜单必须是带样式底板的弹出层（否则实机上会渲染成全黑）。"""
        window = self._tray_window(close_tray_asked=True)
        menu = window._tray.setContextMenu.call_args.args[0]
        self.assertIsInstance(menu, QMenu)
        self.assertTrue(menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        labels = [action.text() for action in menu.actions() if not action.isSeparator()]
        self.assertIn('显示主窗口', labels)
        self.assertIn('退出', labels)

    def test_tray_menu_scheme_items(self):
        """菜单项：显示主窗口 / 打开输出目录 / 关于 / 分隔 / 退出。"""
        window = self._tray_window(close_tray_asked=True)
        menu = window._tray.setContextMenu.call_args.args[0]
        labels = [action.text() for action in menu.actions() if not action.isSeparator()]
        self.assertEqual(labels, ['显示主窗口', '打开输出目录', '关于', '退出'])
        self.assertEqual(len([a for a in menu.actions() if a.isSeparator()]), 1)

    def test_tray_show_action_restores_window(self):
        window = self._tray_window(close_tray_asked=True)
        window.show()
        window.close()             # 收进托盘（已记住 → 不问）
        self.assertFalse(window.isVisible())
        window._tray_show_action.trigger()
        self.assertTrue(window.isVisible())

    def test_tray_about_action_opens_dialog(self):
        window = self._tray_window(close_tray_asked=True)
        dialog_cls = self._patch('gui.main_window.AboutDialog')
        window._tray_about_action.trigger()
        dialog_cls.assert_called_once()

    def test_tray_output_action_disabled_without_output(self):
        window = self._tray_window(close_tray_asked=True)
        window._refresh_tray_menu()
        self.assertFalse(window._tray_output_action.isEnabled())
        window._open_tray_output_dir()
        self.assertIn('没有输出目录', window._status_label.text())

    def test_tray_output_action_opens_last_output_dir(self):
        window = self._tray_window(close_tray_asked=True)
        out_dir = self.dir / 'out'
        out_dir.mkdir()
        page = window.pages['video']
        page.last_output_dir = lambda: str(out_dir)
        window._refresh_tray_menu()
        self.assertTrue(window._tray_output_action.isEnabled())
        with patch('gui.main_window.pc.open_path', return_value=True) as opened:
            window._open_tray_output_dir()
        opened.assert_called_once_with(str(out_dir))

    def test_tray_icons_follow_theme(self):
        """菜单图标来自主题图标集（主题管理器缺失时不崩、返回空图标）。"""
        icon_path = ROOT / 'ico' / 'Miku.ico'
        manager = SimpleNamespace(
            icon_path=lambda name, variant='fg': str(icon_path))
        window = self._tray_window(theme_mgr=manager, close_tray_asked=True)
        self.assertFalse(window._tray_show_action.icon().isNull())
        self.assertFalse(window._tray_quit_action.icon().isNull())
        # 主题管理器缺失时安全降级
        window._theme_mgr = None
        window._apply_tray_icons()
        self.assertTrue(window._tray_show_action.icon().isNull())

    def test_tray_quit_confirms_while_converting(self):
        window = self._tray_window(close_tray_asked=True, close_to_tray=True)
        window.pages['video'].is_converting = lambda: True
        with patch('gui.main_window.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.No) as ask:
            window._quit_from_tray()
        ask.assert_called_once()
        self.assertIsNotNone(window._tray)          # 取消 → 程序还在
        self.assertTrue(window.isVisible())         # 并把窗口还给用户
        with patch('gui.main_window.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.Yes):
            window._quit_from_tray()
        self.assertIsNone(window._tray)             # 确认 → 真正退出

    def test_tray_quit_without_conversion_skips_confirm(self):
        window = self._tray_window(close_tray_asked=True, close_to_tray=True)
        window.pages['video'].is_converting = lambda: False
        with patch('gui.main_window.QMessageBox.question') as ask:
            window._quit_from_tray()
        ask.assert_not_called()
        self.assertIsNone(window._tray)

    def test_toggle_off_from_settings_removes_tray(self):
        window = self._tray_window(close_tray_asked=True)
        tray = window._tray
        window._set_close_to_tray(False)
        self.assertIsNone(window._tray)
        tray.hide.assert_called_once()
        self.assertFalse(self.app_settings.close_to_tray)
        self.assertIn('已关闭', window._status_label.text())

    def test_toggle_on_from_settings_creates_tray(self):
        window = self._tray_window(close_tray_asked=True, close_to_tray=False)
        self.assertIsNone(window._tray)
        window._set_close_to_tray(True)
        self.assertIsNotNone(window._tray)
        self.assertIn('已开启', window._status_label.text())

    def test_toggle_on_without_platform_tray_reports_status(self):
        window = self._window()          # 当前桌面没有托盘
        window._set_close_to_tray(True)
        self.assertIsNone(window._tray)
        self.assertIn('没有系统托盘', window._status_label.text())


class TestUpdateCheckFlow(_GuiTestBase):
    """启动静默检查更新与结果处理。"""

    def _checked_window(self):
        window = self._window()
        window._show_update_dialog = MagicMock()
        return window

    def test_auto_check_skipped_when_disabled(self):
        window = self._window()
        worker_cls = self._patch('gui.main_window.UpdateCheckWorker')
        self._patch('gui.main_window.updater.should_auto_check', return_value=False)
        window._auto_check_updates()
        worker_cls.assert_not_called()

    def test_auto_check_skipped_when_worker_running(self):
        window = self._window()
        running = MagicMock()
        running.isRunning.return_value = True
        window._update_check_worker = running
        worker_cls = self._patch('gui.main_window.UpdateCheckWorker')
        self._patch('gui.main_window.updater.should_auto_check', return_value=True)
        window._auto_check_updates()
        worker_cls.assert_not_called()

    def test_auto_check_starts_worker(self):
        window = self._window()
        worker = MagicMock(name='UpdateCheckWorker')
        self._patch('gui.main_window.updater.should_auto_check', return_value=True)
        worker_cls = self._patch('gui.main_window.UpdateCheckWorker',
                                 return_value=worker)
        window._auto_check_updates()
        worker_cls.assert_called_once_with(APP_VERSION)
        worker.checked.connect.assert_called_once()
        worker.finished.connect.assert_called_once()
        worker.start.assert_called_once()
        self.assertIs(window._update_check_worker, worker)

    def test_invalid_result_ignored(self):
        window = self._checked_window()
        window._on_update_checked('not-a-result')
        self.assertIsNone(window._update_check_worker)
        window._show_update_dialog.assert_not_called()
        self.assertEqual(window._status_label.text(), '就绪')

    def test_failed_result_does_not_mark_checked(self):
        window = self._checked_window()
        result = updater.UpdateCheckResult(False, APP_VERSION, error='网络不可用')
        window._on_update_checked(result)
        window._show_update_dialog.assert_not_called()
        loaded = updater.UpdateSettings.load(self.dir / 'update.json')
        self.assertEqual(loaded.last_check, 0.0)
        self.assertEqual(window._status_label.text(), '就绪')

    def test_rate_limited_result_defers_auto_check(self):
        """被 GitHub 限流：不写检查时间，但暂停一段时间的自动检查。"""
        window = self._checked_window()
        result = updater.UpdateCheckResult(
            False, APP_VERSION, error='受限', rate_limited=True)
        with windows_platform():
            window._on_update_checked(result)
        window._show_update_dialog.assert_not_called()
        loaded = updater.UpdateSettings.load(self.dir / 'update.json')
        self.assertTrue(loaded.auto_check_deferred())
        self.assertEqual(loaded.last_check, 0.0)
        with windows_platform():
            self.assertFalse(loaded.should_auto_check())

    def test_plain_failure_does_not_defer_auto_check(self):
        window = self._checked_window()
        window._on_update_checked(
            updater.UpdateCheckResult(False, APP_VERSION, error='网络不可用'))
        self.assertFalse(self.settings.auto_check_deferred())

    def test_no_update_marks_checked_without_dialog(self):
        window = self._checked_window()
        window._on_update_checked(_result(version=APP_VERSION))
        window._show_update_dialog.assert_not_called()
        loaded = updater.UpdateSettings.load(self.dir / 'update.json')
        self.assertGreater(loaded.last_check, 0.0)
        self.assertEqual(window._status_label.text(), '就绪')

    def test_update_available_shows_dialog_and_status(self):
        window = self._checked_window()
        result = _result()
        window._on_update_checked(result)
        window._show_update_dialog.assert_called_once_with(result)
        self.assertEqual(window._status_label.text(), f'发现新版本 v{NEXT_VERSION}')
        self.assertIsNone(window._update_check_worker)

    def test_ignored_version_does_not_show_dialog(self):
        window = self._checked_window()
        self.settings.ignore_version(NEXT_VERSION)
        window._on_update_checked(_result())
        window._show_update_dialog.assert_not_called()
        self.assertEqual(window._status_label.text(), '就绪')

    def test_session_skipped_version_does_not_show_dialog(self):
        window = self._checked_window()
        window._on_update_later(NEXT_VERSION)
        self.assertIn(NEXT_VERSION, window._session_skipped_versions)
        self.assertEqual(window._status_label.text(), f'已稍后提醒：v{NEXT_VERSION}')
        window._on_update_checked(_result())
        window._show_update_dialog.assert_not_called()

    def test_modal_widget_switches_to_status_hint(self):
        window = self._checked_window()
        self._patch('gui.main_window.QApplication.activeModalWidget',
                    return_value=object())
        window._on_update_checked(_result())
        window._show_update_dialog.assert_not_called()
        self.assertIn('可在「关于」中查看', window._status_label.text())

    def test_result_forwarded_to_open_about_dialog(self):
        window = self._checked_window()
        window._about_dialog = MagicMock()
        window._on_update_checked(_result(version=APP_VERSION))
        window._about_dialog.set_check_result.assert_called_once()

    def test_never_status_message(self):
        window = self._window()
        window._on_update_never(NEXT_VERSION)
        self.assertEqual(window._status_label.text(),
                         f'已忽略 v{NEXT_VERSION} 的更新提醒')

    def test_show_update_dialog_requires_update(self):
        window = self._window()
        dialog_cls = self._patch('gui.main_window.UpdateDialog')
        window._show_update_dialog(_result(version=APP_VERSION))
        dialog_cls.assert_not_called()
        self.assertIsNone(window._update_dialog)

    def test_show_update_dialog_wires_and_reuses_dialog(self):
        window = self._window()
        dialog_cls = self._patch('gui.main_window.UpdateDialog')
        dialog = dialog_cls.return_value
        result = _result()
        window._show_update_dialog(result)
        dialog_cls.assert_called_once()
        self.assertEqual(dialog_cls.call_args.kwargs['build_info'], self.build_info)
        self.assertIs(dialog_cls.call_args.kwargs['settings'], self.settings)
        self.assertIs(dialog_cls.call_args.kwargs['parent'], window)
        self.assertIs(dialog_cls.call_args.args[0], result)
        dialog.apply_requested.connect.assert_called_once()
        dialog.later_requested.connect.assert_called_once()
        dialog.never_requested.connect.assert_called_once()
        dialog.finished.connect.assert_called_once()
        dialog.show.assert_called_once()
        self.assertIs(window._update_dialog, dialog)
        # 第二次只前置已有窗口，不重复创建
        window._show_update_dialog(result)
        dialog_cls.assert_called_once()
        self.assertEqual(dialog.raise_.call_count, 2)

    def test_show_update_dialog_recreates_when_cached_dialog_hidden(self):
        """缓存里的更新窗已隐藏时重建，避免「发现新版本却弹不出来」。"""
        window = self._window()
        stale = MagicMock(name='HiddenUpdateDialog')
        stale.isVisible.return_value = False
        window._update_dialog = stale
        dialog_cls = self._patch('gui.main_window.UpdateDialog')
        window._show_update_dialog(_result())
        dialog_cls.assert_called_once()
        dialog_cls.return_value.show.assert_called_once()
        self.assertIs(window._update_dialog, dialog_cls.return_value)
        stale.raise_.assert_not_called()
        stale.deleteLater.assert_called_once()

    def test_clear_update_dialog_only_clears_matching(self):
        window = self._window()
        dialog = MagicMock()
        window._update_dialog = dialog
        other = MagicMock()
        window._clear_update_dialog(other)
        self.assertIs(window._update_dialog, dialog)
        other.deleteLater.assert_called_once()
        window._clear_update_dialog(dialog)
        self.assertIsNone(window._update_dialog)
        dialog.deleteLater.assert_called_once()

    def test_apply_update_on_posix_only_prompts_manual(self):
        window = self._window()
        apply_mock = self._patch('gui.main_window.updater.apply_update')
        with posix_platform(), \
                patch('gui.main_window.QMessageBox.information') as info:
            window._apply_update(str(self.dir / 'pkg.zip'))
        apply_mock.assert_not_called()
        info.assert_called_once()
        self.assertIn('手动更新', window._status_label.text())

    def test_apply_update_on_windows_invokes_updater_and_restarts(self):
        window = self._window()
        self.settings.downloaded_sha256 = 'abc123'
        apply_mock = self._patch('gui.main_window.updater.apply_update')
        with windows_platform():
            window._apply_update(str(self.dir / 'pkg.zip'))
        apply_mock.assert_called_once()
        args, kwargs = apply_mock.call_args
        self.assertEqual(args[0], str(self.dir / 'pkg.zip'))
        self.assertIs(args[1], self.build_info)
        self.assertEqual(args[2], os.getpid())
        self.assertEqual(kwargs['expected_sha256'], 'abc123')
        self.assertIs(kwargs.get('verify_hash'), False,
                      'GUI 不得在 UI 线程重复整包哈希（由更新器脚本安装前复核）')
        self.qTimer.singleShot.assert_called_once()
        self.assertEqual(self.qTimer.singleShot.call_args.args[0], 400)
        self.assertIn('正在更新', window._status_label.text())

    def test_apply_update_failure_resets_dialog(self):
        window = self._window()
        dialog = MagicMock()
        window._update_dialog = dialog
        self._patch('gui.main_window.logger')
        self._patch('gui.main_window.updater.apply_update',
                    side_effect=updater.UpdateError('更新包损坏'))
        with windows_platform(), \
                patch('gui.main_window.QMessageBox.warning') as warning:
            window._apply_update(str(self.dir / 'pkg.zip'))
        dialog.reset_after_apply_failure.assert_called_once_with('更新包损坏')
        warning.assert_called_once()
        self.qTimer.singleShot.assert_not_called()


class TestShortcutsAndNavigation(_GuiTestBase):
    """快捷键绑定、页面切换与历史回放。"""

    def test_shortcuts_registered(self):
        window = self._window()
        actual = {s.key().toString() for s in window.findChildren(QShortcut)}
        expected = set()
        for sequence in ('Ctrl+1', 'Ctrl+2', 'Ctrl+3', 'Ctrl+4', 'Ctrl+5',
                         'F1'):
            expected.update(D.shortcut_sequences(sequence))
        self.assertTrue(expected.issubset(actual), actual)

    def test_page_shortcut_switches_page(self):
        window = self._window()
        self._shortcut(window, 'Ctrl+2').activated.emit()
        self.assertEqual(window.stack.currentIndex(), 1)
        self.assertEqual(window._status_label.text(), '当前：图片转换')
        self._shortcut(window, 'Ctrl+4').activated.emit()
        self.assertEqual(window.stack.currentIndex(), 3)
        self.assertEqual(window._status_label.text(), '当前：视频剪辑')
        self._shortcut(window, 'Ctrl+5').activated.emit()
        self.assertEqual(window.stack.currentIndex(), 4)
        self.assertEqual(window._status_label.text(), '历史记录')

    def test_f1_shortcut_opens_about(self):
        window = self._window()
        dialog_cls = self._patch('gui.main_window.AboutDialog')
        self._shortcut(window, 'F1').activated.emit()
        dialog_cls.assert_called_once()
        self.assertIs(window._about_dialog, dialog_cls.return_value)

    def test_page_changed_animates_current_page_only_when_visible(self):
        window = self._window()
        page_enter = self._patch('gui.main_window.anim.page_enter')
        window._on_page_changed(1)
        self.assertEqual(window.stack.currentIndex(), 1)
        self.assertEqual(window._status_label.text(), '当前：图片转换')
        page_enter.assert_not_called()   # 窗口不可见时不加动画
        window.isVisible = lambda: True
        window._on_page_changed(2)
        page_enter.assert_called_once()
        self.assertIs(page_enter.call_args.args[0], window.pages['audio'])

    def test_page_changed_history_refreshes_table(self):
        window = self._window()
        window.history_table.refresh = MagicMock()
        window._on_page_changed(4)
        self.assertEqual(window.stack.currentIndex(), 4)
        window.history_table.refresh.assert_called_once()

    def _record(self, filepath, fmt='mp4', options=None, output=''):
        return {'file': str(filepath), 'format': fmt,
                'options': options or {}, 'output': output}

    def test_replay_missing_file_warns(self):
        window = self._window()
        with patch('gui.main_window.QMessageBox.warning') as warning:
            window._on_replay(self._record(self.dir / 'gone.mp4'))
        warning.assert_called_once()
        self.assertIn('原文件已不存在', warning.call_args[0][2])
        self.assertEqual(window._status_label.text(), '就绪')

    def test_replay_loads_video_page_with_options(self):
        window = self._window()
        source = self.dir / 'clip.mp4'
        source.write_bytes(b'video')
        page = window.pages['video']
        page.load_file = MagicMock()
        page.select_format = MagicMock()
        page.param_panel.apply_options = MagicMock()
        output = self.dir / 'out' / 'clip_converted.mp4'
        output.parent.mkdir()
        output.write_bytes(b'out')
        record = self._record(source, 'mp4', {'quality': 18, 'preset': 'slow'},
                              str(output))
        window._on_replay(record)
        page.load_file.assert_called_once_with(str(source))
        page.select_format.assert_called_once_with('mp4')
        page.param_panel.apply_options.assert_called_once_with(
            {'quality': 18, 'preset': 'slow'})
        self.assertEqual(_real(page.combo_output.currentText()), _real(self.dir / 'out'))
        self.assertEqual(window.sidebar._current, 0)
        self.assertIn('已加载历史文件: clip.mp4', window._status_label.text())

    def test_replay_routes_image_and_audio(self):
        window = self._window()
        png = self.dir / 'pic.png'
        png.write_bytes(b'img')
        mp3 = self.dir / 'song.mp3'
        mp3.write_bytes(b'audio')
        for page in window.pages.values():
            page.load_file = MagicMock()
            page.select_format = MagicMock()
            page.param_panel.apply_options = MagicMock()
        window._on_replay(self._record(png, 'png'))
        window.pages['image'].load_file.assert_called_once_with(str(png))
        window.pages['video'].load_file.assert_not_called()
        window._on_replay(self._record(mp3, 'mp3'))
        window.pages['audio'].load_file.assert_called_once_with(str(mp3))
        self.assertEqual(window.sidebar._current, 2)

    def test_replay_uses_output_dir_as_given_when_not_a_file(self):
        window = self._window()
        source = self.dir / 'clip.mp4'
        source.write_bytes(b'video')
        page = window.pages['video']
        page.load_file = MagicMock()
        page.select_format = MagicMock()
        page.param_panel.apply_options = MagicMock()
        out_dir = self.dir / 'exports'
        window._on_replay(self._record(source, 'mp4', {}, str(out_dir)))
        self.assertEqual(_real(page.combo_output.currentText()), _real(out_dir))

    def test_replay_without_format_defaults_to_video(self):
        window = self._window()
        source = self.dir / 'clip.mkv'
        source.write_bytes(b'video')
        page = window.pages['video']
        page.load_file = MagicMock()
        page.select_format = MagicMock()
        page.param_panel.apply_options = MagicMock()
        window._on_replay(self._record(source, fmt=''))
        page.load_file.assert_called_once()
        page.select_format.assert_not_called()


class TestCloseEventCleanup(_GuiTestBase):
    """closeEvent：定时器、对话框、worker、转换器与页面全部收尾。"""

    def test_close_stops_timer_and_cleans_dialogs(self):
        window = self._window()
        about = MagicMock()
        update = MagicMock()
        window._about_dialog = about
        window._update_dialog = update
        timer = window._update_check_timer
        self.assertTrue(window.close())
        timer.stop.assert_called_once()
        for dialog in (about, update):
            dialog.cleanup.assert_called_once()
            dialog.close.assert_called_once()
        self.assertIsNone(window._about_dialog)
        self.assertIsNone(window._update_dialog)

    def test_close_stops_update_check_worker(self):
        window = self._window()
        worker = MagicMock()
        window._update_check_worker = worker
        stop = self._patch('gui.main_window.stop_worker')
        window.close()
        worker.checked.disconnect.assert_called_once()
        stop.assert_called_once()
        self.assertEqual(stop.call_args.args[0], worker)
        self.assertEqual(stop.call_args.kwargs['wait_ms'], 800)
        self.assertIsNone(window._update_check_worker)

    def test_close_cleans_converters_and_pages(self):
        window = self._window()
        for page in window.pages.values():
            page.cleanup = MagicMock()
        window.close()
        for conv in window._converters.values():
            conv.cleanup.assert_called_once()
        for page in window.pages.values():
            page.cleanup.assert_called_once()

    def test_close_waits_for_install_and_detect_workers(self):
        window = self._window()
        install = MagicMock()
        install.isRunning.return_value = True
        install.wait.return_value = True
        window._install_worker = install
        detect = self.detect_worker
        detect.isRunning.return_value = True
        detect.wait.return_value = False
        window.close()
        install.wait.assert_called_once_with(3000)
        self.assertIsNone(window._install_worker)
        detect.requestInterruption.assert_called_once()
        detect.wait.assert_called_once_with(11000)
        detect.finished.connect.assert_called()
        self.assertIsNone(window._detect_worker)

    def test_close_event_is_accepted(self):
        window = self._window()
        window.close()
        self.assertFalse(window.isVisible())


if __name__ == '__main__':
    unittest.main()
