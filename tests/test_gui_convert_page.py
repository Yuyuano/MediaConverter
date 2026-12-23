"""转换页行为测试（offscreen）。

覆盖 ``gui/pages/convert_page.py``：格式选择与参数面板联动、输出目录 / 文件名
预览与校验、批量 / 预览入口的可用性、状态更新、裁剪入口，以及开始转换
时的 worker 启动与回调。

外部依赖全部替身化：
* ``InfoWorker`` / ``ConvertWorker`` / ``CropWorker`` 换成 MagicMock，不启动真实
  QThread；FFmpeg / ffprobe 子进程因此完全不会被执行；
* ``QMessageBox`` / ``QFileDialog`` 全部 mock，不弹真实模态框；
* ``BatchDialog`` / ``InfoDialog`` 换成 MagicMock；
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

from PyQt6.QtCore import QObject, QPoint, Qt, pyqtSignal  # noqa: E402
from PyQt6.QtGui import QKeySequence, QPixmap, QShortcut  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QSizePolicy  # noqa: E402

from core import platform_compat as pc  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from core.target_size import MIN_VIDEO_KBPS, target_size_to_bitrate  # noqa: E402
from gui import design as D  # noqa: E402
from gui.dialogs.crop_dialog import CropDialog  # noqa: E402
from gui.pages.convert_page import ConvertPage, _unique_path  # noqa: E402
from gui.widgets.param_panel import ParamPanel  # noqa: E402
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
        self.reset_cancellation = MagicMock()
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
        self.assertEqual(page.btn_convert.text(), '开始转换')
        self.assertEqual(page.btn_preview.text(), '预览命令')
        self.assertTrue(page.btn_open_out.isHidden())
        self.assertEqual(page.action_bar.objectName(), 'actionBar')
        self.assertEqual(page.splitter.count(), 2)
        self.assertEqual(page.progress_panel.status_label.text(), '就绪')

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

    def test_default_output_dir_from_settings_is_only_default(self):
        page = self._page()
        target = str(self.dir / 'settings-out')
        page.set_default_output_dir(target)
        self.assertEqual(page.combo_output.currentText(), target)
        # 用户手改后，再次应用设置不覆盖当前选择
        page.combo_output.setCurrentText(str(self.dir / 'manual'))
        page.set_default_output_dir(str(self.dir / 'other'))
        self.assertEqual(page.combo_output.currentText(),
                         str(self.dir / 'manual'))
        page.set_default_output_dir('')
        self.assertEqual(page.combo_output.currentText(), '与源文件同目录')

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

    def test_compress_defers_while_info_probe_running(self):
        """P1 GUI #9：信息未返回时不在 GUI 线程补跑 ffprobe，而是等探测完成后自动继续。"""
        page = self._compress_page(duration=60.0)
        page._file_info = {}
        source = page._current_file
        info_worker = MagicMock(name='InfoWorker')
        info_worker.isRunning.return_value = True
        page._info_worker = info_worker
        page._start_convert = MagicMock()
        page._on_convert()
        # 不阻塞、不补跑 ffprobe、不启动转换；记录待办动作
        self.converter.get_info.assert_not_called()
        page._start_convert.assert_not_called()
        self.assertEqual(page._pending_compress_action, 'convert')
        self.assertTrue(any('正在读取视频信息' in line for line in self.status))
        # 信息返回后由 UI 线程自动继续（QTimer.singleShot 立即投递）
        with patch('gui.pages.convert_page.QTimer.singleShot',
                   side_effect=lambda _ms, fn: fn()):
            page._on_info_ready(source, {'valid': True, 'duration': 60.0})
        page._start_convert.assert_called_once()
        opts = page._start_convert.call_args.args[2]
        self.assertEqual(opts.bitrate, f'{target_size_to_bitrate(60.0, 10)}k')
        self.assertEqual(page._pending_compress_action, '')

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


class TestCompressPreview(_ConvertPageTestBase):
    """智能压缩：预览命令必须与真正执行时构建的命令完全一致。"""

    def _compress_page(self, duration=120.0, target_mb=10, fmt='mp4'):
        page = self._page()
        page._current_file = str(self._source_file())
        if fmt:
            page.select_format(fmt)
        page._file_info = {'valid': True, 'duration': duration}
        page.param_panel.check_compress.setChecked(True)
        page.param_panel.spin_compress.setValue(target_mb)
        return page

    @staticmethod
    def _fake_build_command(input_file, output_file, opts):
        """模拟 core.Converter.build_command：目标码率会落成 -b:v。"""
        return ['ffmpeg', '-i', input_file, '-b:v', opts.bitrate, output_file]

    def test_preview_uses_same_compress_options_as_execution(self):
        page = self._compress_page()
        self.converter.build_command.side_effect = self._fake_build_command
        expected_bitrate = f'{target_size_to_bitrate(120.0, 10)}k'

        with patch('gui.pages.convert_page.QMessageBox') as box_cls:
            page._on_preview()
        preview_text = box_cls.return_value.setText.call_args.args[0]
        preview_input, preview_output, preview_opts = (
            self.converter.build_command.call_args.args)

        # 预览命令真的带上了目标码率（修复前走的是普通转换分支，没有 -b:v）
        self.assertIn('-b:v', preview_text)
        self.assertIn(expected_bitrate, preview_text)
        self.assertEqual(preview_opts.bitrate, expected_bitrate)
        self.assertEqual(preview_opts.audio_bitrate, '128k')
        self.assertEqual(preview_opts.preset, 'slow')
        # 智能压缩自行反推码率，不注入格式基线
        self.converter.get_default_opts.assert_not_called()

        # 执行路径构建的参数 / 输入 / 输出与预览完全一致
        page._start_convert = MagicMock()
        with patch('gui.pages.convert_page.QMessageBox'):
            page._on_convert()
        exec_input, exec_output, exec_opts = page._start_convert.call_args.args
        self.assertEqual(preview_input, exec_input)
        self.assertEqual(_real(preview_output), _real(exec_output))
        self.assertEqual(preview_opts, exec_opts)
        self.assertEqual(Path(preview_output).name, 'clip_compressed.MP4')

    def test_preview_compress_without_duration_warns_and_skips_build(self):
        page = self._compress_page(duration=0)
        self.converter.build_command.return_value = ['ffmpeg']
        with patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_preview()
        self.assertEqual(warning.call_args[0][2], '无法获取视频时长')
        self.converter.build_command.assert_not_called()

    def test_preview_compress_without_format_matches_mp4_execution(self):
        page = self._compress_page(fmt=None)
        self.converter.build_command.side_effect = self._fake_build_command
        with patch('gui.pages.convert_page.QMessageBox'):
            page._on_preview()
        self.converter.build_command.assert_called_once()
        preview_output = self.converter.build_command.call_args.args[1]
        # 与 _run_compress 的默认扩展名一致（未选格式时按 mp4 执行）
        self.assertEqual(Path(preview_output).name, 'clip_compressed.mp4')


class TestConvertWorkerLifecycle(_ConvertPageTestBase):
    """worker 启动 / 回调 / 取消 / 超时收尾。"""

    def test_start_convert_wires_worker_and_locks_ui(self):
        page = self._page()
        worker = self.convert_worker_cls.return_value
        opts = ConvertOptions()
        page._start_convert('in.mp4', 'out.mp4', opts)
        self.converter.reset_cancellation.assert_called_once()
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


class TestBoxCropEntry(_ConvertPageTestBase):
    """「框选裁剪」入口：无文件提示、对话框参数、结果回填。"""

    def _dialog_stub(self, accepted=True, result=(5, 6, 50, 40)):
        dialog = MagicMock(name='CropDialog')
        dialog.exec.return_value = (QDialog.DialogCode.Accepted if accepted
                                    else QDialog.DialogCode.Rejected)
        dialog.result_crop.return_value = result
        return dialog

    def test_without_file_warns(self):
        page = self._page('video')
        dialog = self._dialog_stub()
        with patch('gui.dialogs.crop_dialog.CropDialog',
                   return_value=dialog) as dialog_cls, \
                patch('gui.pages.convert_page.QMessageBox.warning') as warning:
            page._on_box_crop('video')
        self.assertEqual(warning.call_args[0][2], '请先选择文件')
        dialog_cls.assert_not_called()

    def test_video_dialog_uses_current_crop_and_start_position(self):
        page = self._page('video')
        page._current_file = str(self._source_file())
        panel = page.param_panel
        panel.input_start.setText('00:00:12.500')
        panel.spin_crop_w.setValue(320)
        panel.spin_crop_h.setValue(240)
        panel.spin_crop_x.setValue(4)
        panel.spin_crop_y.setValue(8)
        dialog = self._dialog_stub(result=(10, 20, 100, 80))
        with patch('gui.dialogs.crop_dialog.CropDialog',
                   return_value=dialog) as dialog_cls:
            page._on_box_crop('video')
        dialog_cls.assert_called_once_with(
            self.converter, page._current_file, 'video', (4, 8, 320, 240),
            12.5, page)
        self.assertEqual(
            (panel.spin_crop_w.value(), panel.spin_crop_h.value(),
             panel.spin_crop_x.value(), panel.spin_crop_y.value()),
            (100, 80, 10, 20))
        self.assertEqual(self.status[-1], '已应用框选裁剪: 100×80+10+20')

    def test_image_dialog_has_no_position_and_empty_crop(self):
        page = self._page('image')
        page._current_file = str(self._source_file('pic.png'))
        dialog = self._dialog_stub(result=(1, 2, 30, 40))
        with patch('gui.dialogs.crop_dialog.CropDialog',
                   return_value=dialog) as dialog_cls:
            page._on_box_crop('image')
        dialog_cls.assert_called_once_with(
            self.converter, page._current_file, 'image', None, 0.0, page)
        panel = page.param_panel
        self.assertEqual(
            (panel.spin_crop_w.value(), panel.spin_crop_h.value(),
             panel.spin_crop_x.value(), panel.spin_crop_y.value()),
            (30, 40, 1, 2))

    def test_rejected_dialog_keeps_parameters(self):
        page = self._page('image')
        page._current_file = str(self._source_file('pic.png'))
        page.param_panel.spin_crop_w.setValue(64)
        page.param_panel.spin_crop_h.setValue(48)
        dialog = self._dialog_stub(accepted=False, result=None)
        with patch('gui.dialogs.crop_dialog.CropDialog',
                   return_value=dialog):
            page._on_box_crop('image')
        self.assertEqual(page.param_panel.spin_crop_w.value(), 64)
        self.assertEqual(page.param_panel.spin_crop_h.value(), 48)
        self.assertEqual(self.status, [])


class _SyncFrameGrabWorker(QObject):
    """FrameGrabWorker 替身：start() 时同步发 frame_ready，不起真线程。"""

    frame_ready = pyqtSignal(str, str)
    finished = pyqtSignal()

    def __init__(self, converter, source: str, position: float = 0.0):
        super().__init__()
        self.converter = converter
        self.source = source
        self.position = float(position)
        self.path = ''

    def start(self):
        self.frame_ready.emit(self.source, self.path)
        self.finished.emit()

    def isRunning(self):
        return False

    def deleteLater(self):
        pass


class TestCropDialog(_ConvertPageTestBase):
    """CropDialog：图片 / 视频取帧、应用与取消语义。"""

    def _image_file(self):
        pixmap = QPixmap(320, 240)
        pixmap.fill()
        path = self.dir / 'frame.png'
        self.assertTrue(pixmap.save(str(path)))
        return str(path)

    def test_image_mode_returns_selected_crop(self):
        dialog = CropDialog(self.converter, self._image_file(), 'image',
                            (10, 20, 100, 80))
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.windowTitle(), '框选裁剪')
        self.assertTrue(dialog.isModal())
        self.assertEqual(dialog.overlay.crop(), (10, 20, 100, 80))
        self.assertTrue(dialog.overlay.btn_apply.isEnabled())
        dialog.overlay.applied.emit()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.result_crop(), (10, 20, 100, 80))

    def test_cancel_returns_none(self):
        dialog = CropDialog(self.converter, self._image_file(), 'image')
        self.addCleanup(dialog.deleteLater)
        dialog.overlay.cancelled.emit()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertIsNone(dialog.result_crop())

    def test_invalid_image_warns_and_disables_apply(self):
        with patch('gui.dialogs.crop_dialog.QMessageBox.warning') as warning:
            dialog = CropDialog(self.converter,
                                str(self.dir / 'missing.png'), 'image')
        self.addCleanup(dialog.deleteLater)
        warning.assert_called_once()
        self.assertFalse(dialog.overlay.btn_apply.isEnabled())
        self.assertIsNone(dialog.result_crop())

    def test_video_mode_grabs_frame_at_position(self):
        path = self._image_file()
        seen = {}

        class _Worker(_SyncFrameGrabWorker):
            def __init__(self, converter, source, position=0.0):
                super().__init__(converter, source, position)
                self.path = path
                seen['source'] = source
                seen['position'] = position

        with patch('gui.dialogs.crop_dialog.FrameGrabWorker', _Worker):
            dialog = CropDialog(self.converter, 'clip.mp4', 'video',
                                None, 12.5)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(seen, {'source': 'clip.mp4', 'position': 12.5})
        self.assertEqual(dialog.overlay.crop(), (0, 0, 320, 240))
        self.assertTrue(dialog.overlay.btn_apply.isEnabled())
        dialog.overlay.applied.emit()
        self.assertEqual(dialog.result_crop(), (0, 0, 320, 240))

    def test_video_grab_failure_warns_and_blocks_apply(self):
        class _FailWorker(_SyncFrameGrabWorker):
            def start(self):
                self.frame_ready.emit(self.source, '')
                self.finished.emit()

        with patch('gui.dialogs.crop_dialog.FrameGrabWorker', _FailWorker), \
                patch('gui.dialogs.crop_dialog.QMessageBox.warning') as warning:
            dialog = CropDialog(self.converter, 'clip.mp4', 'video')
        self.addCleanup(dialog.deleteLater)
        warning.assert_called_once()
        self.assertFalse(dialog.overlay.btn_apply.isEnabled())
        dialog.overlay.applied.emit()
        self.assertIsNone(dialog.result_crop())


class TestCropGroupImageMode(_ConvertPageTestBase):
    """画面裁剪组：视频 / 图片可见、按钮样式与图片参数回放。"""

    def test_box_crop_button_style(self):
        panel = self._page('video').param_panel
        button = panel.btn_box_crop
        self.assertEqual(button.text(), '框选裁剪')
        self.assertEqual(button.objectName(), 'primaryBtn')
        policy = button.sizePolicy()
        self.assertEqual(policy.horizontalPolicy(), QSizePolicy.Policy.Fixed)
        self.assertEqual(policy.verticalPolicy(), QSizePolicy.Policy.Fixed)

    def test_crop_group_visible_for_video_and_image_only(self):
        for media_type in ('video', 'image'):
            with self.subTest(media_type=media_type):
                panel = self._page(media_type).param_panel
                self.assertFalse(panel._crop_panel.isHidden())
                self.assertFalse(panel.spin_crop_w.isHidden())
        audio = self._page('audio').param_panel
        self.assertTrue(audio._crop_panel.isHidden())

    def test_box_crop_signal_carries_media_type(self):
        for media_type in ('video', 'image'):
            with self.subTest(media_type=media_type):
                # 裸面板：页面会同时连到真正打开对话框的槽，这里只测按钮信号
                panel = ParamPanel()
                panel.set_media_type(media_type)
                received = []
                panel.box_crop_requested.connect(received.append)
                panel.btn_box_crop.click()
                self.assertEqual(received, [media_type])

    def test_page_connects_box_crop_signal(self):
        page = self._page('image')
        page._current_file = str(self._source_file('pic.png'))
        dialog = MagicMock(name='CropDialog')
        dialog.exec.return_value = QDialog.DialogCode.Rejected
        dialog.result_crop.return_value = None
        with patch('gui.dialogs.crop_dialog.CropDialog',
                   return_value=dialog) as dialog_cls:
            page.param_panel.box_crop_requested.emit('image')
        dialog_cls.assert_called_once()
        self.assertEqual(dialog_cls.call_args.args[2], 'image')

    def test_auto_crop_detect_disabled_in_image_mode(self):
        panel = self._page('image').param_panel
        self.assertFalse(panel.btn_auto_crop.isEnabled())
        panel.set_crop_result(10, 8, 1, 2)
        self.assertFalse(panel.btn_auto_crop.isEnabled())

    def test_image_options_include_crop(self):
        page = self._page('image')
        panel = page.param_panel
        panel.spin_crop_w.setValue(640)
        panel.spin_crop_h.setValue(480)
        panel.spin_crop_x.setValue(12)
        panel.spin_crop_y.setValue(34)
        opts = page._get_options()
        self.assertEqual(
            (opts.crop_w, opts.crop_h, opts.crop_x, opts.crop_y),
            (640, 480, 12, 34))

    def test_image_crop_needs_both_dimensions(self):
        page = self._page('image')
        page.param_panel.spin_crop_w.setValue(640)
        self.assertIsNone(page._get_options().crop_w)

    def test_image_apply_options_restores_and_resets_crop(self):
        panel = self._page('image').param_panel
        panel.apply_options({'quality': 80, 'crop_w': 100, 'crop_h': 80,
                             'crop_x': 10, 'crop_y': 20})
        self.assertEqual(
            (panel.spin_crop_w.value(), panel.spin_crop_h.value(),
             panel.spin_crop_x.value(), panel.spin_crop_y.value()),
            (100, 80, 10, 20))
        panel.apply_options({'quality': 80})
        self.assertEqual(panel.spin_crop_w.value(), 0)
        self.assertEqual(panel.spin_crop_h.value(), 0)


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


class TestBatchPreview(_ConvertPageTestBase):
    """批量 / 命令预览入口的可用性。"""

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
        dialog_cls.assert_called_once_with(
            self.converter, page, hardware_acceleration=True)
        dialog_cls.return_value.exec.assert_called_once()

    def test_batch_dialog_rate_control_and_lookahead(self):
        from gui.dialogs.batch_dialog import BatchDialog
        dialog = BatchDialog(self.converter, hardware_acceleration=False)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.check_gpu.isChecked())
        self.assertEqual(dialog.combo_rate_control.currentData(), '')
        values = [dialog.combo_rate_control.itemData(i)
                  for i in range(dialog.combo_rate_control.count())]
        for mode in ('vbr', 'cbr', 'cq', 'cqp'):
            self.assertIn(mode, values)
        self.assertFalse(dialog.spin_lookahead.isEnabled())
        dialog.check_lookahead.setChecked(True)
        self.assertTrue(dialog.spin_lookahead.isEnabled())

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


class TestCompactConvertLayout(_ConvertPageTestBase):
    """精简主页 + 高级设置抽屉 + 压缩体积任务模式。"""

    def test_home_shows_summary_and_keeps_param_panel_in_hidden_drawer(self):
        page = self._page('video')
        self.assertTrue(page._drawer.isHidden())
        self.assertFalse(page.summary_card.isHidden())
        self.assertTrue(page.compress_card.isHidden())
        self.assertIn('原图', page._summary_values['resolution'].text())
        self.assertIn('原帧', page._summary_values['fps'].text())
        self.assertIn('CRF 23', page._summary_values['quality'].text())
        self.assertIn('192k', page._summary_values['audio'].text())

    def test_quick_quality_updates_param_panel_and_summary(self):
        page = self._page('video')
        page._quick_quality_btns[18].click()
        self.assertEqual(page.param_panel.spin_quality.value(), 18)
        self.assertTrue(page.param_panel._quality_user_set)
        self.assertTrue(page._quick_quality_btns[18].isChecked())
        self.assertIn('18', page._summary_values['quality'].text())

        page._quick_quality_btns[28].click()
        self.assertEqual(page.param_panel.spin_quality.value(), 28)
        self.assertFalse(page._quick_quality_btns[18].isChecked())
        self.assertTrue(page._quick_quality_btns[28].isChecked())
        self.assertIn('28', page._summary_values['quality'].text())

    def test_advanced_drawer_opens_and_closes_on_scrim_click(self):
        page = self._page('video')
        page.resize(1200, 800)
        page.show()
        QApplication.processEvents()
        page.open_advanced_drawer()
        QApplication.processEvents()
        self.assertFalse(page._drawer.isHidden())
        self.assertEqual(page._drawer.geometry(), page.rect())
        self.assertEqual(page._drawer.parent(), page)
        self.assertEqual(page._drawer.panel, page.param_card)

        QTest.mouseClick(page._drawer, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, QPoint(5, 5))
        QApplication.processEvents()
        self.assertTrue(page._drawer.isHidden())

    def test_advanced_drawer_closes_with_escape_and_follows_resize(self):
        page = self._page('video')
        page.resize(1200, 800)
        page.show()
        QApplication.processEvents()
        page.open_advanced_drawer()
        page.resize(1000, 760)
        QApplication.processEvents()
        self.assertEqual(page._drawer.geometry(), page.rect())
        page._drawer._esc_shortcut.activated.emit()
        QApplication.processEvents()
        self.assertTrue(page._drawer.isHidden())

    def test_video_compress_mode_switches_header_cards_and_action_text(self):
        page = self._page('video')
        page.show()
        QApplication.processEvents()
        page.set_task_mode('compress')
        self.assertEqual(page._task_mode, 'compress')
        self.assertEqual(page.header.title_label.text(), '压缩体积')
        self.assertIn('目标大小', page.header.subtitle_label.text())
        self.assertTrue(page.summary_card.isHidden())
        self.assertFalse(page.compress_card.isHidden())
        self.assertTrue(page.param_panel.is_compress_enabled())
        self.assertEqual(page.btn_convert.text(), '开始压缩')
        self.assertTrue(page.btn_batch.isHidden())
        self.assertIsNotNone(page.format_selector.selected_format)
        self.assertEqual(page.format_selector.selected_format[0].lower(), 'mp4')

        page.set_task_mode('convert')
        self.assertEqual(page.header.title_label.text(), '视频转换')
        self.assertFalse(page.summary_card.isHidden())
        self.assertTrue(page.compress_card.isHidden())
        self.assertFalse(page.param_panel.is_compress_enabled())
        self.assertEqual(page.btn_convert.text(), '开始转换')
        self.assertFalse(page.btn_batch.isHidden())

    def test_compress_target_syncs_and_estimates_bitrate(self):
        page = self._page('video')
        page.set_task_mode('compress')
        page._file_info = {'valid': True, 'duration': 60.0}
        page._update_compress_estimate()
        self.assertIn('kbps', page.compress_estimate.text())
        page.compress_target.setValue(120)
        self.assertEqual(page.param_panel.get_compress_target_mb(), 120)
        page.param_panel.spin_compress.setValue(80)
        self.assertEqual(page.compress_target.value(), 80)
        self.assertIn('kbps', page.compress_estimate.text())

    def test_compress_task_keeps_its_switch_enabled(self):
        page = self._page('video')
        page.set_task_mode('compress')
        page.param_panel.check_compress.setChecked(False)
        self.assertTrue(page.param_panel.check_compress.isChecked())

    def test_convert_refuses_while_shared_batch_is_running(self):
        page = self._page('video')
        page._current_file = 'x.mp4'
        page.shared_busy_checker = lambda: True
        page._run_compress = MagicMock()
        with patch('gui.pages.convert_page.QMessageBox.warning') as warn:
            page._on_convert()
        warn.assert_called_once()
        page._run_compress.assert_not_called()


if __name__ == '__main__':
    unittest.main()
