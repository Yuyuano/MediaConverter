"""预览管线（core/preview_pipeline.py）测试：不依赖真实 libmpv。"""
import unittest
from unittest.mock import patch

from core.edit import EditModel
from core.preview_pipeline import (
    MISSING_LIBRARY_HINT, PreviewPipeline, PreviewUnavailable,
    mpv_available,
)


class _FakePlayer:
    """最小 mpv 替身：记录属性写入与命令，可注入异常。"""

    def __init__(self):
        object.__setattr__(self, '_attrs', {'time_pos': 0.0, 'duration': 30.0,
                                            'pause': True, 'idle_active': False})
        object.__setattr__(self, 'commands', [])
        object.__setattr__(self, 'played', [])
        object.__setattr__(self, 'terminated', False)
        object.__setattr__(self, 'raise_on_get', None)
        object.__setattr__(self, 'raise_on_set', None)

    def __getattr__(self, name):
        attrs = object.__getattribute__(self, '_attrs')
        if name in attrs:
            error = object.__getattribute__(self, 'raise_on_get')
            if error is not None:
                raise error
            return attrs[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        error = object.__getattribute__(self, 'raise_on_set')
        if error is not None:
            raise error
        attrs = object.__getattribute__(self, '_attrs')
        if name in attrs:
            attrs[name] = value
            return
        object.__setattr__(self, name, value)

    def command(self, *args):
        self.commands.append(args)
        return None

    def play(self, path):
        self.played.append(path)

    def terminate(self):
        self.terminated = True


class TestAvailability(unittest.TestCase):

    def test_mpv_available_returns_bool(self):
        self.assertIsInstance(mpv_available(), bool)

    def test_missing_library_hint_is_actionable(self):
        self.assertIn('libmpv', MISSING_LIBRARY_HINT)
        self.assertIn('预览', MISSING_LIBRARY_HINT)


class TestPreviewPipeline(unittest.TestCase):

    def setUp(self):
        self.player = _FakePlayer()
        self.pipeline = PreviewPipeline(self.player)

    def test_open_plays_file(self):
        self.assertTrue(self.pipeline.open('in.mp4'))
        self.assertEqual(self.player.played, ['in.mp4'])

    def test_apply_model_sets_vf_and_deduplicates(self):
        model = EditModel(crop_w=400, crop_h=200, rotate=90)
        self.assertTrue(self.pipeline.apply_model(model))
        self.assertEqual(self.player.vf,
                         'crop=400:200:0:0,transpose=1')
        writes = self.player.commands[:]
        self.assertTrue(self.pipeline.apply_model(model), '相同 vf 应幂等')
        self.assertEqual(self.player.commands, writes)

    def test_apply_model_clears_filters(self):
        self.pipeline.apply_model(EditModel(crop_w=10, crop_h=10))
        self.pipeline.apply_model(EditModel())
        self.assertEqual(self.player.vf, '')

    def test_set_ab_loop_and_clear(self):
        self.assertTrue(self.pipeline.set_ab_loop(2.0, 6.0))
        self.assertEqual(self.player.ab_loop_a, 2.0)
        self.assertEqual(self.player.ab_loop_b, 6.0)
        self.assertTrue(self.pipeline.clear_ab_loop())
        self.assertEqual(self.player.ab_loop_b, 'no')

    def test_seek_uses_exact_flags(self):
        self.assertTrue(self.pipeline.seek(1.5, exact=True))
        self.assertEqual(self.player.commands[-1],
                         ('seek', 1.5, 'absolute+exact'))
        self.pipeline.seek(2.0, exact=False)
        self.assertEqual(self.player.commands[-1],
                         ('seek', 2.0, 'absolute+keyframes'))

    def test_frame_step_commands(self):
        self.pipeline.frame_step(1)
        self.pipeline.frame_step(-1)
        self.assertEqual(self.player.commands,
                         [('frame-step',), ('frame-back-step',)])

    def test_toggle_pause(self):
        self.assertTrue(self.pipeline.paused)
        self.pipeline.toggle_pause()
        self.assertFalse(self.pipeline.paused)

    def test_properties_fall_back_when_mpv_raises(self):
        self.player.raise_on_get = SystemError('shutdown')
        self.assertEqual(self.pipeline.time_pos, 0.0)
        self.assertEqual(self.pipeline.duration, 0.0)
        self.assertTrue(self.pipeline.paused)

    def test_none_properties_are_zero(self):
        self.player._attrs['time_pos'] = None
        self.player._attrs['duration'] = None
        self.assertEqual(self.pipeline.time_pos, 0.0)
        self.assertEqual(self.pipeline.duration, 0.0)

    def test_close_terminates_and_is_idempotent(self):
        self.pipeline.close()
        self.assertTrue(self.player.terminated)
        self.assertTrue(self.pipeline.closed)
        self.pipeline.close()   # 第二次不应抛异常

    def test_calls_after_close_are_safe(self):
        self.pipeline.close()
        self.assertFalse(self.pipeline.open('x.mp4'))
        self.assertFalse(self.pipeline.seek(1.0))
        self.assertFalse(self.pipeline.frame_step(1))
        self.assertEqual(self.pipeline.time_pos, 0.0)


class TestCreate(unittest.TestCase):

    def test_create_passes_window_id_and_vo(self):
        captured = {}

        class _FakeMpvModule:
            @staticmethod
            def MPV(**kwargs):
                captured.update(kwargs)
                return _FakePlayer()

        with patch('core.preview_pipeline._load_mpv',
                   return_value=_FakeMpvModule):
            pipeline = PreviewPipeline.create(12345)
        self.assertEqual(captured['wid'], '12345')
        self.assertEqual(captured['vo'], 'gpu')
        self.assertTrue(pipeline.paused, '创建后应保持暂停，等用户点播放')

    def test_create_maps_errors_to_preview_unavailable(self):
        class _BrokenModule:
            @staticmethod
            def MPV(**kwargs):
                raise OSError('cannot load libmpv')

        with patch('core.preview_pipeline._load_mpv',
                   return_value=_BrokenModule):
            with self.assertRaises(PreviewUnavailable) as ctx:
                PreviewPipeline.create(1)
        self.assertIn('libmpv', str(ctx.exception))

    def test_load_mpv_import_error_raises(self):
        with patch.dict('sys.modules', {'mpv': None}):
            with self.assertRaises(PreviewUnavailable):
                PreviewPipeline.create(1)


if __name__ == '__main__':
    unittest.main()
