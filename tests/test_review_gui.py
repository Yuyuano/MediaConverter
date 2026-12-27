# -*- coding: utf-8 -*-
"""GUI 域审查修复回归（P1 GUI 10 条 + P2 GUI 23 条中的关键行为）。

覆盖点与 ``docs/reviews/2026-12-21-audit-gui.md`` 一一对应：

* P1：快捷键绕过禁用按钮、命令预览 PlainText、分析陈旧守卫 + 切段停分析、
  ``_output_dir`` 纯解析 / 导出才建目录、KeyframeWorker/StreamsWorker 多源登记、
  关闭 / 更新前确认、InfoWorker 单飞初始化与并发限流、背景滑条防抖与壁纸解码
  上限、压缩路径异步 ffprobe、雪碧图 mtime 缓存键与清理；
* P2：timeline 前缀和与 pixmap 缓存清理、progress_panel 日志块上限 / 动画复用、
  对话框与 worker deleteLater、代理 ready 不 pop worker、重复 ffprobe 合并、
  静默异常日志 + worker 失败信号、PlainText / 转义、多段导出提示与源文件校验、
  裁剪对话框临时帧清理、crop_overlay 拖动中不重排、_pending_clip_adds 多位置、
  edit_page 拆分后的控制器兼容层、启动清理接线。
"""
import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QColor, QImage, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from core import proxy_cache  # noqa: E402
from core.app_settings import AppSettings  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from gui import anim  # noqa: E402
from gui.main_window import MainWindow  # noqa: E402
from gui.pages.convert_page import ConvertPage  # noqa: E402
from gui.pages.edit_page import EditPage  # noqa: E402
from gui.pages.settings_page import SettingsPage  # noqa: E402
from gui.widgets.background import BackgroundHost, _max_wallpaper_size  # noqa: E402
from gui.widgets.crop_overlay import CropOverlay  # noqa: E402
from gui.widgets.history_table import HistoryTable  # noqa: E402
from gui.widgets.progress_panel import ProgressPanel  # noqa: E402
from gui.widgets.timeline import TimelineClip, TimelineView  # noqa: E402
from gui.workers.edit_workers import KeyframeWorker  # noqa: E402
from gui.workers.info_worker import (  # noqa: E402
    InfoWorker, ensure_converter_initialized,
)
from isolation import DataRootIsolation, temp_data_root  # noqa: E402
import main as app_main  # noqa: E402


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


class _EditConverter:
    def __init__(self):
        self.ffmpeg_path = '/usr/bin/ffmpeg'
        self.ffprobe_path = '/usr/bin/ffprobe'
        self.history = MagicMock()
        self.cleanup = MagicMock()
        self.reset_cancellation = MagicMock()
        self.register_process = MagicMock()
        self.unregister_process = MagicMock()
        self.build_command = MagicMock(
            return_value=['ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4'])

    def get_default_opts(self, fmt, media_type='video'):
        return ConvertOptions(quality=23, preset='medium')

    def get_keyframes(self, path):
        return []


class _ConvertConverter:
    def __init__(self):
        self.ffmpeg_path = '/usr/bin/ffmpeg'
        self.cleanup = MagicMock()
        self.reset_cancellation = MagicMock()
        self.get_default_opts = MagicMock(return_value=ConvertOptions())
        self.build_command = MagicMock(
            return_value=['ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4'])
        self.get_file_summary = MagicMock(return_value={})


class _GuiBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-review-gui-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        anim.set_motion_enabled(False)
        self.addCleanup(anim.set_motion_enabled, None)
        self.converter = _EditConverter()
        self.page = EditPage(self.converter)
        self.addCleanup(self._destroy_page)
        # 不启动真实雪碧图 / 关键帧 / 轨道线程
        self.page._start_timeline_workers = MagicMock()
        # 代理 worker 用 mock（除专门验证代理生命周期的子类）
        if not getattr(self, '_real_proxy_worker_patch', False):
            self._proxy_worker_patcher = patch(
                'gui.pages.edit_controllers.ProxyWorker',
                return_value=MagicMock(name='ProxyWorker'))
            self._proxy_worker_patcher.start()
            self.addCleanup(self._proxy_worker_patcher.stop)

    def _destroy_page(self):
        try:
            self.page._preview_timer.stop()
            self.page._play_timer.stop()
            with temp_data_root():
                self.page.cleanup()
            self.page.deleteLater()
        except RuntimeError:
            pass

    # ── 辅助 ──
    def _load(self, duration=30.0):
        self.page._media_path = str(self.dir / 'clip.mp4')
        self.page._on_info_ready(self.page._media_path,
                                 {'valid': True, 'duration': duration})
        self.page._preview_timer.stop()

    def _add_clip(self, name='a.mp4', duration=10.0, width=1280,
                  height=720, fps=30.0, audio=True):
        path = str(self.dir / name)
        Path(path).write_bytes(b'x')
        self.page._pool_info[path] = {
            'valid': True, 'duration': duration, 'width': width,
            'height': height, 'fps': fps,
            'audio_codec': 'aac' if audio else '',
        }
        self.page.media_pool.add_paths([path])
        self.assertTrue(self.page._append_clip(path))
        return path


# ══════════════════════════════════════════════════════════
#  P1 GUI #1：快捷键不能绕过被禁用的按钮
# ══════════════════════════════════════════════════════════
class TestShortcutGuards(_GuiBase):

    def test_edit_export_shortcut_respects_disabled_button(self):
        self._load()
        self.page._start_export = MagicMock()
        self.page.converter_cleanup_for_new_task = MagicMock()
        self.page.btn_export.setEnabled(False)
        with patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_export()
        warning.assert_called_once()
        self.page._start_export.assert_not_called()
        self.page.converter_cleanup_for_new_task.assert_not_called()

    def test_edit_export_shortcut_respects_running_worker(self):
        self._load()
        self.page._start_export = MagicMock()
        self.page._worker = MagicMock(name='ConvertWorker')
        self.page._worker.isRunning.return_value = True
        with patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_export()
        warning.assert_called_once()
        self.page._start_export.assert_not_called()
        self.page._worker = None

    def test_convert_shortcut_respects_disabled_button(self):
        converter = _ConvertConverter()
        page = ConvertPage(converter, 'video')
        self.addCleanup(page.deleteLater)
        page._current_file = str(self.dir / 'clip.mp4')
        Path(page._current_file).write_bytes(b'x')
        page.select_format('mp4')
        page._start_convert = MagicMock()
        page.btn_convert.setEnabled(False)
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_convert()
        warning.assert_called_once()
        page._start_convert.assert_not_called()
        page.cleanup()

    def test_convert_shortcut_respects_running_worker(self):
        converter = _ConvertConverter()
        page = ConvertPage(converter, 'video')
        self.addCleanup(page.deleteLater)
        page._current_file = str(self.dir / 'clip.mp4')
        Path(page._current_file).write_bytes(b'x')
        page.select_format('mp4')
        page._start_convert = MagicMock()
        page._worker = MagicMock(name='ConvertWorker')
        page._worker.isRunning.return_value = True
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_convert()
        warning.assert_called_once()
        page._start_convert.assert_not_called()
        page._worker = None
        page.cleanup()


# ══════════════════════════════════════════════════════════
#  P1 GUI #2 / P2 GUI #15：命令预览与用户内容 PlainText
# ══════════════════════════════════════════════════════════
class TestPlainTextSafety(_GuiBase):

    def test_edit_command_preview_is_plain_text(self):
        self._load()
        self.converter.build_command = MagicMock(
            return_value=['ffmpeg', '-i', 'a<b>.mp4', 'out.mp4'])
        with patch('gui.pages.edit_page.QMessageBox') as box_cls:
            self.page._on_preview_command()
        box = box_cls.return_value
        box.setTextFormat.assert_called_once_with(Qt.TextFormat.PlainText)
        self.assertIn('a<b>.mp4', box.setText.call_args.args[0])

    def test_convert_command_preview_is_plain_text(self):
        converter = _ConvertConverter()
        page = ConvertPage(converter, 'video')
        self.addCleanup(page.deleteLater)
        page._current_file = str(self.dir / 'clip.mp4')
        Path(page._current_file).write_bytes(b'x')
        page.select_format('mp4')
        with patch('gui.pages.convert_page.QMessageBox') as box_cls:
            page._on_preview()
        box = box_cls.return_value
        box.setTextFormat.assert_called_once_with(Qt.TextFormat.PlainText)
        page.cleanup()

    def test_history_table_tooltip_escapes_rich_text(self):
        """F-012：历史文件路径（用户可控）放进 tooltip 前必须转义。"""
        history = MagicMock()
        history.get_recent.return_value = [{
            'time': '2026-12-27 10:00:00',
            'file': '/tmp/<b>clip</b><img src=x>.mp4',
            'format': 'mp4',
            'output': '/tmp/out.mp4',
        }]
        with patch('gui.widgets.history_table.get_theme', return_value=None):
            table = HistoryTable(history)
            self.addCleanup(table.deleteLater)
            tip = table.table.item(0, 1).toolTip()
        self.assertIn('&lt;b&gt;clip&lt;/b&gt;', tip)
        self.assertIn('&lt;img src=x&gt;.mp4', tip)
        self.assertNotIn('<b>', tip)
        self.assertNotIn('<img', tip)

    def test_output_preview_label_is_plain_text(self):
        converter = _ConvertConverter()
        page = ConvertPage(converter, 'video')
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.label_output_preview.textFormat(),
                         Qt.TextFormat.PlainText)
        page.cleanup()

    def test_convert_page_dialogs_are_deleted_after_exec(self):
        converter = _ConvertConverter()
        page = ConvertPage(converter, 'video')
        self.addCleanup(page.deleteLater)
        info_cls = MagicMock(name='InfoDialog')
        with patch('gui.dialogs.info_dialog.InfoDialog', info_cls):
            page._on_info_requested(str(self.dir / 'a.mp4'))
        info_cls.return_value.deleteLater.assert_called_once()
        crop_cls = MagicMock(name='CropDialog')
        crop_cls.return_value.exec.return_value = QDialog.DialogCode.Rejected
        page._current_file = str(self.dir / 'a.mp4')
        with patch('gui.dialogs.crop_dialog.CropDialog', crop_cls):
            page._on_box_crop('video')
        crop_cls.return_value.deleteLater.assert_called_once()
        batch_cls = MagicMock(name='BatchDialog')
        with patch('gui.dialogs.batch_dialog.BatchDialog', batch_cls):
            page._open_batch()
        batch_cls.return_value.deleteLater.assert_called_once()
        page.cleanup()


# ══════════════════════════════════════════════════════════
#  P1 GUI #3：分析结果陈旧守卫 + 切段停止分析
# ══════════════════════════════════════════════════════════
class TestAnalysisStaleGuard(_GuiBase):

    def _two_clips(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 8.0)
        return first, second

    def test_stale_analysis_result_is_ignored(self):
        first, second = self._two_clips()
        self.page._selected = 1
        self.page._media_path = second
        self.page._analysis_source = first
        self.page._analysis_selected = 0
        before = (self.page._model.start, self.page._model.end)
        self.page._on_analysis_done('auto_trim', (1.5, 5.0), '报告')
        self.assertEqual((self.page._model.start, self.page._model.end), before)
        self.assertNotIn('auto_trim', self.page._analysis_results)

    def test_current_analysis_result_applies(self):
        self._load(30.0)
        self.page._analysis_source = self.page._media_path
        self.page._analysis_selected = self.page._selected
        self.page._on_analysis_done('auto_trim', (1.5, 20.0), '报告')
        self.page._preview_timer.stop()
        self.assertAlmostEqual(self.page._model.start, 1.5)
        self.assertAlmostEqual(self.page._model.end, 20.0)

    def test_switching_clip_stops_running_analysis(self):
        first, second = self._two_clips()
        worker = MagicMock(name='AnalysisWorker')
        worker.isRunning.return_value = True
        worker.wait.return_value = True
        self.page._analysis_worker = worker
        self.page._analysis_source = first
        self.page._analysis_selected = 0
        self.page._select_sequence_clip(1)
        self.assertIsNone(self.page._analysis_worker)
        worker.cancel.assert_called_once()
        self.assertEqual(self.page._analysis_source, '')
        self.assertEqual(self.page._analysis_selected, -1)


# ══════════════════════════════════════════════════════════
#  P1 GUI #4：_output_dir 纯解析 vs 导出时建目录
# ══════════════════════════════════════════════════════════
class TestOutputDirSeparation(_GuiBase):

    def test_preview_does_not_create_directory(self):
        self._load()
        # Windows runner 的 %TEMP% 是 8.3 短路径，resolve_output_dir 返回 realpath；
        # 断言用解析后的真实路径（macOS /var → /private/var 同理）。
        target = (self.dir / 'exports' / 'nested').resolve()
        self.page.combo_output.setCurrentText(str(target))
        self.page._update_export_preview()
        self.assertFalse(target.exists())
        self.assertEqual(self.page._output_dir(), target)
        self.assertIn(str(target), self.page.label_output_preview.text())
        self.assertFalse(target.exists())

    def test_export_creates_directory(self):
        self._load()
        target = (self.dir / 'exports' / 'nested').resolve()
        self.page.combo_output.setCurrentText(str(target))
        self.page._start_export = MagicMock()
        self.page._on_export()
        self.assertTrue(target.is_dir())
        self.page._start_export.assert_called_once()
        output = self.page._start_export.call_args.args[0]
        self.assertEqual(Path(output).parent, target)
        self.assertEqual(self.page._start_export.call_args.args[1].output_dir,
                         str(target))

    def test_invalid_output_dir_falls_back_on_export(self):
        self._load()
        self.page.combo_output.setCurrentText(os.path.join('..', 'escape'))
        self.page._start_export = MagicMock()
        messages = []
        self.page.status_message.connect(messages.append)
        self.page._on_export()
        output = self.page._start_export.call_args.args[0]
        self.assertEqual(Path(output).parent.resolve(), self.dir.resolve())
        self.assertTrue(any('无效的输出目录' in m for m in messages))


# ══════════════════════════════════════════════════════════
#  P1 GUI #5 / P2 GUI #8 / #9：worker 生命周期与代理登记
# ══════════════════════════════════════════════════════════
class TestWorkerLifecycle(_GuiBase):

    def test_stop_worker_success_deletes_later(self):
        worker = MagicMock(name='Worker')
        worker.isRunning.return_value = True
        worker.wait.return_value = True
        self.assertIsNone(self.page._stop_worker(worker))
        worker.requestInterruption.assert_called_once()
        worker.deleteLater.assert_called_once()
        self.assertEqual(self.page._pending_workers, [])

    def test_timeout_parks_worker_for_finished(self):
        worker = MagicMock(name='Worker')
        worker.isRunning.return_value = True
        worker.wait.return_value = False
        patch('gui.pages.edit_page.logger')
        with patch('gui.pages.edit_page.logger'):
            self.assertIs(self.page._stop_worker(worker, 100), worker)
        self.assertIn(worker, self.page._pending_workers)
        self.assertEqual(worker.finished.connect.call_count, 2)
        self.page._release_pending_worker(worker)
        self.assertEqual(self.page._pending_workers, [])

    def test_keyframe_and_streams_workers_registered_per_source(self):
        factory = MagicMock(side_effect=lambda *a, **k: MagicMock(name='Worker'))
        with patch('gui.pages.edit_page.KeyframeWorker', factory), \
                patch('gui.pages.edit_page.StreamsWorker', factory):
            self.page._start_selected_workers(str(self.dir / 'a.mp4'))
            self.page._start_selected_workers(str(self.dir / 'b.mp4'))
        self.assertEqual(len(self.page._keyframe_workers), 2)
        self.assertEqual(len(self.page._streams_workers), 2)
        self.page._stop_preview_workers()
        self.assertEqual(self.page._keyframe_workers, {})
        self.assertEqual(self.page._streams_workers, {})
        self.assertEqual(factory.call_count, 4)

    def test_crop_worker_is_visible_to_cleanup(self):
        dead = MagicMock(name='FrameGrabWorker')
        dead.cancel.side_effect = RuntimeError('wrapped C/C++ object deleted')
        self.page._crop_worker = dead
        self.page._crop_mode = True
        self.page._crop_entry = (0, 0, 0, 0)
        self.page._on_crop_mode_toggled(False)
        self.assertIsNone(self.page._crop_worker)

    def test_crop_worker_timeout_goes_to_pending(self):
        worker = MagicMock(name='FrameGrabWorker')
        worker.isRunning.return_value = True
        worker.wait.return_value = False
        self.page._crop_worker = worker
        self.page._crop_mode = True
        self.page._crop_entry = (0, 0, 0, 0)
        with patch('gui.pages.edit_page.logger'):
            self.page._on_crop_mode_toggled(False)
        self.assertIn(worker, self.page._pending_workers)
        self.page._release_pending_worker(worker)
        self.assertEqual(self.page._pending_workers, [])


class TestProxyLifecycle(_GuiBase):

    def setUp(self):
        super().setUp()
        self._isolation = DataRootIsolation()
        self._isolation.start()
        self.addCleanup(self._isolation.stop)
        self._cached_patcher = patch(
            'gui.pages.edit_controllers.proxy_cache.is_cached',
            return_value=False)
        self._cached_patcher.start()
        self.addCleanup(self._cached_patcher.stop)

    def _add_4k_clip(self):
        path = str(self.dir / '4k.mp4')
        Path(path).write_bytes(b'x')
        self.page._pool_info[path] = {
            'valid': True, 'duration': 10.0, 'width': 3840, 'height': 2160,
            'fps': 30.0, 'audio_codec': 'aac', 'bitrate': 40_000_000,
        }
        self.page.media_pool.add_paths([path])
        self.assertTrue(self.page._append_clip(path))
        return path

    def test_proxy_ready_keeps_worker_until_finished(self):
        source = self._add_4k_clip()
        worker = self.page._proxy_workers[source]
        proxy = proxy_cache.proxy_dir() / 'ready.mp4'
        proxy.write_bytes(b'x')
        self.page._on_proxy_ready(source, str(proxy))
        self.assertIs(self.page._proxy_workers.get(source), worker)
        self.assertEqual(self.page._proxy_paths.get(source), str(proxy))
        self.page._on_proxy_worker_finished(source)
        worker.deleteLater.assert_called_once()
        self.assertNotIn(source, self.page._proxy_workers)

    def test_proxy_ready_without_clip_logs_and_skips_registration(self):
        source = self._add_4k_clip()
        worker = self.page._proxy_workers[source]
        proxy = proxy_cache.proxy_dir() / 'orphan.mp4'
        proxy.write_bytes(b'x')
        self.page._sequence = type(self.page._sequence)()
        self.page._selected = -1
        with self.assertLogs('MediaConverter', level='WARNING') as logs:
            self.page._on_proxy_ready(source, str(proxy))
        self.assertTrue(any('已不在序列中' in line for line in logs.output))
        self.assertNotIn(source, self.page._proxy_paths)
        self.assertIn(source, self.page._proxy_workers)
        self.page._on_proxy_worker_finished(source)
        worker.deleteLater.assert_called_once()

    def test_proxy_creation_failure_reports_status(self):
        self._proxy_worker_patcher.stop()
        self._proxy_worker_patcher = patch(
            'gui.pages.edit_controllers.ProxyWorker',
            side_effect=OSError('no worker'))
        self._proxy_worker_patcher.start()
        self.addCleanup(self._proxy_worker_patcher.stop)
        messages = []
        self.page.status_message.connect(messages.append)
        source = self._add_4k_clip()
        # _add_4k_clip 已触发一次失败；再切回该段确认不重复创建
        self.assertIn(source, self.page._proxy_failures)
        self.assertNotIn(source, self.page._proxy_workers)
        self.assertTrue(any('预览代理创建失败' in m for m in messages))


# ══════════════════════════════════════════════════════════
#  P1 GUI #6：关闭 / 更新前确认任务与未保存序列
# ══════════════════════════════════════════════════════════
class TestQuitAndUpdateGuards(_GuiBase):

    def _window_stub(self, unsaved=False, running=False):
        win = MainWindow.__new__(MainWindow)
        win._any_conversion_running = lambda: running
        win._edit_has_unsaved_sequence = lambda: unsaved
        win._update_dialog = MagicMock(name='UpdateDialog')
        win._build_info = {}
        win._update_settings = SimpleNamespace(downloaded_sha256='')
        win._set_status = lambda msg: None
        return win

    def test_confirm_quit_when_conversion_or_unsaved(self):
        win = self._window_stub(unsaved=True)
        with patch('gui.main_window.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.No) as ask:
            self.assertFalse(win._confirm_quit_with_pending_work())
        ask.assert_called_once()
        self.assertIn('未导出的序列', ask.call_args.args[2])
        with patch('gui.main_window.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(win._confirm_quit_with_pending_work())

    def test_confirm_quit_skips_when_idle(self):
        win = self._window_stub()
        with patch('gui.main_window.QMessageBox.question') as ask:
            self.assertTrue(win._confirm_quit_with_pending_work())
        ask.assert_not_called()

    def test_unsaved_sequence_tracks_edits_and_export(self):
        self.assertFalse(self.page.has_unsaved_sequence())
        self._add_clip('a.mp4', 10.0)
        self.assertTrue(self.page.has_unsaved_sequence())
        self.page._on_export_done(True, '')
        self.assertFalse(self.page.has_unsaved_sequence())

    def test_apply_update_cancelled_when_unsaved(self):
        win = self._window_stub(unsaved=True)
        win._confirm_quit_with_pending_work = lambda: False
        with patch('gui.main_window.pc.auto_update_supported',
                   return_value=True), \
                patch('gui.main_window.updater.apply_update') as apply_mock:
            MainWindow._apply_update(win, str(self.dir / 'pkg.zip'))
        apply_mock.assert_not_called()
        win._update_dialog.reset_after_apply_failure.assert_called_once()

    def test_show_update_allowed_when_idle(self):
        win = self._window_stub()
        win._confirm_quit_with_pending_work = lambda: True
        with patch('gui.main_window.pc.auto_update_supported',
                   return_value=True), \
                patch('gui.main_window.updater.apply_update') as apply_mock, \
                patch('gui.main_window.QTimer.singleShot'):
            MainWindow._apply_update(win, str(self.dir / 'pkg.zip'))
        apply_mock.assert_called_once()


# ══════════════════════════════════════════════════════════
#  P1 GUI #7：InfoWorker 单飞初始化 + 并发限流
# ══════════════════════════════════════════════════════════
class TestInfoWorkerCoordination(_GuiBase):

    def test_concurrent_init_is_single_flight(self):
        class _SlowConverter:
            def __init__(self):
                self.ffmpeg_path = None
                self.init_calls = 0
                self._lock = threading.Lock()

            def init(self):
                with self._lock:
                    self.init_calls += 1
                time.sleep(0.05)
                self.ffmpeg_path = '/usr/bin/ffmpeg'
                return True

        converter = _SlowConverter()
        results = []
        threads = [
            threading.Thread(
                target=lambda: results.append(
                    ensure_converter_initialized(converter)))
            for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(converter.init_calls, 1)
        self.assertEqual(results, [True] * 8)

    def test_info_worker_logs_failure(self):
        class _Broken:
            ffmpeg_path = '/usr/bin/ffmpeg'

            def get_file_summary(self, path):
                raise ValueError('bad probe')

        worker = InfoWorker(_Broken(), 'a.mp4')
        results = []
        worker.info_ready.connect(lambda p, i: results.append((p, i)))
        with self.assertLogs('MediaConverter', level='ERROR'):
            worker.run()
        self.assertEqual(results, [('a.mp4', {})])

    def test_import_limits_concurrent_info_workers(self):
        workers = []

        def make(_converter, path):
            worker = MagicMock(name=f'InfoWorker-{path}')
            worker.filepath = path
            workers.append(worker)
            return worker

        paths = []
        for index in range(6):
            path = self.dir / f'v{index}.mp4'
            path.write_bytes(b'x')
            paths.append(str(path))
        with patch('gui.pages.edit_page.InfoWorker', side_effect=make):
            self.page._import_files(paths)
            self.assertEqual(len(workers), 4)
            self.assertEqual(len(self.page._info_queue), 2)
            # 一个 worker 结束 → 自动补上下一个排队文件
            self.page._forget_info_worker(workers[0])
            self.assertEqual(len(workers), 5)

    def test_keyframe_worker_broad_exception_emits_failed(self):
        class _Broken:
            def get_keyframes(self, path):
                raise ZeroDivisionError('boom')

        worker = KeyframeWorker(_Broken(), 'a.mp4')
        failed = []
        ready = []
        worker.failed.connect(lambda p, m: failed.append((p, m)))
        worker.keyframes_ready.connect(lambda p, f: ready.append((p, f)))
        with self.assertLogs('MediaConverter', level='ERROR'):
            worker.run()
        self.assertEqual(failed, [('a.mp4', 'boom')])
        self.assertEqual(ready, [('a.mp4', [])])


# ══════════════════════════════════════════════════════════
#  P1 GUI #8 / P2 GUI #22：背景滑条防抖、壁纸解码上限、showEvent 异步统计
# ══════════════════════════════════════════════════════════
class TestBackgroundPerformance(_GuiBase):

    def test_slider_changes_are_debounced_and_flushed(self):
        settings_path = self.dir / 'settings.json'
        image = self.dir / 'wall.png'
        pixmap = QPixmap(80, 45)
        pixmap.fill(QColor('#336699'))
        self.assertTrue(pixmap.save(str(image)))
        settings = AppSettings.load(settings_path)
        settings.set_background(enabled=True, image=str(image))
        page = SettingsPage(settings)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.cleanup)
        page.refresh()
        page._set_status = lambda _msg: None
        events = []
        page.background_changed.connect(lambda: events.append(1))
        page.slider_background_opacity.setValue(61)
        page.slider_background_blur.setValue(7)
        page.slider_background_dim.setValue(33)
        # 防抖窗口内：不写盘、不发重绘信号
        self.assertEqual(events, [])
        self.assertTrue(page._background_timer.isActive())
        self.assertEqual(AppSettings.load(settings_path).background_blur, 0)
        page._flush_background_change()
        loaded = AppSettings.load(settings_path)
        self.assertEqual(loaded.background_opacity, 61)
        self.assertEqual(loaded.background_blur, 7)
        self.assertEqual(loaded.background_dim, 33)
        self.assertEqual(events, [1])
        self.assertFalse(page._background_timer.isActive())

    def test_show_event_stats_are_async(self):
        settings = AppSettings.load(self.dir / 'settings.json')
        page = SettingsPage(settings)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.cleanup)
        with patch('gui.pages.settings_page.proxy_cache.total_bytes',
                   return_value=2048) as total, \
                patch('gui.pages.settings_page._StatsWorker') as worker_cls:
            worker = worker_cls.return_value
            page.show()
            QApplication.processEvents()
        # showEvent 把统计交给后台线程，不在 GUI 线程调用 total_bytes
        total.assert_not_called()
        worker.start.assert_called()

    def test_wallpaper_decode_is_bounded(self):
        max_w, max_h = _max_wallpaper_size()
        self.assertLessEqual(max_w, 3840)
        self.assertLessEqual(max_h, 2160)
        image = QImage(max_w + 600, 120, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.darkCyan)
        path = self.dir / 'big.png'
        self.assertTrue(image.save(str(path)))
        host = BackgroundHost()
        loaded = host._load_source(str(path))
        self.assertGreater(loaded.width(), 0)
        self.assertLessEqual(loaded.width(), max_w)
        self.assertGreater(loaded.height(), 0)
        expected = (max_w + 600) / 120.0
        self.assertAlmostEqual(loaded.width() / loaded.height(), expected,
                               delta=0.1)


# ══════════════════════════════════════════════════════════
#  P1 GUI #9：压缩路径不在 GUI 线程补跑 ffprobe（异步续跑）
# ══════════════════════════════════════════════════════════
class TestCompressAsync(_GuiBase):

    def test_compress_defers_until_info_ready(self):
        converter = _ConvertConverter()
        page = ConvertPage(converter, 'video')
        self.addCleanup(page.deleteLater)
        source = self.dir / 'clip.mp4'
        source.write_bytes(b'x')
        page._current_file = str(source)
        page.select_format('mp4')
        page.param_panel.check_compress.setChecked(True)
        page.param_panel.spin_compress.setValue(10)
        page._file_info = {}
        worker = MagicMock(name='InfoWorker')
        worker.isRunning.return_value = True
        page._info_worker = worker
        page._start_convert = MagicMock()
        page._on_convert()
        converter.get_info = MagicMock()
        converter.get_info.assert_not_called()
        page._start_convert.assert_not_called()
        self.assertEqual(page._pending_compress_action, 'convert')
        with patch('gui.pages.convert_page.QTimer.singleShot',
                   side_effect=lambda _ms, fn: fn()):
            page._on_info_ready(str(source), {'valid': True, 'duration': 60.0})
        page._start_convert.assert_called_once()
        self.assertEqual(page._pending_compress_action, '')
        page.cleanup()


# ══════════════════════════════════════════════════════════
#  P1 GUI #10 / P2 GUI #10：雪碧图缓存键 / 清理 / 重复 ffprobe 合并
# ══════════════════════════════════════════════════════════
class TestSpriteCacheAndProbes(_GuiBase):

    def test_sprite_cache_replaced_and_old_root_cleaned(self):
        source = str(self.dir / 'a.mp4')
        with temp_data_root() as data_root:
            root1 = Path(data_root) / 'tmp' / 'sprites' / 'old'
            root2 = Path(data_root) / 'tmp' / 'sprites' / 'new'
            root1.mkdir(parents=True)
            root2.mkdir(parents=True)
            old = SimpleNamespace(root=str(root1))
            new = SimpleNamespace(root=str(root2))
            self.page._on_clip_sprites_ready(source, old, ('stamp', 1))
            self.page._on_clip_sprites_ready(source, new, ('stamp', 2))
            self.assertFalse(root1.exists())
            self.assertIs(self.page._sprites_by_source[source], new)
            self.assertEqual(self.page._sprite_stamps[source], ('stamp', 2))

    def test_stale_sprite_stamp_triggers_regeneration(self):
        source = str(self.dir / 'a.mp4')
        Path(source).write_bytes(b'x')
        with temp_data_root() as data_root:
            root = Path(data_root) / 'tmp' / 'sprites' / 'stale'
            root.mkdir(parents=True)
            old = SimpleNamespace(root=str(root))
            self.page._sprites_by_source[source] = old
            self.page._sprite_stamps[source] = ('old', 0)
            self.page._media_path = ''
            worker = MagicMock(name='SpriteWorker')
            with patch('gui.pages.edit_page.SpriteWorker', return_value=worker):
                self.page._start_clip_workers(source)
            self.assertFalse(root.exists())
        self.assertIs(self.page._sprite_workers.get(source), worker)
        worker.start.assert_called_once()
        worker.failed.connect.assert_called_once()

    def test_removing_last_clip_prunes_source_caches(self):
        source = self._add_clip('a.mp4', 10.0)
        with temp_data_root() as data_root:
            root = Path(data_root) / 'tmp' / 'sprites' / 'a'
            root.mkdir(parents=True)
            self.page._sprites_by_source[source] = SimpleNamespace(
                root=str(root))
            self.page._keyframes_by_source[source] = [0.0]
            self.page._streams_by_source[source] = []
            self.page.media_pool.clear()
            self.page._remove_clip_at(0)
            self.assertFalse(root.exists())
        self.assertEqual(self.page._sprites_by_source, {})
        self.assertEqual(self.page._keyframes_by_source, {})
        self.assertEqual(self.page._streams_by_source, {})
        self.assertEqual(self.page._pool_info, {})

    def test_streams_from_info_skip_streams_worker(self):
        source = self._add_clip('a.mp4', 10.0, audio=False)
        streams = [
            {'index': 0, 'type': 'video', 'codec': 'h264'},
            {'index': 1, 'type': 'audio', 'codec': 'aac'},
        ]
        self.page._pool_info.pop(source, None)
        self.page._media_path = source
        self.page._selected = 0
        self.page._on_info_ready(source, {
            'valid': True, 'duration': 10.0, 'width': 1280, 'height': 720,
            'fps': 30.0, 'streams': streams, 'audio_codec': 'aac',
        })
        self.assertIn(source, self.page._streams_by_source)
        self.assertTrue(all(clip.has_audio for clip in self.page._sequence.clips))
        with patch('gui.pages.edit_page.KeyframeWorker') as key_cls, \
                patch('gui.pages.edit_page.StreamsWorker') as stream_cls:
            self.page._start_selected_workers(source)
        key_cls.assert_called_once()
        stream_cls.assert_not_called()


# ══════════════════════════════════════════════════════════
#  P2 GUI #19 / #23：_pending_clip_adds 多位置
# ══════════════════════════════════════════════════════════
class TestPendingClipAdds(_GuiBase):

    def test_same_file_queued_twice_keeps_both_positions(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        third = str(self.dir / 'c.mp4')
        Path(third).write_bytes(b'x')
        self.assertFalse(self.page._append_clip(third, 0))
        self.assertFalse(self.page._append_clip(third, 2))
        self.assertEqual(self.page._pending_clip_adds[third], [0, 2])
        self.page._on_info_ready(third, {
            'valid': True, 'duration': 3.0, 'width': 1280, 'height': 720,
            'fps': 30.0, 'streams': [], 'audio_codec': '',
        })
        sources = [clip.source for clip in self.page._sequence.clips]
        self.assertEqual(sources, [third, first, second, third])
        self.assertEqual(self.page._pending_clip_adds, {})


# ══════════════════════════════════════════════════════════
#  P2 GUI #1 / #2：timeline 缓存与偏移预计算
# ══════════════════════════════════════════════════════════
class TestTimelineCacheAndOffsets(_GuiBase):

    def _view(self):
        view = TimelineView()
        self.addCleanup(view.deleteLater)
        view.resize(800, 160)
        view.set_sequence([
            TimelineClip(source='a', name='a', start=0.0, end=10.0,
                         duration=10.0),
            TimelineClip(source='b', name='b', start=2.0, end=5.0,
                         duration=8.0),
            TimelineClip(source='c', name='c', start=1.0, end=3.0,
                         duration=5.0),
        ], selected=1)
        return view

    def test_offsets_are_precomputed_and_updated(self):
        view = self._view()
        self.assertEqual(view._offsets, [0.0, 10.0, 13.0, 15.0])
        self.assertAlmostEqual(view.duration, 15.0)
        self.assertAlmostEqual(view._clip_global_start(2), 13.0)
        self.assertEqual(view._clip_at(view.time_to_x(10.0)), 1)  # 边界归后一段
        view.update_clip(0, 0.0, 4.0)
        self.assertEqual(view._offsets, [0.0, 4.0, 7.0, 9.0])
        self.assertAlmostEqual(view.duration, 9.0)
        self.assertEqual(view._clip_at(view.time_to_x(4.0)), 1)

    def test_set_clip_sprites_evicts_pixmap_cache(self):
        view = self._view()
        view._pixmap_cache['old-sheet.jpg'] = object()
        view.set_clip_sprites(0, SimpleNamespace(root='', files=[]))
        self.assertEqual(view._pixmap_cache, {})


# ══════════════════════════════════════════════════════════
#  P2 GUI #3 / #4：progress_panel 日志块上限、动画复用 / 节流
# ══════════════════════════════════════════════════════════
class TestProgressPanelLimits(_GuiBase):

    def test_log_block_count_is_capped(self):
        panel = ProgressPanel()
        self.addCleanup(panel.deleteLater)
        self.assertEqual(panel.log_view.document().maximumBlockCount(), 2000)

    def test_progress_animation_is_reused_and_throttled(self):
        anim.set_motion_enabled(True)
        panel = ProgressPanel()
        self.addCleanup(panel.deleteLater)
        self.addCleanup(anim.set_motion_enabled, False)
        panel.set_progress(10)
        first = panel._anim
        self.assertIsNotNone(first)
        panel.set_progress(20)
        # 立即到来的第二次更新被节流：复用同一动画对象，等定时器 flush
        self.assertIs(panel._anim, first)
        self.assertTrue(panel._progress_timer.isActive())
        self.assertEqual(panel._pending_progress, 20)
        panel._flush_progress_anim()
        self.assertIs(panel._anim, first)
        self.assertEqual(first.endValue(), 20)
        self.assertFalse(panel._progress_timer.isActive())
        panel.clear()


# ══════════════════════════════════════════════════════════
#  P2 GUI #21：crop_overlay 拖动中不重排
# ══════════════════════════════════════════════════════════
class TestCropOverlayRelayout(_GuiBase):

    def test_drag_does_not_relayout_until_release(self):
        overlay = CropOverlay()
        self.addCleanup(overlay.deleteLater)
        overlay.resize(640, 420)
        pixmap = QPixmap(320, 180)
        pixmap.fill(QColor('#336699'))
        overlay.set_frame(pixmap, None)
        overlay.controls.relayout = MagicMock()
        overlay._on_canvas_crop(10, 10, 100, 60)
        overlay.controls.relayout.assert_not_called()
        overlay.canvas.interaction_finished.emit()
        overlay.controls.relayout.assert_called_once()
        overlay.controls.relayout.reset_mock()
        overlay.set_crop((10, 10, 100, 60))
        overlay.controls.relayout.assert_called_once()


# ══════════════════════════════════════════════════════════
#  P2 GUI #16 / #17：多段提示 + 源文件校验、裁剪临时帧清理
# ══════════════════════════════════════════════════════════
class TestMultiSegmentExportHints(_GuiBase):

    def _two_clips(self):
        return self._add_clip('a.mp4', 10.0), self._add_clip('b.mp4', 5.0)

    def test_multi_export_with_crop_asks_confirmation(self):
        first, second = self._two_clips()
        self.page.spin_crop_x.setValue(0)
        self.page.spin_crop_y.setValue(0)
        self.page.spin_crop_w.setValue(640)
        self.page.spin_crop_h.setValue(480)
        self.page._start_export_plan = MagicMock()
        plan = MagicMock()
        with patch('gui.pages.edit_page.build_sequence_plan',
                   return_value=plan), \
                patch('gui.pages.edit_page.QMessageBox.question',
                      return_value=QMessageBox.StandardButton.No) as ask:
            self.page._on_export()
        ask.assert_called_once()
        self.assertIn('裁剪', ask.call_args.args[2])
        self.page._start_export_plan.assert_not_called()
        with patch('gui.pages.edit_page.build_sequence_plan',
                   return_value=plan), \
                patch('gui.pages.edit_page.QMessageBox.question',
                      return_value=QMessageBox.StandardButton.Yes):
            self.page._on_export()
        self.page._start_export_plan.assert_called_once_with(plan)
        self.assertTrue(first != second)

    def test_multi_export_rejects_missing_source(self):
        first, second = self._two_clips()
        Path(second).unlink()
        self.page._start_export_plan = MagicMock()
        with patch('gui.pages.edit_page.build_sequence_plan') as build, \
                patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_export()
        warning.assert_called_once()
        build.assert_not_called()
        self.page._start_export_plan.assert_not_called()
        self.assertTrue(first)

    def test_plan_none_shows_warning(self):
        self._two_clips()
        self.page._start_export_plan = MagicMock()
        with patch('gui.pages.edit_page.build_sequence_plan',
                   return_value=None), \
                patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_export()
        warning.assert_called_once()
        self.page._start_export_plan.assert_not_called()

    def test_crop_dialog_temp_frame_is_cleaned(self):
        from gui.dialogs.crop_dialog import CropDialog

        with temp_data_root() as root:
            frame_dir = Path(root) / 'tmp' / 'crop' / 'dialog-test'
            frame_dir.mkdir(parents=True)
            frame = frame_dir / 'frame_x.png'
            pixmap = QPixmap(320, 180)
            pixmap.fill(QColor('#336699'))
            self.assertTrue(pixmap.save(str(frame)))
            worker = MagicMock(name='FrameGrabWorker')
            worker.isRunning.return_value = False
            with patch('gui.dialogs.crop_dialog.FrameGrabWorker',
                       return_value=worker):
                dialog = CropDialog(self.converter, 'clip.mp4', 'video')
            self.addCleanup(dialog.deleteLater)
            dialog._on_frame_ready('clip.mp4', str(frame))
            self.assertFalse(frame.exists())
            dialog._cleanup_frame_dir()
            self.assertFalse(dialog._frame_dir.exists())


# ══════════════════════════════════════════════════════════
#  P2 GUI #6 / #11 / #12：缩略图解码上限、异常日志、InfoDialog
# ══════════════════════════════════════════════════════════
class TestThumbnailAndLogging(_GuiBase):

    def test_info_dialog_thumbnail_decode_is_bounded(self):
        from gui.dialogs.info_dialog import InfoDialog

        image = QImage(1600, 1000, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        path = self.dir / 'thumb.jpg'
        self.assertTrue(image.save(str(path)))
        worker = MagicMock(name='InfoWorker')
        worker.isRunning.return_value = False
        with patch('gui.dialogs.info_dialog.InfoWorker', return_value=worker):
            dialog = InfoDialog(self.converter, str(self.dir / 'clip.mp4'))
        self.addCleanup(dialog.deleteLater)
        dialog._on_thumb_ready(str(path))
        shown = dialog.thumb_label.pixmap()
        self.assertFalse(shown.isNull())
        self.assertLessEqual(shown.width(), 210)
        self.assertLessEqual(shown.height(), 130)
        self.assertFalse(path.exists(), '缩略图临时文件应被删除')


# ══════════════════════════════════════════════════════════
#  P2 GUI #18 / 启动清理 / 重复代码收敛
# ══════════════════════════════════════════════════════════
class TestStructureAndWiring(_GuiBase):

    def test_controllers_are_composed_with_compat_proxies(self):
        from gui.pages.edit_controllers import (
            CropModeController, PreviewProxyController,
        )

        self.assertIsInstance(self.page._proxy_ctrl, PreviewProxyController)
        self.assertIsInstance(self.page._crop_ctrl, CropModeController)
        # 状态属性代理到控制器（测试 / 旧代码仍可访问）
        self.page._proxy_paths['x'] = 'y'
        self.assertEqual(self.page._proxy_ctrl.paths['x'], 'y')
        self.page._crop_mode = True
        self.assertTrue(self.page._crop_ctrl.mode)
        self.page._crop_mode = False
        self.assertEqual(self.page._proxy_ctrl.paths.pop('x'), 'y')

    def test_startup_cleanup_calls_editor_cleaners(self):
        win = MainWindow.__new__(MainWindow)
        with patch('core.export_plan.cleanup_stale') as export_clean, \
                patch('core.sprites.cleanup_stale') as sprite_clean:
            MainWindow._run_startup_cleanup(win)
        export_clean.assert_called_once()
        sprite_clean.assert_called_once()

    def test_startup_cleanup_failure_does_not_block_other_cleaner(self):
        win = MainWindow.__new__(MainWindow)
        with patch('core.export_plan.cleanup_stale',
                   side_effect=OSError('denied')), \
                patch('core.sprites.cleanup_stale') as sprite_clean, \
                patch('gui.main_window.logger'):
            MainWindow._run_startup_cleanup(win)
        sprite_clean.assert_called_once()

    def test_shared_labels_and_helpers_are_single_source(self):
        from gui import helpers, labels
        from gui.main_window import _GPU_VENDOR_LABELS as win_labels
        from gui.widgets.param_panel import _GPU_VENDOR_LABELS as panel_labels

        self.assertIs(win_labels, labels.GPU_VENDOR_LABELS)
        self.assertIs(panel_labels, labels.GPU_VENDOR_LABELS)
        self.assertEqual(win_labels, panel_labels)
        from gui.pages.convert_page import _unique_path as conv_unique
        from gui.pages.edit_page import _unique_path as edit_unique
        self.assertIs(conv_unique, helpers.unique_path)
        self.assertIs(edit_unique, helpers.unique_path)
        self.assertEqual(labels.rate_control_label('cbr'), 'CBR（固定码率）')

    def test_export_playback_sequence_controllers_composed(self):
        """P2 GUI #18：导出 / 播放 / 序列控制器与 EditPage 兼容代理。"""
        from gui.pages.edit_controllers_export import ExportController
        from gui.pages.edit_controllers_playback import PlaybackController
        from gui.pages.edit_controllers_sequence import SequenceController

        self.assertIsInstance(self.page._export_ctrl, ExportController)
        self.assertIsInstance(self.page._play_ctrl, PlaybackController)
        self.assertIsInstance(self.page._seq_ctrl, SequenceController)
        # 状态 property 读写双向代理到控制器
        worker = MagicMock(name='ExportWorker')
        self.page._worker = worker
        self.assertIs(self.page._export_ctrl.worker, worker)
        self.page._worker = None
        self.page._last_segments = ['a']
        self.assertEqual(self.page._export_ctrl.last_segments, ['a'])
        self.page._last_output = 'out.mp4'
        self.assertEqual(self.page._export_ctrl.last_output, 'out.mp4')
        self.page._last_play_pos = 1.5
        self.assertEqual(self.page._play_ctrl.last_play_pos, 1.5)
        self.page._play_armed = False
        self.assertFalse(self.page._play_ctrl.armed)
        self.page._media_path = str(self.dir / 'a.mp4')
        self.assertEqual(self.page._seq_ctrl.media_path,
                         str(self.dir / 'a.mp4'))
        self.page._selected = 3
        self.assertEqual(self.page._seq_ctrl.selected, 3)
        self.page._selected = -1
        self.page._media_path = ''
        # 空序列时转发方法行为与旧实现一致
        self.assertEqual(self.page._global_playhead(), 0.0)
        self.assertEqual(self.page._clip_offset(0), 0.0)
        self.assertFalse(self.page.has_unsaved_sequence())


class TestGuiSmokeIsolation(unittest.TestCase):
    """F-002：自检开关无用户数据副作用（放在 GUI 模块，避免无依赖文档 job 导入 PyQt6）。"""

    def test_gui_smoke_test_leaves_data_root_untouched(self):
        """F-002：真实自检不创建/修改/删除数据根内的历史、偏好、日志、图标或 tmp 残留。"""
        from PyQt6.QtWidgets import QApplication
        from core import paths as app_paths

        with tempfile.TemporaryDirectory(prefix='mediaconverter-gui-smoke-') as tmp:
            root = Path(tmp)
            history = root / 'history'
            history.mkdir(parents=True)
            (history / '.theme_pref').write_text('{"theme": "dark"}', encoding='utf-8')
            (history / 'converter.log').write_text('existing log\n', encoding='utf-8')
            (history / 'history.json').write_text('{"recent": []}', encoding='utf-8')
            subs = root / 'tmp' / 'subs'
            subs.mkdir(parents=True)
            stale = subs / 'stale.srt'
            stale.write_text('stale', encoding='utf-8')
            old = 1_600_000_000.0
            for target in (stale, subs, root / 'tmp'):
                os.utime(target, (old, old))

            before = _snapshot_tree(root)
            app = QApplication.instance() or QApplication([])
            previous_qss = app.styleSheet()
            try:
                with patch.object(app_paths, 'data_root', lambda: root):
                    self.assertEqual(app_main.gui_smoke_test(), 0)
            finally:
                app.setStyleSheet(previous_qss)

            self.assertEqual(
                _snapshot_tree(root), before,
                'GUI 自检不得新增/修改/删除数据根内任何文件')
            self.assertFalse((history / '.icons').exists())
            self.assertTrue(stale.exists(), '自检不得删除用户 tmp 残留')

    def test_theme_manager_isolated_mode_has_no_disk_side_effects(self):
        """F-002：隔离模式在内存渲染并校验 SVG 图标，不读写偏好/图标缓存。"""
        from PyQt6.QtWidgets import QApplication
        from core import paths as app_paths
        from gui.theme import ThemeManager

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix='mediaconverter-theme-isolated-') as tmp:
            root = Path(tmp)
            before = _snapshot_tree(root)
            previous_qss = app.styleSheet()
            try:
                with patch.object(app_paths, 'data_root', lambda: root):
                    manager = ThemeManager(app, ROOT, isolated=True)
                    manager.load_theme(manager.current)
                    self.assertTrue(manager.qss_text())
                    self.assertTrue(manager.verify_icons())
                    self.assertIsNone(manager.icon_dir)
            finally:
                app.setStyleSheet(previous_qss)
            self.assertEqual(_snapshot_tree(root), before)


if __name__ == '__main__':
    unittest.main()
