import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication

from core import presets as preset_store
from gui.widgets.param_panel import ParamPanel


class TestParamPanel(unittest.TestCase):
    """apply_options 冒烟测试：历史记录回放必须能无异常恢复全部参数。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self, media_type: str) -> ParamPanel:
        panel = ParamPanel()
        panel.set_media_type(media_type)
        return panel

    def test_apply_options_video_full(self):
        panel = self._panel('video')
        opts = {
            'width': 1920, 'height': 1080, 'fps': 30, 'quality': 23,
            'bitrate': '5000k', 'codec': 'libx264', 'preset': 'medium',
            'crop_w': 100, 'crop_h': 80, 'crop_x': 10, 'crop_y': 20,
            'start_time': '00:01:00', 'trim_duration': '00:00:30',
        }
        panel.apply_options(opts)
        self.assertEqual(panel.input_resolution.text(), '1920x1080')
        self.assertEqual(panel.input_fps.text(), '30')
        self.assertEqual(panel.spin_quality.value(), 23)
        self.assertEqual(panel.input_bitrate.text(), '5000k')
        self.assertTrue(panel._preset_btns['medium'].isChecked())
        self.assertEqual(panel.spin_crop_w.value(), 100)
        self.assertEqual(panel.spin_crop_h.value(), 80)
        self.assertEqual(panel.spin_crop_x.value(), 10)
        self.assertEqual(panel.spin_crop_y.value(), 20)
        self.assertEqual(panel.input_start.text(), '00:01:00')
        self.assertEqual(panel.input_duration.text(), '00:00:30')

    def test_apply_options_video_partial(self):
        panel = self._panel('video')
        panel.apply_options({'fps': 29.97, 'preset': 'faster'})
        self.assertEqual(panel.input_fps.text(), '29.97')
        self.assertTrue(panel._preset_btns['faster'].isChecked())
        self.assertFalse(panel._preset_btns['medium'].isChecked())

    def test_apply_options_resets_stale_fields(self):
        """回放一条"没有裁剪/截取"的记录时，不能沿用上一条记录的参数。"""
        panel = self._panel('video')
        panel.apply_options({
            'width': 1920, 'height': 1080, 'quality': 18,
            'crop_w': 100, 'crop_h': 80, 'crop_x': 10, 'crop_y': 20,
            'start_time': '00:01:00', 'trim_duration': '00:00:30',
            'stream_copy': True,
        })
        panel.apply_options({'fps': 30})
        self.assertEqual(panel.input_resolution.text(), '')
        self.assertEqual(panel.spin_quality.value(), 23)
        self.assertFalse(panel._quality_user_set)
        self.assertEqual(panel.spin_crop_w.value(), 0)
        self.assertEqual(panel.spin_crop_h.value(), 0)
        self.assertFalse(panel.check_trim.isChecked())
        self.assertEqual(panel.input_start.text(), '')
        self.assertEqual(panel.input_duration.text(), '')
        self.assertFalse(panel.check_stream_copy.isChecked())

    def test_apply_options_image(self):
        panel = self._panel('image')
        panel.apply_options({'quality': 85, 'width': 800, 'height': 600})
        self.assertEqual(panel.spin_img_quality.value(), 85)
        self.assertEqual(panel.spin_img_width.value(), 800)
        self.assertEqual(panel.spin_img_height.value(), 600)

    def test_apply_options_audio(self):
        panel = self._panel('audio')
        panel.apply_options({'audio_codec': 'aac', 'audio_bitrate': '192k'})
        idx = panel.combo_audio_only_codec.findData('aac')
        self.assertGreaterEqual(idx, 0)
        self.assertEqual(panel.combo_audio_only_codec.currentIndex(), idx)
        idx2 = panel.combo_audio_only_bitrate.findText('192k')
        self.assertGreaterEqual(idx2, 0)
        self.assertEqual(panel.combo_audio_only_bitrate.currentIndex(), idx2)

    def test_apply_options_audio_legacy_codec_key(self):
        """旧历史记录把音频编码器存进 codec 字段，回放需兼容。"""
        panel = self._panel('audio')
        panel.apply_options({'codec': 'flac', 'audio_bitrate': '128k'})
        idx = panel.combo_audio_only_codec.findData('flac')
        self.assertGreaterEqual(idx, 0)
        self.assertEqual(panel.combo_audio_only_codec.currentIndex(), idx)
        idx2 = panel.combo_audio_only_bitrate.findText('128k')
        self.assertGreaterEqual(idx2, 0)
        self.assertEqual(panel.combo_audio_only_bitrate.currentIndex(), idx2)

    def test_apply_options_video_trim_checks_checkbox(self):
        """回放裁剪参数时必须勾选裁剪开关，否则输入框禁用、重新转换时参数丢失。"""
        panel = self._panel('video')
        panel.apply_options({'start_time': '00:01:00', 'trim_duration': '00:00:30'})
        self.assertTrue(panel.check_trim.isChecked())
        self.assertTrue(panel.input_start.isEnabled())
        self.assertTrue(panel.input_duration.isEnabled())

    def test_apply_options_video_stream_copy_remove_audio(self):
        panel = self._panel('video')
        panel.apply_options({'stream_copy': True, 'remove_audio': True})
        self.assertTrue(panel.check_stream_copy.isChecked())
        self.assertTrue(panel.check_remove_audio.isChecked())

    def test_apply_options_video_rotate_flip_replace_audio(self):
        panel = self._panel('video')
        panel.apply_options({'rotate': 270, 'flip_h': True, 'flip_v': True})
        self.assertTrue(panel.btn_rot270.isChecked())
        self.assertFalse(panel.btn_rot90.isChecked())
        self.assertTrue(panel.btn_flip_h.isChecked())
        self.assertTrue(panel.btn_flip_v.isChecked())

    def test_get_options_audio_uses_audio_codec_field(self):
        """音频页 get_options 必须写入 audio_codec 而非 codec（回归：编码器被忽略）。"""
        panel = self._panel('audio')
        panel.combo_audio_only_codec.setCurrentIndex(
            panel.combo_audio_only_codec.findData('flac'))
        panel.combo_audio_only_bitrate.setCurrentText('256k')
        opts = panel.get_options()
        self.assertEqual(opts.audio_codec, 'flac')
        self.assertIsNone(opts.codec)
        self.assertEqual(opts.audio_bitrate, '256k')

    def test_apply_options_empty(self):
        panel = self._panel('video')
        panel.apply_options({})
        self.assertEqual(panel.input_resolution.text(), '')

    def test_gpu_available_checked_by_default(self):
        """硬件编码可用时必须默认勾选 GPU 加速（用户仍可手动取消）。"""
        panel = self._panel('video')
        self.assertFalse(panel.check_gpu.isChecked())
        panel.set_gpu_available(True, 'NVIDIA (NVENC)', 'nvidia',
                                hardware_name='NVIDIA GeForce RTX 4060')
        self.assertTrue(panel.check_gpu.isEnabled())
        self.assertTrue(panel.check_gpu.isChecked())
        self.assertEqual(panel.get_options().use_gpu, True)

    def test_gpu_unavailable_unchecks(self):
        """硬件编码不可用（如驱动过旧）时必须禁用并取消勾选，避免误以为在用 GPU。"""
        panel = self._panel('video')
        panel.set_gpu_available(True, 'NVIDIA (NVENC)', 'nvidia',
                                hardware_name='NVIDIA GeForce RTX 4060')
        self.assertTrue(panel.check_gpu.isChecked())
        panel.set_gpu_available(False, '', '', hardware_name='NVIDIA GeForce RTX 4060',
                                reason='driver_too_old', required_version='610.00',
                                advice='请更新显卡驱动')
        self.assertFalse(panel.check_gpu.isEnabled())
        self.assertFalse(panel.check_gpu.isChecked())
        self.assertFalse(panel.get_options().use_gpu)
        self.assertIn('610.00', panel.check_gpu.toolTip())

    def test_apply_options_restores_gpu_state(self):
        """历史回放：记录里 use_gpu=False 时不能被"默认开启"覆盖。"""
        panel = self._panel('video')
        panel.set_gpu_available(True, 'NVIDIA (NVENC)', 'nvidia',
                                hardware_name='NVIDIA GeForce RTX 4060')
        self.assertTrue(panel.check_gpu.isChecked())
        panel.apply_options({'use_gpu': False, 'quality': 20})
        self.assertFalse(panel.check_gpu.isChecked())
        panel.apply_options({'use_gpu': True})
        self.assertTrue(panel.check_gpu.isChecked())

    def test_apply_options_gpu_unavailable_stays_unchecked(self):
        """GPU 不可用时，历史里 use_gpu=True 也只能保持未勾选。"""
        panel = self._panel('video')
        panel.set_gpu_available(False, '', '', reason='driver_too_old')
        panel.apply_options({'use_gpu': True})
        self.assertFalse(panel.check_gpu.isChecked())
        self.assertFalse(panel.get_options().use_gpu)

    def test_global_hardware_switch_controls_gpu(self):
        """设置页关闭硬件加速后，页内隐藏镜像与 GPU 选项都必须失效。"""
        panel = self._panel('video')
        panel.set_gpu_available(True, 'NVIDIA (NVENC)', 'nvidia',
                                hardware_name='NVIDIA GeForce RTX 4060')
        self.assertTrue(panel.get_options().use_gpu)
        panel.set_hardware_acceleration(False)
        self.assertFalse(panel.check_gpu.isChecked())
        self.assertFalse(panel.combo_rate_control.isEnabled())
        self.assertFalse(panel.get_options().use_gpu)
        panel.set_hardware_acceleration(True)
        self.assertTrue(panel.check_gpu.isChecked())
        self.assertTrue(panel.get_options().use_gpu)

    def test_gpu_checkbox_moved_out_of_visible_layout(self):
        panel = self._panel('video')
        self.assertTrue(panel.check_gpu.isHidden())

    def test_gpu_rate_control_and_lookahead_roundtrip(self):
        panel = self._panel('video')
        panel.set_gpu_available(True, 'NVIDIA (NVENC)', 'nvidia',
                                hardware_name='NVIDIA GeForce RTX 4060')
        panel.combo_rate_control.setCurrentIndex(
            panel.combo_rate_control.findData('cbr'))
        panel.check_lookahead.setChecked(True)
        panel.spin_lookahead.setValue(24)
        opts = panel.get_options()
        self.assertEqual(opts.rate_control, 'cbr')
        self.assertEqual(opts.lookahead, 24)
        panel.apply_options({'rate_control': 'cqp', 'lookahead': 8})
        self.assertEqual(panel.combo_rate_control.currentData(), 'cqp')
        self.assertTrue(panel.check_lookahead.isChecked())
        self.assertEqual(panel.spin_lookahead.value(), 8)

    def test_preset_refresh_and_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'presets.json'
            with patch.object(preset_store, 'presets_path', return_value=path):
                preset_store.save_preset(
                    '测试预设', 'video',
                    {'width': 1280, 'height': 720, 'quality': 18},
                    output_format='mp4')
                panel = self._panel('video')
                panel.refresh_presets()
                self.assertGreaterEqual(panel.combo_preset_scheme.count(), 1)
                self.assertEqual(panel.combo_preset_scheme.itemData(0)['name'],
                                 '测试预设')
                captured = []
                panel.preset_applied.connect(captured.append)
                panel._apply_selected_preset()
                self.assertEqual(panel.input_resolution.text(), '1280x720')
                self.assertEqual(panel.spin_quality.value(), 18)
                self.assertEqual(captured[0]['format'], 'mp4')

    def test_apply_options_ignores_malformed_numeric_types(self):
        """F-003：非法类型不得在 Qt 槽里抛 TypeError；应忽略并保持默认值。"""
        panel = self._panel('video')
        panel.apply_options({
            'quality': 'high', 'crop_w': 'abc', 'crop_h': 80,
            'width': 'bad', 'height': 'worse', 'fps': 'fast',
            'lookahead': 'deep', 'replace_audio_file': 123,
        })
        self.assertEqual(panel.spin_quality.value(), 23)
        self.assertEqual(panel.spin_crop_w.value(), 0)
        self.assertEqual(panel.spin_crop_h.value(), 0)
        self.assertEqual(panel.input_resolution.text(), '')
        self.assertEqual(panel.input_fps.text(), '')
        self.assertFalse(panel.check_lookahead.isChecked())

    def test_apply_options_coerces_numeric_values(self):
        """数值型字段的浮点值按 ConvertOptions 规则收敛为整数后再写入控件。"""
        panel = self._panel('video')
        panel.apply_options({
            'quality': 23.5, 'crop_w': 100.0,
            'crop_h': 80, 'crop_x': 10, 'crop_y': 20,
        })
        self.assertEqual(panel.spin_quality.value(), 23)
        self.assertEqual(panel.spin_crop_w.value(), 100)
        self.assertEqual(panel.spin_crop_h.value(), 80)
        self.assertEqual(panel.spin_crop_x.value(), 10)
        self.assertEqual(panel.spin_crop_y.value(), 20)

    def test_apply_options_image_ignores_malformed_types(self):
        panel = self._panel('image')
        panel.apply_options({
            'quality': 'ultra', 'width': '800',
            'height': 600.0, 'crop_w': 'abc',
        })
        self.assertEqual(panel.spin_img_quality.value(), 85)
        self.assertEqual(panel.spin_img_width.value(), 0)
        self.assertEqual(panel.spin_img_height.value(), 600)
        self.assertEqual(panel.spin_crop_w.value(), 0)

    def test_malformed_imported_preset_can_be_applied(self):
        """F-003 端到端：导入含非数值类型的预设后应用，不得抛出异常。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'presets.json'
            source = Path(tmp) / 'import.json'
            source.write_text(json.dumps({'presets': [{
                'name': '损坏预设', 'media_type': 'video',
                'options': {
                    'quality': 'high', 'crop_w': 'abc',
                    'width': 1280, 'height': 720,
                },
            }]}), encoding='utf-8')
            preset_store.import_presets(source, path=path)
            with patch.object(preset_store, 'presets_path', return_value=path):
                panel = self._panel('video')
                panel.refresh_presets()
                captured = []
                panel.preset_applied.connect(captured.append)
                panel._apply_selected_preset()
            self.assertEqual(panel.input_resolution.text(), '1280x720')
            self.assertEqual(panel.spin_quality.value(), 23)
            self.assertEqual(panel.spin_crop_w.value(), 0)
            self.assertEqual(captured[0]['name'], '损坏预设')

    def test_export_failure_message_escapes_rich_text(self):
        """F-012：导出失败提示里的路径 / 异常必须转义，不能被 Qt 当富文本解析。"""
        panel = self._panel('video')
        bad = '/tmp/<b>bad</b>/<img src=x>.json'
        with patch('gui.widgets.param_panel.QFileDialog.getSaveFileName',
                   return_value=(bad, '')), \
                patch.object(preset_store, 'export_presets', side_effect=OSError(bad)), \
                patch('gui.widgets.param_panel.QMessageBox.warning') as warning:
            panel._export_presets()
        warning.assert_called_once()
        message = warning.call_args.args[2]
        self.assertIn('&lt;b&gt;bad&lt;/b&gt;', message)
        self.assertIn('&lt;img src=x&gt;.json', message)
        self.assertNotIn('<b>', message)
        self.assertNotIn('<img', message)

    def test_export_success_message_escapes_rich_text(self):
        """F-012：导出完成提示里的目标路径同样必须转义。"""
        panel = self._panel('video')
        target = Path('/tmp/<b>out</b>/<img src=x>.json')
        with patch('gui.widgets.param_panel.QFileDialog.getSaveFileName',
                   return_value=(str(target), '')), \
                patch.object(preset_store, 'export_presets', return_value=target), \
                patch('gui.widgets.param_panel.QMessageBox.information') as info:
            panel._export_presets()
        info.assert_called_once()
        message = info.call_args.args[2]
        self.assertIn('&lt;b&gt;out', message)
        self.assertIn('&lt;img src=x&gt;.json', message)
        self.assertNotIn('<b>', message)
        self.assertNotIn('<img', message)


if __name__ == '__main__':
    unittest.main()
