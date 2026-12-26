"""视频剪辑页（gui/pages/edit_page.py）测试（offscreen）。

预览后端一律降级：offscreen 平台没有真实 HWND，本页必须显示中文原因且
参数编辑 / 导出仍可用；真实 libmpv 播放验证见 ``scripts/mpv_smoke.py``。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QKeySequence, QShortcut  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QSizePolicy  # noqa: E402

from core import proxy_cache  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from gui import anim  # noqa: E402
from gui import design as D  # noqa: E402
from gui.pages.edit_page import EditPage  # noqa: E402
from gui.widgets.responsive import FieldRow  # noqa: E402
from isolation import DataRootIsolation, temp_data_root  # noqa: E402


class _StubConverter:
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


class _FakePipeline:
    """预览管线替身：只实现 EditPage 会调用的 PreviewPipeline 接口。

    真实 libmpv 的播放时序（ab-loop 回绕 / 异步 loadfile）无法在 offscreen
    单测里复现，这里用可手动设置的 ``position`` 模拟 time_pos 的推进。
    """

    def __init__(self, position: float = 0.0, paused: bool = True):
        self.position = float(position)
        self.paused = bool(paused)
        self.closed = False
        self.idle_active = False
        self.opened = []
        self.starts = []
        self.seeks = []
        self.ab_loops = []
        self.quality_calls = []
        self.model_calls = []

    @property
    def time_pos(self):
        return self.position

    @property
    def duration(self):
        return 0.0

    def open(self, path, start=None):
        self.opened.append(path)
        self.starts.append(start)
        if start is not None:
            self.position = float(start)
        return True

    def close(self):
        self.closed = True

    def set_paused(self, paused):
        self.paused = bool(paused)
        return True

    def toggle_pause(self):
        return self.set_paused(not self.paused)

    def seek(self, seconds, exact=True):
        self.position = float(seconds)
        self.seeks.append((self.position, exact))
        return True

    def frame_step(self, direction=1):
        return True

    def apply_quality(self, quality):
        self.quality_calls.append(quality)
        return True

    def apply_model(self, model, width=1280, height=720, *,
                    quality='original'):
        self.model_calls.append((model, width, height, quality))
        return True

    def set_ab_loop(self, start, end):
        self.ab_loops.append((start, end))
        return True


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-editpage-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        # 关闭动效：进度条 / 折叠动画会让断言依赖事件循环时序
        anim.set_motion_enabled(False)
        self.addCleanup(anim.set_motion_enabled, None)
        self.converter = _StubConverter()
        self.page = EditPage(self.converter)
        self.addCleanup(self._destroy)
        # 不启动真实后台线程（雪碧图 / 关键帧探测在别处单独覆盖）
        self.page._start_timeline_workers = MagicMock()

    def _destroy(self):
        try:
            self.page._preview_timer.stop()
            self.page._play_timer.stop()
            self.page.deleteLater()
        except RuntimeError:
            pass

    # ── 辅助 ──
    def _load(self, duration=30.0):
        self.page._media_path = str(self.dir / 'clip.mp4')
        self.page._on_info_ready(self.page._media_path,
                                 {'valid': True, 'duration': duration})
        self.page._preview_timer.stop()

    def _set_cuts(self, start, end):
        self.page._set_cut_value('start', start)
        self.page._set_cut_value('end', end)

    def _shortcut_keys(self):
        return {shortcut.key().toString()
                for shortcut in self.page.findChildren(QShortcut)}


class TestConstruction(_Base):

    def test_widgets_and_defaults(self):
        self.assertIsNotNone(self.page.timeline)
        self.assertIsNotNone(self.page.progress_panel)
        self.assertFalse(self.page.btn_play.isEnabled(),
                         '未加载视频时播放按钮应禁用')
        self.assertEqual(self.page._format(), 'mp4')
        self.assertEqual(self.page.combo_format.findData('mkv') > -1, True)
        self.assertEqual(self.page._model.start, 0.0)
        self.assertIsNone(self.page._model.end)

    def test_shortcuts_registered(self):
        keys = self._shortcut_keys()
        for sequence in ('Ctrl+O', 'Ctrl+E', 'Ctrl+P',
                         'Left', 'Right', 'Shift+Left', 'Shift+Right',
                         'Alt+I', 'Alt+O', 'Ctrl+K'):
            self.assertIn(QKeySequence(sequence).toString(), keys, sequence)
        # Space 不能用 QShortcut（WindowShortcut 会抢走复选框 / 按钮的空格键），
        # 改由 keyPressEvent 处理，见下面的行为测试。
        self.assertNotIn('Space', keys)
        # 方向键必须只作用于时间轴（否则会抢走时间码输入框的光标移动）
        for shortcut in self.page.findChildren(QShortcut):
            if shortcut.key().toString() in ('Left', 'Right', 'Shift+Left',
                                             'Shift+Right'):
                self.assertEqual(shortcut.context(),
                                 Qt.ShortcutContext.WidgetWithChildrenShortcut)
                self.assertIs(shortcut.parent(), self.page.timeline)

    def test_space_toggles_play_without_stealing_control_space(self):
        """预览 / 时间轴聚焦时空格播放；复选框聚焦时空格仍切换自己。"""
        self._load(duration=30.0)
        self.page.show()
        QApplication.processEvents()

        self.page.preview_surface.setFocus()
        QApplication.processEvents()
        with patch.object(self.page, '_toggle_play') as toggle:
            QTest.keyClick(self.page.preview_surface, Qt.Key.Key_Space)
            QApplication.processEvents()
            toggle.assert_called_once()

        self.page.timeline.setFocus()
        QApplication.processEvents()
        with patch.object(self.page, '_toggle_play') as toggle:
            QTest.keyClick(self.page.timeline, Qt.Key.Key_Space)
            QApplication.processEvents()
            toggle.assert_called_once()

        checkbox = self.page.check_stream_copy
        checkbox.setChecked(False)
        checkbox.setFocus()
        QApplication.processEvents()
        with patch.object(self.page, '_toggle_play') as toggle:
            QTest.keyClick(checkbox, Qt.Key.Key_Space)
            QApplication.processEvents()
            toggle.assert_not_called()
        self.assertTrue(checkbox.isChecked())

    def test_stacked_orientation(self):
        self.page.set_stacked(True)
        self.assertEqual(self.page.top_splitter.orientation(),
                         Qt.Orientation.Vertical)
        self.page.set_stacked(False)
        self.assertEqual(self.page.top_splitter.orientation(),
                         Qt.Orientation.Horizontal)

    def test_pool_column_has_room_for_file_names(self):
        """视频池默认分栏要放得下中文文件名 + 时长/分辨率信息。"""
        self.assertGreater(D.POOL_DEFAULT_W, D.POOL_MIN_W)
        self.assertGreaterEqual(D.POOL_MIN_W, 260)
        self.assertEqual(self.page.media_pool.minimumWidth(), D.POOL_MIN_W)
        self.page.resize(1069, 760)
        self.page.show()
        QApplication.processEvents()
        self.page.resize(1069, 760)
        QApplication.processEvents()
        pool_width = self.page.bottom_splitter.sizes()[0]
        self.assertGreaterEqual(pool_width, D.POOL_DEFAULT_W,
                                f'视频池分栏只有 {pool_width}px，文件名会被省略')

    def test_gpu_available(self):
        self.assertFalse(self.page.check_gpu.isEnabled())
        self.page.set_gpu_available(True, 'RTX 4090', 'nvidia')
        self.assertTrue(self.page.check_gpu.isEnabled())
        self.assertTrue(self.page.check_gpu.isChecked())
        self.assertIn('RTX 4090', self.page.check_gpu.toolTip())

    def test_hardware_acceleration_switch_moved_to_settings(self):
        self.assertTrue(self.page.check_gpu.isHidden())
        self.page.set_gpu_available(True, 'RTX 4090', 'nvidia')
        self.page.set_hardware_acceleration(False)
        self.assertFalse(self.page.check_gpu.isChecked())
        self.assertTrue(self.page.check_gpu.isHidden())
        self.page.set_hardware_acceleration(True)
        self.assertTrue(self.page.check_gpu.isChecked())

    def test_default_output_dir_is_only_a_default(self):
        self.page.set_default_output_dir(r'D:\out')
        self.assertEqual(self.page.combo_output.currentText(), r'D:\out')
        # 用户手动改过目录后，再改设置不能覆盖当前选择
        self.page.combo_output.setCurrentText(r'D:\custom')
        self.page.set_default_output_dir(r'D:\other')
        self.assertEqual(self.page.combo_output.currentText(), r'D:\custom')
        # 恢复默认（空）会清空目录选择
        self.page.set_default_output_dir('')
        self.assertEqual(self.page.combo_output.currentText(),
                         '与源文件同目录')


class TestMediaLoading(_Base):

    def test_info_ready_populates_model_and_timeline(self):
        self._load(30.0)
        self.assertEqual(self.page._duration, 30.0)
        self.assertEqual(self.page.timeline.duration, 30.0)
        self.assertEqual(self.page.timeline.selection, (0.0, 30.0))
        self.assertEqual(self.page._model.end, 30.0)
        self.assertEqual(self.page.label_duration.text(), '/ 00:00:30.000')

    def test_preview_degrades_without_native_window(self):
        self._load(30.0)
        self.assertIsNone(self.page._pipeline)
        text = self.page.preview_placeholder.text()
        self.assertTrue('offscreen' in text.lower() or '无界面' in text)
        self.assertIn('导出', text)

    def test_invalid_info_shows_reason(self):
        self.page._media_path = str(self.dir / 'broken.mp4')
        self.page._on_info_ready(self.page._media_path, {})
        self.assertIn('无法读取视频信息', self.page.preview_placeholder.text())

    def test_open_file_starts_info_worker(self):
        worker = MagicMock(name='InfoWorker')
        with patch('gui.pages.edit_page.InfoWorker', return_value=worker):
            self.page.open_file(str(self.dir / 'movie.mp4'))
        worker.start.assert_called_once()
        self.assertEqual(self.page._media_path, str(self.dir / 'movie.mp4'))
        self.assertIn('movie.mp4', self.page.label_media.text())

    def test_export_preview_mentions_output_file(self):
        self._load(30.0)
        self.page._update_export_preview()
        self.assertIn('clip_edited.mp4', self.page.label_output_preview.text())


class TestModelSync(_Base):

    def test_picture_controls_update_model(self):
        self._load(30.0)
        self.page.spin_crop_x.setValue(100)
        self.page.spin_crop_y.setValue(50)
        self.page.spin_crop_w.setValue(400)
        self.page.spin_crop_h.setValue(200)
        self.page.combo_rotate.setCurrentIndex(1)   # 90°
        self.page.check_flip_h.setChecked(True)
        self.page.spin_width.setValue(1280)
        self.page.spin_height.setValue(720)
        self.page._preview_timer.stop()
        model = self.page._model
        self.assertEqual(model.crop(), (400, 200, 100, 50))
        self.assertEqual(model.rotate, 90)
        self.assertTrue(model.flip_h)
        self.assertEqual((model.width, model.height), (1280, 720))

    def test_range_changed_updates_model_and_inputs(self):
        self._load(30.0)
        self.page.timeline.range_changed.emit(5.0, 20.0)
        self.page._preview_timer.stop()
        self.assertEqual(self.page._model.start, 5.0)
        self.assertEqual(self.page._model.end, 20.0)
        self.assertEqual(self.page.input_start.text(), '00:00:05.000')
        self.assertEqual(self.page.input_end.text(), '00:00:20.000')
        self.assertIn('15.000', self.page.label_selection.text())

    def test_edit_timecodes(self):
        self._load(30.0)
        self.page.input_start.setText('00:00:12.500')
        self.page._on_start_edited()
        self.assertEqual(self.page._model.start, 12.5)
        self.page.input_end.setText('00:00:20')
        self.page._on_end_edited()
        self.assertEqual(self.page._model.end, 20.0)
        self.page._preview_timer.stop()

    def test_invalid_timecode_reverts(self):
        self._load(30.0)
        self.page.input_start.setText('not-a-time')
        self.page._on_start_edited()
        self.assertEqual(self.page._model.start, 0.0)
        self.assertEqual(self.page.input_start.text(), '00:00:00.000')


class TestExport(_Base):

    def test_export_options_map_selection_and_transforms(self):
        self._load(30.0)
        self._set_cuts(10.0, 20.0)
        self.page.spin_crop_w.setValue(400)
        self.page.spin_crop_h.setValue(200)
        self.page.spin_crop_x.setValue(10)
        self.page.spin_crop_y.setValue(20)
        self.page.combo_rotate.setCurrentIndex(2)   # 180°
        self.page._preview_timer.stop()
        opts = self.page._build_export_options()
        self.assertEqual(opts.start_time, '00:00:10.000')
        self.assertEqual(opts.trim_duration, '00:00:10.000')
        self.assertEqual((opts.crop_w, opts.crop_h), (400, 200))
        self.assertEqual((opts.crop_x, opts.crop_y), (10, 20))
        self.assertEqual(opts.rotate, 180)
        self.assertEqual(opts.quality, 23, '应合入格式基线质量')

    def test_stream_copy_sets_option(self):
        self._load(30.0)
        self._set_cuts(0.0, 10.0)
        self.page.check_stream_copy.setChecked(True)
        self.page._preview_timer.stop()
        self.assertTrue(self.page._build_export_options().stream_copy)

    def test_rate_control_and_lookahead_feed_export_options(self):
        self._load(30.0)
        self._set_cuts(0.0, 10.0)
        self.page.combo_rate_control.setCurrentIndex(
            self.page.combo_rate_control.findData('cbr'))
        self.page.check_lookahead.setChecked(True)
        self.page.spin_lookahead.setValue(24)
        opts = self.page._build_export_options()
        self.assertEqual(opts.rate_control, 'cbr')
        self.assertEqual(opts.lookahead, 24)
        # 流复制时两个控件禁用，避免用户误以为会生效
        self.page.check_stream_copy.setChecked(True)
        self.assertFalse(self.page.combo_rate_control.isEnabled())
        self.assertFalse(self.page.check_lookahead.isEnabled())
        self.assertFalse(self.page.spin_lookahead.isEnabled())

    def test_stream_copy_rejects_non_keyframe_cut(self):
        self._load(30.0)
        self.page._keyframes = [0.0, 2.0, 4.0, 6.0]
        self._set_cuts(1.0, 4.0)
        self.page.check_stream_copy.setChecked(True)
        self.assertFalse(self.page._stream_copy_cut_ok())
        self.assertIn('关键帧', self.page.label_stream_copy.text())
        self.page._start_export = MagicMock()
        with patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_export()
        warning.assert_called_once()
        self.page._start_export.assert_not_called()

    def test_stream_copy_accepts_keyframe_cut(self):
        self._load(30.0)
        self.page._keyframes = [0.0, 2.0, 4.0, 6.0]
        self._set_cuts(2.0, 6.0)
        self.page.check_stream_copy.setChecked(True)
        self.assertTrue(self.page._stream_copy_cut_ok())
        self.page._start_export = MagicMock()
        self.page._on_export()
        self.page._start_export.assert_called_once()
        output = self.page._start_export.call_args.args[0]
        self.assertTrue(output.endswith('clip_edited.mp4'))

    def test_invalid_model_blocks_export(self):
        self._load(30.0)
        self.page._set_cut_value('start', 20.0)
        self.page._set_cut_value('end', 20.0)
        self.page._model.end = 10.0        # 非法：出点早于入点
        self.page._start_export = MagicMock()
        with patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_export()
        warning.assert_called_once()
        self.page._start_export.assert_not_called()

    def test_export_done_updates_state(self):
        self._load(30.0)
        done = []
        self.page.conversion_done.connect(lambda: done.append(True))
        self.page._on_export_done(True, str(self.dir / 'out' / 'clip_edited.mp4'))
        self.assertEqual(done, [True])
        self.assertFalse(self.page.btn_open_out.isHidden())
        self.assertEqual(self.page.last_output_dir(), str(self.dir / 'out'))
        self.assertEqual(self.page.progress_panel.progress_bar.value(), 100)

    def test_preview_command_requires_media(self):
        with patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_preview_command()
        warning.assert_called_once()


class TestResponsiveLayout(_Base):
    """右侧参数栏必须随窗口宽度自适应：不出现水平滚动条、不裁切控件"""

    def _layout(self, width: int, height: int = 760):
        self.page.resize(width, height)
        self.page.show()
        QApplication.processEvents()
        # 再 resize 一次：首次 show 时 splitter 还按 sizeHint 分配宽度，
        # 第二次才能拿到「窗口变化后」的真实分栏尺寸
        self.page.resize(width, height)
        QApplication.processEvents()
        return self.page.params_scroll

    def test_params_column_is_vertical_scroll_only(self):
        scroll = self._layout(1069)
        content = scroll.widget()
        self.assertFalse(scroll.horizontalScrollBar().isVisible())
        self.assertLessEqual(content.minimumSizeHint().width(),
                             scroll.viewport().width())
        self.assertGreaterEqual(scroll.width(), D.EDIT_PARAMS_MIN_W)

    def test_params_column_fits_at_narrow_page(self):
        scroll = self._layout(760)
        content = scroll.widget()
        self.assertFalse(scroll.horizontalScrollBar().isVisible())
        self.assertLessEqual(content.minimumSizeHint().width(),
                             scroll.viewport().width())

    def test_visible_field_rows_are_not_clipped(self):
        scroll = self._layout(1069)
        content = scroll.widget()
        rows = [row for row in content.findChildren(FieldRow)
                if row.isVisible()]
        self.assertGreaterEqual(len(rows), 4)
        for row in rows:
            for field in (row._label, *row._fields):
                if not field.isVisible():
                    continue
                self.assertLessEqual(
                    field.geometry().right(), row.width() + 1,
                    f'{type(field).__name__} 在 FieldRow 内被裁切: '
                    f'{field.geometry()} vs {row.width()}')

    def test_preview_controls_wrap_on_narrow_page(self):
        self._layout(1069)
        # 1069px 跨到 760px 时，Linux offscreen 的布局请求会晚于一次
        # processEvents 才落到子控件；复用 _layout() 的二次 resize，并让
        # 事件循环真正转一小圈，避免 CI 上把「尚未重排」误判成不换行。
        self._layout(760)
        QTest.qWait(30)
        self.assertTrue(
            self.page.preview_controls.is_stacked(),
            '窄页面下预览控制条必须换行，而不是把按钮压扁'
            f'（width={self.page.preview_controls.width()}, '
            f'needed={self.page.preview_controls._needed_width()}）')

    def test_analysis_buttons_wrap_into_grid(self):
        self._layout(1069)
        buttons = self.page.advanced._analysis_buttons
        self.assertEqual(len(buttons), 6)
        tops = {button.geometry().top() for button in buttons}
        self.assertGreaterEqual(len(tops), 2, '6 个分析按钮必须折成多行')
        for button in buttons:
            self.assertTrue(button.isVisible())
            self.assertLessEqual(button.geometry().right(),
                                 self.page.advanced.width() + 1)


class TestCropBox(_Base):
    """交互式框选裁剪：进入 / 双向同步 / 应用 / 取消 / 截帧失败降级"""

    def _frame(self):
        from PyQt6.QtGui import QColor, QPixmap
        path = str(self.dir / 'frame.png')
        pixmap = QPixmap(320, 180)
        pixmap.fill(QColor('#336699'))
        self.assertTrue(pixmap.save(path))
        return path

    def test_enter_shows_overlay_with_full_frame_box(self):
        self._load()
        self.page._crop_mode = True
        self.page._crop_entry = (0, 0, 0, 0)
        self.page._on_crop_frame_ready(self.page._media_path, self._frame())
        self.assertIs(self.page.preview_stack.currentWidget(),
                      self.page.crop_overlay)
        self.assertEqual(self.page.crop_overlay.crop(), (0, 0, 320, 180))

    def _assert_crop_canvas_not_clipped(self):
        overlay = self.page.crop_overlay
        canvas = overlay.canvas
        bottom = canvas.mapTo(overlay, canvas.rect().bottomLeft()).y()
        self.assertLessEqual(bottom, overlay.height() - 1,
                             '裁剪画布超出覆盖层底部会被裁掉，画面比例随之失真')
        self.assertGreaterEqual(canvas.height(), 120)
        rect = canvas._crop_wrect()
        self.assertAlmostEqual(rect.width() / rect.height(), 320 / 180,
                               places=2)
        self.assertLessEqual(rect.bottom(), canvas.height() + 0.5)

    def test_narrow_window_crop_canvas_is_not_clipped(self):
        """小窗（含低高度）下画布不能被提示栏顶出、出现只显示半截的裁剪框。"""
        self._load(duration=216.667)
        self.page.resize(1069, 760)
        self.page.show()
        QApplication.processEvents()
        self.page._crop_mode = True
        self.page._on_crop_frame_ready(self.page._media_path, self._frame())
        QTest.qWait(30)
        self._assert_crop_canvas_not_clipped()

        self.page.resize(820, 760)
        self.page.set_stacked(True)
        QApplication.processEvents()
        QTest.qWait(30)
        self._assert_crop_canvas_not_clipped()

    def test_very_narrow_window_crop_canvas_is_not_clipped(self):
        """极窄窗（600 / 560 / 700 宽）下裁剪画布仍不能被裁掉、比例不能失真。

        这几个宽度来自一次线下复现（画布被提示栏顶出、只显示半截）；此前只有
        1069x760 与 820x760(stacked) 两个尺寸有断言，窄档容易回归。
        """
        self._load(duration=216.667)
        self.page.show()
        self.page._crop_mode = True
        self.page._on_crop_frame_ready(self.page._media_path, self._frame())
        QTest.qWait(30)
        for width, height in ((600, 760), (560, 760), (700, 600)):
            with self.subTest(size=f'{width}x{height}'):
                self.page.resize(width, height)
                QApplication.processEvents()
                QTest.qWait(30)
                self._assert_crop_canvas_not_clipped()

    def test_box_changed_syncs_spins_and_model(self):
        self._load()
        self.page._crop_mode = True
        self.page._on_crop_box_changed(10, 20, 300, 200)
        self.assertEqual(self.page.spin_crop_x.value(), 10)
        self.assertEqual(self.page.spin_crop_y.value(), 20)
        self.assertEqual(self.page.spin_crop_w.value(), 300)
        self.assertEqual(self.page.spin_crop_h.value(), 200)
        self.assertEqual(self.page._model.crop(), (300, 200, 10, 20))

    def test_spin_edit_pushes_to_overlay(self):
        self._load()
        self.page._crop_mode = True
        self.page._on_crop_frame_ready(self.page._media_path, self._frame())
        self.page.spin_crop_w.setValue(160)
        self.page.spin_crop_h.setValue(90)
        self.assertEqual(self.page.crop_overlay.crop()[2:], (160, 90))

    def test_cancel_restores_entry_snapshot(self):
        self._load()
        self.page.spin_crop_x.setValue(1)
        self.page.spin_crop_y.setValue(2)
        self.page.spin_crop_w.setValue(3)
        self.page.spin_crop_h.setValue(4)
        self.page._crop_mode = True
        self.page._crop_entry = (1, 2, 3, 4)
        self.page._on_crop_box_changed(10, 20, 300, 200)
        self.page._on_crop_mode_toggled(False)
        self.assertEqual(self.page.spin_crop_x.value(), 1)
        self.assertEqual(self.page.spin_crop_w.value(), 3)
        self.assertEqual(self.page._model.crop(), (3, 4, 1, 2))
        self.assertFalse(self.page._crop_mode)

    def test_apply_keeps_values_and_exits(self):
        self._load()
        self.page._crop_mode = True
        self.page._crop_entry = (0, 0, 0, 0)
        self.page._on_crop_box_changed(10, 20, 300, 200)
        self.page._on_crop_applied()
        self.assertFalse(self.page.btn_crop_box.isChecked())
        self.assertFalse(self.page._crop_mode)
        self.assertEqual(self.page.spin_crop_w.value(), 300)

    def test_frame_failure_exits_mode(self):
        self._load()
        self.page._crop_mode = True
        self.page._on_crop_frame_ready(self.page._media_path, '')
        self.assertFalse(self.page._crop_mode)
        self.assertFalse(self.page.btn_crop_box.isChecked())

    def test_cancel_after_worker_deleted_does_not_raise(self):
        # worker 已 finished + deleteLater：cancel() 抛 RuntimeError 必须被吞掉
        self._load()
        self.page._crop_mode = True
        self.page._crop_entry = (0, 0, 0, 0)
        dead = MagicMock()
        dead.cancel.side_effect = RuntimeError('wrapped C/C++ object deleted')
        self.page._crop_worker = dead
        self.page._on_crop_mode_toggled(False)
        self.assertFalse(self.page._crop_mode)

    def test_forget_crop_worker_clears_reference(self):
        self._load()
        worker = MagicMock()
        self.page._crop_worker = worker
        self.page._forget_crop_worker(worker)
        self.assertIsNone(self.page._crop_worker)

    def test_crop_button_is_primary_and_compact(self):
        self.assertEqual(self.page.btn_crop_box.objectName(), 'primaryBtn')
        self.assertEqual(self.page.btn_crop_box.sizePolicy().horizontalPolicy(),
                         QSizePolicy.Policy.Fixed)


class TestMultiClip(_Base):
    """多段序列：视频池 → 拖入时间轴 → 多段导出"""

    def _add_clip(self, name: str, duration: float, width: int = 1280,
                  height: int = 720, fps: float = 30.0, audio: bool = True):
        path = str(self.dir / name)
        Path(path).write_bytes(b'x')      # 只用于 os.path.isfile 校验
        self.page._pool_info[path] = {
            'valid': True, 'duration': duration, 'width': width,
            'height': height, 'fps': fps,
            'audio_codec': 'aac' if audio else '',
        }
        self.page.media_pool.add_paths([path])
        self.assertTrue(self.page._append_clip(path), name)
        return path

    def test_drop_adds_clip_to_timeline(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        self.assertEqual(len(self.page._sequence.clips), 2)
        self.assertEqual(len(self.page.timeline.clips), 2)
        self.assertAlmostEqual(self.page.timeline.duration, 15.0)
        self.assertEqual(self.page._selected, 1)

    def test_preview_aspect_tracks_source_crop_rotation_and_output(self):
        """预览舞台比例 = 源尺寸 → 裁剪 → 旋转 → 输出尺寸（消除黑边的依据）。"""
        self._add_clip('wide.mp4', 10.0, width=1920, height=1080)
        self.assertAlmostEqual(self.page._preview_frame_aspect(), 16 / 9)

        # 裁剪 640×480 → 4:3
        self.page.spin_crop_w.setValue(640)
        self.page.spin_crop_h.setValue(480)
        self.assertAlmostEqual(self.page._preview_frame_aspect(), 4 / 3)

        # 再旋转 90°：显示比例取倒数
        index = self.page.combo_rotate.findData(90)
        self.page.combo_rotate.setCurrentIndex(index)
        self.assertAlmostEqual(self.page._preview_frame_aspect(), 3 / 4)

        # 输出宽高都指定时，最终按输出比例显示
        self.page.spin_width.setValue(1280)
        self.page.spin_height.setValue(720)
        self.assertAlmostEqual(self.page._preview_frame_aspect(), 16 / 9)

    def test_preview_stage_video_geometry_matches_aspect(self):
        self._add_clip('wide.mp4', 10.0, width=1920, height=1080)
        self.page.resize(1069, 760)
        self.page.show()
        QApplication.processEvents()
        self.page.resize(1069, 760)
        QApplication.processEvents()
        stage = self.page.preview_stage
        stage.resize(640, 360)
        self.page._update_preview_aspect()
        QApplication.processEvents()
        self.assertAlmostEqual(stage.frame_aspect(), 16 / 9)
        geometry = self.page.preview_surface.geometry()
        self.assertGreater(geometry.width(), 0)
        self.assertGreater(geometry.height(), 0)
        self.assertAlmostEqual(geometry.width() / geometry.height(),
                               16 / 9, delta=0.02)

    def test_import_fills_pool_without_timeline(self):
        worker = MagicMock(name='InfoWorker')
        with patch('gui.pages.edit_page.InfoWorker', return_value=worker):
            paths = [str(self.dir / 'one.mp4'), str(self.dir / 'two.mp4')]
            for path in paths:
                Path(path).write_bytes(b'x')
            self.page._import_files(paths)
        self.assertEqual(self.page.media_pool.count(), 2)
        self.assertEqual(len(self.page._sequence.clips), 0)
        self.assertEqual(worker.start.call_count, 2)

    def test_drop_inserts_at_requested_index(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        third = str(self.dir / 'c.mp4')
        Path(third).write_bytes(b'x')
        self.page._pool_info[third] = {
            'valid': True, 'duration': 3.0, 'width': 1280,
            'height': 720, 'fps': 30.0, 'audio_codec': 'aac',
        }
        self.page.media_pool.add_paths([third])
        self.page._on_clip_dropped(third, 0)
        sources = [clip.source for clip in self.page._sequence.clips]
        self.assertEqual(sources, [third, first, second])

    def test_remove_selected_clip(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        self.page._remove_selected_clip()
        self.assertEqual(len(self.page._sequence.clips), 1)
        self.assertEqual(self.page._selected, 0)
        self.assertAlmostEqual(self.page.timeline.duration, 10.0)

    def test_clip_moved_reorders_and_follows_selection(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        third = self._add_clip('c.mp4', 4.0)
        self.page.timeline.set_px_per_sec(30.0)
        self.page._on_clip_moved(0, 2)
        sources = [clip.source for clip in self.page._sequence.clips]
        self.assertEqual(sources, [second, first, third])
        self.assertEqual(self.page._selected, 1)
        self.assertEqual(self.page.timeline.selected_index, 1)
        # 换位不改变总时长 → 保留用户缩放
        self.assertAlmostEqual(self.page.timeline.px_per_sec, 30.0)

    def test_clip_moved_noop_same_position(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        self.page._on_clip_moved(0, 0)
        self.page._on_clip_moved(0, 1)
        sources = [clip.source for clip in self.page._sequence.clips]
        self.assertEqual(sources, [first, second])

    def test_multi_clip_disables_stream_copy_and_advanced(self):
        self._add_clip('a.mp4', 10.0)
        self.assertEqual(self.page.check_stream_copy.isEnabled(), True)
        self._add_clip('b.mp4', 5.0)
        self.assertFalse(self.page.check_stream_copy.isEnabled())
        self.assertFalse(self.page.advanced_card.isEnabled())

    def test_multi_export_uses_sequence_plan(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        plan = MagicMock(name='ExportPlan')
        plan.cmd = ['ffmpeg', '-i', 'a', '-i', 'b', 'out.mp4']
        self.page._start_export_plan = MagicMock()
        with patch('gui.pages.edit_page.build_sequence_plan',
                   return_value=plan) as build:
            self.page._on_export()
        build.assert_called_once()
        clips = build.call_args.args[1]
        self.assertEqual(len(clips), 2)
        self.page._start_export_plan.assert_called_once_with(plan)

    def test_multi_export_rejects_advanced_effects(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        self.page.advanced.spin_speed.setValue(1.5)
        self.page._preview_timer.stop()
        self.page._start_export_plan = MagicMock()
        with patch('gui.pages.edit_page.QMessageBox.warning') as warning:
            self.page._on_export()
        warning.assert_called_once()
        self.page._start_export_plan.assert_not_called()

    def test_single_clip_still_uses_convert_path(self):
        self._add_clip('a.mp4', 10.0)
        self.page._start_export = MagicMock()
        self.page._on_export()
        self.page._start_export.assert_called_once()
        output = self.page._start_export.call_args.args[0]
        self.assertTrue(output.endswith('a_edited.mp4'))

    def test_export_resets_cancellation_on_ui_thread_before_worker(self):
        """P0-2 同类根因：取消授权必须在 UI 线程、起 worker 之前"""
        self._load(30.0)
        worker_cls = MagicMock()
        with patch('gui.pages.edit_page.ConvertWorker', worker_cls), \
                patch('gui.pages.edit_page.EditExportWorker') as plan_worker_cls:
            self.page._start_export(str(self.dir / 'out.mp4'), ConvertOptions())
            self.converter.reset_cancellation.assert_called_once()
            self.assertTrue(worker_cls.called)
            # 再走高级 / 多段导出入口
            plan = MagicMock()
            plan.cmd = ['ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
            self.page._start_export_plan(plan)
            self.assertEqual(self.converter.reset_cancellation.call_count, 2)
            self.assertTrue(plan_worker_cls.called)

    def test_in_out_panel_applies_to_selected_clip(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        self.page._set_cut_value('end', 3.0)
        clip = self.page._sequence.clips[self.page._selected]
        self.assertAlmostEqual(clip.end, 3.0)
        self.assertAlmostEqual(self.page.timeline.selection[1],
                              self.page._clip_offset(1) + 3.0)


class TestSplitClip(_Base):
    """裁剪：时间轴中键按鼠标位置裁断 + 「裁剪」按钮从游标位置裁成两段。"""

    def _add_clip(self, name: str, duration: float, width: int = 1280,
                  height: int = 720, fps: float = 30.0, audio: bool = True):
        path = str(self.dir / name)
        Path(path).write_bytes(b'x')
        self.page._pool_info[path] = {
            'valid': True, 'duration': duration, 'width': width,
            'height': height, 'fps': fps,
            'audio_codec': 'aac' if audio else '',
        }
        self.page.media_pool.add_paths([path])
        self.assertTrue(self.page._append_clip(path), name)
        return path

    def _install_pipeline(self, position: float = 0.0,
                          paused: bool = True) -> _FakePipeline:
        pipeline = _FakePipeline(position, paused)
        self.page._pipeline = pipeline
        self.page._pipeline_source = self.page._current_clip().source
        self.addCleanup(self._drop_pipeline)
        return pipeline

    def _drop_pipeline(self):
        try:
            self.page._play_timer.stop()
            self.page._pipeline = None
            self.page._pipeline_source = ''
        except RuntimeError:
            pass

    def _collect_status(self):
        messages = []
        self.page.status_message.connect(messages.append)
        return messages

    def test_split_button_defaults_and_shortcut(self):
        self.assertEqual(self.page.btn_split.text(), "裁剪")
        self.assertFalse(self.page.btn_split.isEnabled())
        self.assertIn("游标", self.page.btn_split.toolTip())
        self.assertIn("中键", self.page.btn_split.toolTip())
        self.assertIn("中键", self.page.timeline.toolTip())
        self.assertIn(QKeySequence("Ctrl+K").toString(),
                      self._shortcut_keys())
        self._add_clip('a.mp4', 10.0)
        self.assertTrue(self.page.btn_split.isEnabled())

    def test_split_button_disabled_after_last_clip_removed(self):
        self._add_clip('a.mp4', 10.0)
        self.assertTrue(self.page.btn_split.isEnabled())
        self.page._remove_clip_at(0)
        self.assertFalse(self.page.btn_split.isEnabled())
        self.assertEqual(len(self.page._sequence.clips), 0)

    def test_button_splits_at_playhead_into_two_parts(self):
        source = self._add_clip('a.mp4', 10.0)
        messages = self._collect_status()
        self.page.timeline.set_playhead(4.0)
        self.assertTrue(self.page._split_at_playhead())
        clips = self.page._sequence.clips
        self.assertEqual(len(clips), 2)
        self.assertEqual([clip.source for clip in clips], [source, source])
        self.assertAlmostEqual(clips[0].start, 0.0)
        self.assertAlmostEqual(clips[0].end, 4.0)
        self.assertAlmostEqual(clips[1].start, 4.0)
        self.assertAlmostEqual(clips[1].end, 10.0)
        self.assertAlmostEqual(self.page._sequence.total_duration(), 10.0)
        self.assertEqual(self.page._selected, 1)
        self.assertEqual(self.page.timeline.selected_index, 1)
        self.assertEqual(len(self.page.timeline.clips), 2)
        self.assertAlmostEqual(self.page.timeline.playhead, 4.0)
        self.assertAlmostEqual(self.page._model.start, 4.0)
        self.assertAlmostEqual(self.page._model.end, 10.0)
        self.assertEqual(self.page.input_start.text(), '00:00:04.000')
        self.assertEqual(self.page.input_end.text(), '00:00:10.000')
        self.assertEqual(self.page.label_time.text(), '00:00:04.000')
        self.assertTrue(any('裁剪为两段' in message for message in messages))
        # 两段序列：走多段导出限制（与手动拖入两段一致）
        self.assertFalse(self.page.check_stream_copy.isEnabled())
        self.assertFalse(self.page.advanced_card.isEnabled())
        self.assertIn('2 段合并', self.page.label_output_preview.text())

    def test_button_splits_trimmed_clip_using_source_time(self):
        self._add_clip('a.mp4', 10.0)
        self.page._set_cut_value('start', 2.0)
        self.page._set_cut_value('end', 8.0)
        self.page.timeline.set_playhead(5.0)      # 序列 5s = 源内 7s
        self.assertTrue(self.page._split_at_playhead())
        clips = self.page._sequence.clips
        self.assertEqual(len(clips), 2)
        self.assertAlmostEqual(clips[0].start, 2.0)
        self.assertAlmostEqual(clips[0].end, 7.0)
        self.assertAlmostEqual(clips[1].start, 7.0)
        self.assertAlmostEqual(clips[1].end, 8.0)
        self.assertAlmostEqual(self.page.timeline.duration, 6.0)
        self.assertAlmostEqual(self.page.timeline.playhead, 5.0)
        self.assertAlmostEqual(self.page.timeline.selection[0], 5.0)
        self.assertAlmostEqual(self.page.timeline.selection[1], 6.0)
        self.assertAlmostEqual(self.page._model.start, 7.0)
        self.assertAlmostEqual(self.page._model.end, 8.0)
        self.assertEqual(self.page._selected, 1)

    def test_middle_click_signal_splits_at_mouse_position(self):
        self._add_clip('a.mp4', 10.0)
        self.page.timeline.clip_split_requested.emit(6.5)
        clips = self.page._sequence.clips
        self.assertEqual(len(clips), 2)
        self.assertAlmostEqual(clips[0].end, 6.5, places=6)
        self.assertAlmostEqual(clips[1].start, 6.5, places=6)
        self.assertEqual(self.page._selected, 1)
        self.assertAlmostEqual(self.page.timeline.playhead, 6.5, places=6)
        self.assertAlmostEqual(self.page._model.start, 6.5, places=6)

    def test_split_selects_clip_under_playhead_even_if_not_selected(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        self.assertEqual(self.page._selected, 1)
        self.page.timeline.set_playhead(3.0)      # 游标在未选中的第一段内
        self.assertTrue(self.page._split_at_playhead())
        clips = self.page._sequence.clips
        self.assertEqual([clip.source for clip in clips],
                         [first, first, second])
        self.assertEqual(self.page._selected, 1)
        self.assertEqual(self.page.timeline.selected_index, 1)
        self.assertEqual(self.page._media_path, first)
        self.assertAlmostEqual(self.page._model.start, 3.0)
        self.assertAlmostEqual(self.page._model.end, 10.0)
        self.assertAlmostEqual(self.page.timeline.playhead, 3.0)
        self.assertAlmostEqual(self.page.timeline.duration, 15.0)

    def test_split_rejects_boundaries_edges_and_empty_timeline(self):
        messages = self._collect_status()
        self.assertFalse(self.page._split_at_playhead())
        self.assertEqual(len(self.page._sequence.clips), 0)
        self.assertTrue(any('请先把视频拖到时间轴' in m for m in messages))

        self._add_clip('a.mp4', 10.0)
        for position in (0.0, 0.005, 9.995, 10.0, -1.0, 12.0):
            self.assertFalse(self.page._split_sequence_at(position),
                             f'position={position}')
        self.assertEqual(len(self.page._sequence.clips), 1)
        self.assertAlmostEqual(self.page._sequence.total_duration(), 10.0)
        self.assertTrue(any('无法裁剪' in m for m in messages))

        # 两段序列的段边界同样不可裁剪（不会生成 0 秒片段）
        self._add_clip('b.mp4', 5.0)
        self.assertFalse(self.page._split_sequence_at(10.0))
        self.assertEqual(len(self.page._sequence.clips), 2)
        self.assertAlmostEqual(self.page._sequence.total_duration(), 15.0)

    def test_split_stops_playback_and_seeks_same_source_pipeline(self):
        self._add_clip('a.mp4', 10.0)
        pipeline = self._install_pipeline(position=3.0, paused=False)
        self.page._play_timer.start()
        self.page.timeline.set_playhead(4.0)
        self.assertTrue(self.page._split_at_playhead())
        self.assertTrue(pipeline.paused)
        self.assertFalse(self.page._play_timer.isActive())
        self.assertEqual(self.page.btn_play.text(), "播放")
        self.assertAlmostEqual(pipeline.time_pos, 4.0, places=6)
        self.assertEqual(pipeline.seeks[-1], (4.0, True))
        self.assertEqual(pipeline.ab_loops[-1], (4.0, 10.0))
        self.assertEqual(pipeline.opened, [], '同一素材不应重新 loadfile')

    def test_split_switches_source_for_non_selected_clip(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 10.0)
        pipeline = self._install_pipeline(position=2.0, paused=True)
        self.assertEqual(self.page._pipeline_source, second)
        self.page.timeline.set_playhead(4.0)      # 第一段内
        self.assertTrue(self.page._split_at_playhead())
        self.assertEqual(pipeline.opened, [first])
        self.assertEqual(pipeline.starts, [4.0])
        self.assertEqual(self.page._pipeline_source, first)
        self.assertAlmostEqual(pipeline.time_pos, 4.0, places=6)
        self.assertEqual(self.page._selected, 1)
        self.assertEqual([clip.source for clip in self.page._sequence.clips],
                         [first, first, second])

    def test_split_preserves_clip_metadata_on_both_parts(self):
        source = self._add_clip('a.mp4', 10.0, width=1920, height=1080,
                                fps=25.0, audio=True)
        self.page.timeline.set_playhead(4.0)
        self.assertTrue(self.page._split_at_playhead())
        left, right = self.page._sequence.clips
        for clip in (left, right):
            self.assertEqual(clip.source, source)
            self.assertEqual(clip.duration, 10.0)
            self.assertEqual((clip.width, clip.height), (1920, 1080))
            self.assertEqual(clip.fps, 25.0)
            self.assertTrue(clip.has_audio)
            self.assertEqual(clip.audio_codec, 'aac')

    def test_clip_from_info_uses_streams_for_audio_metadata(self):
        info = {
            'valid': True, 'duration': 10.0, 'width': 1280, 'height': 720,
            'fps': 30.0,
            'streams': [
                {'index': 0, 'type': 'video', 'codec': 'h264'},
                {'index': 1, 'type': 'audio', 'codec': 'aac'},
            ],
        }
        clip = EditPage._clip_from_info(str(self.dir / 'a.mp4'), info)
        self.assertIsNotNone(clip)
        self.assertTrue(clip.has_audio)
        self.assertEqual(clip.audio_codec, 'aac')

    def test_streams_ready_backfills_both_split_parts(self):
        source = self._add_clip('a.mp4', 10.0, audio=False)
        self.page.timeline.set_playhead(4.0)
        self.assertTrue(self.page._split_at_playhead())
        self.assertEqual([clip.has_audio for clip in self.page._sequence.clips],
                         [False, False])
        streams = [
            {'index': 0, 'type': 'video', 'codec': 'h264'},
            {'index': 1, 'type': 'audio', 'codec': 'aac'},
        ]
        self.page._on_streams_ready(source, streams)
        clips = self.page._sequence.clips
        self.assertEqual([clip.has_audio for clip in clips], [True, True])
        self.assertEqual([clip.audio_codec for clip in clips], ['aac', 'aac'])
        info = self.page._pool_info[source]
        self.assertEqual(info['streams'], streams)
        self.assertEqual(info['audio_codec'], 'aac')

    def test_export_after_split_uses_sequence_plan(self):
        self._add_clip('a.mp4', 10.0)
        self.page.timeline.set_playhead(4.0)
        self.assertTrue(self.page._split_at_playhead())
        plan = MagicMock(name='ExportPlan')
        plan.cmd = ['ffmpeg', '-i', 'a', '-i', 'a', 'out.mp4']
        self.page._start_export_plan = MagicMock()
        with patch('gui.pages.edit_page.build_sequence_plan',
                   return_value=plan) as build:
            self.page._on_export()
        build.assert_called_once()
        clips = build.call_args.args[1]
        self.assertEqual(len(clips), 2)
        self.assertAlmostEqual(clips[0].span, 4.0)
        self.assertAlmostEqual(clips[1].span, 6.0)
        self.assertAlmostEqual(sum(clip.span for clip in clips), 10.0)
        self.page._start_export_plan.assert_called_once_with(plan)


class TestPlaybackSequence(_Base):
    """多段预览：跨段续接 / 第一段点击 seek / 右键删除片段。"""

    def _add_clip(self, name: str, duration: float, width: int = 1280,
                  height: int = 720, fps: float = 30.0, audio: bool = True):
        path = str(self.dir / name)
        Path(path).write_bytes(b'x')
        self.page._pool_info[path] = {
            'valid': True, 'duration': duration, 'width': width,
            'height': height, 'fps': fps,
            'audio_codec': 'aac' if audio else '',
        }
        self.page.media_pool.add_paths([path])
        self.assertTrue(self.page._append_clip(path), name)
        return path

    def _install_pipeline(self, position: float = 0.0,
                          paused: bool = True) -> _FakePipeline:
        pipeline = _FakePipeline(position, paused)
        self.page._pipeline = pipeline
        self.page._pipeline_source = self.page._current_clip().source
        self.addCleanup(self._drop_pipeline)
        return pipeline

    def _drop_pipeline(self):
        try:
            self.page._play_timer.stop()
            self.page._pipeline = None
            self.page._pipeline_source = ''
        except RuntimeError:
            pass

    def _drag_playhead_to(self, seconds: float):
        """模拟时间轴点击（与 mousePressEvent → seek_requested 同一条路径）"""
        x = self.page.timeline.time_to_x(seconds)
        self.page.timeline._drag_mode = 'playhead'
        try:
            self.page.timeline._apply_drag(x)
        finally:
            self.page.timeline._drag_mode = ''
        return x

    def test_playback_advances_to_next_clip(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        self.page._select_sequence_clip(0)
        pipeline = self._install_pipeline(position=9.95, paused=False)
        pipeline.seeks.clear()
        pipeline.opened.clear()

        self.page._on_play_tick()

        self.assertEqual(self.page._selected, 1)
        self.assertEqual(pipeline.opened, [second])
        self.assertEqual(pipeline.starts, [0.0])
        self.assertEqual(pipeline.seeks[-1], (0.0, True))
        self.assertFalse(pipeline.paused)
        self.assertTrue(self.page._play_timer.isActive())
        self.assertEqual(self.page.btn_play.text(), "暂停")
        self.assertNotEqual(first, second)

    def test_playback_advances_when_ab_loop_wraps(self):
        """轮询没采到段尾时，用 time_pos 倒退（ab-loop 回绕）兜底续接。"""
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        self.page._select_sequence_clip(0)
        pipeline = self._install_pipeline(position=9.5, paused=False)
        self.page._on_play_tick()
        self.assertEqual(self.page._selected, 0)

        pipeline.position = 0.1          # mpv ab-loop 回绕到入点
        self.page._on_play_tick()
        self.assertEqual(self.page._selected, 1)

    def test_playback_advances_between_clips_of_same_source(self):
        """同一素材拖两次：切源是空操作，ab-loop 也要换到下一段范围。"""
        path = self._add_clip('a.mp4', 10.0)
        self.assertTrue(self.page._append_clip(path))
        self.page._select_sequence_clip(0)
        pipeline = self._install_pipeline(position=9.95, paused=False)
        pipeline.opened.clear()

        self.page._on_play_tick()

        self.assertEqual(self.page._selected, 1)
        self.assertEqual(pipeline.opened, [])
        self.assertEqual(pipeline.ab_loops[-1], (0.0, 10.0))
        self.assertEqual(pipeline.seeks[-1], (0.0, True))

    def test_last_clip_keeps_looping(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        pipeline = self._install_pipeline(position=4.95, paused=False)
        pipeline.opened.clear()
        self.page._on_play_tick()
        self.assertEqual(self.page._selected, 1)
        self.assertEqual(pipeline.opened, [])
        self.assertAlmostEqual(self.page.timeline.playhead, 14.95, places=2)

    def test_stale_position_after_switch_does_not_skip_clip(self):
        """切源后旧素材的段尾 time_pos 不能把播放再跳到第三段。"""
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 10.0)
        self._add_clip('c.mp4', 10.0)
        self.page._select_sequence_clip(0)
        pipeline = self._install_pipeline(position=9.95, paused=False)

        self.page._on_play_tick()        # 第一段 → 第二段
        self.assertEqual(self.page._selected, 1)

        pipeline.position = 9.9          # 旧源残留的段尾值
        self.page._on_play_tick()
        self.page._on_play_tick()
        self.assertEqual(self.page._selected, 1)

        pipeline.position = 0.05         # 新素材真正开始播放 → 重新武装
        self.page._on_play_tick()
        self.assertEqual(self.page._selected, 1)

        pipeline.position = 9.95         # 第二段播完 → 正常进入第三段
        self.page._on_play_tick()
        self.assertEqual(self.page._selected, 2)

    def test_click_second_half_of_first_clip_seeks(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 5.0)
        self.page._select_sequence_clip(0)
        pipeline = self._install_pipeline(position=0.0, paused=True)
        pipeline.seeks.clear()
        pipeline.opened.clear()
        target = 7.0

        x = self.page.timeline.time_to_x(target)
        self.assertEqual(self.page.timeline._clip_at(x), 0)
        self._drag_playhead_to(target)

        self.assertEqual(self.page._selected, 0)
        self.assertEqual(pipeline.opened, [])          # 不应重新加载源
        self.assertAlmostEqual(pipeline.seeks[-1][0], target, places=6)
        self.assertTrue(pipeline.seeks[-1][1])
        self.assertAlmostEqual(self.page._pipeline.time_pos, target, places=6)
        self.assertAlmostEqual(self.page.timeline.playhead, target, places=6)

    def test_click_on_other_clip_switches_source_and_seeks(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        self.page._select_sequence_clip(0)
        pipeline = self._install_pipeline(position=0.0, paused=True)
        pipeline.seeks.clear()
        pipeline.opened.clear()

        self._drag_playhead_to(12.0)     # 第二段第 2 秒

        self.assertEqual(self.page._selected, 1)
        self.assertEqual(pipeline.opened, [second])
        self.assertEqual(self.page._pipeline_source, second)
        # 切源与定位合并成 loadfile(start=...)，避免异步加载丢掉 seek
        self.assertEqual(pipeline.starts, [2.0])
        self.assertAlmostEqual(self.page._pipeline.time_pos, 2.0, places=6)
        self.assertNotEqual(first, second)

    def test_clip_selected_switches_and_keeps_playing(self):
        """右键菜单等程序化选段：切到段起点且不打断正在播放的预览。"""
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 10.0)
        self.page._select_sequence_clip(0)
        pipeline = self._install_pipeline(position=3.0, paused=False)
        pipeline.opened.clear()
        pipeline.starts.clear()
        self.page._play_timer.start()

        self.page.timeline.clip_selected.emit(1)

        self.assertEqual(self.page._selected, 1)
        self.assertEqual(pipeline.opened, [second])
        self.assertEqual(pipeline.starts, [0.0])
        self.assertFalse(pipeline.paused)
        self.assertTrue(self.page._play_timer.isActive())
        self.assertAlmostEqual(self.page._pipeline.time_pos, 0.0, places=6)
        self.assertAlmostEqual(self.page.timeline.playhead, 10.0, places=6)
        self.assertNotEqual(first, second)

    def test_context_menu_delete_removes_clip(self):
        first = self._add_clip('a.mp4', 10.0)
        second = self._add_clip('b.mp4', 5.0)
        pipeline = self._install_pipeline(position=0.0, paused=False)
        self.page._play_timer.start()

        self.page.timeline.clip_delete_requested.emit(0)

        self.assertEqual([clip.source for clip in self.page._sequence.clips],
                         [second])
        self.assertEqual(self.page._selected, 0)
        self.assertEqual(self.page._current_clip().source, second)
        self.assertAlmostEqual(self.page.timeline.duration, 5.0)
        self.assertFalse(self.page._play_timer.isActive())
        self.assertTrue(pipeline.paused)
        self.assertEqual(self.page.btn_play.text(), "播放")
        self.assertNotEqual(first, second)

    def test_remove_non_selected_clip_keeps_selection(self):
        self._add_clip('a.mp4', 10.0)
        self._add_clip('b.mp4', 10.0)
        third = self._add_clip('c.mp4', 10.0)
        self.assertEqual(self.page._selected, 2)

        self.page._remove_clip_at(0)

        self.assertEqual([clip.source for clip in self.page._sequence.clips],
                         [str(self.dir / 'b.mp4'), third])
        self.assertEqual(self.page._selected, 1)
        self.assertEqual(self.page._current_clip().source, third)


class TestPreviewQualityProxy(_Base):
    """智能画质档的代理选择 / 裁剪坐标换算 / 缓存清理（不启动真实 FFmpeg）。"""

    def setUp(self):
        super().setUp()
        # 代理缓存与测试数据隔离到临时目录；Worker 用 mock，避免真实 FFmpeg / 线程
        self._isolation = DataRootIsolation()
        self._isolation.start()
        self.addCleanup(self._isolation.stop)
        self._worker_patcher = patch(
            'gui.pages.edit_controllers.ProxyWorker', return_value=MagicMock())
        self.worker_cls = self._worker_patcher.start()
        self.addCleanup(self._worker_patcher.stop)
        self._cached_patcher = patch(
            'gui.pages.edit_page.proxy_cache.is_cached', return_value=False)
        self._cached_patcher.start()
        self.addCleanup(self._cached_patcher.stop)

    def _add_4k_clip(self, name: str = '4k.mp4'):
        path = str(self.dir / name)
        Path(path).write_bytes(b'x')
        self.page._pool_info[path] = {
            'valid': True, 'duration': 10.0, 'width': 3840, 'height': 2160,
            'fps': 30.0, 'audio_codec': 'aac', 'bitrate': 40_000_000,
        }
        self.page.media_pool.add_paths([path])
        self.assertTrue(self.page._append_clip(path))
        return path

    def _write_proxy(self, source: str):
        cache_dir = proxy_cache.proxy_dir()
        proxy = cache_dir / 'ready-proxy.mp4'
        proxy.write_bytes(b'x')
        self.page._proxy_paths[source] = str(proxy)
        self.page._proxy_sizes[source] = (1280, 720)
        return str(proxy)

    def test_smart_quality_uses_proxy_only_when_ready(self):
        source = self._add_4k_clip()
        clip = self.page._current_clip()
        self.assertEqual(self.page._preview_quality, 'smart')
        self.assertEqual(self.page._preview_source_for(clip), source)
        self._write_proxy(source)
        self.assertEqual(self.page._preview_source_for(clip),
                         self.page._proxy_paths[source])
        self.page.set_preview_quality('smooth')
        self.assertEqual(self.page._preview_source_for(clip), source)
        self.assertEqual(self.page._effective_preview_quality(), 'smooth')
        self.page.set_preview_quality('original')
        self.assertEqual(self.page._effective_preview_quality(), 'original')

    def test_proxy_crop_is_scaled_to_proxy_coordinates(self):
        source = self._add_4k_clip()
        clip = self.page._current_clip()
        proxy = self._write_proxy(source)
        self.page.spin_crop_x.setValue(200)
        self.page.spin_crop_y.setValue(100)
        self.page.spin_crop_w.setValue(1920)
        self.page.spin_crop_h.setValue(1080)
        model = self.page._preview_model_for_source(clip, proxy)
        self.assertEqual(model.crop_w, 640)     # 1920 * 1280/3840
        self.assertEqual(model.crop_h, 360)     # 1080 * 720/2160
        self.assertEqual(model.crop_x, 67)      # 200 / 3 四舍五入
        self.assertEqual(model.crop_y, 33)      # 100 / 3 四舍五入
        # 原片预览不换算
        original = self.page._preview_model_for_source(clip, source)
        self.assertEqual(original.crop_w, 1920)

    def test_smart_starts_proxy_worker_for_4k(self):
        source = self._add_4k_clip()
        self.assertIn(source, self.page._proxy_workers)
        worker = self.page._proxy_workers[source]
        self.assertIs(worker, self.worker_cls.return_value)
        worker.start.assert_called_once()

    def test_proxy_ready_registers_path_and_size(self):
        source = self._add_4k_clip()
        proxy = self._write_proxy(source)
        self.page._proxy_paths.clear()
        self.page._proxy_sizes.clear()
        self.page._on_proxy_ready(source, proxy)
        self.assertEqual(self.page._proxy_paths.get(source), proxy)
        self.assertEqual(self.page._proxy_sizes.get(source), (1280, 720))

    def test_cache_off_clears_proxy_paths(self):
        source = self._add_4k_clip()
        proxy = self._write_proxy(source)
        self.assertTrue(Path(proxy).is_file())
        self.page.set_proxy_cache_mode('off')
        self.assertEqual(self.page._proxy_paths, {})
        self.assertFalse(Path(proxy).is_file())

    def test_proxy_ready_switches_immediately_while_playing(self):
        """代理就绪即切源：正在播放也直接切，并保留播放状态。"""
        source = self._add_4k_clip()
        proxy = self._write_proxy(source)
        pipeline = MagicMock(name='PreviewPipeline')
        pipeline.closed = False
        pipeline.paused = False
        pipeline.time_pos = 2.0
        pipeline.open.return_value = True
        self.page._pipeline = pipeline
        self.page._pipeline_source = source
        try:
            switched = self.page._schedule_proxy_switch(source)
            self.assertTrue(switched)
            self.assertEqual(self.page._pipeline_source, proxy)
            pipeline.open.assert_called_once_with(proxy)
            pipeline.set_paused.assert_any_call(False)
            self.assertTrue(self.page._play_timer.isActive())
            self.assertEqual(self.page.btn_play.text(), "暂停")
        finally:
            self.page._play_timer.stop()
            self.page._pipeline = None
            self.page._pipeline_source = ''


class TestCleanup(_Base):

    def test_cleanup_closes_player_and_removes_sprites(self):
        self._load(30.0)
        fake_pipeline = MagicMock()
        self.page._pipeline = fake_pipeline
        with temp_data_root() as root:
            sprites = Path(root) / 'tmp' / 'sprites' / 'x'
            sprites.mkdir(parents=True)
            (sprites / 'a.jpg').write_bytes(b'x')
            self.page._sprites_root = str(sprites)
            self.page.cleanup()
            self.assertFalse(sprites.exists())
        fake_pipeline.close.assert_called_once()
        self.assertIsNone(self.page._pipeline)


class TestAdvancedFeatures(_Base):

    def test_advanced_values_sync_to_model(self):
        self._load(30.0)
        self.page.advanced.spin_speed.setValue(1.5)
        self.page.advanced.check_loudnorm.setChecked(True)
        self.page.advanced.check_silence_remove.setChecked(True)
        self.page.advanced.edit_watermark_text.setText('水印')
        self.page.advanced.spin_segment.setValue(60)
        self.page._preview_timer.stop()
        model = self.page._model
        self.assertAlmostEqual(model.speed, 1.5)
        self.assertTrue(model.loudnorm)
        self.assertTrue(model.silence_remove)
        self.assertEqual(model.watermark_text, '水印')
        self.assertEqual(model.segment_seconds, 60)
        self.assertIn('分段', self.page.label_output_preview.text())

    def test_interpolate_mode_combo_syncs_to_model(self):
        self._load(30.0)
        combo = self.page.advanced.combo_interpolate
        self.assertEqual(combo.currentData(), '')  # 默认关闭
        combo.setCurrentIndex(combo.findData('libplacebo'))
        self.page._preview_timer.stop()
        self.assertTrue(self.page._model.interpolate)
        self.assertEqual(self.page._model.interpolate_mode, 'libplacebo')
        combo.setCurrentIndex(0)
        self.page._preview_timer.stop()
        self.assertFalse(self.page._model.interpolate)

    def test_streams_fill_track_combos(self):
        self._load(30.0)
        streams = [
            {'index': 0, 'type': 'video', 'codec': 'h264'},
            {'index': 1, 'type': 'audio', 'codec': 'aac', 'language': 'chi'},
            {'index': 2, 'type': 'audio', 'codec': 'aac', 'language': 'eng'},
            {'index': 3, 'type': 'subtitle', 'codec': 'subrip', 'language': 'chi'},
        ]
        self.page._on_streams_ready(self.page._media_path, streams)
        self.assertEqual(self.page.advanced.combo_audio_track.count(), 3)
        self.assertEqual(self.page.advanced.combo_subtitle_track.count(), 2)
        self.assertEqual(
            self.page.advanced.combo_audio_track.itemData(2), 1)

    def test_keyframes_fill_panel_list(self):
        self._load(30.0)
        self.page._on_keyframes_ready(self.page._media_path, [0.0, 2.0, 4.0])
        self.assertEqual(self.page.advanced.list_keyframes.count(), 3)
        self.assertEqual(len(self.page._keyframes), 3)

    def test_auto_trim_applies_cuts(self):
        self._load(30.0)
        self.page._on_analysis_done('auto_trim', (1.5, 20.0), '报告')
        self.page._preview_timer.stop()
        self.assertAlmostEqual(self.page._model.start, 1.5)
        self.assertAlmostEqual(self.page._model.end, 20.0)
        self.assertEqual(self.page.input_start.text(), '00:00:01.500')

    def test_analysis_request_starts_worker(self):
        self._load(30.0)
        worker = MagicMock(name='AnalysisWorker')
        with patch('gui.pages.edit_page.AnalysisWorker', return_value=worker):
            self.page._on_analysis_requested('black')
        worker.start.assert_called_once()
        self.assertFalse(self.page.advanced._analysis_buttons[0].isEnabled())

    def test_export_advanced_uses_plan(self):
        self._load(30.0)
        self.page.advanced.spin_speed.setValue(2.0)
        plan = MagicMock()
        plan.cmd = ['ffmpeg', '-i', 'in', 'out']
        with patch('gui.pages.edit_page.build_export_plan',
                   return_value=plan) as build:
            self.page._start_export_plan = MagicMock()
            with patch('gui.pages.edit_page.QMessageBox.warning') as warning:
                self.page._on_export()
        build.assert_called_once()
        warning.assert_not_called()
        self.page._start_export_plan.assert_called_once_with(plan)

    def test_zoom_slider_and_fit(self):
        self._load(30.0)
        before = self.page.timeline.px_per_sec
        self.page._on_zoom_slider(90)
        self.assertGreater(self.page.timeline.px_per_sec, before)
        self.page._on_timeline_zoom_changed(self.page.timeline.px_per_sec)
        self.assertGreaterEqual(self.page.slider_zoom.value(), 0)
        self.assertNotEqual(self.page.label_zoom.text(), '—')
        self.page.timeline.fit_to_width()
        self.assertGreaterEqual(self.page.slider_zoom.value(), 0)

    def test_segments_done_reports_count(self):
        self._load(30.0)
        messages = []
        self.page.status_message.connect(messages.append)
        self.page._last_segments = [str(self.dir / 'a_part_000.mp4'),
                                    str(self.dir / 'a_part_001.mp4')]
        self.page._on_export_done(True, '')
        self.assertTrue(any('2 段' in message for message in messages), messages)
        self.assertEqual(self.page._last_output, self.page._last_segments[0])

    def test_cleanup_stops_analysis(self):
        self._load(30.0)
        worker = MagicMock(name='AnalysisWorker')
        worker.isRunning.return_value = True
        worker.wait.return_value = True
        self.page._analysis_worker = worker
        self.page.cleanup()
        worker.cancel.assert_called_once()
        self.assertIsNone(self.page._analysis_worker)


if __name__ == '__main__':
    unittest.main()
