"""预览管线（core/preview_pipeline.py）测试：不依赖真实 libmpv。"""
import inspect
import unittest
from unittest.mock import patch

from core import preview_pipeline as preview_module
from core.edit import EditModel
from core.preview_pipeline import (
    MISSING_LIBRARY_HINT, PreviewPipeline, PreviewUnavailable,
    _libmpv_names, mpv_available,
)
from core.preview_quality import (
    QUALITY_ORIGINAL, QUALITY_SMART, QUALITY_SMOOTH,
    mpv_render_options, preview_downscale_filter,
)


class _FakePlayer:
    """最小 mpv 替身：记录属性写入与命令，可注入异常。"""

    def __init__(self):
        object.__setattr__(self, '_attrs', {'time_pos': 0.0, 'duration': 30.0,
                                            'pause': True, 'idle_active': False})
        object.__setattr__(self, 'commands', [])
        object.__setattr__(self, 'played', [])
        object.__setattr__(self, 'loaded', [])
        object.__setattr__(self, 'terminated', False)
        object.__setattr__(self, 'raise_on_get', None)
        object.__setattr__(self, 'raise_on_set', None)
        object.__setattr__(self, 'writes', [])

    def __getattr__(self, name):
        attrs = object.__getattribute__(self, '_attrs')
        if name in attrs:
            error = object.__getattribute__(self, 'raise_on_get')
            if error is not None:
                raise error
            return attrs[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name in ('raise_on_set', 'raise_on_get'):
            # 故障注入开关本身永远可写，否则无法在用例中途恢复
            object.__setattr__(self, name, value)
            return
        error = object.__getattribute__(self, 'raise_on_set')
        if error is not None:
            raise error
        attrs = object.__getattribute__(self, '_attrs')
        if name in attrs:
            attrs[name] = value
        else:
            object.__setattr__(self, name, value)
        object.__getattribute__(self, 'writes').append((name, value))

    def command(self, *args):
        self.commands.append(args)
        return None

    def play(self, path):
        self.played.append(path)

    def loadfile(self, path, mode='replace', index=None, **options):
        self.loaded.append((path, mode, index, options))

    def terminate(self):
        self.terminated = True


class TestAvailability(unittest.TestCase):

    def test_mpv_available_returns_bool(self):
        self.assertIsInstance(mpv_available(), bool)

    def test_missing_library_hint_is_actionable(self):
        self.assertIn('libmpv', MISSING_LIBRARY_HINT)
        self.assertIn('预览', MISSING_LIBRARY_HINT)


class TestLibmpvNames(unittest.TestCase):
    """libmpv 运行库文件名必须委托 platform_compat（契约 S2：不在业务模块里判平台）"""

    def test_delegates_to_platform_compat(self):
        with patch('core.preview_pipeline.pc.libmpv_names',
                   return_value=('sentinel.so',)) as names:
            self.assertEqual(_libmpv_names(), ('sentinel.so',))
        names.assert_called_once_with()

    def test_names_follow_platform_compat_per_platform(self):
        from core import platform_compat as pc
        cases = (
            (True, False, False, ('libmpv-2.dll', 'mpv-2.dll', 'mpv-1.dll')),
            (False, True, False, ('libmpv.dylib',)),
            (False, False, True, ('libmpv.so', 'libmpv.so.2', 'libmpv.so.1')),
        )
        for is_windows, is_macos, is_linux, expected in cases:
            with self.subTest(windows=is_windows, macos=is_macos):
                with patch.object(pc, 'IS_WINDOWS', is_windows), \
                        patch.object(pc, 'IS_MACOS', is_macos), \
                        patch.object(pc, 'IS_LINUX', is_linux):
                    self.assertEqual(_libmpv_names(), expected)

    def test_source_has_no_inline_platform_branch(self):
        """平台判断只能出现在 core.platform_compat（源码级契约回归）"""
        source = inspect.getsource(preview_module)
        self.assertNotIn('os.name ==', source)
        self.assertNotIn('os.uname', source)
        self.assertIn('pc.libmpv_names()', source)


class TestPreviewPipeline(unittest.TestCase):

    def setUp(self):
        self.player = _FakePlayer()
        self.pipeline = PreviewPipeline(self.player)

    def test_open_plays_file(self):
        self.assertTrue(self.pipeline.open('in.mp4'))
        self.assertEqual(self.player.played, ['in.mp4'])

    def test_open_with_start_uses_loadfile_option(self):
        """切源定位走 loadfile 的 start 选项（异步加载期间 seek 会丢）。"""
        self.assertTrue(self.pipeline.open('other.mp4', start=12.5))
        self.assertEqual(self.player.loaded,
                         [('other.mp4', 'replace', None, {'start': 12.5})])
        self.assertEqual(self.player.played, [])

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


class TestApplyQuality(unittest.TestCase):
    """预览画质档位 → mpv 渲染属性（假 player，不依赖 libmpv）。"""

    def setUp(self):
        self.player = _FakePlayer()
        self.pipeline = PreviewPipeline(self.player)

    @staticmethod
    def _attr(name: str) -> str:
        """mpv 属性名（连字符）→ python-mpv 属性名（下划线）"""
        return name.replace('-', '_')

    def test_apply_quality_sets_every_render_option(self):
        self.assertTrue(self.pipeline.apply_quality(QUALITY_ORIGINAL))
        for name, value in mpv_render_options(QUALITY_ORIGINAL).items():
            self.assertEqual(getattr(self.player, self._attr(name)), value)

    def test_apply_quality_switches_tier(self):
        self.assertTrue(self.pipeline.apply_quality(QUALITY_ORIGINAL))
        self.assertEqual(self.player.scale, 'lanczos')
        self.assertTrue(self.pipeline.apply_quality(QUALITY_SMOOTH))
        self.assertEqual(self.player.scale, 'bilinear')
        self.assertEqual(self.player.vd_lavc_fast, 'yes')
        self.assertEqual(self.player.framedrop, 'decoder+vo')

    def test_apply_quality_is_idempotent(self):
        self.assertTrue(self.pipeline.apply_quality(QUALITY_SMOOTH))
        writes = len(self.player.writes)
        self.assertTrue(self.pipeline.apply_quality(QUALITY_SMOOTH),
                        '重复相同档位应直接返回 True')
        self.assertEqual(len(self.player.writes), writes, '重复档位不应重复写属性')

    def test_apply_quality_normalizes_input(self):
        self.assertTrue(self.pipeline.apply_quality('  SMOOTH '))
        self.assertEqual(self.player.scale, 'bilinear')
        self.assertEqual(self.pipeline._quality, QUALITY_SMOOTH)

    def test_apply_quality_invalid_falls_back_to_smooth_options(self):
        self.assertTrue(self.pipeline.apply_quality('ultra'))
        smooth = mpv_render_options(QUALITY_SMOOTH)
        for name, value in smooth.items():
            self.assertEqual(getattr(self.player, self._attr(name)), value)

    def test_apply_quality_failure_returns_false_without_raising(self):
        self.player.raise_on_set = RuntimeError('property not writable')
        self.assertFalse(self.pipeline.apply_quality(QUALITY_SMOOTH))
        self.assertIsNone(self.pipeline._quality, '失败时不能缓存档位')

    def test_apply_quality_retries_after_failure(self):
        self.player.raise_on_set = RuntimeError('property not writable')
        self.assertFalse(self.pipeline.apply_quality(QUALITY_SMOOTH))
        self.player.raise_on_set = None
        self.assertTrue(self.pipeline.apply_quality(QUALITY_SMOOTH))
        self.assertEqual(self.player.scale, 'bilinear')

    def test_apply_quality_without_player_returns_false(self):
        self.assertFalse(PreviewPipeline().apply_quality(QUALITY_ORIGINAL))

    def test_apply_quality_after_close_returns_false(self):
        self.pipeline.close()
        self.assertFalse(self.pipeline.apply_quality(QUALITY_ORIGINAL))


class TestApplyModelQuality(unittest.TestCase):
    """apply_model 的 quality 参数：流畅 / 智能档位在 vf 末尾追加降采样。"""

    def setUp(self):
        self.player = _FakePlayer()
        self.pipeline = PreviewPipeline(self.player)

    def test_default_quality_keeps_legacy_vf(self):
        model = EditModel(crop_w=400, crop_h=200, rotate=90)
        self.assertTrue(self.pipeline.apply_model(model))
        self.assertEqual(self.player.vf, 'crop=400:200:0:0,transpose=1')

    def test_original_quality_has_no_downscale(self):
        model = EditModel(crop_w=400, crop_h=200)
        self.assertTrue(self.pipeline.apply_model(
            model, quality=QUALITY_ORIGINAL))
        self.assertNotIn('scale=w=', self.player.vf)
        self.assertEqual(self.player.vf, 'crop=400:200:0:0')

    def test_smooth_appends_downscale_at_end(self):
        model = EditModel(crop_w=400, crop_h=200, rotate=90)
        self.assertTrue(self.pipeline.apply_model(model, quality=QUALITY_SMOOTH))
        downscale = preview_downscale_filter()
        self.assertEqual(
            self.player.vf,
            f'crop=400:200:0:0,transpose=1,{downscale}')
        self.assertTrue(self.player.vf.endswith(downscale))

    def test_smart_falls_back_to_smooth_downscale(self):
        self.assertTrue(self.pipeline.apply_model(
            EditModel(crop_w=400, crop_h=200), quality=QUALITY_SMART))
        self.assertTrue(
            self.player.vf.endswith(preview_downscale_filter()))

    def test_empty_model_smooth_vf_is_single_filter(self):
        self.assertTrue(self.pipeline.apply_model(
            EditModel(), quality=QUALITY_SMOOTH))
        self.assertEqual(self.player.vf, preview_downscale_filter(),
                         '无其它滤镜时不能有前导逗号')

    def test_cache_hit_skips_rewrite(self):
        model = EditModel(crop_w=400, crop_h=200)
        self.assertTrue(self.pipeline.apply_model(model, quality=QUALITY_SMOOTH))
        writes = len(self.player.writes)
        self.assertTrue(self.pipeline.apply_model(
            model, quality=QUALITY_SMOOTH))
        self.assertEqual(len(self.player.writes), writes)

    def test_cache_key_includes_quality(self):
        model = EditModel(crop_w=400, crop_h=200)
        self.assertTrue(self.pipeline.apply_model(
            model, quality=QUALITY_ORIGINAL))
        self.assertNotIn('scale=w=', self.player.vf)
        self.assertTrue(self.pipeline.apply_model(model, quality=QUALITY_SMOOTH))
        self.assertTrue(
            self.player.vf.endswith(preview_downscale_filter()))

    def test_apply_model_failure_returns_false(self):
        self.player.raise_on_set = RuntimeError('vf not writable')
        self.assertFalse(self.pipeline.apply_model(
            EditModel(crop_w=10, crop_h=10), quality=QUALITY_SMOOTH))
        self.assertFalse(self.pipeline.apply_model(EditModel(crop_w=10, crop_h=10)))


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
        # 嵌入式 GUI 抑制 mpv 终端 warn/info 日志（timescale not set 等噪音）
        self.assertEqual(captured['msg_level'], 'all=error')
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
