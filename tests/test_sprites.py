"""时间轴雪碧图（core/sprites.py）测试：计划、JPEG 解析、索引、生成与清理。"""
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from core.sprites import (  # noqa: E402
    DEFAULT_GRID, MAX_TILES, MIN_KEYFRAMES, SpriteGenerator, SpriteIndex,
    cleanup_sprites, image_size, plan_keyframe_samples, plan_sprites,
)
from isolation import temp_data_root  # noqa: E402


def fixed_uuid_patch():
    """让本次生成的临时目录名固定为 ``fixed``，便于断言目录 / 清理行为"""
    return patch('core.sprites.uuid.uuid4',
                 return_value=type('Uuid', (), {'hex': 'fixed'})())


def make_fake_run(commands, sheets=2):
    """伪造 ``SpriteGenerator._run``：记录命令并在输出目录写若干合法 jpg"""

    def fake_run(cmd, timeout):
        commands.append(list(cmd))
        out_dir = Path(cmd[-1]).parent
        for index in range(1, sheets + 1):
            (out_dir / f'sprite_{index:03d}.jpg').write_bytes(
                jpeg_bytes(800, 450))
        return 0, ''

    return fake_run


def filters_of(cmd):
    """取 FFmpeg 命令里的 ``-vf`` 滤镜串"""
    return cmd[cmd.index('-vf') + 1]


def jpeg_bytes(width: int, height: int) -> bytes:
    """构造只含 SOI + SOF0 + EOI 的最小 JPEG（尺寸解析足够）"""
    sof = (b'\x08' + struct.pack('>HH', height, width) + b'\x03'
           + b'\x01\x11\x00\x02\x11\x01\x03\x11\x01')
    return b'\xff\xd8\xff\xc0' + struct.pack('>H', len(sof) + 2) + sof + b'\xff\xd9'


class TestPlanSprites(unittest.TestCase):

    def test_short_video_uses_one_second(self):
        plan = plan_sprites(30)
        self.assertEqual(plan.interval, 1.0)
        self.assertEqual(plan.grid, DEFAULT_GRID)
        self.assertEqual(plan.tile_count, 31)
        self.assertEqual(plan.sheet_count, 2)

    def test_medium_video_keeps_tile_budget(self):
        plan = plan_sprites(600)
        self.assertLessEqual(plan.tile_count, MAX_TILES + 1)
        self.assertGreater(plan.interval, 1.0)

    def test_long_video_sparse(self):
        plan = plan_sprites(2 * 3600)
        self.assertEqual(plan.interval, 30.0)
        self.assertLessEqual(plan.sheet_count, 12)

    def test_unknown_duration_falls_back(self):
        plan = plan_sprites(0)
        self.assertEqual(plan.interval, 1.0)
        self.assertEqual(plan.tile_count, 1)

    def test_extremely_long_video_stays_within_budget(self):
        plan = plan_sprites(12 * 3600)
        self.assertLessEqual(plan.tile_count, MAX_TILES + 1)
        self.assertGreater(plan.interval, 30.0)


class TestImageSize(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-sprites-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_reads_jpeg_dimensions(self):
        path = self.dir / 'a.jpg'
        path.write_bytes(jpeg_bytes(800, 450))
        self.assertEqual(image_size(str(path)), (800, 450))

    def test_missing_or_invalid_returns_none(self):
        self.assertIsNone(image_size(str(self.dir / 'missing.jpg')))
        bad = self.dir / 'bad.jpg'
        bad.write_bytes(b'not a jpeg')
        self.assertIsNone(image_size(str(bad)))
        png = self.dir / 'a.png'
        png.write_bytes(b'\x89PNG\r\n\x1a\n')
        self.assertIsNone(image_size(str(png)))


class TestSpriteIndex(unittest.TestCase):

    def _index(self, files=('a.jpg', 'b.jpg'), duration=30.0, interval=1.0):
        return SpriteIndex(files=tuple(files), duration=duration,
                           interval=interval, grid=DEFAULT_GRID,
                           thumb_w=160, thumb_h=90, source='in.mp4', root='')

    def test_time_to_tile_mapping(self):
        index = self._index()
        self.assertEqual(index.tile_for_time(0), (0, 0, 0))
        self.assertEqual(index.tile_for_time(10.5), (0, 0, 2))
        self.assertEqual(index.tile_for_time(25), (1, 0, 0))
        self.assertEqual(index.tile_for_time(30), (1, 0, 1))
        # 索引覆盖不到片尾时（时长 > 图数×间隔）钳制到最后一张图的最后一格
        sparse = self._index(duration=300.0)
        self.assertEqual(sparse.tile_for_time(299), (1, 4, 4))

    def test_negative_and_invalid_time(self):
        index = self._index()
        self.assertEqual(index.tile_for_time(-3), (0, 0, 0))
        self.assertIsNone(index.tile_for_time('abc'))

    def test_empty_index(self):
        index = self._index(files=())
        self.assertIsNone(index.tile_for_time(5))
        self.assertEqual(index.path_for_time(5), '')

    def test_path_and_rect(self):
        index = self._index()
        self.assertEqual(index.path_for_time(10.5), 'a.jpg')
        self.assertEqual(index.tile_rect(0, 1, 2), (160, 180, 160, 90))
        self.assertEqual(index.tile_count, 50)


class TestSpriteIndexWithTimes(unittest.TestCase):
    """非均匀采样：``times`` 决定 tile 查询，忽略 tile 滤镜补的黑格"""

    def _index(self, times, files=('a.jpg',), duration=694.0, interval=1.0):
        return SpriteIndex(files=tuple(files), duration=duration,
                           interval=interval, grid=DEFAULT_GRID,
                           thumb_w=160, thumb_h=90, source='in.mp4', root='',
                           times=tuple(times))

    def test_tile_count_uses_times_and_ignores_padding(self):
        times = tuple(float(index) for index in range(26))
        index = self._index(times, files=('a.jpg', 'b.jpg'))
        # 26 格 → 2 张图（第 2 张只有 1 格有效，其余是 tile 滤镜补的黑格）
        self.assertEqual(index.tile_count, 26)
        self.assertEqual(index.tile_for_time(25.0), (1, 0, 0))
        self.assertEqual(index.tile_for_time(999.0), (1, 0, 0))
        self.assertEqual(index.path_for_time(25.0), 'b.jpg')

    def test_boundaries_and_between_tiles(self):
        index = self._index((0.0, 5.0, 12.5, 30.0))
        self.assertEqual(index.tile_count, 4)
        cases = (
            (-1.0, (0, 0, 0)),          # 负值 → 首格
            (0.0, (0, 0, 0)),           # 正好在首格
            (4.999, (0, 0, 0)),         # 两格之间取左边
            (5.0, (0, 1, 0)),           # 正好在第二格
            (12.4, (0, 1, 0)),
            (12.5, (0, 2, 0)),
            (29.999, (0, 2, 0)),
            (30.0, (0, 3, 0)),          # 末格
            (999.0, (0, 3, 0)),         # 超出总时长 → 钳制到末格
        )
        for seconds, expected in cases:
            with self.subTest(seconds=seconds):
                self.assertEqual(index.tile_for_time(seconds), expected)

    def test_times_take_precedence_over_interval(self):
        # interval 形如 1s，但真实取样点是 5s 一个：12.4s 必须落第 2 格而非第 12 格
        index = self._index((0.0, 5.0, 12.5), duration=30.0, interval=1.0)
        self.assertEqual(index.tile_for_time(12.4), (0, 1, 0))
        self.assertEqual(index.tile_rect(0, 3, 0), (480, 0, 160, 90))

    def test_times_across_sheets(self):
        times = tuple(float(index * 10) for index in range(30))
        index = self._index(times, files=('a.jpg', 'b.jpg'))
        self.assertEqual(index.tile_for_time(260.0), (1, 1, 0))
        self.assertEqual(index.tile_rect(1, 1, 0), (160, 0, 160, 90))
        self.assertEqual(index.tile_rect(1, 2, 1), (320, 90, 160, 90))

    def test_invalid_seconds_and_empty(self):
        index = self._index((1.0, 2.0))
        self.assertIsNone(index.tile_for_time('abc'))
        self.assertEqual(index.tile_count, 2)
        empty = self._index((), files=())
        self.assertIsNone(empty.tile_for_time(5.0))
        self.assertEqual(empty.tile_count, 0)


class TestKeyframeSampling(unittest.TestCase):
    """关键帧抽稀计划：≤ MAX_TILES、时间升序、首帧保留、步长与命令一致"""

    def test_small_list_keeps_all(self):
        keyframes = [index * 7.0 for index in range(100)]
        times, step = plan_keyframe_samples(keyframes)
        self.assertEqual(step, 1)
        self.assertEqual(len(times), 100)
        self.assertEqual(list(times), sorted(times))
        self.assertEqual(times[0], keyframes[0])
        self.assertEqual(times[-1], keyframes[-1])
        self.assertLessEqual(len(times), MAX_TILES)

    def test_large_list_decimated_with_step(self):
        keyframes = [index * 0.5 for index in range(1000)]
        times, step = plan_keyframe_samples(keyframes)
        self.assertEqual(step, 4)
        self.assertEqual(len(times), 250)
        self.assertEqual(list(times), list(keyframes[::4]))
        self.assertLessEqual(len(times), MAX_TILES)
        self.assertEqual(times[0], keyframes[0])
        # 末格落在最后一个完整 step 边界上，距片尾不足一个 step
        self.assertEqual(times[-1], keyframes[996])
        self.assertLess(keyframes[-1] - times[-1], step * 0.5)

    def test_budget_respected_for_any_size(self):
        for count in (0, 1, MIN_KEYFRAMES, 299, 300, 301, 1000, 5000):
            keyframes = [index * 0.5 for index in range(count)]
            times, step = plan_keyframe_samples(keyframes)
            with self.subTest(count=count):
                self.assertLessEqual(len(times), MAX_TILES)
                self.assertGreaterEqual(step, 1)
                if not count:
                    self.assertEqual((times, step), ((), 1))
                    continue
                self.assertEqual(times[0], keyframes[0])
                self.assertEqual(times[-1],
                                 keyframes[(count - 1) // step * step])
                self.assertEqual(list(times), sorted(times))

    def test_invalid_values_filtered(self):
        times, step = plan_keyframe_samples(
            [3.0, -1.0, 'x', float('nan'), 1.0, 3.0])
        self.assertEqual(step, 1)
        self.assertEqual(times, (1.0, 3.0))

    def test_custom_budget(self):
        times, step = plan_keyframe_samples(range(100), max_tiles=5)
        self.assertEqual(step, 20)
        self.assertEqual(len(times), 5)


class TestSpriteGenerator(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-sprites-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.video = self.dir / 'in.mp4'
        self.video.write_bytes(b'x')

    def test_success_builds_index(self):
        generator = SpriteGenerator(ffmpeg_path='/fake/ffmpeg')

        def fake_run(cmd, timeout):
            out_dir = Path(cmd[-1]).parent
            for index in (1, 2):
                (out_dir / f'sprite_{index:03d}.jpg').write_bytes(
                    jpeg_bytes(800, 450))
            return 0, ''

        with patch('core.sprites.uuid.uuid4',
                   return_value=type('Uuid', (), {'hex': 'fixed'})()), \
                patch.object(generator, '_run', side_effect=fake_run), \
                temp_data_root() as root:
            index = generator.generate(str(self.video), duration=30.0)
            self.assertIsNotNone(index)
            self.assertEqual(len(index.files), 2)
            self.assertEqual((index.thumb_w, index.thumb_h), (160, 90))
            self.assertEqual(index.root, str(root / 'tmp' / 'sprites' / 'fixed'))

    def test_failure_cleans_output_dir(self):
        generator = SpriteGenerator(ffmpeg_path='/fake/ffmpeg')
        with patch('core.sprites.uuid.uuid4',
                   return_value=type('Uuid', (), {'hex': 'fixed'})()), \
                patch.object(generator, '_run', return_value=(1, 'boom')), \
                temp_data_root() as root:
            self.assertIsNone(generator.generate(str(self.video), 10.0))
            self.assertFalse((root / 'tmp' / 'sprites' / 'fixed').exists())

    def test_cancelled_generation_returns_none(self):
        generator = SpriteGenerator(ffmpeg_path='/fake/ffmpeg')
        generator.cancel()
        with temp_data_root():
            self.assertIsNone(generator.generate(str(self.video), 10.0))

    def test_missing_input_or_ffmpeg(self):
        self.assertIsNone(
            SpriteGenerator(ffmpeg_path=None).generate(str(self.video), 10.0))
        self.assertIsNone(
            SpriteGenerator(ffmpeg_path='/fake/ffmpeg').generate(
                str(self.dir / 'missing.mp4'), 10.0))


class TestSpriteGeneratorKeyframePath(unittest.TestCase):
    """关键帧快速路径：命令构造、times 索引、回退、取消（不依赖真实 FFmpeg）"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-sprites-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.video = self.dir / 'in.mp4'
        self.video.write_bytes(b'x')

    def _generator(self):
        return SpriteGenerator(ffmpeg_path='/fake/ffmpeg',
                               ffprobe_path='/fake/ffprobe')

    def test_keyframe_path_builds_select_command(self):
        generator = self._generator()
        keyframes = [index * 7.0 for index in range(100)]
        commands = []
        with fixed_uuid_patch(), \
                patch.object(generator, '_run',
                             side_effect=make_fake_run(commands)), \
                temp_data_root() as root:
            index = generator.generate(
                str(self.video), duration=694.0,
                keyframe_provider=lambda _video: keyframes)
            self.assertTrue(
                (root / 'tmp' / 'sprites' / 'fixed' / 'sprite_001.jpg').exists())

        self.assertIsNotNone(index)
        self.assertEqual(len(commands), 1)
        cmd = commands[0]
        self.assertEqual(cmd[0], '/fake/ffmpeg')
        self.assertIn('-hide_banner', cmd)
        self.assertEqual(cmd[cmd.index('-loglevel') + 1], 'error')
        self.assertIn('-y', cmd)
        self.assertIn('-an', cmd)
        self.assertEqual(cmd[cmd.index('-q:v') + 1], '5')
        # -skip_frame 是输入选项：必须在 -i 之前
        self.assertIn('-skip_frame', cmd)
        self.assertLess(cmd.index('-skip_frame'), cmd.index('-i'))
        self.assertEqual(cmd[cmd.index('-skip_frame') + 1], 'nokey')
        self.assertEqual(cmd[cmd.index('-i') + 1], str(self.video))
        filters = filters_of(cmd)
        self.assertIn("select='not(mod(n,1))'", filters)
        self.assertIn('scale=160:-1', filters)
        self.assertIn('tile=5x5', filters)
        self.assertNotIn('fps=', filters)
        # 必须禁用 muxer 的 CFR 复制帧，否则 100 个关键帧会膨胀成上万帧
        self.assertEqual(cmd[cmd.index('-fps_mode') + 1], 'passthrough')
        # 100 个关键帧 < MAX_TILES：step=1，全部保留
        self.assertEqual(index.times, tuple(keyframes))
        self.assertEqual(index.tile_count, 100)
        self.assertEqual(index.tile_count, len(index.times))
        self.assertAlmostEqual(index.interval, 694.0 / 100, places=4)
        self.assertEqual((index.thumb_w, index.thumb_h), (160, 90))
        self.assertEqual(index.duration, 694.0)

    def test_keyframes_decimated_to_tile_budget(self):
        generator = self._generator()
        keyframes = [index * 0.5 for index in range(1000)]
        commands = []
        with fixed_uuid_patch(), \
                patch.object(generator, '_run',
                             side_effect=make_fake_run(commands)), \
                temp_data_root():
            index = generator.generate(
                str(self.video), duration=694.0,
                keyframe_provider=lambda _video: keyframes)

        cmd = commands[0]
        self.assertEqual(cmd[cmd.index('-skip_frame') + 1], 'nokey')
        self.assertIn("select='not(mod(n,4))'", filters_of(cmd))
        # 1000/300 → step=4 → 250 格；times 与 select 表达式严格对应
        self.assertEqual(index.times, tuple(keyframes[::4]))
        self.assertEqual(index.tile_count, 250)
        self.assertLessEqual(index.tile_count, MAX_TILES)
        self.assertAlmostEqual(index.interval, 694.0 / 250, places=4)

    def test_probe_failure_falls_back_to_fps(self):
        generator = self._generator()
        commands = []

        def broken_provider(_video):
            raise OSError('ffprobe not available')

        with fixed_uuid_patch(), \
                patch.object(generator, '_run',
                             side_effect=make_fake_run(commands)), \
                temp_data_root():
            index = generator.generate(str(self.video), duration=694.0,
                                       keyframe_provider=broken_provider)

        self.assertIsNotNone(index)
        cmd = commands[0]
        self.assertNotIn('-skip_frame', cmd)
        filters = filters_of(cmd)
        self.assertIn('fps=1/5', filters)
        self.assertIn('tile=5x5', filters)
        self.assertEqual(index.times, ())
        self.assertEqual(index.tile_count, 50)      # 2 张图 × 25 格
        self.assertEqual(index.interval, 5.0)

    def test_too_few_keyframes_fall_back_to_fps(self):
        for keyframes in ([], [index * 5.0 for index in range(MIN_KEYFRAMES - 1)]):
            generator = self._generator()
            commands = []
            with self.subTest(count=len(keyframes)), fixed_uuid_patch(), \
                    patch.object(generator, '_run',
                                 side_effect=make_fake_run(commands)), \
                    temp_data_root():
                index = generator.generate(
                    str(self.video), duration=400.0,
                    keyframe_provider=lambda _video, frames=keyframes: frames)
                self.assertNotIn('-skip_frame', commands[0])
                self.assertIn('fps=1/2', filters_of(commands[0]))
                self.assertEqual(index.times, ())
                self.assertEqual(index.tile_count, 50)

    def test_invalid_provider_result_falls_back(self):
        generator = self._generator()
        commands = []
        with fixed_uuid_patch(), \
                patch.object(generator, '_run',
                             side_effect=make_fake_run(commands)), \
                temp_data_root():
            index = generator.generate(
                str(self.video), duration=60.0,
                keyframe_provider=lambda _video: 42)
        self.assertNotIn('-skip_frame', commands[0])
        self.assertEqual(index.times, ())

    def test_without_ffprobe_falls_back(self):
        generator = SpriteGenerator(ffmpeg_path='/fake/ffmpeg')   # 无 ffprobe
        commands = []
        with fixed_uuid_patch(), \
                patch.object(generator, '_run',
                             side_effect=make_fake_run(commands)), \
                temp_data_root():
            index = generator.generate(str(self.video), duration=400.0)
        self.assertNotIn('-skip_frame', commands[0])
        self.assertEqual(index.times, ())
        self.assertEqual(index.interval, 2.0)

    def test_fast_path_failure_retries_fps(self):
        """旧版 FFmpeg 不认 -fps_mode：快路径失败后清半成品并回退，缩略图不缺失"""
        generator = self._generator()
        keyframes = [index * 10.0 for index in range(10)]
        calls = []

        def fake_run(cmd, timeout):
            calls.append(list(cmd))
            out_dir = Path(cmd[-1]).parent
            if len(calls) == 1:
                # 快路径失败前可能已经写出半成品，回退时必须清掉
                (out_dir / 'sprite_001.jpg').write_bytes(jpeg_bytes(800, 450))
                return 1, "Unknown option 'fps_mode'"
            for index in range(1, 3):
                (out_dir / f'sprite_{index:03d}.jpg').write_bytes(
                    jpeg_bytes(800, 450))
            return 0, ''

        with fixed_uuid_patch(), \
                patch.object(generator, '_run', side_effect=fake_run), \
                temp_data_root():
            index = generator.generate(
                str(self.video), duration=694.0,
                keyframe_provider=lambda _video: keyframes)

        self.assertIsNotNone(index)
        self.assertEqual(len(calls), 2)
        self.assertIn('-skip_frame', calls[0])
        self.assertIn('-fps_mode', calls[0])
        self.assertNotIn('-skip_frame', calls[1])
        self.assertNotIn('-fps_mode', calls[1])
        self.assertIn('fps=1/5', filters_of(calls[1]))
        # 回退后索引退化为均匀采样，陈旧半成品不能混进 files
        self.assertEqual(index.times, ())
        self.assertEqual(len(index.files), 2)
        self.assertEqual(index.tile_count, 50)

    def test_real_probe_path_reuses_ffprobe_json(self):
        """默认 provider 走 ffprobe：-skip_frame nokey + parse_keyframe_times"""
        generator = self._generator()
        keyframes = [index * 10.0 for index in range(10)]
        payload = json.dumps(
            {'frames': [{'pts_time': f'{value:.6f}'} for value in keyframes]})
        probe_commands, commands = [], []

        def fake_capture(cmd, timeout):
            probe_commands.append(list(cmd))
            return 0, payload, ''

        with fixed_uuid_patch(), \
                patch.object(generator, '_run_capture',
                             side_effect=fake_capture), \
                patch.object(generator, '_run',
                             side_effect=make_fake_run(commands)), \
                temp_data_root():
            index = generator.generate(str(self.video), duration=694.0)

        self.assertEqual(len(probe_commands), 1)
        probe = probe_commands[0]
        self.assertEqual(probe[0], '/fake/ffprobe')
        self.assertEqual(probe[probe.index('-skip_frame') + 1], 'nokey')
        self.assertEqual(probe[-1], str(self.video))
        self.assertEqual(index.times, tuple(keyframes))
        self.assertEqual(index.tile_count, 10)
        # 生成命令也走只解码关键帧
        self.assertEqual(commands[0][commands[0].index('-skip_frame') + 1],
                         'nokey')

    def test_cancel_during_probe_does_not_generate(self):
        generator = self._generator()
        commands = []

        def cancelling_provider(_video):
            generator.cancel()
            return [index * 10.0 for index in range(20)]

        with fixed_uuid_patch(), \
                patch.object(generator, '_run',
                             side_effect=make_fake_run(commands)), \
                temp_data_root() as root:
            self.assertIsNone(generator.generate(
                str(self.video), duration=200.0,
                keyframe_provider=cancelling_provider))
            # 取消后不得再创建输出目录 / 启动 ffmpeg
            self.assertFalse((root / 'tmp' / 'sprites' / 'fixed').exists())
        self.assertEqual(commands, [])


class TestCleanupSprites(unittest.TestCase):

    def test_removes_directory_inside_tmp(self):
        with temp_data_root() as root:
            target = root / 'tmp' / 'sprites' / 'x'
            target.mkdir(parents=True)
            (target / 'a.jpg').write_bytes(b'x')
            cleanup_sprites(target)
            self.assertFalse(target.exists())

    def test_refuses_outside_tmp(self):
        with temp_data_root():
            with tempfile.TemporaryDirectory(prefix='mediaconverter-keep-') as tmp:
                target = Path(tmp) / 'keep'
                target.mkdir()
                cleanup_sprites(target)
                self.assertTrue(target.exists())


if __name__ == '__main__':
    unittest.main()
