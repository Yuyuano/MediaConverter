#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 审查修复回归（P1 10 条 + P2 21 条 + 启动清理 / 自检开关）

与 ``tests/test_tui_app.py`` / ``tests/test_tui_update.py`` 一样走
``tests/fakes.py`` 的共享 App 会话（``AppHost`` + ``wait_until`` / ``settle``）：
交互用例复用同一个 headless App，需要验证「启动那一刻」的用例才新建 App。

覆盖映射见 ``docs/reviews/2026-12-21-audit-tui.md``；更新弹窗的 #4/#5/#14 回归在
``tests/test_tui_update.py::TestUpdateReviewFixes``。
"""

import asyncio
import hashlib
import importlib.util
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from textual.widgets import (  # noqa: E402
    Button,
    DataTable,
    Input,
    RichLog,
    Select,
    Static,
    TabbedContent,
)
from textual.widgets._select import InvalidSelectValueError  # noqa: E402

from core import export_plan, paths as app_paths, presets as preset_store  # noqa: E402
from core import platform_compat as pc  # noqa: E402
from core import sprites, updater  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from tui import i18n, ui_helpers, worker  # noqa: E402
from tui.app import (  # noqa: E402
    AboutModal,
    CommandModal,
    ConfirmModal,
    InstallFFmpegModal,
    MediaConverterTUI,
    OverwriteModal,
    TextPromptModal,
)
from tui.i18n import configure_language, reset_language  # noqa: E402
from tests.fakes import (  # noqa: E402
    AppHost,
    FakeConverter,
    TuiAppCase,
    close_screens,
    restore_screen_state,
    settle,
    snapshot_screen_state,
    wait_until,
)

UPDATE_ENV = 'MEDIACONVERTER_NO_UPDATE_CHECK'

BOOTSTRAP_OK = {
    'ok': True, 'ffmpeg': 'ffmpeg.exe', 'source': 'system',
    'gpu_type': None, 'gpu_name': '',
}


def _snapshot_tree(root: Path):
    """记录目录树内每个条目的类型 / mtime / 大小 / 哈希（自检无副作用断言用）。"""
    entries = []
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root).as_posix()
        info = path.stat()
        if path.is_dir():
            entries.append((rel, 'dir', info.st_mtime_ns))
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append((rel, 'file', info.st_mtime_ns, info.st_size, digest))
    return entries


# ==================== 共享 App 会话 ====================

_HOST = AppHost(name='tui-review-tests', size=(120, 40))
_SESSION_TMP = tempfile.TemporaryDirectory()
_SESSION_SETTINGS = updater.UpdateSettings.load(Path(_SESSION_TMP.name) / 'update.json')


def _host() -> AppHost:
    """共享会话宿主（首次使用时启动；模块结束后由 ``tearDownModule`` 卸载）"""
    return _HOST.start()


@asynccontextmanager
async def _make_session():
    """挂载共享 App（bootstrap 用假结果，避免真实探测 FFmpeg）"""
    converter = FakeConverter()
    app = MediaConverterTUI(converter=converter, update_settings=_SESSION_SETTINGS)
    with patch('tui.app.bootstrap', return_value=dict(BOOTSTRAP_OK)):
        async with app.run_test(size=_HOST.size) as pilot:
            await wait_until(pilot, lambda: app._runtime_ready)
            yield app, pilot, converter


async def _reset_app(session) -> None:
    """把共享 App 复位到刚启动时的状态（用例之间互不影响）"""
    app, pilot = session.app, session.pilot
    if len(app.screen_stack) > 1:
        await close_screens(app)
    if len(app.workers):
        await app.workers.wait_for_complete()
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
    app._pending_events.clear()
    app._pending_progress.clear()
    app._last_progress_post.clear()
    app._cancel_filter_timer()
    app._auto_check_started = True
    app._notified_versions.clear()
    app._set_running(False)
    if app._media_type != 'video' or not app.query_one('#video-params').display:
        app._apply_media_type('video')
    restore_screen_state(session.snapshot)
    tabs = app.query_one('#tabs', TabbedContent)
    if tabs.active != 'pane-log':
        tabs.active = 'pane-log'
    filter_input = app.query_one('#filter', Input)
    if filter_input.value:
        filter_input.value = ''
        app._cancel_filter_timer()
        app._render_results()
    log = app.query_one('#log', RichLog)
    if log.lines:
        log.clear()
    session.converter.history = session.history
    session.converter.ffmpeg_path = 'ffmpeg.exe'
    session.converter.ffprobe_path = 'ffprobe.exe'
    session.converter.cleaned = 0
    session.converter.convert_calls = 0
    session.converter.reset_calls = 0
    session.converter.reset_owners.clear()
    if app._rows or app.query_one('#results', DataTable).rows:
        app._load_history_rows()
    if app.theme != session.theme:
        app.theme = session.theme
    app._mounted = True
    app._runtime_ready = True
    await settle(pilot)


@asynccontextmanager
async def _app():
    """进入共享 App 会话"""
    session = await _host().acquire('default', _make_session)
    with session.app._context():
        await _reset_app(session)
        yield session.app, session.pilot, session.converter


@asynccontextmanager
async def _fresh_app(app: MediaConverterTUI):
    """新建一个 headless App（验证启动 / 卸载行为；调用方负责 patch 依赖）"""
    async with app.run_test(size=_HOST.size) as pilot:
        with app._context():
            yield app, pilot


def tearDownModule():
    """模块结束后卸载共享 App 并清理会话级临时设置"""
    _HOST.stop()
    _SESSION_TMP.cleanup()


class _ReviewCase(TuiAppCase, unittest.TestCase):
    """所有 TUI 审查回归用例的基类：固定中文界面、关闭自动检查"""

    host = _HOST

    def setUp(self):
        self._previous_env = os.environ.get(UPDATE_ENV)
        os.environ[UPDATE_ENV] = '1'
        reset_language()
        configure_language('zh')

    def tearDown(self):
        if self._previous_env is None:
            os.environ.pop(UPDATE_ENV, None)
        else:
            os.environ[UPDATE_ENV] = self._previous_env
        reset_language()


def _convert_request(**overrides) -> worker.ConvertRequest:
    """单文件请求（供完成回调测试用）"""
    values = dict(
        input_file='a.mp4', media_type='video', output_format='mp4',
        options={}, output_file='a_converted.mp4',
    )
    values.update(overrides)
    return worker.ConvertRequest(**values)


def _phase_text(app) -> str:
    return str(app.query_one('#phase', Static).content)


def _log_text(app) -> str:
    return ''.join(str(line) for line in app.query_one('#log', RichLog).lines)


def _info_text(app) -> str:
    return str(app.query_one('#file-info', Static).content)


# ==================== P1 #1 Static markup ====================


class TestStaticMarkup(_ReviewCase):
    """远程 / 用户文本不得进入 markup=True 的 Static（P1 TUI #1）"""

    async def test_dynamic_statics_render_brackets_literally(self):
        async with _app() as (app, pilot, _converter):
            app._set_text('#file-info', '[red]bad[/red]')
            app._set_text('#phase', '[FIX] ready')
            app._set_text('#eta', '[1] ETA')
            app._mode = 'single'
            app._apply_event('progress', '[hevc @ 0x1] frame=1')
            await settle(pilot)
            self.assertEqual(str(app.query_one('#file-info', Static).content), '[red]bad[/red]')
            self.assertEqual(str(app.query_one('#phase', Static).content), '[FIX] ready')
            self.assertEqual(str(app.query_one('#eta', Static).content), '[1] ETA')
            self.assertEqual(
                str(app.query_one('#ffmpeg-line', Static).content), '[hevc @ 0x1] frame=1')

            # 覆盖确认窗：路径里的 [ ] 原样显示
            app.push_screen(OverwriteModal('C:/tmp/[FIX] clip.mp4'))
            await wait_until(pilot, lambda: isinstance(app.screen, OverwriteModal))
            await wait_until(
                pilot,
                lambda: bool(str(
                    app.screen.query_one('#overwrite-path', Static).content)))
            self.assertEqual(
                str(app.screen.query_one('#overwrite-path', Static).content),
                'C:/tmp/[FIX] clip.mp4',
            )
            await pilot.press('escape')
            await wait_until(pilot, lambda: not isinstance(app.screen, OverwriteModal))

            # 命令预览：FFmpeg filter 参数里的 [hevc @ 0x…] 原样显示
            command = 'ffmpeg -i in.mp4 -vf "[hevc @ 0x1]scale=1280:720" out.mp4'
            app.push_screen(CommandModal(command))
            await wait_until(pilot, lambda: isinstance(app.screen, CommandModal))
            await wait_until(
                pilot,
                lambda: bool(str(app.screen.query_one('#cmd-text', Static).content)))
            self.assertEqual(
                str(app.screen.query_one('#cmd-text', Static).content), command)
            await pilot.press('escape')
            await wait_until(pilot, lambda: not isinstance(app.screen, CommandModal))

            # 关于窗：检查失败信息里的 [ERR] 原样显示
            app.push_screen(AboutModal(app._update_settings, app._build_info))
            await wait_until(pilot, lambda: isinstance(app.screen, AboutModal))
            modal = app.screen
            modal._result = updater.UpdateCheckResult(
                False, APP_VERSION, error='[ERR] 断网')
            modal._refresh_update_status()
            await settle(pilot)
            self.assertIn(
                '[ERR]', str(modal.query_one('#about-update', Static).content))
            await pilot.press('escape')
            await wait_until(pilot, lambda: not isinstance(app.screen, AboutModal))


# ==================== P1 #2 InvalidSelectValueError ====================


class TestSelectValues(_ReviewCase):
    """历史 / 预设回放遇到未知 Select 值不能抛未捕获异常（P1 TUI #2）"""

    async def test_apply_record_with_unknown_select_values_does_not_raise(self):
        # 确认修复前提：InvalidSelectValueError 不是 ValueError 子类
        self.assertFalse(issubclass(InvalidSelectValueError, ValueError))
        async with _app() as (app, pilot, _converter):
            record = {
                'file': 'C:/media/old.mp4', 'format': 'xyz', 'media_type': 'video',
                'options': {
                    'codec': 'oldcodec', 'preset': 'bogus', 'rate_control': 'nope',
                    'audio_codec': 'bad', 'rotate': '45', 'audio_bitrate': '999k',
                },
            }
            app._apply_record(record)  # 不应抛 InvalidSelectValueError
            await settle(pilot)
            self.assertEqual(app._media_type, 'video')
            self.assertIn(app.query_one('#format', Select).value, worker.FORMATS['video'])
            self.assertEqual(app.query_one('#input-file', Input).value, 'C:/media/old.mp4')

            # 媒体类型与格式不匹配（图片页带 mp4）：回退到图片可用格式
            app._apply_record({'file': 'x.mkv', 'format': 'mp4', 'media_type': 'image'})
            await settle(pilot)
            self.assertEqual(app._media_type, 'image')
            self.assertIn(app.query_one('#format', Select).value, worker.FORMATS['image'])

    async def test_apply_media_type_unknown_format_does_not_raise(self):
        async with _app() as (app, pilot, _converter):
            app._apply_media_type('not-a-media-type')
            await settle(pilot)
            self.assertEqual(app._media_type, 'video')
            self.assertIn(app.query_one('#format', Select).value, worker.FORMATS['video'])


# ==================== P1 #3 输出目录回退 ====================


class TestOutputDirFallback(_ReviewCase):
    """输出目录无效时真正回退源目录，UI 提示与实际一致（P1 TUI #3）"""

    async def test_single_convert_invalid_output_dir_falls_back_to_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'clip.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                app.query_one('#output-dir', Input).value = '../escape'
                with patch('tui.app.run_conversion', return_value=True) as run:
                    app.action_convert()
                    wait = await wait_until(
                        pilot, lambda: run.called and not app._busy)
                self.assertTrue(wait)
                request = run.call_args.args[1]
                self.assertEqual(request.output_dir, '')
                self.assertEqual(Path(request.output_file).parent, source.parent)
                self.assertIn('输出目录无效', _log_text(app))

    async def test_batch_invalid_output_dir_falls_back_to_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for name in ('a.mp4', 'b.mp4'):
                path = Path(tmp) / name
                path.write_bytes(b'')
                files.append(path)
            async with _app() as (app, pilot, _converter):
                app.query_one('#output-dir', Input).value = '../escape'
                with patch('tui.app.run_batch', return_value=(2, 2)) as run:
                    app._on_batch_text('\n'.join(str(p) for p in files))
                    wait = await wait_until(
                        pilot, lambda: run.called and not app._busy)
                self.assertTrue(wait)
                requests = run.call_args.args[1]
                self.assertEqual([r.output_dir for r in requests], ['', ''])
                self.assertTrue(
                    all(Path(worker.output_path(r)).parent == files[0].parent
                        for r in requests))
                self.assertIn('输出目录无效', _log_text(app))

    def test_build_options_validates_output_dir(self):
        converter = FakeConverter()
        invalid = worker.build_options(converter, worker.ConvertRequest(
            input_file='a.mp4', output_dir='../escape', options={}))
        self.assertFalse(invalid.output_dir)
        with tempfile.TemporaryDirectory() as tmp:
            valid = worker.build_options(converter, worker.ConvertRequest(
                input_file='a.mp4', output_dir=tmp, options={}))
            self.assertEqual(
                os.path.normcase(os.path.realpath(valid.output_dir)),
                os.path.normcase(os.path.realpath(tmp)),
            )


# ==================== P1 #7/#8/#9 探测与黑边检测 ====================


class TestProbeAndCropSafety(_ReviewCase):
    """探测 / 黑边检测的异常处理、互斥、陈旧守卫与不重跑 init"""

    async def test_probe_job_exception_is_reported_and_phase_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'clip.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                with patch('tui.app.probe_file', side_effect=RuntimeError('boom')):
                    app.action_probe()
                    ready = await wait_until(
                        pilot, lambda: '无法读取媒体信息' in _phase_text(app))
                self.assertTrue(ready, f'探测异常后阶段未复位: {_phase_text(app)!r}')
                self.assertIn('无法读取媒体信息', _info_text(app))
                self.assertTrue(_info_text(app).startswith('✖'))

    async def test_probe_job_never_reinitializes_converter(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'clip.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, converter):
                converter.ffmpeg_path = None
                app._runtime_ready = True
                app.query_one('#input-file', Input).value = str(source)
                with patch.object(converter, 'init') as init_mock, \
                        patch('tui.app.probe_file') as probe:
                    app.action_probe()
                    ready = await wait_until(
                        pilot, lambda: '尚未就绪' in _phase_text(app))
                self.assertTrue(ready, f'未就绪提示缺失: {_phase_text(app)!r}')
                self.assertFalse(init_mock.called, '探测不得在后台线程重跑 converter.init()')
                self.assertFalse(probe.called)
                self.assertIn('尚未就绪', _info_text(app))

    async def test_detect_crop_job_exception_recovers_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'clip.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                with patch('tui.app.detect_crop', side_effect=RuntimeError('boom')):
                    app.action_detect_crop()
                    ready = await wait_until(
                        pilot, lambda: _phase_text(app) == '就绪')
                self.assertTrue(ready, f'黑边异常后阶段未复位: {_phase_text(app)!r}')
                self.assertEqual(app.query_one('#crop-w', Input).value, '')

    async def test_probe_and_crop_blocked_while_busy_or_modal(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'clip.mp4'
            source.write_bytes(b'')
            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(source)
                with patch('tui.app.probe_file') as probe, \
                        patch('tui.app.detect_crop') as crop:
                    app._busy = True
                    app.action_probe()
                    app.action_detect_crop()
                    await settle(pilot)
                    self.assertFalse(probe.called, '忙碌时不得探测')
                    self.assertFalse(crop.called, '忙碌时不得检测黑边')
                    app._busy = False
                    app._cancelling = False
                    app.push_screen(AboutModal(app._update_settings, app._build_info))
                    await wait_until(pilot, lambda: isinstance(app.screen, AboutModal))
                    app.action_probe()
                    app.action_detect_crop()
                    await settle(pilot)
                    self.assertFalse(probe.called, '模态窗打开时不得探测')
                    self.assertFalse(crop.called, '模态窗打开时不得检测黑边')
                    await pilot.press('escape')
                    await wait_until(pilot, lambda: not isinstance(app.screen, AboutModal))

    async def test_stale_crop_result_is_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / 'a.mp4'
            second = Path(tmp) / 'b.mp4'
            first.write_bytes(b'')
            second.write_bytes(b'')
            started = threading.Event()
            release = threading.Event()

            def slow_detect(_converter, _path):
                started.set()
                release.wait(5.0)
                return {'w': 111, 'h': 222, 'x': 0, 'y': 0}

            async with _app() as (app, pilot, _converter):
                app.query_one('#input-file', Input).value = str(first)
                with patch('tui.app.detect_crop', side_effect=slow_detect):
                    app.action_detect_crop()
                    self.assertTrue(await wait_until(pilot, started.is_set))
                    # 检测进行中用户换了输入文件：旧结果不能写入当前表单
                    app.query_one('#input-file', Input).value = str(second)
                    release.set()
                    ready = await wait_until(pilot, lambda: _phase_text(app) == '就绪')
                self.assertTrue(ready)
                self.assertEqual(app.query_one('#crop-w', Input).value, '')
                self.assertEqual(app.query_one('#crop-h', Input).value, '')

    async def test_stale_probe_result_is_discarded(self):
        async with _app() as (app, pilot, _converter):
            app.query_one('#input-file', Input).value = 'C:/now/b.mp4'
            app._on_probe_done('C:/old/a.mp4', {'valid': True, 'codec': 'h264'})
            await settle(pilot)
            self.assertEqual(app._file_info, {})


# ==================== P1 #6/#10 取消 / 强制退出 / winget 收尸 ====================


class TestCancelAndForceQuit(_ReviewCase):
    """取消去重、_deliver 兜底、强制退出与 winget 取消/收尸"""

    async def test_busy_quit_needs_second_press_and_force_quits(self):
        async with _app() as (app, pilot, converter):
            app._busy = True
            app._mode = 'single'
            with patch.object(app, 'exit') as exit_mock, \
                    patch.object(app, '_warn') as warn_mock:
                app.action_quit()
                self.assertFalse(exit_mock.called, '首次按 q 只提示，不退出')
                self.assertTrue(warn_mock.called)
                self.assertIn('强制退出', str(warn_mock.call_args.args[0]))
                app.action_quit()
            self.assertTrue(exit_mock.called, '3 秒内再次按 q 必须强制退出')
            self.assertGreaterEqual(converter.cleaned, 1, '强制退出需终止子进程')
            self.assertTrue(app._shutting_down)
            self.assertTrue(app._install_cancel_event.is_set())
            self.assertTrue(app._cancel_requested)

    async def test_force_quit_window_resets_when_task_finishes(self):
        async with _app() as (app, pilot, _converter):
            app._busy = True
            app._mode = 'single'
            with patch.object(app, 'exit') as exit_mock, \
                    patch.object(app, '_warn'):
                app.action_quit()
                self.assertGreater(app._force_quit_at, 0.0)
                app._on_convert_done(False, _convert_request())
                await settle(pilot)
            self.assertEqual(app._force_quit_at, 0.0, '任务结束应重置强制退出窗口')
            self.assertFalse(exit_mock.called)
            with patch.object(app, 'exit') as exit_mock:
                app.action_quit()  # 空闲时正常退出
            self.assertTrue(exit_mock.called)

    async def test_force_quit_cancels_batch_queue(self):
        async with _app() as (app, pilot, converter):
            queue = MagicMock()
            app._busy = True
            app._mode = 'batch'
            app._batch_queue = queue
            with patch.object(app, 'exit') as exit_mock, \
                    patch.object(app, '_warn'):
                app.action_quit()
                app.action_quit()
            queue.cancel.assert_called_once()
            self.assertTrue(exit_mock.called)
            self.assertGreaterEqual(converter.cleaned, 1)

    async def test_force_quit_during_install_sets_cancel_event(self):
        async with _app() as (app, pilot, converter):
            app._installing_ffmpeg = True
            with patch.object(app, 'exit') as exit_mock, \
                    patch.object(app, '_warn'):
                app.action_quit()
                self.assertFalse(exit_mock.called)
                self.assertFalse(app._install_cancel_event.is_set())
                app.action_quit()
            self.assertTrue(exit_mock.called)
            self.assertTrue(app._install_cancel_event.is_set(), '强制退出要通知 winget 取消')
            self.assertGreaterEqual(converter.cleaned, 1)

    async def test_action_cancel_is_deduplicated(self):
        async with _app() as (app, pilot, _converter):
            app._busy = True
            app._mode = 'single'
            with patch.object(app, '_cancel_job') as cancel_job:
                app.action_cancel()
                app.action_cancel()
                app.action_cancel()
            self.assertEqual(cancel_job.call_count, 1, '重复按 x 不得叠加 cleanup')
            self.assertTrue(app._cancelling)
            self.assertTrue(app._cancel_requested)
            app._on_convert_done(False, _convert_request())
            await settle(pilot)
            self.assertFalse(app._cancelling)
            self.assertFalse(app._cancel_requested)

    async def test_action_cancel_during_install_sets_winget_cancel_event(self):
        async with _app() as (app, pilot, converter):
            app._installing_ffmpeg = True
            with patch.object(app, '_cancel_job') as cancel_job:
                app.action_cancel()
                app.action_cancel()
            self.assertTrue(app._install_cancel_event.is_set())
            self.assertFalse(cancel_job.called)
            self.assertEqual(converter.cleaned, 0)
            self.assertIn('取消', _log_text(app))

    async def test_cancelled_install_finishes_as_warning(self):
        async with _app() as (app, pilot, _converter):
            app._installing_ffmpeg = True
            app._runtime_ready = False
            with patch.object(app, 'notify') as notify:
                app._on_install_finished({
                    'ok': False, 'installed': False, 'cancelled': True,
                    'ffmpeg': None, 'source': None, 'gpu_type': None, 'gpu_name': '',
                })
            self.assertFalse(app._installing_ffmpeg)
            self.assertTrue(notify.called)
            self.assertEqual(notify.call_args.kwargs.get('severity'), 'warning')
            self.assertIn('取消', str(notify.call_args.args[0]))
            self.assertIn('未找到 FFmpeg', _phase_text(app))

    async def test_deliver_swallows_cancelled_and_unexpected_errors(self):
        async with _app() as (app, pilot, _converter):
            for error in (asyncio.CancelledError(), RuntimeError('closed'),
                          AttributeError('gone'), ValueError('ui callback')):
                with patch.object(app, 'call_from_thread', side_effect=error):
                    app._deliver(app._apply_event, 'log', 'info', 'x')

    def test_install_ffmpeg_forwards_cancel_and_marks_cancelled(self):
        converter = FakeConverter()
        converter.ffmpeg_path = None
        cancel = threading.Event()
        cancel.set()
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch('core.ffmpeg_setup.install_ffmpeg_via_winget',
                      return_value=False) as winget:
            result = worker.install_ffmpeg(converter, worker.Events(), cancel=cancel)
        self.assertIs(winget.call_args.kwargs.get('cancel'), cancel)
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['installed'])
        self.assertFalse(result['ok'])

        converter2 = FakeConverter()
        converter2.ffmpeg_path = None
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch('core.ffmpeg_setup.install_ffmpeg_via_winget', return_value=False):
            result2 = worker.install_ffmpeg(converter2, worker.Events())
        self.assertFalse(result2['cancelled'], '没有取消事件时是普通失败')


# ==================== P2 #1/#2/#3/#4/#21 线程桥接与节流 ====================


class TestThreadBridge(_ReviewCase):
    """UI 线程判定 / 节流锁 / 尾包补发 / unmount 丢弃事件"""

    async def test_ui_thread_id_comes_from_textual_running_thread(self):
        async with _app() as (app, pilot, _converter):
            self.assertFalse(hasattr(app, '_ui_thread_id'))
            self.assertEqual(app._thread_id, threading.get_ident())
            errors = []

            def worker_post():
                try:
                    app._post('log_line', 'bg-thread-line-XYZ')
                except Exception as exc:  # noqa: BLE001 - 记录线程内异常供断言
                    errors.append(exc)

            thread = threading.Thread(target=worker_post)
            thread.start()
            self.assertTrue(await wait_until(
                pilot, lambda: 'bg-thread-line-XYZ' in _log_text(app)))
            await wait_until(pilot, lambda: not thread.is_alive())
            thread.join(timeout=1)
            self.assertFalse(errors)

    async def test_progress_throttle_state_is_lock_protected(self):
        async with _app() as (app, pilot, _converter):
            self.assertIsNotNone(getattr(app, '_progress_lock', None))
            errors = []

            def post(value):
                try:
                    app._post('pct', value)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=post, args=(10 + index,))
                       for index in range(8)]
            for thread in threads:
                thread.start()
            await wait_until(pilot, lambda: all(not t.is_alive() for t in threads))
            for thread in threads:
                thread.join(timeout=1)
            self.assertFalse(errors)
            self.assertIsInstance(app._last_progress_post.get('pct'), float)

    async def test_progress_tail_is_flushed_and_throttle_reset_on_start(self):
        async with _app() as (app, pilot, _converter):
            app._mode = 'single'
            app._busy = True
            app._reset_progress_throttle()
            app._post('progress', 'frame=1')
            app._post('pct', 42)
            app._post('eta', '00:01')
            app._post('pct', 43)   # 100ms 窗口内：暂存，不能丢
            app._post('eta', '00:02')
            await settle(pilot)
            self.assertEqual(app._progress_bar().progress, 42)
            app._on_convert_done(False, _convert_request())
            await settle(pilot)
            self.assertEqual(app._progress_bar().progress, 43, '尾部 pct 应补发')
            self.assertIn('00:02', str(app.query_one('#eta', Static).content))

            # 任务开始必须清空节流时间戳与待补发事件
            app._last_progress_post['pct'] = time.monotonic()
            app._pending_progress['pct'] = ('pct', (10,))
            with patch.object(app, '_convert_job') as job:
                app._start_convert(
                    worker.ConvertRequest(input_file='b.mp4', output_format='mp4'),
                    'b_converted.mp4',
                )
            self.assertEqual(app._last_progress_post, {})
            self.assertEqual(app._pending_progress, {})
            self.assertTrue(job.called)
            app._busy = False
            app._mode = None

    async def test_unmount_drops_pending_events(self):
        async with _app() as (app, pilot, _converter):
            app._mounted = False
            app._pending_events.clear()
            app._apply_event('log_line', 'before-close')
            self.assertEqual(len(app._pending_events), 1)
            app._shutting_down = True
            app._apply_event('log_line', 'after-close')
            self.assertEqual(len(app._pending_events), 1, '退出后事件必须丢弃')

    async def test_batch_progress_does_not_interleave_single_progress(self):
        async with _app() as (app, pilot, _converter):
            app._mode = 'batch'
            app._apply_event('progress', '[hevc @ 0x1] frame=2')
            app._apply_event('eta', 'ETA 0:10')
            await settle(pilot)
            self.assertEqual(str(app.query_one('#ffmpeg-line', Static).content), '')
            self.assertEqual(str(app.query_one('#eta', Static).content), '')
            app._mode = 'single'
            app._apply_event('progress', 'frame=3')
            app._apply_event('eta', 'ETA 0:05')
            await settle(pilot)
            self.assertEqual(
                str(app.query_one('#ffmpeg-line', Static).content), 'frame=3')
            self.assertIn('ETA 0:05', str(app.query_one('#eta', Static).content))


# ==================== P2 #5 结果表上限与过滤去抖 ====================


class TestResultsTable(_ReviewCase):
    """结果表上限 + 过滤去抖（P2 TUI #5）"""

    async def test_results_capped_and_filter_debounced(self):
        async with _app() as (app, pilot, _converter):
            table = app.query_one('#results', DataTable)
            with patch('tui.app._RESULT_ROW_LIMIT', 3):
                for index in range(5):
                    app._append_result(
                        f'10:0{index}:00', f'f{index}.mp4', 'MP4',
                        f'f{index}_out.mp4')
                await settle(pilot)
                self.assertEqual(len(app._rows), 3)
                self.assertEqual(len(table.rows), 3)
                self.assertEqual(app._rows[0][1], 'f4.mp4', '最新结果置顶')
                self.assertEqual(app._rows[-1][1], 'f2.mp4', '最旧结果被截断')

            app.query_one('#filter', Input).value = 'f4'
            await asyncio.sleep(0.01)
            self.assertEqual(len(table.rows), 3, '去抖窗口内不应立即全表重绘')
            self.assertTrue(await wait_until(pilot, lambda: len(table.rows) == 1))
            self.assertIsNone(app._filter_timer, '渲染后应清理去抖计时器')


# ==================== P2 #6/#7/#10/#11 worker 与后台 I/O ====================


class TestBackgroundIOAndWorker(_ReviewCase):
    """历史 / 预设 / 安装询问移出事件循环；回调 owner；批量 2 worker 契约"""

    async def test_history_refresh_runs_in_background(self):
        record = {
            'file': 'D:/media/clip.mp4', 'format': 'mkv',
            'output': 'D:/media/out/clip_converted.mkv',
            'time': '2026-12-07 10:00:00', 'options': {},
        }
        seen = []

        def fake_history(_converter, count=20):
            seen.append(threading.get_ident())
            return [record]

        async with _app() as (app, pilot, _converter):
            with patch('tui.app.history_rows', side_effect=fake_history), \
                    patch.object(app, 'notify') as notify:
                app.action_refresh_history()
                ready = await wait_until(
                    pilot, lambda: notify.called and len(app._rows) == 1)
            self.assertTrue(ready)
            self.assertTrue(seen and all(tid != app._thread_id for tid in seen),
                            '历史文件读取必须在后台线程')
            self.assertIn('历史记录已刷新', str(notify.call_args.args[0]))

    async def test_media_switch_uses_preset_cache_and_refreshes_once(self):
        async with _app() as (app, pilot, _converter):
            with patch('tui.app.preset_store.load_presets',
                       side_effect=AssertionError('切换媒体类型不应读盘')), \
                    patch.object(app, '_refresh_presets',
                                 wraps=app._refresh_presets) as refresh:
                app.query_one('#media-type', Select).value = 'image'
                await settle(pilot)
            self.assertEqual(app._media_type, 'image')
            self.assertEqual(refresh.call_count, 1, '切换媒体类型只刷新一次预设')

    async def test_install_prompt_detection_runs_in_background(self):
        seen = []

        def fake_prompt():
            seen.append(threading.get_ident())
            return False

        async with _app() as (app, pilot, _converter):
            with patch('tui.app.should_prompt_install', side_effect=fake_prompt), \
                    patch('tui.app.manual_install_hint', return_value=''):
                app._maybe_prompt_install()
                ready = await wait_until(
                    pilot, lambda: bool(seen) and not app._install_prompt_pending)
            self.assertTrue(ready)
            self.assertTrue(seen and seen[0] != app._thread_id,
                            'should_prompt_install（shutil.which + 状态文件）应在后台线程')

    def test_worker_callbacks_use_event_owner(self):
        converter = MagicMock()
        converter.ffmpeg_path = 'ffmpeg.exe'
        converter.convert.return_value = True
        events = worker.Events()
        worker.run_conversion(converter, _convert_request(), events)
        self.assertEqual(converter.set_callbacks.call_args.kwargs.get('owner'), id(events))
        self.assertEqual(converter.reset_callbacks.call_args.kwargs.get('owner'), id(events))

        converter2 = MagicMock()
        converter2.ffmpeg_path = 'ffmpeg.exe'
        converter2.convert.return_value = True
        converter2.get_default_opts.side_effect = lambda fmt, media_type='video': ConvertOptions()
        events2 = worker.Events()
        worker.run_batch(converter2, [_convert_request()], events2)
        self.assertEqual(converter2.set_callbacks.call_args.kwargs.get('owner'), id(events2))
        self.assertEqual(converter2.reset_callbacks.call_args.kwargs.get('owner'), id(events2))

        converter3 = MagicMock()
        converter3.ffmpeg_path = 'ffmpeg.exe'
        converter3.init.return_value = True
        events3 = worker.Events()
        with patch('tui.worker.detect_ffmpeg_info', return_value={'source': 'system'}):
            worker.bootstrap(converter3, events3)
        set_owner = converter3.set_callbacks.call_args.kwargs.get('owner')
        reset_owner = converter3.reset_callbacks.call_args.kwargs.get('owner')
        self.assertIsNotNone(set_owner)
        self.assertEqual(set_owner, reset_owner, 'bootstrap 的代理 events 也要按 owner 复位')

    def test_run_batch_keeps_two_workers_and_reports_queue(self):
        converter = MagicMock()
        converter.ffmpeg_path = 'ffmpeg.exe'
        seen = {}

        class FakeQueue:
            def __init__(self, conv, max_workers=2, on_task_done=None, on_all_done=None):
                seen['max_workers'] = max_workers
                seen['converter'] = conv

            def add_task(self, *args):
                seen['tasks'] = seen.get('tasks', 0) + 1
                return 1

            def process(self):
                seen['processed'] = True
                return [True]

        with patch('tui.worker.ConversionQueue', FakeQueue):
            result = worker.run_batch(
                converter, [_convert_request()], worker.Events(),
                on_queue=lambda queue: seen.setdefault('queue', queue),
            )
        self.assertEqual(seen['max_workers'], 2, '批量保持与 GUI 一致的 2 worker')
        self.assertEqual(seen['converter'], converter)
        self.assertTrue(seen.get('processed'))
        self.assertIn('queue', seen)
        self.assertEqual(result, (1, 1))


# ==================== P2 #8 预设导入 / 导出路径 ====================


class TestPresetPaths(_ReviewCase):
    """预设导入 / 导出：默认路径进 history/、存在性确认、路径校验（P2 TUI #8）"""

    async def test_export_default_path_and_overwrite_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            history_dir = Path(tmp) / 'history'
            history_dir.mkdir()
            target = history_dir / 'presets.json'
            target.write_text('{}', encoding='utf-8')
            async with _app() as (app, pilot, _converter):
                with patch.object(app_paths, 'history_dir', return_value=history_dir), \
                        patch('tui.app.preset_store.export_presets') as export:
                    app._export_presets()
                    await wait_until(
                        pilot,
                        lambda: isinstance(app.screen, TextPromptModal)
                        and app.screen.query_one('#prompt-input', Input).region.width > 0)
                    modal = app.screen
                    self.assertEqual(
                        modal.query_one('#prompt-input', Input).value, str(target),
                        '默认导出路径必须落在 history/presets.json，而不是 CWD')
                    await pilot.press('escape')
                    await wait_until(
                        pilot, lambda: not isinstance(app.screen, TextPromptModal))

                    # 目标已存在：先弹确认，取消不写盘
                    app._export_presets_to_prompt(str(target))
                    await wait_until(pilot, lambda: isinstance(app.screen, ConfirmModal))
                    await wait_until(
                        pilot,
                        lambda: app.screen.query_one('#confirm-ok', Button).region.width > 0)
                    self.assertFalse(export.called)
                    app.screen.query_one('#confirm-cancel', Button).press()
                    await wait_until(pilot, lambda: not isinstance(app.screen, ConfirmModal))
                    await settle(pilot)
                    self.assertFalse(export.called)

                    # 确认后才写盘
                    app._export_presets_to_prompt(str(target))
                    await wait_until(pilot, lambda: isinstance(app.screen, ConfirmModal))
                    await wait_until(
                        pilot,
                        lambda: app.screen.query_one('#confirm-ok', Button).region.width > 0)
                    app.screen.query_one('#confirm-ok', Button).press()
                    self.assertTrue(await wait_until(pilot, lambda: export.called))
                    export.assert_called_once_with(target)

                    # 非法路径（含 ..）不写盘
                    export.reset_mock()
                    app._export_presets_to_prompt('../evil.json')
                    await settle(pilot)
                    self.assertFalse(export.called)

    async def test_import_checks_file_existence_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'in.json'
            source.write_text('{"presets": []}', encoding='utf-8')
            missing = Path(tmp) / 'missing.json'
            async with _app() as (app, pilot, _converter):
                with patch('tui.app.preset_store.import_presets',
                           return_value=(2, 1)) as import_mock, \
                        patch.object(app, '_refresh_presets') as refresh, \
                        patch.object(app, 'notify') as notify:
                    app._import_presets_from_path(str(missing))
                    self.assertFalse(import_mock.called)
                    self.assertTrue(notify.called)
                    self.assertEqual(notify.call_args.kwargs.get('severity'), 'error')

                    notify.reset_mock()
                    app._import_presets_from_path(str(source))
                    import_mock.assert_called_once_with(source)
                    refresh.assert_called_once_with(reload=True)
                    self.assertIn('已导入', str(notify.call_args.args[0]))


# ==================== P2 #9/#18 模态拦截与按钮冒泡 ====================


class TestModalGuards(_ReviewCase):
    """模态窗打开时拦截 q/r/ctrl+r/t/z/f 与按钮冒泡（P2 TUI #9/#18）"""

    async def test_global_actions_blocked_while_modal_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            pref = Path(tmp) / 'theme.pref'
            async with _app() as (app, pilot, _converter):
                with patch('tui.app._theme_pref_path', return_value=pref), \
                        patch.object(app, 'exit') as exit_mock:
                    app.push_screen(AboutModal(app._update_settings, app._build_info))
                    await wait_until(pilot, lambda: isinstance(app.screen, AboutModal))
                    theme_before = app.theme
                    for action in ('quit', 'refresh_history', 'replay_history',
                                   'toggle_theme', 'toggle_pause', 'focus_filter'):
                        self.assertFalse(app.check_action(action, ()), action)
                    app.action_toggle_theme()
                    app.action_refresh_history()
                    app.action_toggle_pause()
                    app.action_replay_history()
                    app.action_focus_filter()
                    app.action_quit()
                    await settle(pilot)
                    for key in ('q', 't', 'r', 'z', 'ctrl+r', 'f'):
                        await pilot.press(key)
                    await settle(pilot)
                    self.assertEqual(app.theme, theme_before)
                    self.assertFalse(exit_mock.called)
                    self.assertIsInstance(app.screen, AboutModal)
                    self.assertFalse(pref.exists())
                await pilot.press('escape')
                await wait_until(pilot, lambda: not isinstance(app.screen, AboutModal))

    async def test_button_events_ignored_when_modal_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            pref = Path(tmp) / 'theme.pref'
            async with _app() as (app, pilot, _converter):
                with patch('tui.app._theme_pref_path', return_value=pref):
                    app.push_screen(AboutModal(app._update_settings, app._build_info))
                    await wait_until(pilot, lambda: isinstance(app.screen, AboutModal))
                    theme_before = app.theme
                    event = SimpleNamespace(
                        button=SimpleNamespace(id='btn-theme'), stop=MagicMock())
                    app.on_button_pressed(event)
                    await settle(pilot)
                    self.assertEqual(app.theme, theme_before)
                    event.stop.assert_not_called()
                    await pilot.press('escape')
                    await wait_until(pilot, lambda: not isinstance(app.screen, AboutModal))
                    event2 = SimpleNamespace(
                        button=SimpleNamespace(id='btn-theme'), stop=MagicMock())
                    app.on_button_pressed(event2)
                    await settle(pilot)
                    self.assertNotEqual(app.theme, theme_before)
                    event2.stop.assert_called_once()
                    app.action_toggle_theme()  # 还原主题
                    await settle(pilot)


# ==================== P2 #12/#13/#16/#17 文案与符号 ====================


class TestCopyAndSymbols(_ReviewCase):
    """英文界面去半中半英、重复日志过滤、ASCII 符号统一、死代码清理"""

    def test_localize_core_log_drops_half_chinese_reason_in_english(self):
        try:
            configure_language('zh')
            self.assertEqual(
                worker.localize_core_log('转换失败: 磁盘已满'), '转换失败: 磁盘已满')
            configure_language('en')
            self.assertIsNone(worker.localize_core_log('转换失败: 磁盘已满'))
            self.assertIsNone(worker.localize_core_log('错误: 权限不足'))
            self.assertEqual(
                worker.localize_core_log('转换失败: permission denied'),
                'Conversion failed: permission denied',
            )
            self.assertEqual(
                worker.localize_core_log('转换成功: D:/视频/a.mp4'),
                'Conversion complete: D:/视频/a.mp4',
                '路径里的中文是文件名，不按半中半英丢弃',
            )
            self.assertEqual(
                worker.localize_core_log('转换已取消'), 'Conversion cancelled')
        finally:
            configure_language('zh')

    def test_run_conversion_error_detail_not_half_chinese(self):
        try:
            configure_language('en')
            converter = MagicMock()
            converter.ffmpeg_path = 'ffmpeg.exe'
            converter.convert.side_effect = RuntimeError('磁盘已满')
            logs = []
            events = worker.Events(log=lambda level, msg: logs.append(msg))
            self.assertFalse(worker.run_conversion(
                converter, _convert_request(), events))
            self.assertTrue(any('see the log' in msg for msg in logs), logs)
            self.assertFalse(
                any(any('\u4e00' <= ch <= '\u9fff' for ch in msg) for msg in logs),
                logs,
            )
            configure_language('zh')
            logs.clear()
            self.assertFalse(worker.run_conversion(
                converter, _convert_request(), events))
            self.assertTrue(any('磁盘已满' in msg for msg in logs), logs)
        finally:
            configure_language('zh')

    def test_keep_log_record_filters_duplicate_success_and_cancel(self):
        def record(message):
            return logging.LogRecord(
                'MediaConverter', logging.INFO, __file__, 1, message, None, None)

        self.assertFalse(MediaConverterTUI._keep_log_record(
            record('转换成功: a.mp4 -> a_converted.mp4 (1.00 MB)')))
        self.assertFalse(MediaConverterTUI._keep_log_record(
            record('转换已取消，未写入历史记录')))
        self.assertFalse(MediaConverterTUI._keep_log_record(
            record('转换失败\n详情')))
        self.assertTrue(MediaConverterTUI._keep_log_record(record('FFmpeg: 9.1')))

    async def test_ascii_symbols_cover_results_and_file_info(self):
        async with _app() as (app, pilot, _converter):
            app.query_one('#input-file', Input).value = 'C:/missing-clip.mp4'
            with patch.dict(os.environ, {'MEDIACONVERTER_ASCII': '1'}):
                app._apply_event('task_done', 1, 'a.mp4', True)
                app._apply_event('task_done', 2, 'b.mp4', False)
                app._apply_event('task_done', 3, 'c.mp4', None)
                app._on_probe_done('C:/missing-clip.mp4',
                                   {'valid': False, 'reason': 'probe-failed'})
                await settle(pilot)
                self.assertEqual(app._rows[0][3], 'x 已取消')
                self.assertEqual(app._rows[1][3], 'x 失败')
                self.assertEqual(app._rows[2][3], '+ 完成')
                self.assertTrue(_info_text(app).startswith('x '))
            self.assertEqual(ui_helpers._symbol('ok'), '✔ ')
            self.assertEqual(ui_helpers._symbol('fail'), '✖ ')
            self.assertEqual(ui_helpers._symbol('warn'), '⚠ ')

    def test_dead_code_removed(self):
        self.assertFalse(hasattr(i18n, '_detect_windows_language'))
        self.assertFalse(hasattr(worker, '_gpu_display_name'))
        self.assertFalse(hasattr(worker, 'is_output_dir_valid'))


# ==================== P2 #19/#20 批量校验与路径空白 ====================


class TestInputValidation(_ReviewCase):
    """批量文本校验未知扩展名 / case 去重；路径输入不 strip（P2 TUI #19/#20）"""

    def test_batch_rejects_unknown_extension_and_dedupes_normcase(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / 'a.mp4'
            note = Path(tmp) / 'note.txt'
            video.write_bytes(b'')
            note.write_bytes(b'')
            text = f'{video}\n{note}\n'
            requests, invalid = worker.batch_requests_from_text(
                text, 'video', 'mp4', {})
            self.assertEqual([r.input_file for r in requests], [str(video)])
            self.assertEqual(invalid, [str(note)],
                             '未知扩展名必须进 invalid，不能放行')

            # Windows 大小写不敏感：同一路径的不同大小写只算一次
            with patch('os.path.normcase', side_effect=lambda value: str(value).lower()):
                requests2, invalid2 = worker.batch_requests_from_text(
                    f'{video}\n{str(video).upper()}\n', 'video', 'mp4', {})
            self.assertEqual(len(requests2), 1)
            self.assertEqual(invalid2, [])

    async def test_path_inputs_are_not_stripped_but_option_fields_are(self):
        async with _app() as (app, pilot, _converter):
            app.query_one('#input-file', Input).value = '  C:/media/clip.mp4  '
            app.query_one('#output-dir', Input).value = '  C:/out dir  '
            app.query_one('#quality', Input).value = ' 20 '
            await settle(pilot)
            self.assertEqual(app._input_path(), '  C:/media/clip.mp4  ')
            form = app._collect_form()
            self.assertEqual(form['input_file'], '  C:/media/clip.mp4  ')
            self.assertEqual(form['output_dir'], '  C:/out dir  ')
            self.assertEqual(form['options']['quality'], '20')


# ==================== P1 #15 初始化异常区分 / 启动清理 / 卸载 ====================


class TestStartupLifecycle(_ReviewCase):
    """初始化异常 ≠ 未找到 FFmpeg；后台启动 I/O；卸载清理；入口自检开关说明"""

    async def test_init_exception_not_reported_as_missing_ffmpeg(self):
        converter = FakeConverter()
        app = MediaConverterTUI(converter=converter, update_settings=_SESSION_SETTINGS)
        with patch('tui.app.bootstrap', side_effect=RuntimeError('boom')), \
                patch('tui.app.should_prompt_install') as prompt, \
                patch.object(MediaConverterTUI, 'notify') as notify:
            async with _fresh_app(app) as (running, pilot):
                ready = await wait_until(
                    pilot,
                    lambda: '初始化失败' in str(running.query_one('#phase', Static).content))
                self.assertTrue(ready)
                await settle(pilot)
                self.assertFalse(prompt.called, '初始化异常不得误报「未找到 FFmpeg」去询问安装')
                self.assertNotIsInstance(running.screen, InstallFFmpegModal)
                self.assertFalse(running._runtime_ready)
                self.assertTrue(notify.called)
                self.assertIn('初始化异常', str(notify.call_args.args[0]))

    async def test_mount_jobs_run_off_event_loop_and_unmount_cleans_up(self):
        converter = FakeConverter()
        app = MediaConverterTUI(converter=converter, update_settings=_SESSION_SETTINGS)
        history_threads = []
        preset_threads = []

        def fake_history(_converter, count=20):
            history_threads.append(threading.get_ident())
            return []

        def fake_presets():
            preset_threads.append(threading.get_ident())
            return []

        with patch('tui.app.bootstrap', return_value=dict(BOOTSTRAP_OK)), \
                patch('tui.app.history_rows', side_effect=fake_history), \
                patch('tui.app.preset_store.load_presets', side_effect=fake_presets):
            async with _fresh_app(app) as (running, pilot):
                ready = await wait_until(
                    pilot,
                    lambda: bool(history_threads) and bool(preset_threads)
                    and running._presets_loaded and running._runtime_ready)
                self.assertTrue(ready)
                self.assertTrue(
                    all(tid != running._thread_id for tid in history_threads),
                    'on_mount 的历史读取必须在后台线程')
                self.assertTrue(
                    all(tid != running._thread_id for tid in preset_threads),
                    'on_mount 的预设读取必须在后台线程')
                running._installing_ffmpeg = True
        self.assertTrue(app._shutting_down, '卸载后应进入 shutting_down 状态')
        self.assertTrue(app._install_cancel_event.is_set(), '卸载要通知 winget 取消')
        self.assertGreaterEqual(converter.cleaned, 1, '卸载需清理转换器子进程')


class TestEntryStartup(unittest.TestCase):
    """入口 tui.py：启动清理接线 + MC_TUI_SMOKE 自检开关语义（P2 构建 #1）"""

    @staticmethod
    def _load_entry():
        spec = importlib.util.spec_from_file_location(
            'tui_entry_review_under_test', ROOT / 'tui.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_cleanup_stale_runtime_calls_core_and_swallows_errors(self):
        entry = self._load_entry()
        with patch.object(export_plan, 'cleanup_stale', return_value=2) as subs, \
                patch.object(sprites, 'cleanup_stale', return_value=1) as sprite_cleanup:
            entry._cleanup_stale_runtime()
        subs.assert_called_once_with()
        sprite_cleanup.assert_called_once_with()
        with patch.object(export_plan, 'cleanup_stale', side_effect=OSError('denied')), \
                patch.object(sprites, 'cleanup_stale', side_effect=RuntimeError('boom')):
            entry._cleanup_stale_runtime()  # 清理失败不能阻止 TUI 启动

    def test_entry_wires_cleanup_and_documents_smoke_switch(self):
        source = (ROOT / 'tui.py').read_text(encoding='utf-8')
        main_source = source[source.index('def main() -> int:'):]
        smoke_gate = main_source.index("if os.environ.get('MC_TUI_SMOKE') == '1'")
        self.assertLess(
            smoke_gate, main_source.index('install_tui_logging()'),
            '自检必须在安装日志（创建/打开 history/converter.log）之前执行')
        self.assertLess(
            smoke_gate, main_source.index('_cleanup_stale_runtime()'),
            '自检必须在启动清理（可能删除 tmp/subs、tmp/sprites）之前执行')
        self.assertIn('退出码', source)
        self.assertIn('MEDIACONVERTER_NO_UPDATE_CHECK', source)

    def test_smoke_mode_leaves_data_root_untouched(self):
        """F-002：真实 TUI 自检不创建/修改/删除数据根内任何文件，也不做启动清理。"""
        entry = self._load_entry()
        with tempfile.TemporaryDirectory(prefix='mediaconverter-tui-smoke-') as tmp:
            root = Path(tmp)
            history = root / 'history'
            history.mkdir(parents=True)
            (history / 'converter.log').write_text('existing log\n', encoding='utf-8')
            (history / '.tui_theme_pref').write_text('textual-light', encoding='utf-8')
            (history / 'update.json').write_text('{"auto_check": false}', encoding='utf-8')
            (history / 'history.json').write_text('{"recent": []}', encoding='utf-8')
            (history / 'ffmpeg.sha256').write_text('deadbeef', encoding='utf-8')
            subs = root / 'tmp' / 'subs'
            subs.mkdir(parents=True)
            stale = subs / 'stale.srt'
            stale.write_text('stale', encoding='utf-8')
            sprites = root / 'tmp' / 'sprites' / 'old'
            sprites.mkdir(parents=True)
            old = 1_500_000_000.0
            for target in (stale, subs, sprites, sprites.parent, root / 'tmp'):
                os.utime(target, (old, old))

            before = _snapshot_tree(root)
            env = {'MC_TUI_SMOKE': '1', 'MEDIACONVERTER_NO_UPDATE_CHECK': '1'}
            with patch.object(app_paths, 'data_root', lambda: root), \
                    patch.dict(os.environ, env):
                self.assertEqual(entry.main(), 0)
            self.assertEqual(
                _snapshot_tree(root), before,
                'TUI 自检不得新增/修改/删除数据根内任何文件')
            self.assertTrue(stale.exists(), '自检不得删除 tmp/subs 残留')
            self.assertTrue(sprites.exists(), '自检不得删除 tmp/sprites 残留')


if __name__ == '__main__':
    unittest.main()
