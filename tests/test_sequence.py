"""多段序列模型（core/sequence.py）测试：纯逻辑，零子进程、零 Qt。"""
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.sequence import MIN_CLIP_SPAN, Sequence, SequenceClip  # noqa: E402


def _clip(duration=10.0, start=0.0, end=None, *, source='C:/tmp/clip.mp4',
          width=1920, height=1080, fps=30.0, has_audio=True,
          audio_codec=''):
    """构造一个带完整元数据的片段（测试默认值）"""
    return SequenceClip(source=source, duration=duration, start=start, end=end,
                        width=width, height=height, fps=fps,
                        has_audio=has_audio, audio_codec=audio_codec)


def _sequence_of(*spans):
    """按时长列表造序列（每段整片直出）"""
    return Sequence([_clip(duration=span) for span in spans])


def _snapshot(sequence):
    """记录每段的身份与全部字段，用于断言失败路径没有改动序列"""
    return [(id(clip), clip.source, clip.duration, clip.start, clip.end,
             clip.span, clip.width, clip.height, clip.fps,
             clip.has_audio, clip.audio_codec)
            for clip in sequence]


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


class _SplitTestCase(unittest.TestCase):
    """裁断测试公用断言"""

    def _assert_rejected(self, sequence, operation):
        """断言操作返回 None，且序列的对象身份与全部字段完全不变"""
        before = _snapshot(sequence)
        self.assertIsNone(operation())
        self.assertEqual(_snapshot(sequence), before)


class TestSequenceSplit(_SplitTestCase):
    """Sequence.split：按源内时间裁断指定段"""

    def test_min_clip_span_constant(self):
        self.assertEqual(MIN_CLIP_SPAN, 0.01)

    def test_split_full_clip(self):
        sequence = Sequence([_clip(10.0)])
        self.assertEqual(sequence.split(0, 4.0), 1)
        self.assertEqual(len(sequence), 2)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(0.0, 4.0), (4.0, None)])
        self.assertEqual([clip.span for clip in sequence], [4.0, 6.0])
        self.assertEqual([clip.duration for clip in sequence], [10.0, 10.0])
        self.assertAlmostEqual(sequence.total_duration(), 10.0)

    def test_split_trimmed_clip(self):
        sequence = Sequence([_clip(10.0, start=2.0, end=8.0)])
        self.assertEqual(sequence.split(0, 5.0), 1)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(2.0, 5.0), (5.0, 8.0)])
        self.assertEqual([clip.span for clip in sequence], [3.0, 3.0])
        self.assertAlmostEqual(sequence.total_duration(), 6.0)

    def test_split_keeps_end_none_on_tail(self):
        sequence = Sequence([_clip(10.0, start=1.0)])
        self.assertEqual(sequence.split(0, 3.0), 1)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(1.0, 3.0), (3.0, None)])
        self.assertEqual([clip.span for clip in sequence], [2.0, 7.0])
        self.assertEqual(sequence[1].out_point, 10.0)
        # 原段 start=1.0，裁断前后总时长都是 9.0
        self.assertAlmostEqual(sequence.total_duration(), 9.0)

    def test_split_explicit_end_equal_to_duration_stays(self):
        sequence = Sequence([_clip(10.0, end=10.0)])
        self.assertEqual(sequence.split(0, 4.0), 1)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(0.0, 4.0), (4.0, 10.0)])
        self.assertTrue(sequence[0].trimmed)
        self.assertEqual(sequence[1].end, 10.0)
        self.assertEqual(sequence[1].out_point, 10.0)
        self.assertAlmostEqual(sequence.total_duration(), 10.0)

    def test_split_preserves_all_metadata_and_leaves_original_untouched(self):
        original = _clip(12.5, start=1.25, end=9.75,
                         source='C:/videos/a b.mp4', width=3840, height=2160,
                         fps=59.94, has_audio=False, audio_codec='aac')
        sequence = Sequence([original])
        self.assertEqual(sequence.split(0, 5.0), 1)
        head, tail = sequence.clips
        self.assertEqual(head, replace(original, end=5.0))
        self.assertEqual(tail, replace(original, start=5.0))
        self.assertIsNot(head, original)
        self.assertIsNot(tail, original)
        self.assertIsNot(head, tail)
        for clip in (head, tail):
            self.assertEqual(clip.source, 'C:/videos/a b.mp4')
            self.assertEqual(clip.duration, 12.5)
            self.assertEqual((clip.width, clip.height), (3840, 2160))
            self.assertEqual(clip.fps, 59.94)
            self.assertFalse(clip.has_audio)
            self.assertEqual(clip.audio_codec, 'aac')
        # 调用方仍持有的原对象不得被就地修改
        self.assertEqual((original.start, original.end), (1.25, 9.75))

    def test_split_returns_tail_index_in_multi_clip_sequence(self):
        cases = (
            (0, 4.0, 1, [4.0, 6.0, 5.0, 2.0]),
            (1, 2.5, 2, [10.0, 2.5, 2.5, 2.0]),
            (2, 1.0, 3, [10.0, 5.0, 1.0, 1.0]),
        )
        for index, at, expected_index, expected_spans in cases:
            with self.subTest(index=index):
                sequence = _sequence_of(10.0, 5.0, 2.0)
                self.assertEqual(sequence.split(index, at), expected_index)
                self.assertEqual([clip.span for clip in sequence],
                                 expected_spans)
                self.assertEqual(len(sequence), 4)
                self.assertAlmostEqual(sequence.total_duration(), 17.0)

    def test_split_leaves_other_clips_untouched(self):
        first, middle, last = _clip(10.0), _clip(5.0), _clip(2.0)
        sequence = Sequence([first, middle, last])
        self.assertEqual(sequence.split(1, 2.5), 2)
        self.assertIs(sequence[0], first)
        self.assertIs(sequence[3], last)
        self.assertEqual([clip.span for clip in sequence],
                         [10.0, 2.5, 2.5, 2.0])

    def test_split_accepts_exact_min_span_boundaries(self):
        for at in (0.01, 9.99):
            with self.subTest(at=at):
                sequence = Sequence([_clip(10.0)])
                self.assertEqual(sequence.split(0, at), 1)
                self.assertAlmostEqual(sequence[0].span, at, places=9)
                self.assertAlmostEqual(sequence[1].span, 10.0 - at, places=9)
                self.assertAlmostEqual(sequence.total_duration(), 10.0,
                                       places=9)
        for at in (2.01, 7.99):
            with self.subTest(trimmed_at=at):
                sequence = Sequence([_clip(10.0, start=2.0, end=8.0)])
                self.assertEqual(sequence.split(0, at), 1)
                self.assertAlmostEqual(sequence[0].span, at - 2.0, places=9)
                self.assertAlmostEqual(sequence[1].span, 8.0 - at, places=9)
        # 8.01 - 8.0 在二进制浮点里略小于 0.01，按模块容差仍属合法边界
        sequence = Sequence([_clip(10.0, start=8.0)])
        self.assertEqual(sequence.split(0, 8.01), 1)
        self.assertAlmostEqual(sequence[0].span, 0.01, places=6)
        self.assertAlmostEqual(sequence.total_duration(), 2.0, places=6)
        # 恰好只有 2 * MIN_CLIP_SPAN 的片段也能从正中裁开
        tiny = Sequence([_clip(10.0, start=0.0, end=0.02)])
        self.assertEqual(tiny.split(0, 0.01), 1)
        self.assertEqual([clip.span for clip in tiny], [0.01, 0.01])

    def test_split_rejects_points_within_min_span(self):
        for at in (0.0, 0.004, 0.009, 9.991, 9.996, 10.0):
            with self.subTest(at=at):
                sequence = Sequence([_clip(10.0)])
                self._assert_rejected(sequence,
                                      lambda at=at: sequence.split(0, at))
        sequence = Sequence([_clip(10.0, start=2.0, end=8.0)])
        for at in (1.999, 2.0, 2.009, 7.991, 8.0, 8.001):
            with self.subTest(trimmed_at=at):
                self._assert_rejected(sequence,
                                      lambda at=at: sequence.split(0, at))

    def test_split_rejects_out_of_range_and_invalid_at(self):
        for at in (-1.0, 10.5, 999.0, float('nan'), float('inf'),
                   float('-inf'), None, 'bad', object()):
            with self.subTest(at=at):
                sequence = Sequence([_clip(10.0)])
                self._assert_rejected(sequence,
                                      lambda at=at: sequence.split(0, at))

    def test_split_rejects_invalid_index(self):
        for index in (-1, 3, 99, 1.5, -0.5, 'bad', None, [],
                      float('nan'), float('inf')):
            with self.subTest(index=index):
                sequence = _sequence_of(10.0, 5.0, 2.0)
                self._assert_rejected(
                    sequence, lambda index=index: sequence.split(index, 1.0))

    def test_split_rejects_invalid_min_span(self):
        for min_span in (0.0, -0.5, float('nan'), float('inf'), 'bad', None,
                         11.0):
            with self.subTest(min_span=min_span):
                sequence = Sequence([_clip(10.0)])
                self._assert_rejected(
                    sequence,
                    lambda min_span=min_span: sequence.split(
                        0, 5.0, min_span=min_span))

    def test_split_rejects_empty_sequence(self):
        sequence = Sequence()
        self.assertIsNone(sequence.split(0, 1.0))
        self.assertEqual(sequence.clips, [])

    def test_split_custom_min_span(self):
        sequence = Sequence([_clip(10.0)])
        self._assert_rejected(
            sequence, lambda: sequence.split(0, 1.99, min_span=2.0))
        self._assert_rejected(
            sequence, lambda: sequence.split(0, 8.01, min_span=2.0))
        self.assertEqual(sequence.split(0, 2.0, min_span=2.0), 1)
        self.assertEqual([clip.span for clip in sequence], [2.0, 8.0])
        second = Sequence([_clip(10.0)])
        self.assertEqual(second.split(0, 8.0, min_span=2.0), 1)
        self.assertEqual([clip.span for clip in second], [8.0, 2.0])

    def test_split_uses_clamped_out_point_but_preserves_explicit_end(self):
        sequence = Sequence([_clip(10.0, start=1.0, end=99.0)])
        self.assertEqual(sequence[0].out_point, 10.0)
        self.assertAlmostEqual(sequence[0].span, 9.0)
        self.assertEqual(sequence.split(0, 5.0), 1)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(1.0, 5.0), (5.0, 99.0)])
        self.assertEqual([clip.span for clip in sequence], [4.0, 5.0])
        self.assertAlmostEqual(sequence.total_duration(), 9.0)
        # 出点（钳制后的 10.0）之外不能裁
        for at in (10.0, 12.0, 99.0):
            with self.subTest(at=at):
                fresh = Sequence([_clip(10.0, start=1.0, end=99.0)])
                self._assert_rejected(fresh,
                                      lambda at=at: fresh.split(0, at))

    def test_split_uses_out_point_when_duration_unknown(self):
        sequence = Sequence([_clip(0.0, start=1.0, end=8.0)])
        self.assertEqual(sequence.split(0, 4.0), 1)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(1.0, 4.0), (4.0, 8.0)])
        self.assertEqual([clip.span for clip in sequence], [3.0, 4.0])
        self.assertEqual([clip.duration for clip in sequence], [0.0, 0.0])
        self.assertAlmostEqual(sequence.total_duration(), 7.0)
        # 未知时长且 end=None 时 out_point=0，无法裁断
        unknown = Sequence([_clip(0.0)])
        self._assert_rejected(unknown, lambda: unknown.split(0, 0.5))

    def test_split_preserves_total_duration_for_various_points(self):
        for at in (0.01, 1.23, 4.56, 9.99):
            with self.subTest(at=at):
                sequence = Sequence([_clip(10.0, start=0.0, end=10.0)])
                before = sequence.total_duration()
                self.assertEqual(sequence.split(0, at), 1)
                self.assertAlmostEqual(sequence.total_duration(), before,
                                       places=9)
                self.assertAlmostEqual(sequence[0].span + sequence[1].span,
                                       before, places=9)


class TestSequenceSplitAt(_SplitTestCase):
    """Sequence.split_at：按序列时间定位所在段再裁断"""

    def test_split_at_maps_trimmed_clip_sequence_time_to_source_time(self):
        sequence = Sequence([_clip(10.0, start=2.0, end=8.0), _clip(5.0)])
        self.assertAlmostEqual(sequence.total_duration(), 11.0)
        # 序列时间 3.0s → 第 0 段内 3.0s → 源内 2.0 + 3.0 = 5.0s
        self.assertEqual(sequence.split_at(3.0), 1)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(2.0, 5.0), (5.0, 8.0), (0.0, None)])
        self.assertEqual([clip.span for clip in sequence], [3.0, 3.0, 5.0])
        self.assertAlmostEqual(sequence.total_duration(), 11.0)
        self.assertEqual(sequence.clip_start(1), 3.0)
        self.assertEqual(sequence.clip_start(2), 6.0)
        # 裁断后布局改变，再按序列时间 8.0s 定位应落到新的第 2 段（local=2.0）
        self.assertEqual(sequence.split_at(8.0), 3)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(2.0, 5.0), (5.0, 8.0), (0.0, 2.0), (2.0, None)])
        self.assertEqual([clip.span for clip in sequence],
                         [3.0, 3.0, 2.0, 3.0])
        self.assertAlmostEqual(sequence.total_duration(), 11.0)

    def test_split_at_maps_multi_clip_sequence_to_correct_clip(self):
        cases = (
            (4.0, 1, [4.0, 6.0, 5.0, 2.0]),
            (12.5, 2, [10.0, 2.5, 2.5, 2.0]),
            (16.0, 3, [10.0, 5.0, 1.0, 1.0]),
        )
        for seconds, expected_index, expected_spans in cases:
            with self.subTest(seconds=seconds):
                sequence = _sequence_of(10.0, 5.0, 2.0)
                self.assertEqual(sequence.split_at(seconds), expected_index)
                self.assertEqual([clip.span for clip in sequence],
                                 expected_spans)
                self.assertEqual(len(sequence), 4)
                self.assertAlmostEqual(sequence.total_duration(), 17.0)

    def test_split_at_keeps_end_none_on_tail(self):
        sequence = Sequence([_clip(10.0, start=1.0)])
        self.assertEqual(sequence.split_at(4.0), 1)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(1.0, 5.0), (5.0, None)])
        self.assertEqual([clip.span for clip in sequence], [4.0, 5.0])
        self.assertEqual(sequence[1].out_point, 10.0)
        self.assertAlmostEqual(sequence.total_duration(), 9.0)

    def test_split_at_accepts_exact_min_span_boundaries(self):
        trimmed = Sequence([_clip(10.0, start=2.0, end=8.0), _clip(5.0)])
        cases = (
            ([_clip(10.0)], 0.01, 1, [0.01, 9.99]),
            ([_clip(10.0)], 9.99, 1, [9.99, 0.01]),
            ([_clip(10.0), _clip(5.0), _clip(2.0)], 10.01, 2,
             [10.0, 0.01, 4.99, 2.0]),
            ([_clip(10.0), _clip(5.0), _clip(2.0)], 16.99, 3,
             [10.0, 5.0, 1.99, 0.01]),
        )
        for clips, seconds, expected_index, expected_spans in cases:
            with self.subTest(seconds=seconds):
                sequence = Sequence(clips)
                before = sequence.total_duration()
                self.assertEqual(sequence.split_at(seconds), expected_index)
                self.assertEqual(len(sequence), len(expected_spans))
                for actual, expected in zip(sequence, expected_spans):
                    self.assertAlmostEqual(actual.span, expected, places=6)
                self.assertAlmostEqual(sequence.total_duration(), before,
                                       places=9)
        # 已裁剪段（start=2.0, end=8.0）在序列首尾的精确最小边界
        for seconds, expected_spans in (
                (0.01, [0.01, 5.99, 5.0]), (5.99, [5.99, 0.01, 5.0])):
            with self.subTest(trimmed_seconds=seconds):
                sequence = Sequence([_clip(10.0, start=2.0, end=8.0),
                                     _clip(5.0)])
                self.assertEqual(sequence.split_at(seconds), 1)
                for actual, expected in zip(sequence, expected_spans):
                    self.assertAlmostEqual(actual.span, expected, places=6)
                self.assertAlmostEqual(sequence.total_duration(),
                                       trimmed.total_duration(), places=9)

    def test_split_at_rejects_segment_boundaries_and_out_of_range(self):
        for seconds in (0.0, 10.0, 15.0, 17.0, -0.001, -5.0,
                        17.001, 18.0, 999.0):
            with self.subTest(seconds=seconds):
                sequence = _sequence_of(10.0, 5.0, 2.0)
                self._assert_rejected(
                    sequence,
                    lambda seconds=seconds: sequence.split_at(seconds))

    def test_split_at_rejects_points_within_min_span(self):
        for seconds in (0.005, 9.995, 10.004, 14.995, 15.004, 16.995):
            with self.subTest(seconds=seconds):
                sequence = _sequence_of(10.0, 5.0, 2.0)
                self._assert_rejected(
                    sequence,
                    lambda seconds=seconds: sequence.split_at(seconds))

    def test_split_at_rejects_non_finite_and_bad_input(self):
        for seconds in (float('nan'), float('inf'), float('-inf'),
                        None, 'bad', object()):
            with self.subTest(seconds=seconds):
                sequence = _sequence_of(10.0, 5.0)
                self._assert_rejected(
                    sequence,
                    lambda seconds=seconds: sequence.split_at(seconds))

    def test_split_at_custom_min_span(self):
        sequence = Sequence([_clip(10.0)])
        self._assert_rejected(
            sequence, lambda: sequence.split_at(0.5, min_span=1.0))
        self._assert_rejected(
            sequence, lambda: sequence.split_at(9.5, min_span=1.0))
        self.assertEqual(sequence.split_at(1.0, min_span=1.0), 1)
        self.assertEqual([clip.span for clip in sequence], [1.0, 9.0])
        second = Sequence([_clip(10.0)])
        self.assertEqual(second.split_at(9.0, min_span=1.0), 1)
        self.assertEqual([clip.span for clip in second], [9.0, 1.0])

    def test_split_at_after_previous_split_recomputes_layout(self):
        sequence = Sequence([_clip(10.0)])
        self.assertEqual(sequence.split(0, 4.0), 1)
        self.assertEqual(sequence.split_at(7.0), 2)
        self.assertEqual([(clip.start, clip.end) for clip in sequence],
                         [(0.0, 4.0), (4.0, 7.0), (7.0, None)])
        self.assertEqual([clip.span for clip in sequence], [4.0, 3.0, 3.0])
        self.assertAlmostEqual(sequence.total_duration(), 10.0)
        self._assert_rejected(sequence, lambda: sequence.split_at(4.0))
        self._assert_rejected(sequence, lambda: sequence.split_at(10.0))

    def test_split_at_rejects_empty_sequence(self):
        sequence = Sequence()
        self.assertIsNone(sequence.split_at(1.0))
        self.assertEqual(sequence.clips, [])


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
