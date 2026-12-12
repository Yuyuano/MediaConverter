"""多段序列模型（core/sequence.py）测试：纯逻辑，零子进程、零 Qt。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.sequence import Sequence, SequenceClip  # noqa: E402


def _clip(duration=10.0, start=0.0, end=None, *, source='C:/tmp/clip.mp4',
          width=1920, height=1080, fps=30.0, has_audio=True):
    """构造一个带完整元数据的片段（测试默认值）"""
    return SequenceClip(source=source, duration=duration, start=start, end=end,
                        width=width, height=height, fps=fps,
                        has_audio=has_audio)


def _sequence_of(*spans):
    """按时长列表造序列（每段整片直出）"""
    return Sequence([_clip(duration=span) for span in spans])


class TestSequenceClip(unittest.TestCase):

    def test_full_clip_span(self):
        clip = _clip(10.0)
        self.assertEqual(clip.out_point, 10.0)
        self.assertEqual(clip.span, 10.0)
        self.assertFalse(clip.trimmed)

    def test_in_point_trims_tail(self):
        clip = _clip(10.0, start=2.5)
        self.assertEqual(clip.out_point, 10.0)
        self.assertAlmostEqual(clip.span, 7.5)
        self.assertTrue(clip.trimmed)

    def test_in_and_out_point(self):
        clip = _clip(10.0, start=2.0, end=8.0)
        self.assertEqual(clip.out_point, 8.0)
        self.assertAlmostEqual(clip.span, 6.0)
        self.assertTrue(clip.trimmed)

    def test_out_point_equal_duration_is_not_trimmed(self):
        self.assertFalse(_clip(10.0, end=10.0).trimmed)

    def test_out_point_beyond_duration_is_clamped(self):
        clip = _clip(10.0, start=2.0, end=99.0)
        self.assertEqual(clip.out_point, 10.0)
        self.assertAlmostEqual(clip.span, 8.0)

    def test_out_before_in_has_zero_span(self):
        clip = _clip(10.0, start=8.0, end=4.0)
        self.assertEqual(clip.span, 0.0)

    def test_unknown_duration_uses_given_out_point(self):
        clip = _clip(0.0, start=1.0, end=8.0)
        self.assertEqual(clip.out_point, 8.0)
        self.assertAlmostEqual(clip.span, 7.0)
        self.assertTrue(clip.trimmed)

    def test_unknown_duration_without_out_point_has_zero_span(self):
        self.assertEqual(_clip(0.0, start=2.0).span, 0.0)

    def test_post_init_coerces_dirty_values(self):
        clip = SequenceClip(source=None, duration='10.5', start='-2',
                            end='bad', width='1280', height=-720,
                            fps='29.97', has_audio=1, audio_codec=None)
        self.assertEqual(clip.source, '')
        self.assertAlmostEqual(clip.duration, 10.5)
        self.assertEqual(clip.start, 0.0)
        self.assertEqual(clip.end, 0.0)
        self.assertEqual((clip.width, clip.height), (1280, 0))
        self.assertAlmostEqual(clip.fps, 29.97)
        self.assertTrue(clip.has_audio)
        self.assertEqual(clip.audio_codec, '')

    def test_as_dict_roundtrip(self):
        original = _clip(12.5, start=1.25, end=9.75,
                         source='C:/videos/a b.mp4', width=3840, height=2160,
                         fps=59.94, has_audio=False)
        original.audio_codec = 'aac'
        restored = SequenceClip.from_dict(original.as_dict())
        self.assertEqual(restored, original)
        self.assertEqual(restored.as_dict(), original.as_dict())

    def test_from_dict_tolerates_missing_and_unknown_keys(self):
        clip = SequenceClip.from_dict(
            {'source': 'x.mp4', 'span': 123, 'nonsense': True})
        self.assertEqual(clip.source, 'x.mp4')
        self.assertEqual(clip.duration, 0.0)
        self.assertIsNone(clip.end)
        self.assertEqual((clip.width, clip.height, clip.fps), (0, 0, 0.0))
        self.assertFalse(clip.has_audio)

    def test_from_dict_rejects_non_mapping(self):
        with self.assertRaises(TypeError):
            SequenceClip.from_dict('not-a-dict')


class TestSequenceBasics(unittest.TestCase):

    def setUp(self):
        # 三段：10s + 5s + 2s，总长 17s
        self.sequence = _sequence_of(10.0, 5.0, 2.0)

    def test_total_duration(self):
        self.assertEqual(self.sequence.total_duration(), 17.0)
        self.assertEqual(Sequence().total_duration(), 0.0)

    def test_is_empty(self):
        self.assertFalse(self.sequence.is_empty())
        self.assertTrue(Sequence().is_empty())

    def test_clip_start(self):
        self.assertEqual(self.sequence.clip_start(0), 0.0)
        self.assertEqual(self.sequence.clip_start(1), 10.0)
        self.assertEqual(self.sequence.clip_start(2), 15.0)
        # 越界钳制
        self.assertEqual(self.sequence.clip_start(3), 17.0)
        self.assertEqual(self.sequence.clip_start(99), 17.0)
        self.assertEqual(self.sequence.clip_start(-1), 0.0)
        self.assertEqual(self.sequence.clip_start('bad'), 0.0)

    def test_locate_inside_clips(self):
        self.assertEqual(self.sequence.locate(0.0), (0, 0.0))
        self.assertEqual(self.sequence.locate(5.0), (0, 5.0))
        self.assertEqual(self.sequence.locate(12.5), (1, 2.5))
        self.assertEqual(self.sequence.locate(16.0), (2, 1.0))

    def test_locate_boundary_belongs_to_next_clip(self):
        self.assertEqual(self.sequence.locate(10.0), (1, 0.0))
        self.assertEqual(self.sequence.locate(15.0), (2, 0.0))

    def test_locate_last_clip_end(self):
        self.assertEqual(self.sequence.locate(17.0), (2, 2.0))

    def test_locate_clamps_out_of_range(self):
        self.assertEqual(self.sequence.locate(-5.0), (0, 0.0))
        self.assertEqual(self.sequence.locate(999.0), (2, 2.0))

    def test_locate_empty_sequence(self):
        self.assertEqual(Sequence().locate(3.0), (-1, 0.0))

    def test_container_protocol(self):
        self.assertEqual(len(self.sequence), 3)
        self.assertEqual([clip.span for clip in self.sequence], [10.0, 5.0, 2.0])
        self.assertEqual(self.sequence[1].span, 5.0)


class TestSequenceEditing(unittest.TestCase):

    def test_add_appends_or_inserts_clamped(self):
        sequence = Sequence()
        first = _clip(3.0)
        second = _clip(4.0)
        self.assertEqual(sequence.add(first), 0)
        self.assertEqual(sequence.add(second), 1)
        inserted = sequence.add(_clip(1.0), 0)
        self.assertEqual(inserted, 0)
        self.assertEqual([clip.span for clip in sequence], [1.0, 3.0, 4.0])
        # 越界插入钳制到末尾
        self.assertEqual(sequence.add(_clip(2.0), 99), 3)
        self.assertEqual(sequence.add(_clip(2.0), -5), 0)

    def test_add_rejects_non_clip(self):
        with self.assertRaises(TypeError):
            Sequence().add('x.mp4')

    def test_add_rejects_non_integer_index(self):
        with self.assertRaises(ValueError):
            Sequence().add(_clip(), 'first')

    def test_sequence_accepts_dict_items(self):
        sequence = Sequence([{'source': 'a.mp4', 'duration': 4},
                             {'source': 'b.mp4', 'duration': 6}])
        self.assertEqual(len(sequence), 2)
        self.assertIsInstance(sequence[0], SequenceClip)
        self.assertEqual(sequence.total_duration(), 10.0)

    def test_sequence_rejects_other_items(self):
        with self.assertRaises(TypeError):
            Sequence(['a.mp4'])

    def test_remove(self):
        sequence = _sequence_of(1.0, 2.0, 3.0)
        removed = sequence.remove(1)
        self.assertIsNotNone(removed)
        self.assertAlmostEqual(removed.span, 2.0)
        self.assertEqual(len(sequence), 2)
        self.assertIsNone(sequence.remove(99))
        self.assertIsNone(sequence.remove(-1))
        self.assertIsNone(sequence.remove('bad'))

    def test_move(self):
        sequence = _sequence_of(1.0, 2.0, 3.0)
        self.assertTrue(sequence.move(0, 2))
        self.assertEqual([clip.span for clip in sequence], [2.0, 3.0, 1.0])
        self.assertTrue(sequence.move(2, 0))
        self.assertEqual([clip.span for clip in sequence], [1.0, 2.0, 3.0])
        # 同位置 / 越界
        self.assertTrue(sequence.move(1, 1))
        self.assertFalse(sequence.move(0, 99))
        self.assertFalse(sequence.move(-1, 0))
        self.assertEqual([clip.span for clip in sequence], [1.0, 2.0, 3.0])


class TestSequenceValidate(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-seq-')
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.source = self.directory / 'clip.mp4'
        self.source.write_bytes(b'x')

    def _valid_clip(self, **kwargs):
        values = {'duration': 10.0, 'width': 1280, 'height': 720, 'fps': 30.0}
        values.update(kwargs)
        return _clip(source=str(self.source), **values)

    def test_empty_sequence(self):
        problems = Sequence().validate()
        self.assertTrue(problems)
        self.assertIn('为空', problems[0])

    def test_valid_sequence_has_no_problems(self):
        sequence = Sequence([self._valid_clip(),
                             self._valid_clip(start=1.0, end=4.0)])
        self.assertEqual(sequence.validate(), [])

    def test_missing_file(self):
        missing = str(self.directory / 'nope.mp4')
        problems = Sequence([_clip(source=missing)]).validate()
        self.assertTrue(any('不存在' in item for item in problems))

    def test_empty_source(self):
        problems = Sequence([_clip(source='')]).validate()
        self.assertTrue(any('未指定源文件' in item for item in problems))

    def test_bad_trim_and_duration(self):
        problems = Sequence([
            _clip(source=str(self.source), duration=10.0, start=8.0, end=4.0),
            _clip(source=str(self.source), duration=0.0, start=0.0),
        ]).validate()
        self.assertTrue(any('出点必须晚于入点' in item for item in problems))
        self.assertTrue(any('片段时长必须大于 0' in item for item in problems))
        self.assertTrue(any('无法读取源时长' in item for item in problems))

    def test_out_point_beyond_duration(self):
        problems = Sequence([_clip(source=str(self.source), duration=5.0,
                                   start=0.0, end=9.0)]).validate()
        self.assertTrue(any('出点超出源时长' in item for item in problems))

    def test_missing_metadata(self):
        problems = Sequence([_clip(source=str(self.source), duration=10.0,
                                   width=0, height=0, fps=0.0)]).validate()
        self.assertTrue(any('分辨率' in item for item in problems))
        self.assertTrue(any('帧率' in item for item in problems))


if __name__ == '__main__':
    unittest.main()
