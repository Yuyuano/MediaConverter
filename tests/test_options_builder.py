"""core/options_builder.merge_options 与 GUI 单文件页的基线注入。

背景：GUI 单文件页历史上不注入 ``converter.get_default_opts()`` 基线，导致
「同一个文件在单文件页转」与「批量对话框 / TUI 转」结果不一致
（最典型：GIF 在单文件页保留原分辨率，在批量里变成 480 宽 15fps）。
这里锁住合并语义与三条调用路径的接线。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from core.converter import MediaConverter  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from core.options_builder import merge_options  # noqa: E402


class TestMergeOptions(unittest.TestCase):
    """「界面值 == 默认值」视为未设置，采用基线；否则界面值优先。"""

    def test_none_baseline_returns_override(self):
        override = ConvertOptions(quality=30)
        self.assertIs(merge_options(None, override), override)

    def test_none_override_returns_baseline(self):
        baseline = ConvertOptions(quality=23)
        self.assertIs(merge_options(baseline, None), baseline)

    def test_both_none_returns_default(self):
        merged = merge_options(None, None)
        self.assertEqual(merged.quality, ConvertOptions().quality)

    def test_baseline_fills_unset_fields(self):
        baseline = ConvertOptions(quality=23, preset='medium')
        merged = merge_options(baseline, ConvertOptions())
        self.assertEqual(merged.quality, 23)
        self.assertEqual(merged.preset, 'medium')

    def test_override_wins_over_baseline(self):
        baseline = ConvertOptions(quality=23, preset='medium')
        override = ConvertOptions(quality=30, preset='slow')
        merged = merge_options(baseline, override)
        self.assertEqual(merged.quality, 30)
        self.assertEqual(merged.preset, 'slow')

    def test_partial_override_keeps_remaining_baseline(self):
        """只改了质量时，基线里的 preset 仍然生效。"""
        merged = merge_options(ConvertOptions(quality=23, preset='medium'),
                               ConvertOptions(quality=18))
        self.assertEqual(merged.quality, 18)
        self.assertEqual(merged.preset, 'medium')

    def test_inputs_are_not_mutated(self):
        baseline = ConvertOptions(quality=23, width=480)
        override = ConvertOptions(quality=30)
        merged = merge_options(baseline, override)
        self.assertEqual(baseline.quality, 23)
        self.assertEqual(baseline.width, 480)
        self.assertEqual(override.width, ConvertOptions().width)
        self.assertEqual(merged.width, 480)

    def test_output_dir_from_override_is_preserved(self):
        merged = merge_options(ConvertOptions(quality=23),
                               ConvertOptions(output_dir='/tmp/out'))
        self.assertEqual(merged.output_dir, '/tmp/out')


class TestFormatBaselines(unittest.TestCase):
    """真实基线表（converter.get_default_opts）经合并后落到 ConvertOptions 上。"""

    def setUp(self):
        self.converter = MediaConverter()

    def _merged(self, fmt, media_type='video', override=None):
        baseline = self.converter.get_default_opts(fmt, media_type)
        return merge_options(baseline, override or ConvertOptions())

    def test_mp4_baseline(self):
        merged = self._merged('mp4')
        self.assertEqual(merged.quality, 23)
        self.assertEqual(merged.preset, 'medium')

    def test_gif_baseline_limits_size_and_fps(self):
        """GIF 是被修得最明显的一类：现在与批量 / TUI 一致。"""
        merged = self._merged('gif')
        self.assertEqual(merged.width, 480)
        self.assertEqual(merged.fps, 15)
        self.assertEqual(merged.quality, 10)

    def test_avi_baseline_uses_xvid(self):
        self.assertEqual(self._merged('avi').codec, 'libxvid')

    def test_webm_baseline_quality(self):
        self.assertEqual(self._merged('webm').quality, 28)

    def test_audio_baseline_sets_codec_and_bitrate(self):
        merged = self._merged('mp3', 'audio')
        self.assertEqual(merged.audio_codec, 'libmp3lame')
        self.assertEqual(merged.audio_bitrate, '192k')

    def test_image_baseline_does_not_override_panel_quality(self):
        """图片页总是写入滑块值（85），因此基线不改变结果。"""
        merged = self._merged('jpg', 'image', ConvertOptions(quality=85))
        self.assertEqual(merged.quality, 85)
        merged_low = self._merged('jpg', 'image', ConvertOptions(quality=60))
        self.assertEqual(merged_low.quality, 60)

    def test_unknown_format_falls_back_to_defaults(self):
        merged = self._merged('mkv')
        self.assertEqual(merged.quality, ConvertOptions().quality)


class TestConvertPageBaselineWiring(unittest.TestCase):
    """GUI 单文件页确实注入了基线，且智能压缩路径没有注入。"""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _page(self, converter):
        from gui.pages.convert_page import ConvertPage
        return ConvertPage(converter, 'video')

    def test_video_page_merges_format_baseline(self):
        page = self._page(MediaConverter())
        opts = page._get_options(('gif', 'video'))
        self.assertEqual(opts.width, 480)
        self.assertEqual(opts.fps, 15)
        self.assertEqual(opts.quality, 10)

    def test_baseline_skipped_without_format(self):
        page = self._page(MediaConverter())
        opts = page._get_options()
        self.assertIsNone(opts.width)
        self.assertIsNone(opts.quality)

    def test_compress_path_opts_do_not_inject_baseline(self):
        page = self._page(MediaConverter())
        opts = page._get_options(with_baseline=False)
        self.assertIsNone(opts.quality)


if __name__ == '__main__':
    unittest.main()
