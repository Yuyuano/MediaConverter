"""转换页行为测试（offscreen）。

覆盖 ``gui/pages/convert_page.py``：格式选择与参数面板联动、输出目录 / 文件名
预览与校验、批量 / 拼接 / 预览入口的可用性、状态更新、裁剪入口，以及开始转换
时的 worker 启动与回调。

外部依赖全部替身化：
* ``InfoWorker`` / ``ConvertWorker`` / ``CropWorker`` 换成 MagicMock，不启动真实
  QThread；FFmpeg / ffprobe 子进程因此完全不会被执行；
* ``QMessageBox`` / ``QFileDialog`` 全部 mock，不弹真实模态框；
* ``BatchDialog`` / ``ConcatDialog`` / ``InfoDialog`` 换成 MagicMock；
* 平台差异用 ``tests/platform_fixtures.py`` 的 ``windows_platform()`` /
  ``posix_platform()`` 复现，不依赖本机系统。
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

from PyQt6.QtGui import QKeySequence, QShortcut  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from core import platform_compat as pc  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from core.target_size import MIN_VIDEO_KBPS, target_size_to_bitrate  # noqa: E402
from gui import design as D  # noqa: E402
from gui.pages.convert_page import ConvertPage, _unique_path  # noqa: E402
from platform_fixtures import posix_platform, windows_platform  # noqa: E402


def _real(path) -> str:
    """归一化路径比较（Windows runner 的 %TEMP% 可能是 8.3 短路径）。"""
    return os.path.normcase(os.path.realpath(str(path)))


class _StubConverter:
    """MediaConverter 替身：不探测 FFmpeg、不构建真实命令、不读写真实历史。"""

    def __init__(self):
        self.ffmpeg_path = '/usr/bin/ffmpeg'
        self.gpu_type = ''
        self.gpu_name = ''
        self.cleanup = MagicMock()
        self.get_default_opts = MagicMock(return_value=ConvertOptions())
        self.build_command = MagicMock(return_value=None)
        self.get_file_summary = MagicMock(return_value={})
        self.get_info = MagicMock(return_value={})


class _ConvertPageTestBase(unittest.TestCase):
    """共用 QApplication、临时目录与 worker / 对话框替身。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.converter = _StubConverter()
        self.status = []
        self.done_count = 0
        self._patches = []
        self._pages = []
        self.info_worker_cls = self._patch('gui.pages.convert_page.InfoWorker')
        self.info_worker_cls.return_value.isRunning.return_value = False
        self.convert_worker_cls = self._patch('gui.pages.convert_page.ConvertWorker')
        self.convert_worker_cls.return_value.isRunning.return_value = False

    # ── 替身 / 生命周期 ──
    def _patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self._patches.append(patcher)
        return patcher.start()

    def _patch_object(self, target, attribute, **kwargs):
        patcher = patch.object(target, attribute, **kwargs)
        self._patches.append(patcher)
        return patcher.start()

    def tearDown(self):
        for page in reversed(self._pages):
            try:
                page.cleanup()
            except RuntimeError:
                pass
        self._pages = []
        for patcher in reversed(self._patches):
            patcher.stop()
        self._patches = []

    def _done(self):
        self.done_count += 1

    def _page(self, media_type='video'):
        page = ConvertPage(self.converter, media_type)
        page.status_message.connect(self.status.append)
        page.conversion_done.connect(self._done)
        self._pages.append(page)
        return page

    def _source_file(self, name='clip.mp4'):
        path = self.dir / name
        path.write_bytes(b'x' * 2048)
        return path

    def _shortcut(self, page, sequence):
        expected = QKeySequence(D.shortcut_sequences(sequence)[0]).toString()
        for shortcut in page.findChildren(QShortcut):
            if shortcut.key().toString() == expected:
                return shortcut
        self.fail(f'未找到快捷键 {sequence}（解析为 {expected}）')

    def _worker_stub(self, running=True):
        worker = MagicMock(name='Worker')
        worker.isRunning.return_value = running
        return worker


class TestPageAssembly(_ConvertPageTestBase):
    """页面装配：页头、格式芯片、参数面板、动作条与快捷键。"""

    def test_video_page_layout(self):
        page = self._page('video')
        self.assertEqual(page.header.title_label.text(), '视频转换')
        self.assertIn('选择输出格式', page.header.subtitle_label.text())
        self.assertEqual(page.btn_batch.text(), '批量转换')
        self.assertIn('Ctrl+B', page.btn_batch.toolTip())
        self.assertEqual(page.btn_concat.text(), '视频拼接')
        self.assertIn('合并', page.btn_concat.toolTip())
        self.assertEqual(page.btn_convert.text(), '开始转换')
        self.assertEqual(page.btn_preview.text(), '预览命令')
        self.assertTrue(page.btn_open_out.isHidden())
        self.assertEqual(page.action_bar.objectName(), 'actionBar')
        self.assertEqual(page.splitter.count(), 2)
        self.assertEqual(page.progress_panel.status_label.text(), '就绪')

    def test_concat_button_hidden_for_image_and_audio(self):
        for media_type in ('image', 'audio'):
            with self.subTest(media_type=media_type):
                page = self._page(media_type)
                self.assertTrue(page.btn_concat.isHidden())

    def test_concat_button_is_wired(self):
        page = self._page('video')
        with patch('gui.dialogs.concat_dialog.ConcatDialog') as dialog_cls:
            page.btn_concat.click()
        dialog_cls.assert_called_once_with(self.converter, page)

    def test_concat_action_is_mounted_in_header(self):
        """视频页的「视频拼接」按钮必须挂在页头动作区

        回归：按钮曾只创建 + 接线却没 ``header.add_action()``，成为无父控件的
        孤儿，界面上完全看不到拼接入口（批量按钮正常，所以很容易漏）。
        """
        page = self._page('video')
        self.assertIsNotNone(page.btn_concat.parent(),
                             '「视频拼接」按钮没有父控件：漏了 header.add_action()')
        self.assertFalse(page.btn_concat.isHidden())
        self.assertIs(page.btn_concat.parent(), page.btn_batch.parent(),
                      '两个页头动作应挂在同一行')

    def test_concat_action_hidden_but_mounted_on_image_and_audio(self):
        for media_type in ('image', 'audio'):
            with self.subTest(media_type=media_type):
                page = self._page(media_type)
                self.assertIsNotNone(page.btn_concat.parent())
                self.assertTrue(page.btn_concat.isHidden())

    def test_format_chips_follow_media_type(self):
        expected = {
            'video': {'video_MP4', 'video_AVI', 'video_MKV', 'video_MOV',
                      'video_WEBM', 'video_GIF'},
            'image': {'image_JPG', 'image_PNG', 'image_WEBP', 'image_BMP'},
            'audio': {'audio_MP3', 'audio_WAV', 'audio_AAC', 'audio_FLAC',
                      'audio_OGG', 'audio_WMA', 'audio_M4A'},
        }
        for media_type, keys in expected.items():
            with self.subTest(media_type=media_type):
                page = self._page(media_type)
                self.assertEqual(set(page.format_selector._buttons), keys)

    def test_param_panel_switches_section_by_media_type(self):
        video_page = self._page('video')
        self.assertFalse(video_page.param_panel._video_panel.isHidden())
        self.assertTrue(video_page.param_panel._image_panel.isHidden())
        image_page = self._page('image')
        self.assertTrue(image_page.param_panel._video_panel.isHidden())
        self.assertFalse(image_page.param_panel._image_panel.isHidden())
        audio_page = self._page('audio')
        self.assertFalse(audio_page.param_panel._audio_panel.isHidden())

    def test_shortcuts_registered(self):
        page = self._page()
        actual = {s.key().toString() for s in page.findChildren(QShortcut)}
        expected = set()
        for sequence in ('Ctrl+O', 'Ctrl+Return', 'Ctrl+Enter', 'Ctrl+P',
                         'Ctrl+B', 'Ctrl+L'):
            expected.update(D.shortcut_sequences(sequence))
        self.assertTrue(expected.issubset(actual), actual)

    def test_ctrl_o_shortcut_opens_file_dialog(self):
        page = self._page()
        # 快捷键槽在构造时就绑定到 FileDropWidget.select_file（不能后替换实例属性）
        with patch('gui.widgets.file_drop.QFileDialog.getOpenFileName',
                   return_value=('', '')) as dialog:
            self._shortcut(page, 'Ctrl+O').activated.emit()
        dialog.assert_called_once()


class TestFormatAndPreview(_ConvertPageTestBase):
    """格式选择 ↔ 参数面板联动与输出文件名预览。"""

    def test_select_format_updates_param_panel_and_status(self):
        page = self._page()
        page.select_format('mp4')
        self.assertEqual(page.format_selector.selected_format, ('MP4', 'video'))
        self.assertEqual(page.param_panel._output_format, 'mp4')
        self.assertEqual(self.status[-1], '输出格式: MP4 (video)')
        self.assertIn('MP4', page.format_selector.hint_label.text())

    def test_clear_selection_reports_no_format(self):
        page = self._page()
        page.select_format('mp4')
        page.format_selector.clear_selection()
        self.assertIsNone(page.format_selector.selected_format)
        self.assertEqual(page.param_panel._output_format, '')
        self.assertEqual(self.status[-1], '未选择输出格式')

    def test_format_from_other_media_type_clears_output_format(self):
        page = self._page()
        page.select_format('mp4')
        self.assertEqual(page.param_panel._output_format, 'mp4')
        page.format_selector.format_changed.emit('mp3', 'audio')
        self.assertEqual(page.param_panel._output_format, '')

    def test_preview_before_file_selection_is_placeholder(self):
        page = self._page()
        self.assertEqual(page.label_output_preview.text(),
                         '输出文件名将在选择文件与格式后显示')

    def test_preview_requires_format(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page._update_output_preview()
        self.assertEqual(page.label_output_preview.text(), '尚未选择输出格式')

    def test_preview_shows_stem_and_directory(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page.select_format('mp4')
        self.assertIn('将保存为：', page.label_output_preview.text())
        self.assertIn('clip_converted', page.label_output_preview.text())
        self.assertIn('源文件所在目录', page.label_output_preview.text())

    def test_preview_marks_compressed_suffix(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page.select_format('mp4')
        page.param_panel.check_compress.setChecked(True)
        page._update_output_preview()
        self.assertIn('clip_compressed.MP4', page.label_output_preview.text())

    def test_preview_uses_custom_output_directory(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page.select_format('mp4')
        target = str(self.dir / 'exports')
        page.combo_output.setCurrentText(target)
        page._update_output_preview()
        self.assertIn(target, page.label_output_preview.text())


class TestOutputPathResolution(_ConvertPageTestBase):
    """输出目录 / 文件名校验入口。"""

    def test_default_output_next_to_source(self):
        page = self._page()
        source = self._source_file()
        output = page._get_output_path(str(source), 'converted', 'MP4')
        self.assertEqual(_real(output), _real(self.dir / 'clip_converted.MP4'))

    def test_custom_directory_is_created(self):
        page = self._page()
        source = self._source_file()
        target = self.dir / 'exports' / 'nested'
        page.combo_output.setCurrentText(str(target))
        output = page._get_output_path(str(source), 'converted', 'mp4')
        self.assertEqual(_real(Path(output).parent), _real(target))
        self.assertTrue(target.is_dir())

    def test_invalid_directory_falls_back_to_source(self):
        page = self._page()
        source = self._source_file()
        self._patch('core.validators.logger')
        page.combo_output.setCurrentText(os.path.join('..', 'escape'))
        output = page._get_output_path(str(source), 'converted', 'mp4')
        self.assertEqual(_real(Path(output).parent), _real(self.dir))
        self.assertIn('无效的输出目录', self.status[-1])

    def test_directory_creation_failure_falls_back(self):
        page = self._page()
        source = self._source_file()
        target = self.dir / 'blocked'
        page.combo_output.setCurrentText(str(target))
        with patch('pathlib.Path.mkdir', side_effect=OSError('denied')):
            output = page._get_output_path(str(source), 'converted', 'mp4')
        self.assertEqual(_real(Path(output).parent), _real(self.dir))
        self.assertTrue(any('无法创建输出目录' in line for line in self.status))

    def test_browse_dir_sets_combo(self):
        page = self._page()
        with patch('gui.pages.convert_page.QFileDialog.getExistingDirectory',
                   return_value=str(self.dir / 'chosen')):
            page._browse_dir()
        self.assertEqual(page.combo_output.currentText(), str(self.dir / 'chosen'))

    def test_browse_dir_cancel_keeps_value(self):
        page = self._page()
        before = page.combo_output.currentText()
        with patch('gui.pages.convert_page.QFileDialog.getExistingDirectory',
                   return_value=''):
            page._browse_dir()
        self.assertEqual(page.combo_output.currentText(), before)

    def test_unique_path_appends_counter(self):
        existing = self.dir / 'clip_compressed.MP4'
        existing.write_bytes(b'x')
        self.assertEqual(Path(_unique_path(str(existing))).name,
                         'clip_compressed_1.MP4')
        fresh = self.dir / 'fresh.mp4'
        self.assertEqual(_unique_path(str(fresh)), str(fresh))


class TestOptionsCollection(_ConvertPageTestBase):
    """参数收集与格式默认基线合并。"""

    def test_baseline_merged_for_selected_format(self):
        self.converter.get_default_opts.return_value = ConvertOptions(
            quality=15, preset='medium')
        page = self._page()
        opts = page._get_options(('MP4', 'video'))
        self.converter.get_default_opts.assert_called_once_with('MP4', 'video')
        self.assertEqual(opts.quality, 15)
        self.assertEqual(opts.preset, 'medium')

    def test_user_values_win_over_baseline(self):
        self.converter.get_default_opts.return_value = ConvertOptions(quality=15)
        page = self._page()
        page.param_panel.spin_quality.setValue(30)   # 等同于用户手动改质量
        opts = page._get_options(('MP4', 'video'))
        self.assertEqual(opts.quality, 30)

    def test_without_baseline_does_not_query_converter(self):
        page = self._page()
        page.param_panel.spin_quality.setValue(30)
        opts = page._get_options(with_baseline=False)
        self.converter.get_default_opts.assert_not_called()
        self.assertEqual(opts.quality, 30)

    def test_output_dir_from_combo(self):
        page = self._page()
        target = str(self.dir / 'out')
        page.combo_output.setCurrentText(target)
        self.assertEqual(page._get_options().output_dir, target)
        page.combo_output.setCurrentText('与源文件同目录')
        self.assertIsNone(page._get_options().output_dir)

    def test_baseline_errors_are_ignored(self):
        self.converter.get_default_opts.side_effect = ValueError('bad format')
        page = self._page()
        opts = page._get_options(('BAD', 'video'))
        self.assertIsInstance(opts, ConvertOptions)

    def test_media_type_specific_options(self):
        image_page = self._page('image')
        image_page.param_panel.spin_img_quality.setValue(70)
        image_page.param_panel.spin_img_width.setValue(800)
        opts = image_page._get_options()
        self.assertEqual(opts.quality, 70)
        self.assertEqual(opts.width, 800)
        audio_page = self._page('audio')
        audio_page.param_panel.combo_audio_only_bitrate.setCurrentText('320k')
        self.assertEqual(audio_page._get_options().audio_bitrate, '320k')

    def test_preset_applied_syncs_format_and_status(self):
        page = self._page('video')
        page.format_selector.select_format = MagicMock()
        page._on_preset_applied(
            {'name': '手机 1080p', 'media_type': 'video', 'format': 'mp4'})
        page.format_selector.select_format.assert_called_once_with('mp4')
        self.assertEqual(self.status[-1], '已应用预设: 手机 1080p')

    def test_preset_for_other_media_type_ignored(self):
        page = self._page('video')
        page.format_selector.select_format = MagicMock()
        page._on_preset_applied(
            {'name': '音频预设', 'media_type': 'audio', 'format': 'mp3'})
        page.format_selector.select_format.assert_not_called()
        self.assertEqual(self.status, [])


class TestConvertEntry(_ConvertPageTestBase):
    """「开始转换」入口的分支与智能压缩路径。"""

    def test_convert_without_file_warns(self):
        page = self._page()
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_convert()
        warning.assert_called_once()
        self.assertEqual(warning.call_args[0][2], '请先选择文件')
        self.convert_worker_cls.assert_not_called()

    def test_convert_without_format_warns(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page._start_convert = MagicMock()
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_convert()
            page._on_convert()
        self.assertEqual(warning.call_args[0][2], '请选择输出格式')
        self.assertEqual(warning.call_count, 2)
        page._start_convert.assert_not_called()

    def test_convert_starts_with_resolved_output(self):
        page = self._page()
        source = self._source_file()
        page._current_file = str(source)
        page.select_format('mp4')
        page._start_convert = MagicMock()
        page._on_convert()
        page._start_convert.assert_called_once()
        input_file, output, opts = page._start_convert.call_args.args
        self.assertEqual(_real(input_file), _real(source))
        self.assertEqual(_real(output), _real(self.dir / 'clip_converted.MP4'))
        self.assertIsInstance(opts, ConvertOptions)

    def test_existing_output_rejected(self):
        page = self._page()
        source = self._source_file()
        page._current_file = str(source)
        page.select_format('mp4')
        (self.dir / 'clip_converted.MP4').write_bytes(b'old')
        page._start_convert = MagicMock()
        with patch('gui.pages.convert_page.QMessageBox.question',
                   return_value=self._no_button()) as question:
            page._on_convert()
        question.assert_called_once()
        page._start_convert.assert_not_called()
        self.assertEqual(self.status[-1], '已取消（输出文件已存在）')

    def test_existing_output_accepted(self):
        page = self._page()
        source = self._source_file()
        page._current_file = str(source)
        page.select_format('mp4')
        (self.dir / 'clip_converted.MP4').write_bytes(b'old')
        page._start_convert = MagicMock()
        with patch('gui.pages.convert_page.QMessageBox.question',
                   return_value=self._yes_button()):
            page._on_convert()
        page._start_convert.assert_called_once()

    def _yes_button(self):
        from PyQt6.QtWidgets import QMessageBox
        return QMessageBox.StandardButton.Yes

    def _no_button(self):
        from PyQt6.QtWidgets import QMessageBox
        return QMessageBox.StandardButton.No

    def _compress_page(self, duration=120.0, target_mb=10):
        page = self._page()
        source = self._source_file()
        page._current_file = str(source)
        page.select_format('mp4')
        page._file_info = {'valid': True, 'duration': duration}
        page.param_panel.check_compress.setChecked(True)
        page.param_panel.spin_compress.setValue(target_mb)
        return page

    def test_compress_uses_target_size_bitrate(self):
        page = self._compress_page()
        page._start_convert = MagicMock()
        page._on_convert()
        page._start_convert.assert_called_once()
        _input_file, output, opts = page._start_convert.call_args.args
        expected = f'{target_size_to_bitrate(120.0, 10)}k'
        self.assertEqual(opts.bitrate, expected)
        self.assertEqual(opts.audio_bitrate, '128k')
        self.assertEqual(opts.preset, 'slow')
        self.assertEqual(_real(output),
                         _real(self.dir / 'clip_compressed.MP4'))
        # 智能压缩自行反推码率，绝不能注入格式基线
        self.converter.get_default_opts.assert_not_called()

    def test_compress_without_duration_warns(self):
        page = self._compress_page(duration=0)
        page._start_convert = MagicMock()
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_convert()
        self.assertEqual(warning.call_args[0][2], '无法获取视频时长')
        page._start_convert.assert_not_called()

    def test_compress_falls_back_to_converter_probe(self):
        page = self._compress_page(duration=60.0)
        page._file_info = {}
        self.converter.get_info.return_value = {'duration': 60.0}
        page._start_convert = MagicMock()
        page._on_convert()
        self.converter.get_info.assert_called_once()
        opts = page._start_convert.call_args.args[2]
        self.assertEqual(opts.bitrate, f'{target_size_to_bitrate(60.0, 10)}k')

    def test_compress_min_bitrate_reports_status(self):
        page = self._compress_page(duration=10000.0, target_mb=1)
        page._start_convert = MagicMock()
        page._on_convert()
        opts = page._start_convert.call_args.args[2]
        self.assertEqual(opts.bitrate, f'{MIN_VIDEO_KBPS}k')
        self.assertTrue(any('下限 64k' in line for line in self.status))

    def test_compress_avoids_overwriting_existing_file(self):
        page = self._compress_page()
        (self.dir / 'clip_compressed.MP4').write_bytes(b'old')
        page._start_convert = MagicMock()
        page._on_convert()
        output = page._start_convert.call_args.args[1]
        self.assertEqual(Path(output).name, 'clip_compressed_1.MP4')


class TestConvertWorkerLifecycle(_ConvertPageTestBase):
    """worker 启动 / 回调 / 取消 / 超时收尾。"""

    def test_start_convert_wires_worker_and_locks_ui(self):
        page = self._page()
        worker = self.convert_worker_cls.return_value
        opts = ConvertOptions()
        page._start_convert('in.mp4', 'out.mp4', opts)
        self.convert_worker_cls.assert_called_once_with(
            self.converter, 'in.mp4', 'out.mp4', opts)
        worker.log.connect.assert_called_once()
        worker.progress.connect.assert_called_once()
        worker.progress_pct.connect.assert_called_once()
        worker.eta.connect.assert_called_once()
        worker.done.connect.assert_called_once()
        worker.finished.connect.assert_not_called()
        worker.start.assert_called_once()
        self.assertIs(page._worker, worker)
        self.assertFalse(page.btn_convert.isEnabled())
        self.assertTrue(page.progress_panel.btn_cancel.isEnabled())
        self.assertTrue(page.btn_open_out.isHidden())

    def test_start_convert_stops_previous_worker(self):
        page = self._page()
        old = self._worker_stub(running=True)
        page._worker = old
        page._stop_worker = MagicMock(return_value=None)
        worker = self.convert_worker_cls.return_value
        page._start_convert('in.mp4', 'out.mp4', ConvertOptions())
        old.done.disconnect.assert_called_once()
        old.log.disconnect.assert_called_once()
        self.converter.cleanup.assert_called_once()   # 杀掉旧 ffmpeg
        page._stop_worker.assert_called_once()
        self.assertIs(page._worker, worker)

    def test_start_convert_warns_when_old_worker_unstoppable(self):
        page = self._page()
        old = self._worker_stub(running=True)
        page._worker = old
        page._stop_worker = MagicMock(return_value=old)
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._start_convert('in.mp4', 'out.mp4', ConvertOptions())
        warning.assert_called_once()
        self.assertIn('旧任务未完全停止', warning.call_args[0][2])
        self.convert_worker_cls.assert_not_called()
        self.assertIs(page._worker, old)

    def test_stop_worker_none(self):
        page = self._page()
        self.assertIsNone(page._stop_worker(None))

    def test_stop_worker_not_running_deletes_later(self):
        page = self._page()
        worker = self._worker_stub(running=False)
        self.assertIsNone(page._stop_worker(worker))
        worker.deleteLater.assert_called_once()
        worker.requestInterruption.assert_not_called()

    def test_stop_worker_running_waits(self):
        page = self._page()
        worker = self._worker_stub(running=True)
        worker.wait.return_value = True
        self.assertIsNone(page._stop_worker(worker))
        worker.requestInterruption.assert_called_once()
        worker.wait.assert_called_once_with(10000)
        self.assertEqual(page._pending_workers, [])

    def test_stop_worker_timeout_parks_worker(self):
        page = self._page()
        worker = self._worker_stub(running=True)
        worker.wait.return_value = False
        self._patch('gui.pages.convert_page.logger')
        self.assertIs(page._stop_worker(worker, 500), worker)
        self.assertIn(worker, page._pending_workers)
        self.assertEqual(worker.finished.connect.call_count, 2)
        page._release_pending_worker(worker)
        self.assertNotIn(worker, page._pending_workers)
        page._release_pending_worker(worker)   # 幂等

    def test_convert_done_success_updates_ui(self):
        page = self._page()
        page._worker = self._worker_stub(running=True)
        output = str(self.dir / 'out.mp4')
        page._on_convert_done(True, output)
        self.assertIsNone(page._worker)
        self.assertTrue(page.btn_convert.isEnabled())
        self.assertFalse(page.btn_open_out.isHidden())
        self.assertEqual(page.progress_panel.status_label.text(), '完成')
        self.assertEqual(page.progress_panel.status_label.objectName(), 'badgeSuccess')
        self.assertEqual(page.progress_panel.label_pct.text(), '100%')
        self.assertEqual(self.status[-1], '转换完成')
        self.assertEqual(self.done_count, 1)
        self.assertEqual(page._last_output, output)
        self.assertIn('完成! 输出', page.progress_panel.log_view.toPlainText())

    def test_convert_done_failure_updates_ui(self):
        page = self._page()
        page._worker = self._worker_stub(running=True)
        page._on_convert_done(False, '')
        self.assertIsNone(page._worker)
        self.assertTrue(page.btn_convert.isEnabled())
        self.assertTrue(page.btn_open_out.isHidden())
        self.assertEqual(page.progress_panel.status_label.text(), '失败')
        self.assertEqual(page.progress_panel.status_label.objectName(), 'badgeError')
        self.assertEqual(self.status[-1], '转换失败')
        self.assertEqual(self.done_count, 0)

    def test_cancel_running_conversion(self):
        page = self._page()
        worker = self._worker_stub(running=True)
        page._worker = worker
        page._stop_worker = MagicMock(return_value=None)
        page._on_cancel()
        worker.done.disconnect.assert_called_once()
        self.converter.cleanup.assert_called_once()
        page._stop_worker.assert_called_once()
        self.assertIsNone(page._worker)
        self.assertTrue(page.btn_convert.isEnabled())
        self.assertEqual(page.progress_panel.status_label.text(), '已取消')
        self.assertIn('已取消', page.progress_panel.log_view.toPlainText())

    def test_cancel_without_running_worker_is_noop(self):
        page = self._page()
        page._on_cancel()
        self.assertEqual(self.status, [])
        self.assertTrue(page.btn_convert.isEnabled())

    def test_open_output_dir_requires_output(self):
        page = self._page()
        with patch.object(pc, 'open_path') as opened:
            page._open_output_dir()
        opened.assert_not_called()

    def test_open_output_dir_missing_directory_warns(self):
        page = self._page()
        page._last_output = str(self.dir / 'gone' / 'out.mp4')
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._open_output_dir()
        warning.assert_called_once()

    def test_open_output_dir_uses_platform_open(self):
        page = self._page()
        out_dir = self.dir / 'exports'
        out_dir.mkdir()
        page._last_output = str(out_dir / 'out.mp4')
        with patch.object(pc, 'open_path', return_value=True) as opened:
            page._open_output_dir()
        opened.assert_called_once_with(str(out_dir))

    def test_open_output_dir_failure_reports_status(self):
        page = self._page()
        out_dir = self.dir / 'exports'
        out_dir.mkdir()
        page._last_output = str(out_dir / 'out.mp4')
        with patch.object(pc, 'open_path', return_value=False):
            page._open_output_dir()
        self.assertEqual(self.status[-1], '无法打开输出目录')


class TestCropEntry(_ConvertPageTestBase):
    """裁剪入口：无文件提示、worker 启动、结果回填。"""

    def test_crop_detect_without_file_warns_and_resets(self):
        page = self._page()
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning, \
                patch('gui.workers.crop_worker.CropWorker') as crop_cls:
            page._on_crop_detect('video')
        self.assertEqual(warning.call_args[0][2], '请先选择文件')
        crop_cls.assert_not_called()
        self.assertTrue(page.param_panel.btn_auto_crop.isEnabled())
        self.assertEqual(page.param_panel.btn_auto_crop.text(), '自动检测黑边')

    def test_crop_detect_starts_worker(self):
        page = self._page()
        page._current_file = str(self._source_file())
        with patch('gui.workers.crop_worker.CropWorker') as crop_cls:
            worker = crop_cls.return_value
            worker.isRunning.return_value = False
            page._on_crop_detect('video')
        crop_cls.assert_called_once_with(self.converter, page._current_file)
        worker.crop_ready.connect.assert_called_once()
        worker.start.assert_called_once()
        self.assertIs(page._crop_worker, worker)

    def test_crop_detect_skips_when_already_running(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page._crop_worker = self._worker_stub(running=True)
        with patch('gui.workers.crop_worker.CropWorker') as crop_cls:
            page._on_crop_detect('video')
        crop_cls.assert_not_called()

    def test_crop_ready_fills_parameters(self):
        page = self._page()
        page._crop_worker = self._worker_stub(running=True)
        page._on_crop_ready({'w': 1280, 'h': 720, 'x': 4, 'y': 12})
        panel = page.param_panel
        self.assertEqual((panel.spin_crop_w.value(), panel.spin_crop_h.value(),
                          panel.spin_crop_x.value(), panel.spin_crop_y.value()),
                         (1280, 720, 4, 12))
        self.assertTrue(panel.btn_auto_crop.isEnabled())
        self.assertEqual(self.status[-1], '检测到裁剪: 1280×720+4+12')
        self.assertIsNone(page._crop_worker)

    def test_crop_ready_empty_reports_failure(self):
        page = self._page()
        page._on_crop_ready({})
        self.assertTrue(page.param_panel.btn_auto_crop.isEnabled())
        self.assertEqual(self.status[-1], '未检测到黑边或检测失败')
        self.assertIsNone(page._crop_worker)


class TestFileSelection(_ConvertPageTestBase):
    """选文件 / 加载信息 / 清除 / 媒体信息对话框。"""

    def test_clear_selection_resets_state(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page.select_format('mp4')
        page._on_file_selected('')
        self.assertIsNone(page._current_file)
        self.assertEqual(page._file_info, {})
        self.assertIn('已清除选择', self.status)
        self.assertEqual(page.label_output_preview.text(),
                         '输出文件名将在选择文件与格式后显示')

    def test_file_selected_starts_info_worker(self):
        page = self._page()
        source = self._source_file()
        page._on_file_selected(str(source))
        self.assertEqual(page._current_file, str(source))
        self.info_worker_cls.assert_called_once_with(self.converter, str(source))
        worker = self.info_worker_cls.return_value
        worker.info_ready.connect.assert_called_once()
        worker.start.assert_called_once()
        self.assertIs(page._info_worker, worker)
        self.assertTrue(any('加载文件信息' in line for line in self.status))

    def test_file_selected_stops_previous_info_worker(self):
        page = self._page()
        old = self._worker_stub(running=True)
        page._info_worker = old
        page._stop_worker = MagicMock(return_value=None)
        page._on_file_selected(str(self._source_file('other.mp4')))
        old.info_ready.disconnect.assert_called_once()
        page._stop_worker.assert_called_once()

    def test_info_ready_updates_drop_zone(self):
        page = self._page()
        source = self._source_file()
        page._current_file = str(source)
        info = {'valid': True, 'codec': 'h264', 'width': 1280, 'height': 720,
                'fps': 30, 'duration': 65.0, 'size_mb': 2.0}
        page._on_info_ready(str(source), info)
        self.assertEqual(page._file_info, info)
        self.assertEqual(self.status[-1], '已选择: clip.mp4')
        self.assertIn('1280×720', page.file_drop.file_info_label.text())
        self.assertIn('h264', page.file_drop.file_info_label.text())
        self.assertIsNone(page._info_worker)

    def test_info_ready_for_other_file_is_ignored(self):
        page = self._page('image')
        page._current_file = str(self.dir / 'wanted.png')
        page._on_info_ready(str(self.dir / 'other.png'),
                            {'valid': True, 'width': 10, 'height': 10})
        self.assertEqual(page._file_info, {})
        self.assertEqual(self.status, [])

    def test_info_ready_invalid_reports_error(self):
        page = self._page()
        source = self._source_file()
        page._current_file = str(source)
        page._on_info_ready(str(source), {})
        self.assertEqual(page._file_info, {})
        self.assertEqual(self.status[-1], '无法读取文件信息')

    def test_media_info_dialog_requested(self):
        page = self._page()
        with patch('gui.dialogs.info_dialog.InfoDialog') as dialog_cls:
            page._on_info_requested(str(self._source_file()))
        dialog_cls.assert_called_once_with(
            self.converter, str(self._source_file()), page)
        dialog_cls.return_value.exec.assert_called_once()

    def test_load_file_and_select_format_delegate(self):
        page = self._page()
        page.file_drop.set_file = MagicMock()
        page.format_selector.select_format = MagicMock()
        page.load_file('a.mp4')
        page.select_format('mkv')
        page.file_drop.set_file.assert_called_once_with('a.mp4')
        page.format_selector.select_format.assert_called_once_with('mkv')


class TestBatchConcatPreview(_ConvertPageTestBase):
    """批量 / 拼接 / 命令预览入口的可用性。"""

    def test_batch_blocked_while_converting(self):
        page = self._page()
        page._worker = self._worker_stub(running=True)
        with patch('gui.dialogs.batch_dialog.BatchDialog') as dialog_cls, \
                patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._open_batch()
        warning.assert_called_once()
        self.assertIn('请等待完成或取消', warning.call_args[0][2])
        dialog_cls.assert_not_called()

    def test_batch_opens_when_idle(self):
        page = self._page()
        with patch('gui.dialogs.batch_dialog.BatchDialog') as dialog_cls:
            page._open_batch()
        dialog_cls.assert_called_once_with(self.converter, page)
        dialog_cls.return_value.exec.assert_called_once()

    def test_concat_blocked_while_converting(self):
        page = self._page()
        page._worker = self._worker_stub(running=True)
        with patch('gui.dialogs.concat_dialog.ConcatDialog') as dialog_cls, \
                patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._open_concat()
        self.assertIn('拼接', warning.call_args[0][2])
        dialog_cls.assert_not_called()

    def test_concat_opens_when_idle(self):
        page = self._page()
        with patch('gui.dialogs.concat_dialog.ConcatDialog') as dialog_cls:
            page._open_concat()
        dialog_cls.assert_called_once_with(self.converter, page)
        dialog_cls.return_value.exec.assert_called_once()

    def test_preview_without_file_warns(self):
        page = self._page()
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_preview()
        self.assertEqual(warning.call_args[0][2], '请先选择文件')

    def test_preview_without_format_warns(self):
        page = self._page()
        page._current_file = str(self._source_file())
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_preview()
        self.assertEqual(warning.call_args[0][2], '请选择输出格式')

    def test_preview_build_failure_warns(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page.select_format('mp4')
        self.converter.build_command.return_value = None
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_preview()
        self.assertEqual(warning.call_args[0][2], '无法构建命令，请检查参数')

    def test_preview_windows_quotes_arguments_with_spaces(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page.select_format('mp4')
        self.converter.build_command.return_value = ['ffmpeg', '-i', 'a b.mp4', 'out.mp4']
        with windows_platform(), \
                patch('gui.pages.convert_page.QMessageBox') as box_cls:
            page._on_preview()
        text = box_cls.return_value.setText.call_args.args[0]
        self.assertIn('"a b.mp4"', text)
        box_cls.return_value.exec.assert_called_once()

    def test_preview_posix_uses_shell_join(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page.select_format('mp4')
        self.converter.build_command.return_value = ['ffmpeg', '-i', "a'b.mp4"]
        with posix_platform(), \
                patch.object(pc, 'shell_join', return_value='JOINED') as join, \
                patch('gui.pages.convert_page.QMessageBox') as box_cls:
            page._on_preview()
        join.assert_called_once_with(self.converter.build_command.return_value)
        self.assertEqual(box_cls.return_value.setText.call_args.args[0], 'JOINED')


class TestPageStateHelpers(_ConvertPageTestBase):
    """堆叠布局、主题刷新、GPU 转发、清空与清理。"""

    def test_is_converting_tracks_worker(self):
        page = self._page()
        self.assertFalse(page.is_converting())
        page._worker = self._worker_stub(running=True)
        self.assertTrue(page.is_converting())
        page._worker = self._worker_stub(running=False)
        self.assertFalse(page.is_converting())

    def test_set_stacked_toggles_splitter(self):
        page = self._page()
        self.assertEqual(page.splitter.orientation().name, 'Horizontal')
        page.set_stacked(True)
        self.assertTrue(page._stacked)
        self.assertEqual(page.splitter.orientation().name, 'Vertical')
        self.assertEqual(page._left_col.minimumWidth(), 0)
        self.assertEqual(page._right_col.minimumWidth(), 0)
        page.set_stacked(False)
        self.assertFalse(page._stacked)
        self.assertEqual(page.splitter.orientation().name, 'Horizontal')
        self.assertEqual(page._right_col.minimumWidth(), 360)

    def test_refresh_theme_refreshes_children(self):
        page = self._page()
        page.file_drop.refresh_icons = MagicMock()
        page.param_panel.refresh_icons = MagicMock()
        page.progress_panel.refresh_icons = MagicMock()
        page.refresh_theme()
        page.file_drop.refresh_icons.assert_called_once()
        page.param_panel.refresh_icons.assert_called_once()
        page.progress_panel.refresh_icons.assert_called_once()

    def test_set_gpu_available_forwarded(self):
        page = self._page()
        page.param_panel.set_gpu_available = MagicMock()
        page.set_gpu_available(True, 'RTX 3060', 'nvidia')
        page.param_panel.set_gpu_available.assert_called_once_with(
            True, 'RTX 3060', 'nvidia')

    def test_set_gpu_status_caches_and_forwards(self):
        page = self._page()
        status = SimpleNamespace(usable=True)
        page.param_panel.set_gpu_status = MagicMock()
        page.set_gpu_status(status)
        self.assertIs(page._gpu_status, status)
        page.param_panel.set_gpu_status.assert_called_once_with(status)

    def test_clear_resets_current_state(self):
        page = self._page()
        page._current_file = str(self._source_file())
        page._file_info = {'valid': True}
        page.select_format('mp4')
        page.progress_panel.append_log('info', '旧日志')
        page.clear()
        self.assertIsNone(page._current_file)
        self.assertEqual(page._file_info, {})
        self.assertIsNone(page.format_selector.selected_format)
        self.assertEqual(page.progress_panel.status_label.text(), '就绪')
        self.assertEqual(page.label_output_preview.text(),
                         '输出文件名将在选择文件与格式后显示')

    def test_cleanup_stops_all_workers_and_resets_ui(self):
        page = self._page()
        page._worker = self._worker_stub(running=True)
        page._crop_worker = self._worker_stub(running=True)
        page._info_worker = self._worker_stub(running=True)
        page._stop_worker = MagicMock(return_value=None)
        page.cleanup()
        self.converter.cleanup.assert_called_once()
        self.assertEqual(page._stop_worker.call_count, 3)
        self.assertIsNone(page._worker)
        self.assertIsNone(page._crop_worker)
        self.assertIsNone(page._info_worker)
        self.assertFalse(page.progress_panel.btn_cancel.isEnabled())
        self.assertTrue(page.btn_convert.isEnabled())


if __name__ == '__main__':
    unittest.main()
