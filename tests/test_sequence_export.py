"""多段序列导出命令（core/sequence_export.py）测试：只校验命令形状，不执行 FFmpeg。"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.command_builder import CommandBuilder  # noqa: E402
from core.edit import EditModel  # noqa: E402
from core.sequence import SequenceClip  # noqa: E402
from core.sequence_export import (  # noqa: E402
    MAX_COMMAND_LINE_CHARS, MAX_SEQUENCE_CLIPS,
    build_sequence_plan, sequence_notes,
)

_TMPDIR = None


def _src(name='a.mp4'):
    """在测试临时目录里创建一个真实源文件（``build_sequence_plan`` 会校验存在性）"""
    global _TMPDIR
    if _TMPDIR is None:
        _TMPDIR = tempfile.mkdtemp(prefix='mediaconverter-seq-')
    path = Path(_TMPDIR) / name
    if not path.exists():
        path.write_bytes(b'x')
    return str(path)


def setUpModule():
    _src('a.mp4')


def tearDownModule():
    global _TMPDIR
    if _TMPDIR is not None:
        shutil.rmtree(_TMPDIR, ignore_errors=True)
        _TMPDIR = None


class _Mgr:
    gpu_type = None
    gpu_status = None


class _StubConverter:
    ffmpeg_path = '/fake/ffmpeg'
    gpu_type = ''

    def __init__(self):
        self.command_builder = CommandBuilder(_Mgr())


class _NoFFmpegConverter(_StubConverter):
    ffmpeg_path = ''


class _VaapiStatus:
    usable = True
    encoder = 'h264_vaapi'


class _VaapiMgr:
    gpu_type = 'vaapi'
    gpu_status = _VaapiStatus()


class _VaapiConverter(_StubConverter):
    gpu_type = 'vaapi'

    def __init__(self):
        self.command_builder = CommandBuilder(_VaapiMgr())

    def _vaapi_device(self):
        return '/dev/dri/renderD128'


def _clip(source=None, duration=10.0, start=0.0, end=None,
          width=1280, height=720, fps=30.0, has_audio=True):
    if source is None:
        source = _src('a.mp4')
    return SequenceClip(source=source, duration=duration, start=start, end=end,
                        width=width, height=height, fps=fps,
                        has_audio=has_audio)


def _two_clips():
    return [
        _clip(_src('a.mp4'), 10.0),
        _clip(_src('b.mp4'), 5.0, width=1920, height=1080, fps=25.0),
    ]


def _model(**kwargs):
    values = {'width': 1280, 'height': 720, 'fps': 30.0}
    values.update(kwargs)
    return EditModel(**values)


def _build(model=None, clips=None, filename='out.mp4', converter=None, **kwargs):
    return build_sequence_plan(
        converter if converter is not None else _StubConverter(),
        clips if clips is not None else _two_clips(),
        str(Path('C:/tmp') / filename),
        model if model is not None else _model(), **kwargs)


def _plan(model=None, clips=None, filename='out.mp4', **kwargs):
    plan = _build(model, clips, filename, **kwargs)
    assert plan is not None
    return plan


def _value_after(cmd, flag):
    try:
        return cmd[cmd.index(flag) + 1]
    except (ValueError, IndexError):
        return ''


def _contains_sequence(cmd, sequence):
    size = len(sequence)
    return any(cmd[index:index + size] == sequence
               for index in range(len(cmd) - size + 1))


class TestCommandShape(unittest.TestCase):

    def test_two_inputs_with_input_side_trim(self):
        clips = [_clip(_src('a.mp4'), 10.0, start=1.5, end=4.5),
                 _clip(_src('b.mp4'), 5.0)]
        plan = _plan(clips=clips)
        cmd = plan.cmd
        self.assertEqual(cmd.count('-i'), 2)
        self.assertEqual(cmd.count('-ss'), 2)
        self.assertEqual(cmd.count('-t'), 3)
        self.assertEqual(cmd[-3:-1], ['-t', '00:00:08.000'])
        self.assertTrue(_contains_sequence(
            cmd, ['-ss', '00:00:01.500', '-t', '00:00:03.000',
                  '-i', _src('a.mp4')]))
        self.assertTrue(_contains_sequence(
            cmd, ['-ss', '00:00:00.000', '-t', '00:00:05.000',
                  '-i', _src('b.mp4')]))

    def test_filter_complex_pipeline_and_maps(self):
        graph = _value_after(_plan().cmd, '-filter_complex')
        self.assertIn('[0:v]', graph)
        self.assertIn('[1:v]', graph)
        self.assertIn('scale=1280:720:force_original_aspect_ratio=decrease', graph)
        self.assertIn('pad=1280:720:(ow-iw)/2:(oh-ih)/2', graph)
        self.assertIn('setsar=1', graph)
        self.assertIn('fps=30', graph)
        self.assertIn('[0:a]aformat=sample_fmts=fltp:sample_rates=48000:'
                      'channel_layouts=stereo,aresample=async=1:first_pts=0[a0]',
                      graph)
        self.assertIn('[1:a]', graph)
        self.assertIn('[v0][a0][v1][a1]concat=n=2:v=1:a=1[outv][outa]', graph)
        self.assertEqual(_value_after(_plan().cmd, '-map'), '[outv]')
        self.assertIn('[outa]', _plan().cmd)

    def test_each_video_branch_resets_timestamps_before_fps(self):
        """非帧对齐 -ss 出来的首帧 PTS 略大于 0；fps 前必须归零，否则多停一帧。"""
        clips = [_clip(_src('a.mp4'), 3.0, end=0.813),
                 _clip(_src('a.mp4'), 3.0, start=0.813)]
        graph = _value_after(_plan(clips=clips).cmd, '-filter_complex')
        branches = graph.split(';')
        self.assertEqual(graph.count('setpts=PTS-STARTPTS'), 2)
        for branch in branches[:2]:
            self.assertIn('setpts=PTS-STARTPTS', branch)
            self.assertLess(branch.index('setpts=PTS-STARTPTS'),
                            branch.index('fps=30'))

    def test_transform_filters_apply_to_every_segment(self):
        model = _model(crop_w=800, crop_h=600, crop_x=10, crop_y=20,
                       rotate=90, flip_h=True)
        graph = _value_after(_plan(model=model).cmd, '-filter_complex')
        self.assertEqual(graph.count('crop=800:600:10:20'), 2)
        self.assertEqual(graph.count('transpose=1'), 2)
        self.assertEqual(graph.count('hflip'), 2)
        self.assertTrue(graph.startswith('[0:v]crop=800:600:10:20,'))

    def test_model_frame_format_overrides_first_clip(self):
        model = _model(width=640, height=360, fps=24.0)
        graph = _value_after(_plan(model=model).cmd, '-filter_complex')
        self.assertIn('scale=640:360:force_original_aspect_ratio=decrease', graph)
        self.assertIn('fps=24', graph)

    def test_frame_format_falls_back_to_first_clip(self):
        clips = [_clip(_src('a.mp4'), 10.0, width=1920, height=1080, fps=25.0),
                 _clip(_src('b.mp4'), 5.0, width=1280, height=720, fps=30.0)]
        plan = _plan(model=EditModel(), clips=clips)
        graph = _value_after(plan.cmd, '-filter_complex')
        self.assertIn('scale=1920:1080:force_original_aspect_ratio=decrease', graph)
        self.assertIn('fps=25', graph)
        self.assertTrue(any('取自第一段素材' in note for note in plan.notes))

    def test_quality_passed_to_encoder(self):
        plan = _plan(quality=23)
        self.assertEqual(_value_after(plan.cmd, '-crf'), '23')

    def test_single_clip_is_supported(self):
        plan = _plan(clips=[_clip(_src('only.mp4'), 4.0)])
        graph = _value_after(plan.cmd, '-filter_complex')
        self.assertIn('concat=n=1:v=1:a=1', graph)

    def test_vaapi_upload_only_when_gpu_enabled(self):
        model = _model()
        clips = [_clip(_src('a.mp4'), 4.0)]
        gpu_plan = _plan(model=model, clips=clips,
                         converter=_VaapiConverter(), use_gpu=True)
        graph = _value_after(gpu_plan.cmd, '-filter_complex')
        self.assertIn('format=nv12,hwupload', graph)
        self.assertLess(graph.index('concat='), graph.index('hwupload'),
                        'concat 必须在软件帧完成，之后才 hwupload')
        self.assertEqual(_value_after(gpu_plan.cmd, '-map'), '[vout_hw]')
        self.assertEqual(_value_after(gpu_plan.cmd, '-c:v'), 'h264_vaapi')
        # VAAPI 设备必须在第一个输入前注入，否则 hwupload 会缺少硬件设备引用
        self.assertIn('-vaapi_device', gpu_plan.cmd)
        self.assertEqual(
            _value_after(gpu_plan.cmd, '-vaapi_device'), '/dev/dri/renderD128')
        self.assertLess(gpu_plan.cmd.index('-vaapi_device'),
                        gpu_plan.cmd.index('-i'))
        cpu_plan = _plan(model=model, clips=clips,
                         converter=_VaapiConverter(), use_gpu=False)
        self.assertNotIn('hwupload', _value_after(cpu_plan.cmd, '-filter_complex'))
        self.assertNotIn('-vaapi_device', cpu_plan.cmd)


class TestAudio(unittest.TestCase):

    def test_silent_clip_gets_anullsrc_input(self):
        clips = [_clip(_src('a.mp4'), 10.0, has_audio=True),
                 _clip(_src('b.mp4'), 5.0, has_audio=False)]
        plan = _plan(clips=clips)
        cmd = plan.cmd
        self.assertEqual(cmd.count('-i'), 3)
        self.assertIn('lavfi', cmd)
        self.assertIn('anullsrc=r=48000:cl=stereo', cmd)
        graph = _value_after(cmd, '-filter_complex')
        # 第三个输入（索引 2）就是这一段的 anullsrc
        self.assertIn('[0:a]aformat=', graph)
        self.assertIn('[2:a]aformat=', graph)
        self.assertIn('[v0][a0][v1][a1]concat=n=2:v=1:a=1[outv][outa]', graph)

    def test_all_silent_clips_get_separate_inputs(self):
        clips = [_clip(_src('a.mp4'), 4.0, has_audio=False),
                 _clip(_src('b.mp4'), 6.0, has_audio=False)]
        plan = _plan(clips=clips)
        cmd = plan.cmd
        self.assertEqual(cmd.count('-i'), 4)
        graph = _value_after(cmd, '-filter_complex')
        self.assertIn('[2:a]aformat=', graph)
        self.assertIn('[3:a]aformat=', graph)
        self.assertTrue(any('静音音轨' in note for note in plan.notes))

    def test_remove_audio_skips_audio_inputs_and_concat(self):
        model = _model()
        model.remove_audio = True
        clips = [_clip(_src('a.mp4'), 10.0, has_audio=True),
                 _clip(_src('b.mp4'), 5.0, has_audio=False)]
        plan = _plan(model=model, clips=clips)
        cmd = plan.cmd
        self.assertEqual(cmd.count('-i'), 2)
        self.assertNotIn('anullsrc=r=48000:cl=stereo', cmd)
        self.assertEqual(cmd.count('-an'), 1)
        graph = _value_after(cmd, '-filter_complex')
        self.assertIn('concat=n=2:v=1:a=0[outv]', graph)
        self.assertNotIn('[outa]', cmd)
        self.assertNotIn('[outa]', graph)
        self.assertEqual(cmd.count('-map'), 1)
        self.assertTrue(any('已移除音频' in note for note in plan.notes))


class TestMetadataAndSegment(unittest.TestCase):

    def test_metadata_written_after_map_metadata(self):
        plan = _plan(model=_model(metadata_title='标题', metadata_artist='作者'))
        cmd = plan.cmd
        self.assertIn('title=标题', cmd)
        self.assertIn('artist=作者', cmd)
        self.assertLess(cmd.index('-map_metadata'), cmd.index('title=标题'))
        self.assertFalse(any('暂不支持高级处理' in note for note in plan.notes),
                         '元数据是多段导出支持的功能，不应进「已忽略」提示')

    def test_segment_uses_segment_muxer(self):
        plan = _plan(model=_model(segment_seconds=60))
        cmd = plan.cmd
        self.assertEqual(_value_after(cmd, '-f'), 'segment')
        self.assertEqual(_value_after(cmd, '-segment_time'), '60')
        self.assertIn('expr:gte(t,n_forced*60)', cmd)
        self.assertIsNotNone(plan.segment_pattern)
        self.assertTrue(plan.segment_pattern.endswith('_part_%03d.mp4'))
        self.assertTrue(plan.produce_check_path.endswith('_part_000.mp4'))
        self.assertNotIn(plan.output_file, cmd)
        self.assertEqual(cmd[-1], plan.segment_pattern,
                         '分段 pattern 必须是最后一个参数（converter.run_command 契约）')

    def test_segment_keeps_output_side_total_cap(self):
        """分段模式仍必须有输出侧总时长 ``-t``，且位于 ``-f segment`` 之前。

        ``-t`` 若出现在 ``-f segment`` 之后会被 segment muxer 当成"每段时长"，
        而不是整条序列的总时长；这条约束原来只在非分段模式有断言
        （``test_two_inputs_with_input_side_trim``），分段模式是空白。
        """
        cmd = _plan(model=_model(segment_seconds=60)).cmd
        self.assertEqual(cmd.count('-t'), 3, '两个输入各一条 + 输出侧总时长一条')
        self.assertTrue(_contains_sequence(cmd, ['-t', '00:00:15.000']),
                        '输出侧 -t 应等于序列总时长')
        total_at = cmd.index('-t', 20)
        self.assertLess(total_at, cmd.index('-f'),
                        '输出侧 -t 必须在 -f segment 之前，否则被当作每段时长')

    def test_segment_seconds_kept_on_plan(self):
        plan = _plan(model=_model(segment_seconds=30))
        self.assertEqual(plan.segment_seconds, 30)
        self.assertEqual(plan.cleanup_files, [])

    def test_segment_larger_than_total_kept_verbatim(self):
        """segment_time 大于总时长时原样保留，总时长靠输出侧 -t 封顶。"""
        plan = _plan(model=_model(segment_seconds=1000))
        cmd = plan.cmd
        self.assertEqual(_value_after(cmd, '-segment_time'), '1000')
        self.assertEqual(cmd[-1], plan.segment_pattern)
        self.assertLess(cmd.index('-t', 20), cmd.index('-f'))


class TestAdvancedIgnored(unittest.TestCase):

    def test_unsupported_advanced_params_noted_and_not_applied(self):
        model = _model(speed=2.0, denoise='hqdn3d', loudnorm=True,
                       watermark_text='水印', subtitle_file='C:/tmp/a.srt',
                       audio_track=1)
        plan = _plan(model=model)
        note = ' '.join(plan.notes)
        self.assertIn('多段序列暂不支持高级处理参数，已忽略：', note)
        for fragment in ('speed', 'denoise', 'loudnorm', 'watermark_text',
                         'subtitle_file', 'audio_track'):
            self.assertIn(fragment, note)
        graph = _value_after(plan.cmd, '-filter_complex')
        self.assertNotIn('setpts=PTS/', graph)  # 不应用变速；仅保留归零 PTS
        self.assertEqual(graph.count('setpts=PTS-STARTPTS'), 2)
        self.assertNotIn('hqdn3d', graph)
        self.assertNotIn('loudnorm', graph)
        self.assertNotIn('drawtext', graph)
        self.assertNotIn('-af', plan.cmd)

    def test_speed_only_still_builds_plan(self):
        plan = _plan(model=_model(speed=1.5))
        note = ' '.join(plan.notes)
        self.assertIn('变速(speed)', note)
        self.assertIn('concat=n=2:v=1:a=1', _value_after(plan.cmd, '-filter_complex'))


class TestGpuEncoderOptions(unittest.TestCase):
    """多段导出透传硬件码率控制 / lookahead。"""

    @staticmethod
    def _gpu_plan(**kwargs):
        converter = _StubConverter()
        converter.gpu_type = 'nvidia'
        converter.command_builder._mgr.gpu_type = 'nvidia'
        plan = _build(converter=converter, use_gpu=True, quality=23, **kwargs)
        assert plan is not None
        return plan

    def test_rate_control_and_lookahead_in_command(self):
        cmd = self._gpu_plan(rate_control='cbr', lookahead=24).cmd
        self.assertEqual(_value_after(cmd, '-rc'), 'cbr')
        self.assertEqual(_value_after(cmd, '-rc-lookahead'), '24')


class TestInvalidInputs(unittest.TestCase):

    def test_empty_clips_returns_none(self):
        self.assertIsNone(_build(clips=[]))

    def test_non_clip_item_returns_none(self):
        self.assertIsNone(_build(clips=[{'source': 'a.mp4'}]))

    def test_zero_span_clip_returns_none(self):
        self.assertIsNone(_build(clips=[_clip(_src('a.mp4'), 10.0, start=4.0,
                                             end=4.0)]))
        self.assertIsNone(_build(clips=[_clip(_src('a.mp4'), 0.0)]))

    def test_empty_source_returns_none(self):
        self.assertIsNone(_build(clips=[_clip('', 10.0)]))

    def test_missing_frame_size_returns_none(self):
        clips = [_clip(_src('a.mp4'), 10.0, width=0, height=0)]
        self.assertIsNone(_build(model=EditModel(fps=30), clips=clips))
        # 只给单边尺寸不算「都有」，仍回退第一段；第一段也没有 → None
        self.assertIsNone(_build(model=EditModel(width=1280, fps=30),
                                 clips=clips))

    def test_missing_fps_returns_none(self):
        clips = [_clip(_src('a.mp4'), 10.0, fps=0.0)]
        self.assertIsNone(_build(model=EditModel(width=1280, height=720),
                                 clips=clips))

    def test_non_video_output_returns_none(self):
        self.assertIsNone(_build(filename='out.mp3'))
        self.assertIsNone(_build(filename='out.xyz'))
        self.assertIsNone(_build(filename=''))

    def test_missing_ffmpeg_returns_none(self):
        self.assertIsNone(_build(converter=_NoFFmpegConverter()))


class TestBuildGuards(unittest.TestCase):
    """P1 #3b / P2 #13：输出==输入、源文件存在性、片段数上限、命令行长度。"""

    def test_missing_source_file_returns_none(self):
        with tempfile.TemporaryDirectory(prefix='mediaconverter-missing-') as tmp:
            missing = str(Path(tmp) / 'nope.mp4')
            self.assertIsNone(_build(clips=[_clip(_src('a.mp4'), 4.0),
                                            _clip(missing, 4.0)]))

    def test_directory_as_source_returns_none(self):
        with tempfile.TemporaryDirectory(prefix='mediaconverter-dir-') as tmp:
            self.assertIsNone(_build(clips=[_clip(tmp, 4.0)]))

    def test_output_equal_to_source_returns_none(self):
        source = _src('a.mp4')
        plan = build_sequence_plan(
            _StubConverter(), [_clip(source, 4.0)], source, _model())
        self.assertIsNone(plan)

    def test_output_hardlink_to_source_returns_none(self):
        source = _src('a.mp4')
        link = Path(_TMPDIR) / 'hardlink.mp4'
        if link.exists():
            link.unlink()
        try:
            os.link(source, link)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest('当前文件系统不支持硬链接')
        self.addCleanup(lambda: link.exists() and link.unlink())
        self.assertIsNone(build_sequence_plan(
            _StubConverter(), [_clip(source, 4.0)], str(link), _model()))

    def test_too_many_clips_returns_none(self):
        clips = [_clip(_src('a.mp4'), 4.0)
                 for _ in range(MAX_SEQUENCE_CLIPS + 1)]
        self.assertIsNone(_build(clips=clips))

    def test_max_clips_is_supported(self):
        clips = [_clip(_src('a.mp4'), 1.0) for _ in range(MAX_SEQUENCE_CLIPS)]
        plan = _build(clips=clips)
        self.assertIsNotNone(plan)
        self.assertIn(f'concat=n={MAX_SEQUENCE_CLIPS}:v=1:a=1',
                      _value_after(plan.cmd, '-filter_complex'))

    def test_overlong_command_line_returns_none(self):
        with patch('core.sequence_export.MAX_COMMAND_LINE_CHARS', 100):
            self.assertIsNone(_build())

    def test_command_line_limit_constant_is_safe_for_windows(self):
        self.assertLessEqual(MAX_COMMAND_LINE_CHARS, 32767)


class TestSequenceNotes(unittest.TestCase):

    def test_empty(self):
        self.assertEqual(sequence_notes([]), ['序列为空'])

    def test_count_and_mixed_metadata(self):
        notes = sequence_notes(_two_clips())
        self.assertIn('共 2 段', notes)
        self.assertTrue(any('分辨率不一致' in note for note in notes))
        self.assertTrue(any('帧率不一致' in note for note in notes))

    def test_silent_clip_note(self):
        notes = sequence_notes([_clip(has_audio=True),
                                 _clip(has_audio=False)])
        self.assertTrue(any('静音音轨' in note for note in notes))

    def test_remove_audio_note(self):
        notes = sequence_notes([_clip(has_audio=True)], remove_audio=True)
        self.assertTrue(any('已移除音频' in note for note in notes))
        self.assertFalse(any('静音音轨' in note for note in notes))


class TestSequencePlanDuration(unittest.TestCase):
    """多段导出进度基准 = 各段 span 之和（而非第一段源时长）"""

    def test_duration_equals_total_span(self):
        clips = _two_clips()
        plan = _plan(clips=clips)
        self.assertAlmostEqual(plan.duration,
                               sum(clip.span for clip in clips))


if __name__ == '__main__':
    unittest.main()
