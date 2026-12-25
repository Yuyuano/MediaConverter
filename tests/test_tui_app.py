#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 界面（headless）测试

用 Textual 的 ``App.run_test()`` 在无终端环境下验证：布局层级、媒体类型切换、
结果表与过滤、工作线程 → call_from_thread 的投递、转换/批量/取消/预览流程、
控制台日志闸门。

真实 ffmpeg 探测与转换在各用例里被 patch 或替换为轻量假 converter，
因此不依赖本机是否安装 FFmpeg。

性能约定（详见 ``tests/fakes.py``）：所有交互用例共享同一个 headless App
会话（``AppHost``），用例之间由 :func:`_reset_shared_app` 复位；``async def``
用例方法由 ``_TuiCase`` 投递到 App 所在的事件循环执行。等待一律走事件驱动
的 :func:`tests.fakes.wait_until`，不再用固定 ``attempts × delay`` 轮询。
"""

import importlib.util
import os
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from textual.css.query import NoMatches  # noqa: E402
from textual.widgets import (  # noqa: E402
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ProgressBar,
    RichLog,
    Select,
    Static,
    TabbedContent,
)

from core import platform_compat as pc  # noqa: E402
from core import presets as preset_store  # noqa: E402
from core import updater  # noqa: E402
from tui import log_bridge  # noqa: E402
from tui.app import (  # noqa: E402
    BatchModal,
    CommandModal,
    InstallFFmpegModal,
    MediaConverterTUI,
    OverwriteModal,
    UpdateModal,
    _build_kind_text,
)
from tui.i18n import configure_language, reset_language  # noqa: E402
from platform_fixtures import windows_platform  # noqa: E402
from tests.fakes import (  # noqa: E402
    AppHost,
    FakeConverter,
    TuiAppCase,
    close_screens,
    restore_screen_state,
    settle,
    wait_until,
)

BOOTSTRAP_OK = {'ok': True, 'ffmpeg': 'ffmpeg.exe', 'source': 'system',
                'gpu_type': None, 'gpu_name': ''}
BOOTSTRAP_FAIL = {'ok': False, 'ffmpeg': None, 'source': None,
                  'gpu_type': None, 'gpu_name': ''}

# 更新检查环境变量闸门：本文件只测界面行为，绝不允许触发真实网络请求
# （需要测自动检查的用例在 tests/test_tui_update.py 里显式打开并 mock 网络）
UPDATE_ENV = 'MEDIACONVERTER_NO_UPDATE_CHECK'


def _posix(macos: bool = False):
    """模拟非 Windows 平台（patch 平台标志，自动更新能力随之关闭）"""
    return patch.multiple(
        pc,
        IS_WINDOWS=False,
        IS_MACOS=macos,
        IS_LINUX=not macos,
        AUTO_UPDATE_SUPPORTED=False,
    )


def _load_entry_module():
    """按文件路径加载入口 ``tui.py``（与 ``tui`` 包重名，不能直接 import）"""
    spec = importlib.util.spec_from_file_location('tui_entry_under_test', ROOT / 'tui.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ==================== 共享 App 会话 ====================

_HOST = AppHost(name='tui-app-tests', size=(120, 40))
# 缺 FFmpeg 会话里 patch 出来的 mark_install_prompted（用例要断言调用参数）
_MARKED: dict = {}
# 「是否弹出安装询问」由用例逐条控制（同一个共享会话不能重复 patch 同一目标）
_PROMPT_FLAG = {'prompt': True}


def _host() -> AppHost:
    """共享会话宿主（首次使用时启动；模块结束后由 ``tearDownModule`` 卸载）"""
    return _HOST.start()


@asynccontextmanager
async def _make_default_session():
    """挂载共享 App（bootstrap 用假结果，避免真实探测 FFmpeg）"""
    converter = FakeConverter()
    app = MediaConverterTUI(converter=converter)
    with patch('tui.app.bootstrap', return_value=dict(BOOTSTRAP_OK)):
        async with app.run_test(size=_HOST.size) as pilot:
            await wait_until(pilot, lambda: app._runtime_ready)
            yield app, pilot, converter


@asynccontextmanager
async def _make_missing_ffmpeg_session():
    """挂载「本机 + 内置都没有 FFmpeg」的共享 App

    询问与否由 :data:`_PROMPT_FLAG` 在用例复位时设置（session 只挂载一次，
    不能为两种分支各挂一个——重复 patch 同一目标会互相覆盖）。
    """
    converter = FakeConverter()
    converter.ffmpeg_path = None
    app = MediaConverterTUI(converter=converter)
    with patch('tui.app.bootstrap', return_value=dict(BOOTSTRAP_FAIL)), \
            patch('tui.app.should_prompt_install',
                  side_effect=lambda *a, **k: _PROMPT_FLAG['prompt']), \
            patch('tui.app.mark_install_prompted') as marked:
        _MARKED['no_ffmpeg'] = marked
        async with app.run_test(size=_HOST.size) as pilot:
            await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
            yield app, pilot, converter


class _TuiCase(TuiAppCase, unittest.TestCase):
    """所有交互用例的基类：共用同一个 App 会话、关闭自动检查、固定中文界面"""

    host = _HOST

    def setUp(self):
        self._previous_update_env = os.environ.get(UPDATE_ENV)
        os.environ[UPDATE_ENV] = '1'
        reset_language()
        configure_language('zh')

    def tearDown(self):
        if self._previous_update_env is None:
            os.environ.pop(UPDATE_ENV, None)
        else:
            os.environ[UPDATE_ENV] = self._previous_update_env
        reset_language()


async def _reset_shared_app(session, profile: str = 'default') -> None:
    """把共享 App 复位到刚启动时的状态（用例之间互不影响）

    只复位「值」与内部标志，不重建控件：重建会再次触发整棵界面样式应用，
    正是本套测试要避免的开销。所有复位都先判断「是否真的偏离初值」——每次
    赋值都会投递界面消息并触发 reactive 回调，整屏无脑复位反而更慢。
    """
    app, pilot = session.app, session.pilot
    changed = False
    if len(app.screen_stack) > 1:
        await close_screens(app)
        changed = True
    if len(app.workers):
        await app.workers.wait_for_complete()
    # 用例可能替换掉的实例方法（模态用例换过 push_screen）
    app.push_screen = session.push_screen
    app.exit = session.exit
    app._exit = False
    app._busy = False
    app._cancel_requested = False
    app._cancelling = False
    app._shutting_down = False
    app._force_quit_at = 0.0
    app._mode = None
    app._pending_request = None
    app._batch_total = 0
    app._batch_done = 0
    app._batch_queue = None
    app._batch_paused = False
    app._installing_ffmpeg = False
    app._install_cancel_event.clear()
    app._install_prompt_pending = False
    app._file_info = {}
    app._last_progress_post.clear()
    app._pending_progress.clear()
    app._pending_events.clear()
    app._cancel_filter_timer()
    app._notified_versions.clear()
    # 自动检查更新在共享会话里已由模块开头付过一次；用例之间不再触发真实网络
    app._auto_check_started = True
    app._set_running(False)
    if app._media_type != 'video' or not app.query_one('#video-params').display:
        app._apply_media_type('video')
        changed = True
    changed = restore_screen_state(session.snapshot) or changed
    tabs = app.query_one('#tabs', TabbedContent)
    if tabs.active != 'pane-log':
        tabs.active = 'pane-log'
        changed = True
    sidebar = app.query_one('#sidebar')
    if sidebar.scroll_offset.y or sidebar.scroll_target_y:
        sidebar.scroll_home(animate=False)
        # 滚动位置变了必须真的刷一次布局，否则下一用例读到的 region 仍是旧滚动坐标
        await pilot.pause()
        changed = True
    filter_input = app.query_one('#filter', Input)
    if filter_input.value:
        filter_input.value = ''
        app._cancel_filter_timer()
        app._render_results()
        changed = True
    log = app.query_one('#log', RichLog)
    if log.lines:
        log.clear()
        changed = True
    session.converter.history = session.history
    session.converter.cleaned = 0
    session.converter.convert_calls = 0
    session.converter.reset_calls = 0
    if app._rows or app.query_one('#results', DataTable).rows:
        app._load_history_rows()
        changed = True
    if app.theme != session.theme:
        app.theme = session.theme
        changed = True
    app._refresh_theme_label()
    app._mounted = True
    if profile == 'no_ffmpeg':
        app._runtime_ready = False
        _MARKED['no_ffmpeg'].reset_mock()
        app._maybe_prompt_install()
        if _PROMPT_FLAG['prompt']:
            await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
        else:
            await wait_until(pilot, lambda: not isinstance(app.screen, InstallFFmpegModal))
        changed = True
    else:
        app._runtime_ready = True
    if changed:
        await settle(pilot)


@asynccontextmanager
async def _app(size=(120, 40)):
    """进入共享默认会话（``size`` 仅为兼容旧调用；会话统一 120×40）"""
    del size
    session = await _host().acquire('default', _make_default_session)
    # 用例代码必须跑在 App 的 contextvars 里（active_app / active_message_pump）：
    # 否则弹窗挂载、reactive 回调里取 self.app 会抛 LookupError。
    with session.app._context():
        await _reset_shared_app(session)
        yield session.app, session.pilot, session.converter


@asynccontextmanager
async def _app_no_ffmpeg(prompt: bool = True):
    """进入共享「缺 FFmpeg」会话（``prompt=False`` 覆盖「不弹窗」分支）"""
    _PROMPT_FLAG['prompt'] = prompt
    session = await _host().acquire('no_ffmpeg', _make_missing_ffmpeg_session)
    with session.app._context():
        await _reset_shared_app(session, 'no_ffmpeg')
        yield session.app, session.pilot, session.converter, _MARKED['no_ffmpeg']


def tearDownModule():
    """模块结束后卸载共享 App（事件循环与日志桥接不泄漏到其它测试模块）"""
    _HOST.stop()


class TestTuiLayout(_TuiCase):
    """布局 = Header + 左栏配置 + 右栏(进度 + 日志/结果 TabbedContent) + Footer"""

    async def test_header_footer_and_body(self):
        async with _app() as (app, pilot, _converter):
            self.assertIsNotNone(app.query_one(Header))
            self.assertIsNotNone(app.query_one(Footer))
            self.assertIsNotNone(app.query_one('#body'))
            self.assertIsNotNone(app.query_one('#sidebar'))
            self.assertIsNotNone(app.query_one('#main'))

    async def test_right_column_progress_and_tabs(self):
        async with _app() as (app, pilot, _converter):
            self.assertIsInstance(app.query_one('#progress', ProgressBar), ProgressBar)
            tabs = app.query_one('#tabs', TabbedContent)
            panes = {pane.id for pane in app.query('TabPane')}
            self.assertEqual(panes, {'pane-log', 'pane-result'})
            self.assertIsNotNone(tabs)
            self.assertIsInstance(app.query_one('#log', RichLog), RichLog)
            self.assertIsInstance(app.query_one('#results', DataTable), DataTable)

    async def test_left_column_config_widgets(self):
        async with _app() as (app, pilot, _converter):
            for selector in (
                '#media-type', '#input-file', '#format', '#resolution',
                '#fps', '#quality', '#bitrate', '#codec', '#preset',
                '#output-dir', '#btn-convert', '#btn-cancel', '#btn-batch',
                '#btn-preview',
            ):
                self.assertIsNotNone(app.query_one(selector), selector)
            self.assertTrue(app.query_one('#btn-cancel', Button).disabled)

    async def test_sidebar_content_scrollable_and_not_clipped(self):
        """回归：左栏参数组曾因容器 height: 1fr 溢出，导致下方选项框被压盖/截断"""
        async with _app(size=(120, 40)) as (app, pilot, _converter):
            sidebar = app.query_one('#sidebar')
            self.assertGreater(
                sidebar.virtual_size.height, sidebar.size.height,
                '侧栏内容高于视口时必须可滚动（容器高度不能是 1fr）',
            )
            self.assertGreater(sidebar.max_scroll_y, 0)

            video = app.query_one('#video-params')
            output_dir = app.query_one('#output-dir')
            button_row = app.query_one('#btn-row')
            self.assertGreaterEqual(output_dir.region.y, video.region.bottom)
            self.assertGreater(button_row.region.y, output_dir.region.y)

            # 侧栏内所有可见控件都必须落在侧栏宽度内（不能被右边界截断）
            from textual.widgets import Select as _Select
            for widget in list(sidebar.query(_Select)) + list(sidebar.query(Input)):
                if widget.display and widget.region.width > 0:
                    self.assertLessEqual(
                        widget.region.right, sidebar.region.right,
                        f'{widget.id} 超出侧栏右边界（会被截断）',
                    )

            # 滚到底部后按钮可在视口内显示（等布局刷新，而不是固定 sleep）
            sidebar.scroll_end(animate=False)
            await wait_until(
                pilot, lambda: button_row.region.width > 0 and button_row.region.y >= 0
                and button_row.region.bottom <= app.size.height)
            self.assertGreaterEqual(button_row.region.y, 0)
            self.assertLessEqual(button_row.region.bottom, app.size.height)

    async def test_param_selects_have_labels(self):
        """回归：音频格式/码率等下拉框只显示「自动」，用户分不清是哪一项"""
        async with _app(size=(120, 40)) as (app, pilot, _converter):
            for selector in (
                '#lbl-codec', '#lbl-preset', '#lbl-v-audio-codec',
                '#lbl-v-audio-bitrate', '#lbl-rotate',
                '#lbl-a-audio-codec', '#lbl-a-audio-bitrate',
            ):
                label = app.query_one(selector, Label)
                self.assertIsNotNone(label, selector)

            # 标签必须紧邻对应下拉框（同一父容器且位于其上方）
            def _check_pair(label_id: str, select_id: str) -> None:
                label = app.query_one(label_id, Label)
                select = app.query_one(select_id, Select)
                self.assertIs(label.parent, select.parent, label_id)
                self.assertGreater(select.region.height, 0, select_id)
                self.assertLess(label.region.y, select.region.y, label_id)

            _check_pair('#lbl-v-audio-codec', '#v-audio-codec')
            _check_pair('#lbl-v-audio-bitrate', '#v-audio-bitrate')

            # 音频页的标签：切到「音频」媒体类型后再检查（否则控件隐藏、区域为 0）
            app.query_one('#media-type', Select).value = 'audio'

            def _audio_labels_laid_out() -> bool:
                pairs = (
                    ('#lbl-a-audio-codec', '#a-audio-codec'),
                    ('#lbl-a-audio-bitrate', '#a-audio-bitrate'),
                )
                for label_id, select_id in pairs:
                    label = app.query_one(label_id, Label)
                    select = app.query_one(select_id, Select)
                    if select.region.height <= 0 or label.region.y >= select.region.y:
                        return False
                return True

            await wait_until(pilot, _audio_labels_laid_out)
            _check_pair('#lbl-a-audio-codec', '#a-audio-codec')
            _check_pair('#lbl-a-audio-bitrate', '#a-audio-bitrate')

    async def test_action_buttons_not_clipped(self):
        """回归：「批量」按钮曾被侧栏右边界截断（4 个按钮挤一行放不下）"""
        async with _app(size=(120, 40)) as (app, pilot, _converter):
            sidebar = app.query_one('#sidebar')
            sidebar.scroll_end(animate=False)
            # 等最后一个按钮完成布局（不再固定 sleep 0.3s）
            await wait_until(
                pilot, lambda: app.query_one('#btn-preview', Button).region.width > 0
                and app.query_one('#btn-preview', Button).region.bottom <= app.size.height)
            for button_id in ('#btn-convert', '#btn-cancel', '#btn-batch', '#btn-preview'):
                button = app.query_one(button_id, Button)
                self.assertTrue(button.display, button_id)
                self.assertGreater(button.region.width, 0, button_id)
                self.assertLessEqual(
                    button.region.right, sidebar.region.right,
                    f'{button_id} 超出侧栏右边界（按钮文字会被截断）',
                )
                self.assertGreaterEqual(button.region.y, 0)
                self.assertLessEqual(button.region.bottom, app.size.height)

    async def test_console_gate_closed_while_running(self):
        """App 运行期间控制台日志闸门必须是关闭的（否则日志会覆盖界面）"""
        async with _app() as (app, pilot, _converter):
            self.assertFalse(log_bridge.is_console_enabled())

    async def test_runtime_ready_flag_set(self):
        """后台初始化完成后置位 runtime_ready（探测前置条件）"""
        async with _app() as (app, pilot, _converter):
            await wait_until(pilot, lambda: app._runtime_ready)
            self.assertTrue(app._runtime_ready)

    async def test_bindings_declared(self):
        # BINDINGS 现在是 Binding 对象（为了用 show=False 控制 Footer 显示）
        actions = {
            binding.action if hasattr(binding, 'action') else binding[1]
            for binding in MediaConverterTUI.BINDINGS
        }
        for action in (
            'convert', 'cancel', 'batch', 'preview', 'probe',
            'detect_crop', 'focus_filter', 'refresh_history', 'about', 'quit',
        ):
            self.assertIn(action, actions)


class TestTuiInteractions(_TuiCase):
    """交互行为"""

    async def test_media_type_switch(self):
        async with _app() as (app, pilot, _converter):
            # 默认视频：视频参数可见、图片/音频参数隐藏
            self.assertTrue(app.query_one('#video-params').display)
            self.assertFalse(app.query_one('#image-params').display)
            self.assertFalse(app.query_one('#audio-params').display)

            app.query_one('#media-type', Select).value = 'image'
            await settle(pilot)
            self.assertFalse(app.query_one('#video-params').display)
            self.assertTrue(app.query_one('#image-params').display)
            self.assertIn(app.query_one('#format', Select).value, ('jpg', 'png', 'webp', 'bmp'))

            app.query_one('#media-type', Select).value = 'audio'
            await settle(pilot)
            self.assertTrue(app.query_one('#audio-params').display)
            self.assertIn(app.query_one('#format', Select).value,
                          ('mp3', 'wav', 'aac', 'flac', 'ogg', 'wma', 'm4a'))

    async def test_custom_resolution_toggles_size_row(self):
        async with _app() as (app, pilot, _converter):
            self.assertFalse(app.query_one('#size-row').display)
            app.query_one('#resolution', Select).value = 'custom'
            await settle(pilot)
            self.assertTrue(app.query_one('#size-row').display)

    async def test_results_table_and_filter(self):
        async with _app() as (app, pilot, _converter):
            table = app.query_one('#results', DataTable)
            app._append_result('10:00:00', 'alpha.mp4', 'MP4', 'alpha_converted.mp4')
            app._append_result('10:01:00', 'beta.mp4', 'MKV', 'beta_converted.mkv')
            await wait_until(pilot, lambda: len(table.rows) == 2)

            app.query_one('#filter', Input).value = 'alpha'
            await wait_until(pilot, lambda: len(table.rows) == 1)

            app.query_one('#filter', Input).value = ''
            await wait_until(pilot, lambda: len(table.rows) == 2)
            self.assertEqual(len(table.rows), 2)

    async def test_filter_focus_action(self):
        async with _app() as (app, pilot, _converter):
            app.action_focus_filter()
            await settle(pilot)
            self.assertEqual(app.focused.id, 'filter')
            self.assertEqual(app.query_one('#tabs', TabbedContent).active, 'pane-result')

    async def test_progress_pct_and_eta_not_blocked_by_progress_line(self):
        """progress → pct → eta 连发时，progress 不能把 pct / eta 一起节流掉"""
        async with _app() as (app, pilot, _converter):
            app._mode = 'single'
            app._last_progress_post.clear()
            # core/converter.py 每条进度行依次回调 on_progress → on_progress_pct → on_eta
            app._post('progress', 'frame=1 time=00:00:01.000')
            app._post('pct', 42)
            app._post('eta', '00:01')
            await settle(pilot)
            # 共用时间戳的旧实现里进度条整场停在 0、ETA 永远为空
            self.assertEqual(app._progress_bar().progress, 42)
            self.assertIn('00:01', str(app.query_one('#eta', Static).content))
            # 同类事件仍按 100ms 节流（保持原有抑制高频重绘的行为）
            app._post('pct', 43)
            await settle(pilot)
            self.assertEqual(app._progress_bar().progress, 42)

    async def test_worker_thread_updates_ui_via_call_from_thread(self):
        """后台线程经 _post → call_from_thread 写入日志面板"""
        async with _app() as (app, pilot, _converter):
            errors = []

            def worker():
                try:
                    app._post('log_line', 'from-worker-thread-XYZ')
                except Exception as exc:  # noqa: BLE001 - 记录线程内异常供断言
                    errors.append(exc)

            thread = threading.Thread(target=worker)
            thread.start()
            # call_from_thread 会等待事件循环处理，因此不能先 join（会死锁），
            # 而是让事件循环转起来，线程自然结束
            log = app.query_one('#log', RichLog)

            def rendered():
                return ''.join(str(line) for line in log.lines)

            await wait_until(pilot, lambda: 'from-worker-thread-XYZ' in rendered())
            # call_from_thread 的返回值要等事件循环再转一圈才回传；这里必须在协程里
            # 等线程自己退出，不能直接 join——join 会阻塞会话事件循环，反而让线程
            # 卡在 future.result() 直到 join 超时。
            await wait_until(pilot, lambda: not thread.is_alive())
            thread.join(timeout=1)
            self.assertFalse(errors, f'工作线程投递异常: {errors}')
            self.assertIn('from-worker-thread-XYZ', rendered())

    async def test_probe_blocked_while_initializing(self):
        """初始化未完成时按 i 只提示，不启动探测（避免 ffprobe 未就绪静默失败）"""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'clip.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app._runtime_ready = False
                app.query_one('#input-file', Input).value = str(source)
                with patch('tui.app.probe_file') as probe:
                    app.action_probe()
                    await settle(pilot)
                self.assertFalse(probe.called)
                self.assertEqual(app._file_info, {})

    async def test_probe_switches_media_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'clip.mp3'
            source.write_bytes(b'')
            info = {
                'valid': True, 'codec': 'mp3', 'width': 0, 'height': 0,
                'duration': 3.2, 'size_mb': 0.1, 'bitrate': 192_000, 'fps': 0,
            }
            async with _app() as (app, pilot, _converter):
                app._runtime_ready = True
                app.query_one('#input-file', Input).value = str(source)
                with patch('tui.app.probe_file', return_value=info):
                    app.action_probe()
                    await wait_until(pilot, lambda: bool(app._file_info))
                self.assertEqual(app._media_type, 'audio')
                self.assertEqual(app._file_info.get('codec'), 'mp3')
                self.assertIn('mp3', str(app.query_one('#file-info', Static).content))

    async def test_probe_missing_file_warns(self):
        async with _app() as (app, pilot, _converter):
            app.query_one('#input-file', Input).value = 'C:/definitely/missing.mp4'
            app.action_probe()
            await settle(pilot)
            self.assertEqual(app._file_info, {})


class TestTuiFlows(_TuiCase):
    """转换 / 批量 / 取消 / 预览 / 覆盖确认"""

    async def test_convert_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                with patch('tui.app.run_conversion', return_value=True) as run:
                    app.action_convert()
                    await wait_until(pilot, lambda: not app._busy and run.called)
                self.assertTrue(run.called)
                self.assertFalse(app._busy)
                self.assertIsNone(app._mode)
                self.assertIsNone(app._pending_request)
                self.assertGreaterEqual(len(app.query_one('#results', DataTable).rows), 1)

    async def test_start_convert_resets_cancellation_before_dispatch(self):
        """取消授权必须在 UI 线程、派发 worker 之前完成（P0-2）。"""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, converter):
                app.query_one('#input-file', Input).value = str(source)
                seen = {}

                def fake_run(_converter, _request, _events=None):
                    seen['reset_calls'] = converter.reset_calls
                    return True

                with patch('tui.app.run_conversion', side_effect=fake_run):
                    app.action_convert()
                    await wait_until(pilot, lambda: 'reset_calls' in seen and not app._busy)
                self.assertGreaterEqual(seen['reset_calls'], 1)

    async def test_batch_start_resets_cancellation_before_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, converter):
                seen = {}

                def fake_batch(_converter, _requests, _events=None, **_kwargs):
                    seen['reset_calls'] = converter.reset_calls
                    return (1, 1)

                with patch('tui.app.run_batch', side_effect=fake_batch):
                    app._on_batch_text(str(source))
                    await wait_until(pilot, lambda: 'reset_calls' in seen and not app._busy)
                self.assertGreaterEqual(seen['reset_calls'], 1)

    async def test_batch_queue_cancelled_when_cancel_precedes_queue_ready(self):
        """队列创建前已按取消：回填队列时必须补取消，不能继续提交任务。"""
        async with _app() as (app, pilot, _converter):
            app._mode = 'batch'
            app._cancel_requested = True
            queue = MagicMock()
            queue.is_paused.return_value = True
            app._set_batch_queue(queue)
            queue.cancel.assert_called_once()
            self.assertFalse(app._batch_paused)

    async def test_convert_requires_existing_input(self):
        async with _app() as (app, pilot, _converter):
            app.query_one('#input-file', Input).value = ''
            app.action_convert()
            await settle(pilot)
            self.assertFalse(app._busy)
            self.assertIsNone(app._pending_request)

    async def test_convert_busy_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                app._busy = True
                with patch('tui.app.run_conversion', return_value=True) as run:
                    app.action_convert()
                    await settle(pilot)
                self.assertFalse(run.called)
                app._busy = False

    async def test_overwrite_modal_rename(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            target = Path(tmp) / 'a_converted.mp4'
            target.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                app.action_convert()
                await wait_until(pilot, lambda: isinstance(app.screen, OverwriteModal))
                await wait_until(
                    pilot, lambda: app.screen.query_one('#rename', Button).region.width > 0)
                self.assertIsInstance(app.screen, OverwriteModal)
                with patch('tui.app.run_conversion', return_value=True) as run:
                    await pilot.click('#rename')
                    await wait_until(pilot, lambda: run.called)
                self.assertTrue(run.called)
                request = run.call_args.args[1]
                self.assertTrue(request.output_file.endswith('_1.mp4'))

    async def test_overwrite_modal_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            target = Path(tmp) / 'a_converted.mp4'
            target.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                app.action_convert()
                await wait_until(pilot, lambda: isinstance(app.screen, OverwriteModal))
                await pilot.press('escape')
                await wait_until(
                    pilot, lambda: not isinstance(app.screen, OverwriteModal))
                self.assertIsNone(app._pending_request)
                self.assertFalse(app._busy)

    async def test_cancel_when_idle_does_not_cleanup(self):
        async with _app() as (app, pilot, converter):
            app.action_cancel()
            await settle(pilot)
            self.assertEqual(converter.cleaned, 0)

    async def test_cancel_when_busy_cleans_up_in_thread(self):
        async with _app() as (app, pilot, converter):
            app._busy = True
            app._mode = 'single'
            app.action_cancel()
            await wait_until(pilot, lambda: converter.cleaned > 0)
            self.assertGreaterEqual(converter.cleaned, 1)
            self.assertTrue(app._cancel_requested)
            app._busy = False

    async def test_preview_pushes_command_modal(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                app.action_preview()
                await wait_until(pilot, lambda: isinstance(app.screen, CommandModal))
                self.assertIsInstance(app.screen, CommandModal)
                await pilot.press('escape')
                await wait_until(
                    pilot, lambda: not isinstance(app.screen, CommandModal))
                self.assertNotIsInstance(app.screen, CommandModal)

    async def test_batch_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for name in ('a.mp4', 'b.mp4'):
                path = Path(tmp) / name
                path.write_bytes(b'')
                files.append(str(path))
            async with _app() as (app, pilot, _converter):
                with patch('tui.app.run_batch', return_value=(2, 2)) as run:
                    app._on_batch_text('\n'.join(files))
                    await wait_until(pilot, lambda: run.called and not app._busy)
                self.assertTrue(run.called)
                self.assertEqual(app._batch_total, 2)
                self.assertFalse(app._busy)
                self.assertEqual(app.query_one('#progress', ProgressBar).total, 2)

    async def test_batch_without_valid_files(self):
        async with _app() as (app, pilot, _converter):
            with patch('tui.app.run_batch', return_value=(0, 0)) as run:
                app._on_batch_text('C:/definitely/missing.mp4')
                await settle(pilot)
            self.assertFalse(run.called)
            self.assertFalse(app._busy)

    async def test_batch_cancelled_task_shows_cancelled(self):
        """队列对运行中取消回 None：结果表显示「已取消」，不能算失败"""
        async with _app() as (app, pilot, _converter):
            app._batch_total = 2
            app._apply_event('task_done', 1, 'a.mp4', None)
            app._apply_event('task_done', 2, 'b.mp4', False)
            await wait_until(
                pilot, lambda: len(app.query_one('#results', DataTable).rows) == 2)
            table = app.query_one('#results', DataTable)
            # 后插入的行置顶：index 0 是失败项，index 1 是被取消项
            self.assertIn('失败', str(table.get_row_at(0)[3]))
            self.assertIn('已取消', str(table.get_row_at(1)[3]))

    async def test_detect_crop_fills_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                app.action_detect_crop()
                await wait_until(pilot, lambda: app.query_one('#crop-w', Input).value == '1280')
                self.assertEqual(app.query_one('#crop-w', Input).value, '1280')
                self.assertEqual(app.query_one('#crop-h', Input).value, '720')

    async def test_batch_modal_composes(self):
        async with _app() as (app, pilot, _converter):
            app.action_batch()
            await wait_until(pilot, lambda: isinstance(app.screen, BatchModal))
            self.assertIsInstance(app.screen, BatchModal)
            await pilot.press('escape')
            await wait_until(pilot, lambda: not isinstance(app.screen, BatchModal))
            self.assertNotIsInstance(app.screen, BatchModal)

    async def test_running_state_disables_buttons(self):
        async with _app() as (app, pilot, _converter):
            app._set_running(True)
            await settle(pilot)
            self.assertTrue(app.query_one('#btn-convert', Button).disabled)
            self.assertFalse(app.query_one('#btn-cancel', Button).disabled)
            app._set_running(False)
            await settle(pilot)
            self.assertFalse(app.query_one('#btn-convert', Button).disabled)
            self.assertTrue(app.query_one('#btn-cancel', Button).disabled)


class TestTuiFfmpegSetup(_TuiCase):
    """FFmpeg 缺失时的检测 / 询问 / winget 安装流程"""

    async def test_missing_ffmpeg_prompts_install_once(self):
        """本机与内置都没有时弹一次安装询问，并先落盘「已询问」"""
        async with _app_no_ffmpeg() as (app, pilot, _converter, marked):
            await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
            self.assertIsInstance(app.screen, InstallFFmpegModal)
            self.assertFalse(app._runtime_ready)
            self.assertIn('asked', [call.args[0] for call in marked.call_args_list])

    async def test_skip_marks_skipped(self):
        """选择跳过后记录状态（只提醒一次）"""
        async with _app_no_ffmpeg() as (app, pilot, _converter, marked):
            await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
            await pilot.press('escape')
            await wait_until(
                pilot, lambda: 'skipped' in [call.args[0] for call in marked.call_args_list])
            self.assertIn('skipped', [call.args[0] for call in marked.call_args_list])
            self.assertFalse(app._runtime_ready)

    async def test_install_choice_runs_worker_and_becomes_ready(self):
        """选择安装 → 后台安装 → 成功后进入就绪状态（安装按钮仅 Windows 提供）"""
        # auto_install_supported() 还要求本机有 winget：CI runner 上没有，
        # 这里一并 patch（winget 探测本身由 test_ffmpeg_setup 覆盖）
        with windows_platform(), \
                patch('tui.modals_install.auto_install_supported', return_value=True):
            async with _app_no_ffmpeg() as (app, pilot, _converter, marked):
                await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
                result = dict(BOOTSTRAP_OK)
                result['installed'] = True
                with patch('tui.app.install_ffmpeg', return_value=result) as install:
                    await wait_until(
                        pilot, lambda: app.screen.query_one('#install', Button).region.width > 0)
                    await pilot.click('#install')
                    await wait_until(
                        pilot, lambda: install.called and not app._installing_ffmpeg)
                self.assertTrue(install.called)
                self.assertIn('install', [call.args[0] for call in marked.call_args_list])
                self.assertTrue(app._runtime_ready)

    async def test_install_failure_keeps_not_ready(self):
        """安装失败时不进入就绪状态，也不崩溃（安装按钮仅 Windows 提供）"""
        with windows_platform(), \
                patch('tui.modals_install.auto_install_supported', return_value=True):
            async with _app_no_ffmpeg() as (app, pilot, _converter, _marked):
                await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
                failure = {'installed': False, 'ok': False, 'ffmpeg': None,
                           'source': None, 'gpu_type': None, 'gpu_name': ''}
                with patch('tui.app.install_ffmpeg', return_value=failure):
                    await wait_until(
                        pilot, lambda: app.screen.query_one('#install', Button).region.width > 0)
                    await pilot.click('#install')
                    await wait_until(pilot, lambda: not app._installing_ffmpeg)
                self.assertFalse(app._installing_ffmpeg)
                self.assertFalse(app._runtime_ready)

    async def test_no_prompt_when_disabled(self):
        """winget 不可用 / 已询问过时不弹窗"""
        async with _app_no_ffmpeg(prompt=False) as (app, pilot, _converter, marked):
            await settle(pilot)
            self.assertNotIsInstance(app.screen, InstallFFmpegModal)
            self.assertFalse(app._runtime_ready)
            self.assertEqual(marked.call_args_list, [])

    async def test_convert_blocked_while_installing(self):
        """安装期间禁止起转换任务"""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                app._installing_ffmpeg = True
                with patch('tui.app.run_conversion', return_value=True) as run:
                    app.action_convert()
                    await settle(pilot)
                self.assertFalse(run.called)
                app._installing_ffmpeg = False


class TestTuiStdio(unittest.TestCase):
    """入口 stdio 准备：三平台都切 UTF-8（不再只在 Windows 执行）"""

    @staticmethod
    def _stream():
        """可记录 reconfigure 调用的假输出流"""
        class _Stream:
            def __init__(self):
                self.calls = []

            def reconfigure(self, **kwargs):
                self.calls.append(kwargs)

        return _Stream()

    def test_prepare_stdio_runs_on_posix(self):
        entry = _load_entry_module()
        out, err = self._stream(), self._stream()
        with patch.object(sys, 'stdout', out), patch.object(sys, 'stderr', err), \
                patch.object(sys, 'platform', 'linux'):
            entry._prepare_stdio()
        self.assertEqual(out.calls, [{'encoding': 'utf-8', 'errors': 'replace'}])
        self.assertEqual(err.calls, [{'encoding': 'utf-8', 'errors': 'replace'}])

    def test_prepare_stdio_runs_on_macos(self):
        entry = _load_entry_module()
        out, err = self._stream(), self._stream()
        with patch.object(sys, 'stdout', out), patch.object(sys, 'stderr', err), \
                patch.object(sys, 'platform', 'darwin'):
            entry._prepare_stdio()
        self.assertEqual(len(out.calls), 1)
        self.assertEqual(len(err.calls), 1)

    def test_prepare_stdio_runs_on_windows(self):
        """Windows 行为不变（仍切 UTF-8）"""
        entry = _load_entry_module()
        out, err = self._stream(), self._stream()
        with patch.object(sys, 'stdout', out), patch.object(sys, 'stderr', err), \
                patch.object(sys, 'platform', 'win32'):
            entry._prepare_stdio()
        self.assertEqual(len(out.calls), 1)
        self.assertEqual(len(err.calls), 1)

    def test_prepare_stdio_ignores_unsupported_streams(self):
        """不支持 reconfigure / 已关闭的流被静默跳过（LANG=C、管道重定向）"""
        entry = _load_entry_module()

        class _Bad:
            def reconfigure(self, **kwargs):
                raise ValueError('closed')

        class _NoReconfigure:
            pass

        with patch.object(sys, 'stdout', _Bad()), \
                patch.object(sys, 'stderr', _NoReconfigure()):
            entry._prepare_stdio()  # 不应抛异常


class TestTuiPlatformBranches(_TuiCase):
    """非 Windows 分支：安装提示、命令预览、ASCII 符号、构建类型"""

    async def test_posix_install_modal_has_no_winget_button(self):
        """Linux/macOS 询问窗不提供自动安装按钮，只展示包管理器命令"""
        with _posix(), patch.object(pc, 'package_manager', return_value='brew'):
            async with _app_no_ffmpeg() as (app, pilot, _converter, _marked):
                await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
                modal = app.screen
                await wait_until(pilot, lambda: modal.query_one('#skip', Button).display)
                with self.assertRaises(NoMatches):
                    modal.query_one('#install', Button)
                self.assertTrue(modal.query_one('#skip', Button).display)
                command = str(modal.query_one('#install-cmd', Static).content)
                self.assertIn('brew install ffmpeg', command)
                hint = str(modal.query_one('#install-hint', Static).content)
                self.assertIn('ffmpeg', hint)
                self.assertNotIn('winget', command.lower())

    async def test_posix_skip_does_not_start_winget(self):
        """跳过安装只记录状态，不启动任何安装任务"""
        with _posix(), patch.object(pc, 'package_manager', return_value='apt'), \
                patch('tui.app.install_ffmpeg') as install:
            async with _app_no_ffmpeg() as (app, pilot, _converter, marked):
                await wait_until(pilot, lambda: isinstance(app.screen, InstallFFmpegModal))
                await pilot.press('escape')
                await wait_until(
                    pilot, lambda: 'skipped' in [c.args[0] for c in marked.call_args_list])
                self.assertIn('skipped', [c.args[0] for c in marked.call_args_list])
                self.assertFalse(install.called)

    async def test_posix_start_install_is_refused(self):
        """即使被调用也不启动安装线程，改为在日志里给命令"""
        async with _app() as (app, pilot, _converter):
            with _posix(), patch.object(pc, 'package_manager', return_value='apt'), \
                    patch('tui.app.install_ffmpeg') as install:
                app._start_ffmpeg_install()
                await settle(pilot)
            self.assertFalse(install.called, '非 Windows 平台不得启动安装线程')
            self.assertFalse(app._installing_ffmpeg)
            rendered = ''.join(str(line) for line in app.query_one('#log', RichLog).lines)
            self.assertIn('apt-get', rendered)

    async def test_posix_preview_uses_shell_join(self):
        """非 Windows 用 shlex 安全引用（$ 与反引号不会被 shell 展开）"""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'a.mp4'
            source.write_bytes(b'')
            command = ['ffmpeg', '-i', 'a b.mp4', '$HOME/out.mp4', '`x`.mp4']
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                with _posix(), patch('tui.app.command_preview', return_value=command):
                    app.action_preview()
                    await wait_until(pilot, lambda: isinstance(app.screen, CommandModal))
                    await wait_until(
                        pilot, lambda: app.screen.query_one('#cmd-text', Static).content)
                self.assertIsInstance(app.screen, CommandModal)
                text = str(app.screen.query_one('#cmd-text', Static).content)
                self.assertIn("'$HOME/out.mp4'", text)
                self.assertIn("'a b.mp4'", text)
                self.assertIn("'`x`.mp4'", text)

    async def test_ascii_symbols_env_switches_prefix(self):
        """MEDIACONVERTER_ASCII=1 时日志前缀用 x / ! 代替 ✖ / ⚠"""
        async with _app() as (app, pilot, _converter):
            with patch.dict(os.environ, {'MEDIACONVERTER_ASCII': '1'}):
                app._write_log_level('error', 'boom-ascii')
                app._write_log_level('warning', 'warn-ascii')
            await settle(pilot)
            rendered = ''.join(str(line) for line in app.query_one('#log', RichLog).lines)
            self.assertIn('x boom-ascii', rendered)
            self.assertIn('! warn-ascii', rendered)
            self.assertNotIn('✖', rendered)

    async def test_default_symbols_unchanged(self):
        """默认行为不变：仍用 ✖ / ⚠ 前缀"""
        async with _app() as (app, pilot, _converter):
            os.environ.pop('MEDIACONVERTER_ASCII', None)
            app._write_log_level('error', 'boom-default')
            await settle(pilot)
            rendered = ''.join(str(line) for line in app.query_one('#log', RichLog).lines)
            self.assertIn('✖ boom-default', rendered)

    def test_build_kind_text_posix_hides_installed(self):
        """非 Windows 不显示「安装版」（Inno Setup 判定是 Windows 专有）"""
        with tempfile.TemporaryDirectory() as tmp:
            info = updater.BuildInfo(
                ui='tui', variant='full', frozen=True, installed=True,
                program_dir=Path(tmp), exe_path=Path(tmp) / 'MediaConverterTUI',
            )
            configure_language('zh')
            with _posix():
                kind = _build_kind_text(info)
            self.assertIn('便携版', kind)
            self.assertNotIn('安装版', kind)
            with patch.object(pc, 'IS_WINDOWS', True):
                self.assertIn('安装版', _build_kind_text(info))

    async def test_gpu_report_shows_encoder_on_new_platforms(self):
        """macOS / Linux：GPU 日志额外显示实际硬件编码器"""
        async with _app() as (app, pilot, _converter):
            app._write_gpu_report({'gpu_status': {
                'usable': True, 'hardware_type': 'apple',
                'hardware_name': 'Apple M2', 'encoder': 'h264_videotoolbox',
            }})
            await settle(pilot)
            rendered = ''.join(str(line) for line in app.query_one('#log', RichLog).lines)
            self.assertIn('Apple M2', rendered)
            self.assertIn('h264_videotoolbox', rendered)

    async def test_gpu_report_windows_log_unchanged(self):
        """Windows 日志逐字不变：不追加编码器行"""
        async with _app() as (app, pilot, _converter):
            app._write_gpu_report({'gpu_status': {
                'usable': True, 'hardware_type': 'nvidia',
                'hardware_name': 'RTX 3060', 'encoder': 'h264_nvenc',
            }})
            await settle(pilot)
            rendered = ''.join(str(line) for line in app.query_one('#log', RichLog).lines)
            self.assertIn('GPU 加速: RTX 3060', rendered)
            self.assertNotIn('h264_nvenc', rendered)

    def test_gpu_summary_new_platform_labels(self):
        """新平台（Apple / VAAPI）无具体型号时用中英成对厂商标签"""
        name, usable = MediaConverterTUI._gpu_summary({
            'ok': True, 'gpu_type': 'vaapi', 'gpu_name': '',
            'gpu_status': {'usable': True, 'hardware_type': 'vaapi',
                           'encoder': 'h264_vaapi'},
        })
        self.assertTrue(usable)
        self.assertEqual(name, 'VAAPI 硬件编码')

        name, usable = MediaConverterTUI._gpu_summary({
            'ok': True, 'gpu_type': 'apple', 'gpu_name': '',
            'gpu_status': {'usable': True, 'hardware_type': 'apple',
                           'encoder': 'h264_videotoolbox'},
        })
        self.assertTrue(usable)
        self.assertEqual(name, 'Apple (VideoToolbox)')

    def test_gpu_summary_windows_labels_unchanged(self):
        """Windows 展示名与旧版一致（仍为厂商大写名，不变成编码器名）"""
        name, usable = MediaConverterTUI._gpu_summary({
            'ok': True, 'gpu_type': 'nvidia', 'gpu_name': '',
            'gpu_status': {'usable': True, 'hardware_type': 'nvidia',
                           'encoder': 'h264_nvenc'},
        })
        self.assertTrue(usable)
        self.assertEqual(name, 'NVIDIA')

    def test_ffmpeg_missing_text_platform(self):
        """缺 FFmpeg 的阶段文案不再硬编码 ffmpeg.exe"""
        # 该方法只读模块级平台常量，不需要真正的 App 实例（避免启动副作用）
        with _posix():
            text = MediaConverterTUI._ffmpeg_missing_text(None)
            self.assertIn('请先安装', text)
            self.assertNotIn('ffmpeg.exe', text)
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc, 'FFMPEG_EXE', 'ffmpeg.exe'):
            self.assertIn('ffmpeg.exe', MediaConverterTUI._ffmpeg_missing_text(None))


class TestTuiNewFeatures(_TuiCase):
    """主题切换 / 历史回放 / 队列暂停恢复 / GPU 高级参数。"""

    async def test_theme_toggle_persists_and_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            pref = Path(tmp) / 'theme.pref'
            with patch('tui.app._theme_pref_path', return_value=pref):
                async with _app() as (app, pilot, _converter):
                    start = app.theme
                    app.action_toggle_theme()
                    await settle(pilot)
                    self.assertNotEqual(app.theme, start)
                    self.assertEqual(pref.read_text(encoding='utf-8'), app.theme)
                    app.action_toggle_theme()
                    await settle(pilot)
                    self.assertEqual(app.theme, start)

    async def test_history_replay_restores_all_params(self):
        record = {
            'file': 'D:/media/clip.mp4',
            'format': 'mkv',
            'output': 'D:/media/out/clip_converted.mkv',
            'time': '2026-12-07 10:00:00',
            'options': {
                'width': 1280, 'height': 720, 'fps': 30, 'quality': 20,
                'codec': 'libx265', 'preset': 'slow', 'use_gpu': True,
                'rate_control': 'vbr', 'lookahead': 24,
                'start_time': '00:00:05', 'trim_duration': '10',
                'audio_codec': 'aac', 'audio_bitrate': '128k',
            },
        }
        async with _app() as (app, pilot, converter):
            converter.history = SimpleNamespace(get_recent=lambda count=20: [record])
            app._load_history_rows()
            await settle(pilot)
            table = app.query_one('#results', DataTable)
            table.move_cursor(row=0)
            app.action_replay_history()
            await settle(pilot)
            self.assertEqual(app.query_one('#input-file', Input).value, record['file'])
            self.assertEqual(app.query_one('#format', Select).value, 'mkv')
            self.assertEqual(app.query_one('#width', Input).value, '1280')
            self.assertEqual(app.query_one('#height', Input).value, '720')
            self.assertEqual(app.query_one('#quality', Input).value, '20')
            self.assertEqual(app.query_one('#rate-control', Select).value, 'vbr')
            self.assertEqual(app.query_one('#lookahead', Input).value, '24')
            self.assertEqual(app.query_one('#rotate', Select).value, '')

    async def test_batch_queue_pause_resume_toggle(self):
        class FakeQueue:
            def __init__(self):
                self.paused = False

            def pause(self):
                self.paused = True

            def resume(self):
                self.paused = False

            def is_paused(self):
                return self.paused

        async with _app() as (app, pilot, _converter):
            queue = FakeQueue()
            app._mode = 'batch'
            app._batch_queue = queue
            app._batch_paused = False
            app.action_toggle_pause()
            await settle(pilot)
            self.assertTrue(queue.paused)
            self.assertTrue(app._batch_paused)
            app.action_toggle_pause()
            await settle(pilot)
            self.assertFalse(queue.paused)
            self.assertFalse(app._batch_paused)
            app._mode = None
            app._batch_queue = None

    async def test_batch_modal_reorders_lines(self):
        async with _app() as (app, pilot, _converter):
            app.action_batch()
            await wait_until(pilot, lambda: isinstance(app.screen, BatchModal))
            modal = app.screen
            self.assertIsInstance(modal, BatchModal)
            await wait_until(pilot, lambda: modal.query_one('#batch-input').display)
            area = modal.query_one('#batch-input')
            area.text = 'a.mp4\nb.mp4'
            area.move_cursor((0, 0))
            modal._move_line(1)
            self.assertEqual(area.text, 'b.mp4\na.mp4')
            modal._move_line(-1)
            self.assertEqual(area.text, 'a.mp4\nb.mp4')
            await pilot.press('escape')
            await settle(pilot)

    async def test_preset_save_refresh_and_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'presets.json'
            with patch.object(preset_store, 'presets_path', return_value=path):
                preset_store.save_preset(
                    'TUI预设', 'video',
                    {'width': 1920, 'height': 1080, 'quality': 18,
                     'rate_control': 'vbr', 'lookahead': 12},
                    output_format='mp4')
                async with _app() as (app, pilot, _converter):
                    try:
                        app._refresh_presets(reload=True)
                        await settle(pilot)
                        self.assertEqual(app._preset_choices[0]['name'], 'TUI预设')
                        app.query_one('#quality', Input).value = '40'
                        app.query_one('#rate-control', Select).value = ''
                        app._apply_selected_preset()
                        await settle(pilot)
                        self.assertEqual(app.query_one('#format', Select).value, 'mp4')
                        self.assertEqual(app.query_one('#width', Input).value, '1920')
                        self.assertEqual(app.query_one('#height', Input).value, '1080')
                        self.assertEqual(app.query_one('#quality', Input).value, '18')
                        self.assertEqual(app.query_one('#rate-control', Select).value, 'vbr')
                        self.assertEqual(app.query_one('#lookahead', Input).value, '12')
                    finally:
                        # 清掉用例注入的临时预设，避免污染共享会话后续用例
                        app._all_presets = []
                        app._refresh_presets()

    async def test_gpu_advanced_fields_present(self):
        async with _app() as (app, pilot, _converter):
            self.assertIsNotNone(app.query_one('#rate-control', Select))
            self.assertIsNotNone(app.query_one('#lookahead', Input))
            self.assertIsNotNone(app.query_one('#preset-scheme', Select))
            self.assertIsNotNone(app.query_one('#btn-pause', Button))
            self.assertIsNotNone(app.query_one('#btn-theme', Button))


if __name__ == '__main__':
    unittest.main()
