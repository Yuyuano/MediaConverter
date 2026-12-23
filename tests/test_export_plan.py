"""高级导出命令构建（core/export_plan.py）测试：只校验命令形状，不执行 FFmpeg。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.command_builder import CommandBuilder  # noqa: E402
from core.ffmpeg import GPUStatus, GPU_OK  # noqa: E402
from core.edit import EditModel  # noqa: E402
from core.export_plan import (  # noqa: E402
    atempo_chain, build_export_plan,
)


class _Mgr:
    gpu_type = None
    gpu_status = None


class _StubConverter:
    ffmpeg_path = '/fake/ffmpeg'
    gpu_type = ''

    def __init__(self):
        self.command_builder = CommandBuilder(_Mgr())

    def build_command(self, input_file, output_file, opts):
        return ['simple', input_file, output_file]


def _plan(model, filename='out.mp4', **kwargs):
    converter = _StubConverter()
    output = str(Path('C:/tmp') / filename)
    plan = build_export_plan(converter, 'C:/tmp/in.mp4', output, model,
                             source_duration=30.0, **kwargs)
    assert plan is not None
    return plan


def _value_after(cmd, flag):
    try:
        return cmd[cmd.index(flag) + 1]
    except (ValueError, IndexError):
        return ''


class TestAtempo(unittest.TestCase):

    def test_default_speed_no_filter(self):
        self.assertEqual(atempo_chain(1.0), [])
        self.assertEqual(atempo_chain('bad'), [])

    def test_within_single_stage(self):
        self.assertEqual(atempo_chain(1.5), ['atempo=1.5'])
        self.assertEqual(atempo_chain(0.75), ['atempo=0.75'])

    def test_extremes_are_chained(self):
        self.assertEqual(atempo_chain(4.0), ['atempo=2', 'atempo=2'])
        self.assertEqual(atempo_chain(0.25), ['atempo=0.5', 'atempo=0.5'])


class TestSimplePath(unittest.TestCase):

    def test_no_advanced_uses_converter_command(self):
        plan = _plan(EditModel(start=1, end=5))
        self.assertEqual(plan.cmd[0], 'simple')
        self.assertEqual(plan.notes, [])

    def test_stream_copy_notes_ignored_advanced(self):
        model = EditModel(start=1, end=5, speed=2.0)
        plan = _plan(model, stream_copy=True)
        self.assertEqual(plan.cmd[0], 'simple')
        self.assertTrue(any('流复制' in note for note in plan.notes))


class TestComplexAudioTrack(unittest.TestCase):
    """水印复杂图分支同样尊重音轨选择（旧实现静默映射全部音轨）"""

    def test_watermark_with_audio_track_maps_selected_only(self):
        model = EditModel(watermark_image='C:/tmp/wm.png', audio_track=1,
                          loudnorm=True)
        plan = _plan(model)
        self.assertNotIn('0:a?', plan.cmd)
        self.assertIn('[0:a:1]', _value_after(plan.cmd, '-filter_complex'))
        # 有音频滤镜时 map 滤镜输出 [aout]，其输入已是选中轨
        self.assertIn('[aout]', plan.cmd)
        self.assertTrue(any('音轨选择' in note for note in plan.notes))

    def test_watermark_without_audio_track_keeps_optional_map(self):
        plan = _plan(EditModel(watermark_image='C:/tmp/wm.png'))
        self.assertIn('0:a?', plan.cmd)


class TestPlanDuration(unittest.TestCase):
    """ExportPlan.duration = 选区 span / 变速倍率（进度基准）"""

    def test_duration_span_over_speed(self):
        plan = _plan(EditModel(start=10, end=20, speed=2.0))
        self.assertAlmostEqual(plan.duration, 5.0)

    def test_duration_plain_span(self):
        plan = _plan(EditModel(start=2, end=10))
        self.assertAlmostEqual(plan.duration, 8.0)


class TestVideoFilters(unittest.TestCase):

    def test_speed_and_trim(self):
        plan = _plan(EditModel(start=10, end=15, speed=2.0))
        cmd = plan.cmd
        self.assertLess(cmd.index('-ss'), cmd.index('-i'))
        self.assertEqual(_value_after(cmd, '-ss'), '00:00:10.000')
        self.assertEqual(_value_after(cmd, '-t'), '00:00:05.000')
        self.assertIn('setpts=PTS/2', _value_after(cmd, '-vf'))
        self.assertIn('atempo=2', _value_after(cmd, '-af'))

    def test_denoise_filters(self):
        fast = _plan(EditModel(denoise='hqdn3d'))
        self.assertIn('hqdn3d', _value_after(fast.cmd, '-vf'))
        quality = _plan(EditModel(denoise='nlmeans'))
        self.assertIn('nlmeans', _value_after(quality.cmd, '-vf'))

    def test_interpolate_filter(self):
        plan = _plan(EditModel(interpolate=True))
        vf = _value_after(plan.cmd, '-vf')
        self.assertIn('minterpolate=fps=60:mi_mode=mci:mc_mode=aobmc:scd=fdiff', vf)

    def test_libplacebo_interpolate_filter(self):
        plan = _plan(EditModel(interpolate=True,
                               interpolate_mode='libplacebo'))
        vf = _value_after(plan.cmd, '-vf')
        self.assertEqual(vf, 'libplacebo=fps=60:frame_mixer=linear')
        self.assertTrue(any('libplacebo' in note for note in plan.notes))

    def test_libplacebo_falls_back_when_filter_missing(self):
        converter = _StubConverter()
        converter.has_filter = lambda name: False
        output = str(Path('C:/tmp') / 'out.mp4')
        plan = build_export_plan(
            converter, 'C:/tmp/in.mp4', output,
            EditModel(interpolate=True, interpolate_mode='libplacebo'),
            source_duration=30.0)
        assert plan is not None
        self.assertIn(
            'minterpolate=fps=60:mi_mode=mci:mc_mode=aobmc:scd=fdiff',
            _value_after(plan.cmd, '-vf'))
        self.assertTrue(any('回退 minterpolate' in note for note in plan.notes))

    def test_loudnorm_and_silence_remove(self):
        plan = _plan(EditModel(loudnorm=True, silence_remove=True))
        audio = _value_after(plan.cmd, '-af')
        self.assertIn('loudnorm=I=-16:TP=-1.5:LRA=11', audio)
        self.assertIn('silenceremove=', audio)

    def test_subtitle_burn_escapes_path(self):
        model = EditModel(subtitle_file='C:/tmp/my sub.ass')
        plan = _plan(model)
        self.assertIn('subtitles=filename=', _value_after(plan.cmd, '-vf'))
        self.assertIn('my sub.ass', _value_after(plan.cmd, '-vf'))

    def test_embedded_subtitle_extraction_plan(self):
        plan = _plan(EditModel(subtitle_track=1))
        self.assertIsNotNone(plan.extract_subtitle)
        track, target = plan.extract_subtitle
        self.assertEqual(track, 1)
        self.assertTrue(target.endswith('.srt'))
        self.assertIn(target, plan.cleanup_files)
        self.assertIn('subtitles=filename=', _value_after(plan.cmd, '-vf'))

    def test_text_watermark(self):
        plan = _plan(EditModel(watermark_text='你好:世界', watermark_position='左上'))
        video = _value_after(plan.cmd, '-vf')
        self.assertIn('drawtext=', video)
        self.assertIn('x=24:y=24', video)


class TestAudioCopyInExport(unittest.TestCase):
    """仅视频处理且源音频兼容时，高级导出直接复制音频。"""

    def _plan_with_codec(self, model, codec, filename='out.mp4'):
        converter = _StubConverter()
        converter.get_cached_info = lambda _path: (
            {'audio_codec': codec} if codec else {})
        output = str(Path('C:/tmp') / filename)
        plan = build_export_plan(
            converter, 'C:/tmp/in.mp4', output, model, source_duration=30.0)
        assert plan is not None
        return plan

    def test_video_only_export_copies_compatible_audio(self):
        plan = self._plan_with_codec(EditModel(interpolate=True), 'aac')
        cmd = plan.cmd
        self.assertEqual(_value_after(cmd, '-c:a'), 'copy')
        self.assertNotIn('-b:a', cmd)
        self.assertNotIn('-af', cmd)

    def test_audio_chain_forces_reencode(self):
        plan = self._plan_with_codec(EditModel(loudnorm=True), 'aac')
        self.assertEqual(_value_after(plan.cmd, '-c:a'), 'aac')
        self.assertIn('-b:a', plan.cmd)

    def test_incompatible_container_audio_reencodes(self):
        plan = self._plan_with_codec(EditModel(interpolate=True), 'opus')
        self.assertEqual(_value_after(plan.cmd, '-c:a'), 'aac')

    def test_watermark_branch_also_copies_audio(self):
        plan = self._plan_with_codec(
            EditModel(watermark_image='C:/tmp/logo.png'), 'aac')
        self.assertEqual(_value_after(plan.cmd, '-c:a'), 'copy')


class TestWatermarkOverlay(unittest.TestCase):

    def test_image_watermark_uses_complex_graph(self):
        plan = _plan(EditModel(watermark_image='C:/tmp/logo.png',
                               watermark_size=120, watermark_position='右下'))
        cmd = plan.cmd
        self.assertIn('-filter_complex', cmd)
        graph = _value_after(cmd, '-filter_complex')
        self.assertIn('[1:v]scale=120:-1[wm]', graph)
        self.assertIn('overlay=W-w-24:H-h-24', graph)
        self.assertIn('[vout]', cmd)

    def test_video_watermark_loop_is_time_limited(self):
        plan = _plan(EditModel(start=10, end=14,
                               watermark_video='C:/tmp/logo.mp4'))
        cmd = plan.cmd
        self.assertIn('-stream_loop', cmd)
        self.assertGreaterEqual(cmd.count('-t'), 2, '循环水印必须显式限制输出时长')
        self.assertEqual(_value_after(cmd, '-t'), '00:00:04.000')


class TestMetadataCoverTracks(unittest.TestCase):

    def test_metadata_written_after_map_metadata(self):
        plan = _plan(EditModel(metadata_title='标题', metadata_artist='作者'))
        cmd = plan.cmd
        self.assertIn('title=标题', cmd)
        self.assertIn('artist=作者', cmd)
        self.assertLess(cmd.index('-map_metadata'),
                        cmd.index('title=标题'))

    def test_audio_cover_attached_pic(self):
        plan = _plan(EditModel(cover_image='C:/tmp/cover.jpg'), 'out.mp3')
        cmd = plan.cmd
        self.assertIn('-map', cmd)
        self.assertIn('1:v:0', cmd)
        self.assertIn('mjpeg', cmd)
        self.assertIn('attached_pic', cmd)

    def test_audio_track_selection(self):
        plan = _plan(EditModel(audio_track=1), 'out.mp4')
        cmd = plan.cmd
        self.assertIn('0:a:1', cmd)
        self.assertIn('0:v:0', cmd)


class TestSegment(unittest.TestCase):

    def test_segment_uses_segment_muxer(self):
        plan = _plan(EditModel(segment_seconds=60))
        cmd = plan.cmd
        self.assertEqual(_value_after(cmd, '-f'), 'segment')
        self.assertEqual(_value_after(cmd, '-segment_time'), '60')
        self.assertIn('expr:gte(t,n_forced*60)', cmd)
        self.assertIsNotNone(plan.segment_pattern)
        self.assertTrue(plan.segment_pattern.endswith('_part_%03d.mp4'))
        self.assertTrue(plan.produce_check_path.endswith('_part_000.mp4'))
        # 分段时不能再额外输出一个完整文件（否则一次导出产生两份结果）
        self.assertNotIn(plan.output_file, cmd)

    def test_segment_ignored_for_audio_output(self):
        plan = _plan(EditModel(segment_seconds=60), 'out.mp3')
        self.assertIsNone(plan.segment_pattern)
        self.assertTrue(any('只对视频输出生效' in note for note in plan.notes))


class TestVaapiUploadOrder(unittest.TestCase):
    """VAAPI 帧上传必须在所有 CPU 滤镜 / overlay 之后。"""

    @staticmethod
    def _vaapi_converter():
        converter = _StubConverter()
        converter.gpu_type = 'vaapi'
        converter.command_builder._mgr.gpu_type = 'vaapi'
        converter.command_builder._mgr.gpu_status = GPUStatus(
            hardware_type='vaapi', encoder='h264_vaapi', hwaccel='vaapi',
            usable=True, reason=GPU_OK)
        return converter

    def test_upload_after_interpolate_filter(self):
        output = str(Path('C:/tmp') / 'out.mp4')
        plan = build_export_plan(
            self._vaapi_converter(), 'C:/tmp/in.mp4', output,
            EditModel(interpolate=True), source_duration=30.0, use_gpu=True)
        assert plan is not None
        vf = _value_after(plan.cmd, '-vf')
        self.assertTrue(vf.endswith('format=nv12,hwupload'))
        self.assertLess(vf.index('minterpolate'), vf.index('format=nv12,hwupload'))

    def test_upload_after_watermark_overlay(self):
        output = str(Path('C:/tmp') / 'out.mp4')
        plan = build_export_plan(
            self._vaapi_converter(), 'C:/tmp/in.mp4', output,
            EditModel(watermark_image='C:/tmp/logo.png'),
            source_duration=30.0, use_gpu=True)
        assert plan is not None
        graph = _value_after(plan.cmd, '-filter_complex')
        self.assertIn('[vout]format=nv12,hwupload[vout_hw]', graph)
        self.assertLess(graph.index('overlay='), graph.index('hwupload'))
        self.assertEqual(_value_after(plan.cmd, '-map'), '[vout_hw]')


class TestGpuEncoderOptions(unittest.TestCase):
    """剪辑导出透传硬件码率控制 / lookahead。"""

    @staticmethod
    def _gpu_plan(**kwargs):
        converter = _StubConverter()
        converter.gpu_type = 'nvidia'
        converter.command_builder._mgr.gpu_type = 'nvidia'
        output = 'C:/tmp/out.mp4'
        plan = build_export_plan(
            converter, 'C:/tmp/in.mp4', output,
            EditModel(start=0, end=5, speed=2.0, width=1280, height=720, fps=30),
            source_duration=10.0, quality=23, use_gpu=True, **kwargs)
        assert plan is not None
        return plan

    def test_rate_control_and_lookahead_in_command(self):
        cmd = self._gpu_plan(rate_control='cbr', lookahead=24).cmd
        self.assertEqual(_value_after(cmd, '-rc'), 'cbr')
        self.assertEqual(_value_after(cmd, '-rc-lookahead'), '24')

    def test_no_rate_options_kept_default(self):
        cmd = self._gpu_plan().cmd
        self.assertNotIn('-rc', cmd)
        self.assertNotIn('-rc-lookahead', cmd)


if __name__ == '__main__':
    unittest.main()
