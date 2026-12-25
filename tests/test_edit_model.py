"""剪辑数据模型（core/edit.py）与「预览滤镜同源」契约测试。"""
import tempfile
import unittest
from pathlib import Path

from core.command_builder import build_transform_filters
from core.converter import MediaConverter
from core.edit import (
    MIN_CLIP_SECONDS, EditModel, format_timecode, parse_timecode,
)
from core.options import ConvertOptions


class TestTimecode(unittest.TestCase):

    def test_format_timecode(self):
        self.assertEqual(format_timecode(0), '00:00:00.000')
        self.assertEqual(format_timecode(10.5), '00:00:10.500')
        self.assertEqual(format_timecode(3723.25), '01:02:03.250')
        self.assertEqual(format_timecode(None), '00:00:00.000')
        self.assertEqual(format_timecode(-3), '00:00:00.000')

    def test_parse_timecode(self):
        self.assertEqual(parse_timecode('10.5'), 10.5)
        self.assertEqual(parse_timecode('10'), 10.0)
        self.assertEqual(parse_timecode('1:02.5'), 62.5)
        self.assertEqual(parse_timecode('01:02:03.250'), 3723.25)
        self.assertEqual(parse_timecode('  7 '), 7.0)

    def test_parse_timecode_rejects_garbage(self):
        for text in ('', 'abc', '-1', '1:2:3:4', '1::3', None, 3):
            self.assertIsNone(parse_timecode(text), repr(text))


class TestEditModel(unittest.TestCase):

    def test_normalized_clamps_to_source_duration(self):
        fixed = EditModel(start=-5, end=999).normalized(30.0)
        self.assertEqual(fixed.start, 0.0)
        self.assertEqual(fixed.end, 30.0)

    def test_normalized_keeps_minimum_clip(self):
        fixed = EditModel(start=29.99, end=30.0).normalized(30.0)
        self.assertGreaterEqual(fixed.end - fixed.start, MIN_CLIP_SECONDS - 1e-9)

    def test_normalized_drops_half_crop_and_bad_rotation(self):
        fixed = EditModel(crop_w=100, crop_h=None, crop_x=5, crop_y=6,
                          rotate=45, width=0, height=-2, fps=0).normalized()
        self.assertIsNone(fixed.crop_w)
        self.assertIsNone(fixed.crop_h)
        self.assertEqual((fixed.crop_x, fixed.crop_y), (0, 0))
        self.assertEqual(fixed.rotate, 0)
        self.assertIsNone(fixed.width)
        self.assertIsNone(fixed.height)
        self.assertIsNone(fixed.fps)

    def test_validate_reports_problems(self):
        problems = EditModel(start=5, end=3, rotate=45).validate(30.0)
        self.assertTrue(any('出点' in item for item in problems))
        self.assertTrue(any('旋转' in item for item in problems))
        self.assertEqual(EditModel(start=1, end=2).validate(30.0), [])

    def test_to_options_partial_selection(self):
        opts = EditModel(start=10.5, end=15.5).to_options('mp4', 30.0)
        self.assertEqual(opts.start_time, '00:00:10.500')
        self.assertEqual(opts.trim_duration, '00:00:05.000')

    def test_to_options_whole_video_has_no_trim(self):
        opts = EditModel(start=0, end=30).to_options('mp4', 30.0)
        self.assertIsNone(opts.start_time)
        self.assertIsNone(opts.trim_duration)
        self.assertIsNone(EditModel().to_options('mp4', 30.0).trim_duration)

    def test_to_options_maps_picture_fields(self):
        model = EditModel(start=1, end=2, crop_x=10, crop_y=20,
                          crop_w=800, crop_h=600, rotate=270, flip_h=True,
                          flip_v=True, width=1280, height=720, fps=29.97)
        opts = model.to_options('mp4', 30.0)
        self.assertEqual((opts.crop_w, opts.crop_h, opts.crop_x, opts.crop_y),
                         (800, 600, 10, 20))
        self.assertEqual(opts.rotate, 270)
        self.assertTrue(opts.flip_h)
        self.assertTrue(opts.flip_v)
        self.assertEqual((opts.width, opts.height), (1280, 720))
        self.assertAlmostEqual(opts.fps, 29.97)

    def test_to_options_stream_copy_flag(self):
        self.assertTrue(
            EditModel(start=0).to_options('mp4', 30.0, stream_copy=True).stream_copy)
        self.assertFalse(
            EditModel(start=0).to_options('mp4', 30.0).stream_copy)

    def test_crop_and_selection_helpers(self):
        model = EditModel(start=2, end=8, crop_x=-3, crop_y=4,
                          crop_w=100, crop_h=50)
        self.assertEqual(model.crop(), (100, 50, 0, 4))
        self.assertEqual(model.selection_duration(30.0), 6.0)
        self.assertIsNone(EditModel(start=2).selection_duration(30.0))


class TestPreviewFilterParity(unittest.TestCase):
    """预览（mpv vf）与导出（FFmpeg -vf）必须来自同一份纯函数。"""

    def test_transform_filters_shared(self):
        model = EditModel(crop_x=100, crop_y=50, crop_w=400, crop_h=200,
                          rotate=90, flip_h=True)
        expected = ','.join(build_transform_filters(ConvertOptions(
            crop_x=100, crop_y=50, crop_w=400, crop_h=200, rotate=90,
            flip_h=True)))
        self.assertEqual(model.to_mpv_vf(), expected)
        self.assertEqual(model.to_mpv_vf(), 'crop=400:200:100:50,transpose=1,hflip')

    def test_preview_scale_is_capped(self):
        model = EditModel(width=3840, height=2160)
        self.assertIn('scale=1280:720', model.to_mpv_vf(1280, 720))
        only_width = EditModel(width=3840)
        # 未指定的一边用 -2（就近取偶数），预览与导出共用同一份滤镜链
        self.assertIn('scale=1280:-2', only_width.to_mpv_vf(1280, 720))
        # 只缩不放：小尺寸输出在预览里保持原比例
        small = EditModel(width=640, height=360)
        self.assertIn('scale=640:360', small.to_mpv_vf(1280, 720))

    def test_filter_order_crop_before_rotate(self):
        chain = EditModel(crop_w=100, crop_h=50, rotate=90).to_preview_chain()
        self.assertLess(chain.index('crop=100:50:0:0'), chain.index('transpose=1'))

    def test_fps_in_preview_chain(self):
        self.assertIn('fps=30.0', EditModel(fps=30).to_mpv_vf())
        self.assertEqual(EditModel().to_mpv_vf(), '')

    def test_interpolate_mode_defaults_and_validation(self):
        self.assertEqual(EditModel().interpolate_mode, 'minterpolate')
        self.assertEqual(
            EditModel(interpolate=True).normalized().interpolate_mode,
            'minterpolate')
        self.assertEqual(
            EditModel(interpolate=True,
                      interpolate_mode='libplacebo').normalized().interpolate_mode,
            'libplacebo')
        self.assertIn('未知的补帧方式',
                      EditModel(interpolate_mode='bad').validate())
        self.assertEqual(
            EditModel(interpolate_mode='bad').normalized().interpolate_mode,
            'minterpolate')


class TestExportCommandShape(unittest.TestCase):
    """P0-1 审查结论固化：入点/出点用输入侧 -ss/-t（帧精确且不牺牲速度）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-edit-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.source = self.dir / 'in.mp4'
        self.source.write_bytes(b'x')
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_ss_and_t_are_input_options(self):
        opts = EditModel(start=10.0, end=25.0).to_options('mp4', 30.0)
        cmd = self.conv.build_command(str(self.source),
                                      str(self.dir / 'out.mp4'), opts)
        self.assertIsNotNone(cmd)
        input_index = cmd.index('-i')
        self.assertLess(cmd.index('-ss'), input_index, '-ss 必须位于 -i 之前')
        self.assertLess(cmd.index('-t'), input_index, '-t 必须位于 -i 之前')
        # 输出侧不能再出现第二个 -ss（那会从头解码、显著变慢）
        self.assertEqual(cmd.count('-ss'), 1)

    def test_trim_duration_is_selection_length(self):
        opts = EditModel(start=10.0, end=25.0).to_options('mp4', 30.0)
        cmd = self.conv.build_command(str(self.source),
                                      str(self.dir / 'out.mp4'), opts)
        self.assertEqual(cmd[cmd.index('-t') + 1], '00:00:15.000')

    def test_crop_rotate_chain_in_export(self):
        opts = EditModel(crop_w=400, crop_h=200, crop_x=10, crop_y=20,
                         rotate=90).to_options('mp4', 30.0)
        cmd = self.conv.build_command(str(self.source),
                                      str(self.dir / 'out.mp4'), opts)
        vf = cmd[cmd.index('-vf') + 1]
        self.assertIn('crop=400:200:10:20', vf)
        self.assertIn('transpose=1', vf)


if __name__ == '__main__':
    unittest.main()
