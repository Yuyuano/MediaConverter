import os
import sys
import tempfile
import unittest
import subprocess
from pathlib import Path
from queue import Empty
from unittest.mock import patch, MagicMock, PropertyMock

sys.path.insert(0, str(Path(__file__).parent))

from isolation import DataRootIsolation  # noqa: E402

from core.converter import MediaConverter  # noqa: E402
from core.options import ConvertOptions  # noqa: E402

# 这些用例会经真实 HistoryManager 落盘（_run_ffmpeg 成功即 add_record），
# 统一把运行时数据根目录钉到临时目录，避免改写项目里的 history/history.json。
_ISOLATION = DataRootIsolation()


def setUpModule():
    _ISOLATION.start()


def tearDownModule():
    _ISOLATION.stop()


class TestMediaConverterDelegation(unittest.TestCase):
    """converter → CommandBuilder / ProgressParser 的委托包装

    具体逻辑（滤镜链构建、GPU 编码器选择、进度解析）在 test_command_builder.py
    与 test_progress_parser.py 里逐条覆盖；这里只钉「包装确实转发了参数」，
    防止抽取子模块后某一层漏接线（曾经有过一次）。
    """

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._cmd_builder = MagicMock()
        self.conv._progress = MagicMock()

    def test_command_builder_wrappers_forward(self):
        opts = ConvertOptions(width=1280)

        self.conv._build_filter(opts)
        self.conv._cmd_builder.build_filter.assert_called_once_with(opts)

        self.conv._get_gpu_encoder('.mp4')
        self.conv._cmd_builder.get_gpu_encoder.assert_called_once_with('.mp4')

        self.conv._get_gpu_quality_args(23)
        self.conv._cmd_builder.get_gpu_quality_args.assert_called_once_with(23)

        self.conv._map_gpu_preset('medium')
        self.conv._cmd_builder.map_gpu_preset.assert_called_once_with('medium')

        self.conv._build_video_opts('.mp4', opts)
        self.conv._cmd_builder.build_video_opts.assert_called_once_with('.mp4', opts)

        self.conv._build_gif_opts(opts)
        self.conv._cmd_builder.build_gif_opts.assert_called_once_with(opts)

        self.conv._build_audio_opts('.mp3', opts)
        self.conv._cmd_builder.build_audio_opts.assert_called_once_with('.mp3', opts)

        self.conv._build_image_opts('.jpg', opts)
        self.conv._cmd_builder.build_image_opts.assert_called_once_with('.jpg', opts)

        self.conv._build_stream_copy_cmd(opts)
        self.conv._cmd_builder.build_stream_copy_cmd.assert_called_once_with(opts)

        self.conv._build_img_to_video_cmd('in.jpg', opts, ['ffmpeg'])
        self.conv._cmd_builder.build_img_to_video_cmd.assert_called_once_with(
            'in.jpg', opts, ['ffmpeg'])

    def test_progress_parser_wrappers_forward(self):
        self.conv._parse_time_to_seconds('00:00:30')
        self.conv._progress.parse_time_to_seconds.assert_called_once_with('00:00:30')

        self.conv._parse_ffmpeg_progress('frame=1', 60.0)
        self.conv._progress.parse_progress.assert_called_once_with('frame=1', 60.0)


class TestMediaConverterBuildVideoOpts(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    # ── _build_video_opts ──
    # 说明：与 test_command_builder.py 完全同构的断言（mp4 默认基线 / -crf 质量）
    # 只保留在 test_command_builder.py 一份；这里只留下 CommandBuilder 用例没覆盖
    # 的格式与选项组合，避免同一逻辑两条用例各测一遍。

    def test_video_opts_webm_audio_codec(self):
        opts = ConvertOptions()
        result = self.conv._build_video_opts('.webm', opts)
        self.assertIn('libvpx-vp9', result)
        self.assertIn('libopus', result)

    def test_video_opts_wmv_audio_codec(self):
        opts = ConvertOptions()
        result = self.conv._build_video_opts('.wmv', opts)
        self.assertIn('wmv2', result)
        self.assertIn('wmav2', result)

    def test_video_opts_avi_codec(self):
        opts = ConvertOptions()
        result = self.conv._build_video_opts('.avi', opts)
        self.assertIn('libxvid', result)

    def test_video_opts_with_bitrate(self):
        opts = ConvertOptions(bitrate='5M')
        result = self.conv._build_video_opts('.mp4', opts)
        self.assertIn('-b:v', result)
        self.assertIn('5M', result)

    def test_video_opts_with_preset(self):
        opts = ConvertOptions(preset='slow')
        result = self.conv._build_video_opts('.mp4', opts)
        self.assertIn('-preset', result)
        self.assertIn('slow', result)

    def test_video_opts_custom_codec(self):
        opts = ConvertOptions(codec='libx265')
        result = self.conv._build_video_opts('.mp4', opts)
        self.assertIn('-c:v', result)
        self.assertIn('libx265', result)

    def test_video_opts_gif_no_dual_vf(self):
        opts = ConvertOptions(width=320, fps=10, quality=8)
        result = self.conv._build_video_opts('.gif', opts)
        vf_count = sum(1 for a in result if a == '-vf')
        self.assertEqual(vf_count, 1)
        vf_idx = result.index('-vf')
        vf_value = result[vf_idx + 1]
        self.assertIn('scale=320:-1', vf_value)
        self.assertIn('fps=10', vf_value)
        self.assertIn('palettegen', vf_value)
        self.assertIn('paletteuse', vf_value)

    def test_video_opts_with_extra_args(self):
        opts = ConvertOptions(extra_args=['-pix_fmt', 'yuv420p'])
        result = self.conv._build_video_opts('.mp4', opts)
        self.assertIn('-pix_fmt', result)
        self.assertIn('yuv420p', result)

    # ── _build_image_opts ──
    # jpg / png / webp 的基线断言已在 test_command_builder.py，这里只留缩放组合。

    def test_image_opts_with_resize(self):
        opts = ConvertOptions(width=800, height=600)
        result = self.conv._build_image_opts('.jpg', opts)
        self.assertTrue(any('scale=800:600' in a for a in result))

    # ── _build_audio_opts ──

    def test_audio_opts_flac(self):
        result = self.conv._build_audio_opts('.flac', ConvertOptions())
        self.assertIn('flac', result)


class TestMediaConverterConvert(unittest.TestCase):
    """convert() 的模态分支

    输入用临时目录里**真实存在**的文件，而不是 ``@patch('os.path.exists',
    return_value=True)``：后者会把整个进程的文件系统判断都改成 True，既掩盖
    「文件不存在」分支，又让用例依赖别的模块不碰 os.path。
    """

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-tests-')
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def _src(self, name: str) -> str:
        """造一个真实存在的输入文件（convert() 会先检查 os.path.exists）"""
        path = self.workdir / name
        path.write_bytes(b'fake-media')
        return str(path)

    def _dst(self, name: str) -> str:
        return str(self.workdir / name)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_video_to_video(self, mock_run):
        opts = ConvertOptions(quality=23, preset='medium')
        result = self.conv.convert(self._src('input.mp4'), self._dst('output.avi'), opts)
        self.assertTrue(result)
        self.assertIn('-c:v', mock_run.call_args[0][0])

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_image_to_image(self, mock_run):
        opts = ConvertOptions(quality=5)
        result = self.conv.convert(self._src('input.jpg'), self._dst('output.png'), opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_video_to_image(self, mock_run):
        opts = ConvertOptions()
        result = self.conv.convert(self._src('input.mp4'), self._dst('output.jpg'), opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_video_to_audio(self, mock_run):
        opts = ConvertOptions()
        result = self.conv.convert(self._src('input.mp4'), self._dst('output.mp3'), opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_audio_to_audio(self, mock_run):
        opts = ConvertOptions(audio_bitrate='320k')
        result = self.conv.convert(self._src('input.wav'), self._dst('output.mp3'), opts)
        self.assertTrue(result)

    def test_convert_file_not_found(self):
        result = self.conv.convert(self._dst('missing.mp4'), self._dst('out.mp4'))
        self.assertFalse(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_image_to_video(self, mock_run):
        opts = ConvertOptions(trim_duration='10')
        result = self.conv.convert(self._src('input.jpg'), self._dst('output.mp4'), opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_with_trim(self, mock_run):
        opts = ConvertOptions(start_time='00:01:00', trim_duration='00:00:30')
        result = self.conv.convert(self._src('input.mp4'), self._dst('output.mp4'), opts)
        self.assertTrue(result)
        cmd = mock_run.call_args[0][0]
        self.assertIn('-ss', cmd)
        self.assertIn('-t', cmd)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_with_gpu(self, mock_run):
        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        self.conv._ffmpeg_mgr._hwaccel = 'cuda'
        opts = ConvertOptions(use_gpu=True)
        result = self.conv.convert(self._src('input.mp4'), self._dst('output.mp4'), opts)
        self.assertTrue(result)
        self.assertIn('-hwaccel', mock_run.call_args[0][0])


class TestMediaConverterGetDefaultOpts(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()

    def test_default_mp4(self):
        opts = self.conv.get_default_opts('mp4', 'video')
        self.assertEqual(opts.quality, 23)
        self.assertEqual(opts.preset, 'medium')

    def test_default_gif(self):
        opts = self.conv.get_default_opts('gif', 'video')
        self.assertEqual(opts.width, 480)
        self.assertEqual(opts.fps, 15)
        self.assertEqual(opts.quality, 10)

    def test_default_jpg(self):
        opts = self.conv.get_default_opts('jpg', 'image')
        self.assertEqual(opts.quality, 85)

    def test_default_unknown(self):
        opts = self.conv.get_default_opts('xyz', 'video')
        self.assertIsNone(opts.quality)


class TestMediaConverterRunFfmpeg(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-tests-')
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    @staticmethod
    def _write_temp_output(mock_popen, data=b'x' * 1024):
        """在 wait() 期间按真实 FFmpeg 的写法生成临时输出，返回 rc=0。"""
        def _produce(timeout=None):
            Path(mock_popen.call_args[0][0][-1]).write_bytes(data)
            return 0
        return _produce

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_success(self, mock_dur, mock_popen):
        output = str(self.workdir / 'out.mp4')
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['frame=100 time=00:00:30.00 speed=2.0x\n'])
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_proc.wait.side_effect = self._write_temp_output(mock_popen)
        mock_popen.return_value = mock_proc
        self.conv.history = MagicMock()

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', output]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', output, '.mp4', ConvertOptions())
        self.assertTrue(result)
        self.assertTrue(Path(output).is_file())
        self.conv.history.add_record.assert_called_once()

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=0.0)
    def test_run_ffmpeg_failure(self, mock_dur, mock_popen):
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 1
        mock_proc.poll.return_value = 1
        mock_popen.return_value = mock_proc

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
        self.assertFalse(result)

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_rc_zero_without_output_is_failure(self, mock_dur, mock_popen):
        """F-001：rc==0 却没写出任何临时输出时必须判失败，不能记成功/写历史。"""
        output = str(self.workdir / 'out.mp4')
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_proc.wait.return_value = 0
        mock_popen.return_value = mock_proc
        self.conv.history = MagicMock()
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', output]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', output, '.mp4', ConvertOptions())

        self.assertFalse(result)
        self.assertFalse(Path(output).exists())
        self.conv.history.add_record.assert_not_called()
        self.assertTrue(any(lvl == 'error' and '转换失败' in msg for lvl, msg in logs))
        self.assertFalse(list(self.workdir.glob('.*mc-tmp*')))

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_rc_zero_without_segment_output_is_failure(self, mock_dur, mock_popen):
        """F-001：分段命令 rc==0 但未生成任何分段文件时同样必须判失败。"""
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_proc.wait.return_value = 0
        mock_popen.return_value = mock_proc
        self.conv.history = MagicMock()
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))

        pattern = str(self.workdir / 'out_part_%03d.mp4')
        output = str(self.workdir / 'out_part_000.mp4')
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', '-f', 'segment', pattern]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', output, '.mp4', ConvertOptions())

        self.assertFalse(result)
        self.assertFalse(Path(output).exists())
        self.conv.history.add_record.assert_not_called()
        self.assertTrue(any(lvl == 'error' and '转换失败' in msg for lvl, msg in logs))
        self.assertFalse(list(self.workdir.glob('.*mc-tmp*')))

    @patch('subprocess.Popen', side_effect=OSError("file not found"))
    def test_run_ffmpeg_exception(self, mock_popen):
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
        self.assertFalse(result)

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_eta_emitted(self, mock_dur, mock_popen):
        output = str(self.workdir / 'out.mp4')
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['frame=100 time=00:00:30.00 speed=2.0x\n'])
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_proc.wait.side_effect = self._write_temp_output(mock_popen)
        mock_popen.return_value = mock_proc

        eta_signals = []
        self.conv.set_callbacks(on_eta=lambda eta: eta_signals.append(eta))
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', output]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', output, '.mp4', ConvertOptions())
        self.assertTrue(result)
        self.assertTrue(any('ETA' in e for e in eta_signals))

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_process_cleaned_up(self, mock_dur, mock_popen):
        output = str(self.workdir / 'out.mp4')
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_proc.wait.side_effect = self._write_temp_output(mock_popen)
        mock_popen.return_value = mock_proc

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', output]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', output, '.mp4', ConvertOptions())
        self.assertTrue(result)
        self.assertEqual(len(self.conv._active_processes), 0)

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    @patch('queue.Queue.get', side_effect=Empty())
    def test_run_ffmpeg_timeout_kills_hung_process(self, mock_qget, mock_dur, mock_popen):
        """ffmpeg 挂起且输出管道不关闭时，超时也必须触发（读循环不能无限阻塞）。

        模拟方式：Queue.get 永远抛 Empty（等价于管道永远不出行、进程不退出），
        stdout 用空迭代器让读取线程立即结束，避免测试自身死循环或悬挂线程。
        """
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.poll.return_value = None     # 进程仍在运行
        mock_proc.wait.return_value = None
        mock_proc.returncode = 1
        mock_popen.return_value = mock_proc

        mono_vals = iter([100.0, 100.0, 100.0, 2000.0])
        with patch('core.converter.time.monotonic', side_effect=lambda: next(mono_vals)):
            cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
            result = self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
        self.assertFalse(result)
        mock_proc.kill.assert_called_once()

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=0.0)
    def test_run_ffmpeg_cancel_before_popen(self, mock_dur, mock_popen):
        self.conv.cleanup()
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
        self.assertFalse(result)
        self.assertFalse(self.conv._active_processes)

    @patch('subprocess.Popen')
    def test_convert_rejected_after_cancel_without_reset(self, mock_popen):
        self.conv.cleanup()
        result = self.conv.convert('in.mp4', 'out.mp4', ConvertOptions())
        self.assertFalse(result)
        self.assertFalse(self.conv._active_processes)

    def test_convert_allowed_after_reset_cancellation(self):
        self.conv.cleanup()
        self.conv.reset_cancellation()
        self.assertFalse(self.conv._cancel_event.is_set())

    def test_reset_callbacks_restores_defaults(self):
        calls = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: calls.append(msg))
        self.conv._on_log('info', 'hi')
        self.assertEqual(calls, ['hi'])
        self.conv.reset_callbacks()
        calls.clear()
        self.conv._on_log('info', 'bye')
        self.assertEqual(calls, [])


class TestMediaConverterCleanup(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()

    def test_cleanup_terminates_running_process(self):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        self.conv._active_processes.add(mock_proc)
        self.conv.cleanup()
        mock_proc.terminate.assert_called_once()

    def test_cleanup_clears_process_set(self):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        self.conv._active_processes.add(mock_proc)
        self.conv.cleanup()
        self.assertEqual(len(self.conv._active_processes), 0)

    def test_cleanup_handles_wait_timeout(self):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_proc.wait.side_effect = subprocess.TimeoutExpired(cmd='', timeout=3)
        self.conv._active_processes.add(mock_proc)
        self.conv.cleanup()
        mock_proc.kill.assert_called_once()
        mock_proc.wait.assert_not_called()


class TestMediaConverterDetectCrop(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_detect_crop_no_ffmpeg(self):
        self.conv._ffmpeg_mgr.ffmpeg_path = None
        result = self.conv.detect_crop('input.mp4')
        self.assertIsNone(result)

    @patch('subprocess.Popen')
    def test_detect_crop_success(self, mock_popen):
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate.return_value = (
            '', 'some lines\n[cropdetect @ 0x55] crop=1280:720:0:30\nmore lines')
        mock_popen.return_value = proc
        result = self.conv.detect_crop('input.mp4')
        self.assertEqual(result, {'w': 1280, 'h': 720, 'x': 0, 'y': 30})

    @patch('subprocess.Popen', side_effect=OSError("fail"))
    def test_detect_crop_exception(self, mock_popen):
        result = self.conv.detect_crop('input.mp4')
        self.assertIsNone(result)


class TestMediaConverterExtractThumbnail(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_thumbnail_no_ffmpeg(self):
        self.conv._ffmpeg_mgr.ffmpeg_path = None
        result = self.conv.extract_thumbnail('in.mp4', 'out.jpg')
        self.assertFalse(result)

    @patch('subprocess.Popen')
    def test_thumbnail_success(self, mock_popen):
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate.return_value = ('', '')
        mock_popen.return_value = proc
        result = self.conv.extract_thumbnail('in.mp4', 'out.jpg', time_sec=5.0)
        self.assertTrue(result)
        cmd = mock_popen.call_args[0][0]
        self.assertIn('-ss', cmd)
        self.assertIn('5.0', cmd)

    @patch('subprocess.Popen')
    def test_thumbnail_failure(self, mock_popen):
        proc = MagicMock()
        proc.returncode = 1
        proc.communicate.return_value = ('', '')
        mock_popen.return_value = proc
        result = self.conv.extract_thumbnail('in.mp4', 'out.jpg')
        self.assertFalse(result)


class TestMediaConverterConvertErrorPaths(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-tests-')
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def _src(self, name: str) -> str:
        path = self.workdir / name
        path.write_bytes(b'fake-media')
        return str(path)

    def test_convert_no_ffmpeg(self):
        conv = MediaConverter()
        result = conv.convert(self._src('in.mp4'), 'out.mp4', ConvertOptions())
        self.assertFalse(result)

    def test_convert_invalid_output_dir(self):
        opts = ConvertOptions(output_dir='..\\..\\Windows')
        result = self.conv.convert(self._src('in.mp4'), 'out.mp4', opts)
        self.assertFalse(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    def test_convert_stream_copy(self, mock_run):
        opts = ConvertOptions(stream_copy=True)
        result = self.conv.convert(self._src('in.mp4'), 'out.mp4', opts)
        self.assertTrue(result)
        cmd = mock_run.call_args[0][0]
        self.assertIn('-c:v', cmd)
        self.assertIn('copy', cmd)


class TestBuildCommand(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-tests-')
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def _src(self, name: str) -> str:
        path = self.workdir / name
        path.write_bytes(b'fake-media')
        return str(path)

    def test_build_command_success(self):
        opts = ConvertOptions(quality=23)
        cmd = self.conv.build_command(self._src('in.mp4'), 'out.mp4', opts)
        self.assertIsNotNone(cmd)
        self.assertEqual(cmd[-1], os.path.abspath('out.mp4'))

    def test_build_command_no_ffmpeg(self):
        conv = MediaConverter()
        cmd = conv.build_command('in.mp4', 'out.mp4', ConvertOptions())
        self.assertIsNone(cmd)

    def test_build_command_input_missing(self):
        cmd = self.conv.build_command('/nonexistent.mp4', 'out.mp4', ConvertOptions())
        self.assertIsNone(cmd)

    def test_build_command_invalid_output_dir(self):
        # 用 os.path.join 构造穿越路径：POSIX 上反斜杠是合法文件名字符，
        # 硬编码 '..\\..\\Windows' 不会被判成路径穿越
        opts = ConvertOptions(output_dir=os.path.join('..', '..', 'Windows'))
        cmd = self.conv.build_command(self._src('in.mp4'), 'out.mp4', opts)
        self.assertIsNone(cmd)

    def test_build_command_vaapi_injects_device(self):
        """Linux VAAPI：必须在 -i 之前注入 -vaapi_device，否则 FFmpeg 报无法打开设备"""
        self.conv._ffmpeg_mgr._hwaccel = 'vaapi'
        with patch('core.converter.vaapi_devices', return_value=['/dev/dri/renderD128']):
            cmd = self.conv.build_command(self._src('in.mp4'), 'out.mp4',
                                          ConvertOptions(use_gpu=True))
        self.assertIn('-vaapi_device', cmd)
        self.assertEqual(cmd[cmd.index('-vaapi_device') + 1], '/dev/dri/renderD128')
        self.assertLess(cmd.index('-vaapi_device'), cmd.index('-i'))

    def test_build_command_vaapi_without_render_node(self):
        """没有渲染节点时不注入设备参数（让 FFmpeg 报错并走 CPU 回退）"""
        self.conv._ffmpeg_mgr._hwaccel = 'vaapi'
        with patch('core.converter.vaapi_devices', return_value=[]):
            cmd = self.conv.build_command(self._src('in.mp4'), 'out.mp4',
                                          ConvertOptions(use_gpu=True))
        self.assertNotIn('-vaapi_device', cmd)

    def test_build_command_cuda_has_no_vaapi_device(self):
        """Windows / NVIDIA 路径不允许出现 VAAPI 专有参数"""
        self.conv._ffmpeg_mgr._hwaccel = 'cuda'
        cmd = self.conv.build_command(self._src('in.mp4'), 'out.mp4',
                                      ConvertOptions(use_gpu=True))
        self.assertNotIn('-vaapi_device', cmd)
        self.assertIn('-hwaccel', cmd)

    def test_build_command_copies_compatible_audio_from_cache(self):
        with patch.object(self.conv, 'get_cached_info',
                          return_value={'audio_codec': 'aac'}):
            cmd = self.conv.build_command(self._src('in.mp4'), 'out.mp4',
                                          ConvertOptions(quality=23))
        self.assertEqual(cmd[cmd.index('-c:a') + 1], 'copy')
        self.assertNotIn('-b:a', cmd)

    def test_build_command_reencodes_unknown_audio(self):
        cmd = self.conv.build_command(self._src('in.mp4'), 'out.mp4',
                                      ConvertOptions(quality=23))
        self.assertEqual(cmd[cmd.index('-c:a') + 1], 'aac')
        self.assertIn('-b:a', cmd)

    def test_video_to_image_uses_single_frame_flags(self):
        cmd = self.conv.build_command(self._src('in.mp4'), 'out.jpg',
                                      ConvertOptions())
        self.assertIn('-frames:v', cmd)
        self.assertNotIn('-vframes', cmd)
        self.assertIn('-an', cmd)
        self.assertIn('-update', cmd)

    def test_qsv_with_filters_downloads_frames_to_nv12(self):
        """FFmpeg 9+ 的 -hwaccel qsv 默认输出 qsv 帧，CPU 滤镜会直接失败。"""
        self.conv._ffmpeg_mgr.gpu_type = 'intel'
        self.conv._ffmpeg_mgr._hwaccel = 'qsv'
        cmd = self.conv.build_command(
            self._src('in.mp4'), 'out.mp4',
            ConvertOptions(use_gpu=True, width=160, height=120, quality=23))
        self.assertIn('-hwaccel_output_format', cmd)
        self.assertEqual(
            cmd[cmd.index('-hwaccel_output_format') + 1], 'nv12')

    def test_qsv_without_filters_keeps_zero_copy_qsv_output(self):
        self.conv._ffmpeg_mgr.gpu_type = 'intel'
        self.conv._ffmpeg_mgr._hwaccel = 'qsv'
        cmd = self.conv.build_command(
            self._src('in.mp4'), 'out.mp4',
            ConvertOptions(use_gpu=True, quality=23))
        self.assertEqual(
            cmd[cmd.index('-hwaccel_output_format') + 1], 'qsv')

    def test_qsv_with_software_encoder_downloads_frames(self):
        self.conv._ffmpeg_mgr.gpu_type = 'intel'
        self.conv._ffmpeg_mgr._hwaccel = 'qsv'
        cmd = self.conv.build_command(
            self._src('in.mp4'), 'out.mp4',
            ConvertOptions(use_gpu=True, codec='libx264', quality=23))
        self.assertEqual(
            cmd[cmd.index('-hwaccel_output_format') + 1], 'nv12')

    def test_non_qsv_hwaccels_do_not_add_output_format(self):
        for hwaccel in ('cuda', 'd3d11va', 'videotoolbox', 'vaapi'):
            with self.subTest(hwaccel=hwaccel):
                self.conv._ffmpeg_mgr._hwaccel = hwaccel
                with patch('core.converter.vaapi_devices', return_value=[]):
                    cmd = self.conv.build_command(
                        self._src('in.mp4'), 'out.mp4',
                        ConvertOptions(use_gpu=True, width=160, quality=23))
                self.assertNotIn('-hwaccel_output_format', cmd)


class TestRunFfmpegCompletionDetection(unittest.TestCase):
    """回归：FFmpeg 已成功完成却报"转换失败，返回码: None"。

    根因：stdout 读取线程在管道 EOF 时先结束，主循环 break 后没有调用
    wait()，`process.returncode` 仍是 None，于是被当成失败。
    """

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'
        self.conv.history = MagicMock()
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = str(Path(self._tmp.name) / 'out.mp4')

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_wait_called_and_returncode_none_still_succeeds(self, mock_dur, mock_popen):
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['frame=1 time=00:00:01.00\n'])
        mock_proc.returncode = None      # 读取结束时尚未回收 → 旧实现判失败
        mock_proc.poll.return_value = None

        def _produce(timeout=None):
            Path(mock_popen.call_args[0][0][-1]).write_bytes(b'x' * 4096)
            return 0  # wait() 才能拿到真实返回码

        mock_proc.wait.side_effect = _produce
        mock_popen.return_value = mock_proc

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', self.out]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', self.out, '.mp4', ConvertOptions())

        self.assertTrue(result)
        self.assertTrue(mock_proc.wait.called, "必须在读取结束后显式 wait() 回收返回码")
        self.assertTrue(Path(self.out).is_file())
        self.conv.history.add_record.assert_called_once()

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_unknown_returncode_with_output_file_is_failure(self, mock_dur, mock_popen):
        """P2 #9：返回码真的取不到（None）一律按失败处理，不能凭输出文件判成功"""
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.returncode = None
        mock_proc.poll.return_value = None
        mock_proc.wait.return_value = None

        def _produce(timeout=None):
            Path(self.out).write_bytes(b'y' * 2048)
            return None

        mock_proc.wait.side_effect = _produce
        mock_popen.return_value = mock_proc

        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', self.out]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', self.out, '.mp4', ConvertOptions())

        self.assertFalse(result)
        self.assertTrue(any('返回码: 未知' in msg for _, msg in logs))
        self.assertTrue(any('转换失败' in msg for _, msg in logs))
        self.conv.history.add_record.assert_not_called()

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_nonzero_returncode_without_output_is_failure(self, mock_dur, mock_popen):
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['Error: no such file or directory\n'])
        mock_proc.returncode = 1
        mock_proc.poll.return_value = 1
        mock_proc.wait.return_value = 1
        mock_popen.return_value = mock_proc

        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', self.out]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', self.out, '.mp4', ConvertOptions())

        self.assertFalse(result)
        self.assertTrue(any(lvl == 'error' and '转换失败' in msg for lvl, msg in logs))
        self.assertTrue(any('返回码: 1' in msg for _, msg in logs))
        self.conv.history.add_record.assert_not_called()

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_failure_logs_command_and_error_tail(self, mock_dur, mock_popen):
        """"报错日志不明确"回归：失败必须把命令、返回码、FFmpeg 输出写进日志文件"""
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['No space left on device\n', 'Error writing trailer\n'])
        mock_proc.returncode = 1
        mock_proc.poll.return_value = 1
        mock_proc.wait.return_value = 1
        mock_popen.return_value = mock_proc

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', self.out]
        with self.assertLogs('MediaConverter', level='ERROR') as captured:
            result = self.conv._run_ffmpeg(cmd, 'in.mp4', self.out, '.mp4', ConvertOptions())

        self.assertFalse(result)
        text = '\n'.join(captured.output)
        self.assertIn('返回码: 1', text)
        self.assertIn('命令:', text)
        self.assertIn('-i in.mp4', text)
        self.assertIn('磁盘空间不足', text)
        self.assertIn('No space left on device', text)

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_cancel_during_run_is_not_reported_as_success(self, mock_dur, mock_popen):
        """取消后即使输出文件有内容，也不能判成功（避免"取消了却提示完成"）"""
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.returncode = -9
        mock_proc.poll.return_value = -9
        mock_proc.wait.return_value = -9
        Path(self.out).write_bytes(b'partial')

        def _cancel(*_args, **_kwargs):
            self.conv._cancel_event.set()
            return -9

        mock_proc.wait.side_effect = _cancel
        mock_popen.return_value = mock_proc

        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', self.out]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', self.out, '.mp4', ConvertOptions())

        self.assertFalse(result)
        self.assertTrue(any('取消' in msg for _, msg in logs))
        self.conv.history.add_record.assert_not_called()

    def test_explain_failure_known_patterns(self):
        explain = MediaConverter._explain_failure
        self.assertIn('磁盘空间不足', explain(['No space left on device'], 1))
        self.assertIn('占用', explain(['Permission denied'], 1))
        self.assertIn('损坏', explain(['Invalid data found when processing input'], 1))
        self.assertIn('驱动版本过旧',
                      explain(['Driver does not support the required nvenc API version'], 1))
        self.assertIn('编码器初始化失败', explain(['Error while opening encoder'], 1))
        self.assertIn('未返回状态', explain([], None))
        self.assertIn('未能完成转换', explain(['random noise'], 1))

    def test_output_produced_requires_new_content(self):
        Path(self.out).write_bytes(b'old')
        before = MediaConverter._output_snapshot(self.out)
        self.assertFalse(MediaConverter._output_produced(self.out, before))
        Path(self.out).write_bytes(b'new content that is longer' * 100)
        self.assertTrue(MediaConverter._output_produced(self.out, before))
        missing = str(Path(self._tmp.name) / 'nope.mp4')
        self.assertIsNone(MediaConverter._output_snapshot(missing))
        self.assertFalse(MediaConverter._output_produced(missing, None))

    def test_output_produced_rejects_empty_output_marker(self):
        """rc==0 但 stderr 报「Output file is empty」必须判为未产出。

        真实 FFmpeg 在 ``-ss`` 超过时长时会以返回码 0 退出并写一个 262 字节的
        MP4 空壳；旧实现只判 ``size > 0``，会把它 os.replace 覆盖用户成品。
        """
        Path(self.out).write_bytes(b'\x00' * 262)
        lines = ['frame=    0 fps=0.0 q=0.0 Lsize=       0KiB',
                 '[out#0/mp4 @ 0x1] Output file is empty, nothing was encoded']
        self.assertEqual(MediaConverter._output_state(self.out, lines), 'empty')

    def test_output_state_distinguishes_missing_and_empty(self):
        missing = str(Path(self._tmp.name) / 'absent.mp4')
        self.assertEqual(MediaConverter._output_state(missing), 'missing')
        Path(self.out).write_bytes(b'\x00' * 4096)
        self.assertEqual(MediaConverter._output_state(self.out), 'ok')
        # 无空输出标记时，非空即 ok（极小合法输出如单帧图片不应被误判）
        Path(self.out).write_bytes(b'x')
        self.assertEqual(MediaConverter._output_state(self.out), 'ok')


class TestGpuStatusReporting(unittest.TestCase):
    """初始化/转换时必须把"识别到显卡但不可用"说清楚（旧版只 DEBUG 后静默回退）"""

    def setUp(self):
        self.conv = MediaConverter()

    def _status(self, **kwargs):
        from core.ffmpeg import GPUStatus
        return GPUStatus(**kwargs)

    def test_gpu_hint_usable(self):
        self.conv._ffmpeg_mgr._gpu_status = self._status(
            hardware_type='nvidia', hardware_name='NVIDIA GeForce RTX 3060',
            encoder='h264_nvenc', hwaccel='cuda', usable=True, reason='ok')
        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        self.assertIn('RTX 3060', self.conv.gpu_hint)
        self.assertIn('GPU 加速', self.conv.gpu_hint)

    def test_gpu_hint_hardware_but_unusable(self):
        self.conv._ffmpeg_mgr._gpu_status = self._status(
            hardware_type='nvidia', hardware_name='NVIDIA GeForce RTX 4060',
            driver_version='566.36', required_version='610.00',
            reason='driver_too_old', usable=False,
            message='检测到 NVIDIA GeForce RTX 4060，但显卡驱动版本过旧（需要 610.00 或更新版本），硬件编码不可用',
            advice='解决办法一：更新驱动')
        hint = self.conv.gpu_hint
        self.assertIn('RTX 4060', hint)
        self.assertIn('不可用', hint)
        self.assertIn('驱动版本过旧', hint)

    def test_gpu_hint_no_hardware(self):
        self.conv._ffmpeg_mgr._gpu_status = self._status(reason='no_hardware')
        self.assertIn('CPU', self.conv.gpu_hint)

    def test_init_logs_actionable_warning(self):
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        status = self._status(
            hardware_type='nvidia', hardware_name='NVIDIA GeForce RTX 4060',
            driver_version='566.36', required_version='610.00',
            reason='driver_too_old', usable=False,
            message='检测到 NVIDIA GeForce RTX 4060，但显卡驱动版本过旧（需要 610.00 或更新版本），硬件编码不可用',
            advice='解决办法一：到显卡厂商官网更新显卡驱动（推荐），更新后重启本程序。\n'
                   '解决办法二：改用 7.x 及更早版本的 FFmpeg')
        with patch.object(self.conv._ffmpeg_mgr, 'find_ffmpeg', return_value='/fake/ffmpeg'), \
                patch.object(self.conv._ffmpeg_mgr, 'get_version', return_value='9.1'), \
                patch.object(self.conv._ffmpeg_mgr, 'detect_gpu', return_value=(None, None)):
            self.conv._ffmpeg_mgr._gpu_status = status
            self.assertTrue(self.conv.init())

        warnings = [msg for lvl, msg in logs if lvl == 'warning']
        self.assertTrue(any('610.00' in msg for msg in warnings))
        self.assertTrue(any('更新显卡驱动' in msg for msg in warnings))
        self.assertIn('CPU', logs[-1][1])

    def test_convert_warns_once_when_gpu_requested_but_unusable(self):
        from core.ffmpeg import GPUStatus
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr._gpu_status = GPUStatus(
            hardware_type='nvidia', hardware_name='RTX 4060', reason='driver_too_old',
            usable=False, message='驱动过旧', advice='请更新驱动')
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        with tempfile.TemporaryDirectory(prefix='mediaconverter-tests-') as tmp:
            src = Path(tmp) / 'in.mp4'
            src.write_bytes(b'fake-media')
            with patch('core.converter.MediaConverter.build_command', return_value=['ffmpeg']), \
                    patch('core.converter.MediaConverter._run_ffmpeg', return_value=True):
                self.conv.convert(str(src), 'out.mp4', ConvertOptions(use_gpu=True))
                self.conv.convert(str(src), 'out.mp4', ConvertOptions(use_gpu=True))
        gpu_warnings = [msg for lvl, msg in logs if lvl == 'warning' and 'GPU 加速不可用' in msg]
        self.assertEqual(len(gpu_warnings), 1, "GPU 回退提示只应出现一次，避免刷屏")


class TestCpuFallbackAfterGpuFailure(unittest.TestCase):
    """GPU 转换失败（硬件解码不兼容等）时自动用 CPU 重试一次"""

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'
        self.conv._ffmpeg_mgr.gpu_type = 'intel'
        self.conv._ffmpeg_mgr._hwaccel = 'qsv'
        self.conv.history = MagicMock()
        self.gpu_cmd = ['ffmpeg', '-y', '-hwaccel', 'qsv', '-i', 'in.mp4',
                        '-c:v', 'h264_qsv', 'out.mp4']
        self.cpu_cmd = ['ffmpeg', '-y', '-i', 'in.mp4', '-c:v', 'libx264', 'out.mp4']
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-tests-')
        self.addCleanup(self._tmp.cleanup)
        self.src = str(Path(self._tmp.name) / 'in.mp4')
        Path(self.src).write_bytes(b'fake-media')

    def _fake_build(self, *_args, **_kwargs):
        opts = _args[2]
        return self.gpu_cmd if opts.use_gpu else self.cpu_cmd

    def test_gpu_failure_retries_with_cpu(self):
        calls = []

        def fake_run(cmd, input_file, output_file, output_ext, opts,
                     add_to_history=True, gen=None, failure_sink=None):
            calls.append((list(cmd), opts.use_gpu))
            if failure_sink is not None:
                failure_sink.update({'returncode': 1, 'lines': ['Decoding error: Invalid argument'],
                                     'explanation': '硬件解码失败', 'produced': False})
            return len(calls) > 1

        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        with patch.object(self.conv, 'build_command', side_effect=self._fake_build), \
                patch.object(self.conv, '_run_ffmpeg', side_effect=fake_run):
            result = self.conv.convert(self.src, 'out.mp4', ConvertOptions(use_gpu=True))

        self.assertTrue(result)
        self.assertEqual(len(calls), 2)
        self.assertIn('-hwaccel', calls[0][0])
        self.assertNotIn('-hwaccel', calls[1][0])
        self.assertIn('libx264', calls[1][0])
        self.assertTrue(any('自动改用 CPU' in msg for _, msg in logs))

    def test_no_retry_when_gpu_not_requested(self):
        calls = []

        def fake_run(cmd, *args, **kwargs):
            calls.append(list(cmd))
            return False

        with patch.object(self.conv, 'build_command', side_effect=self._fake_build), \
                patch.object(self.conv, '_run_ffmpeg', side_effect=fake_run):
            result = self.conv.convert(self.src, 'out.mp4', ConvertOptions(use_gpu=False))
        self.assertFalse(result)
        self.assertEqual(len(calls), 1)

    def test_no_retry_for_disk_or_permission_errors(self):
        calls = []

        def fake_run(cmd, input_file, output_file, output_ext, opts,
                     add_to_history=True, gen=None, failure_sink=None):
            calls.append(list(cmd))
            if failure_sink is not None:
                failure_sink.update({'returncode': 1,
                                     'lines': ['No space left on device'],
                                     'explanation': '磁盘空间不足', 'produced': False})
            return False

        with patch.object(self.conv, 'build_command', side_effect=self._fake_build), \
                patch.object(self.conv, '_run_ffmpeg', side_effect=fake_run):
            result = self.conv.convert(self.src, 'out.mp4', ConvertOptions(use_gpu=True))
        self.assertFalse(result)
        self.assertEqual(len(calls), 1, "磁盘/权限问题换 CPU 也不会成功，不该重试")

    def test_no_retry_after_cancel(self):
        calls = []

        def fake_run(cmd, *args, **kwargs):
            calls.append(list(cmd))
            self.conv._cancel_event.set()
            return False

        with patch.object(self.conv, 'build_command', side_effect=self._fake_build), \
                patch.object(self.conv, '_run_ffmpeg', side_effect=fake_run):
            result = self.conv.convert(self.src, 'out.mp4', ConvertOptions(use_gpu=True))
        self.assertFalse(result)
        self.assertEqual(len(calls), 1)

    def test_cpu_fallback_opts_drops_gpu_codec(self):
        opts = ConvertOptions(use_gpu=True, codec='h264_nvenc', quality=23)
        fallback = MediaConverter._cpu_fallback_opts(opts)
        self.assertFalse(fallback.use_gpu)
        self.assertIsNone(fallback.codec)
        self.assertEqual(fallback.quality, 23)
        keep = MediaConverter._cpu_fallback_opts(ConvertOptions(use_gpu=True, codec='libx265'))
        self.assertEqual(keep.codec, 'libx265')


class TestCallbackOwnership(unittest.TestCase):
    """取消超时后旧线程的 reset 不能清掉新 worker 的回调（代际防护）"""

    def test_reset_by_non_owner_keeps_callbacks(self):
        conv = MediaConverter()
        owner_a, owner_b = object(), object()
        conv.set_callbacks(on_progress=lambda msg: None, owner=owner_a)
        conv.reset_callbacks(owner=owner_b)
        self.assertIs(conv._callbacks_owner, owner_a)
        conv.reset_callbacks(owner=owner_a)
        self.assertIsNone(conv._callbacks_owner)

    def test_reset_without_owner_always_clears(self):
        conv = MediaConverter()
        conv.set_callbacks(on_log=lambda lvl, msg: None, owner=object())
        conv.reset_callbacks()
        self.assertIsNone(conv._callbacks_owner)


class TestProgressDurationBaseline(unittest.TestCase):
    """高级 / 多段导出按真实输出时长算进度，而非源全时长"""

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv.history = MagicMock()
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-tests-')
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    @staticmethod
    def _proc(mock_popen):
        proc = MagicMock()
        proc.stdout = iter(['frame=100 time=00:00:05.00 speed=1.0x\n'])
        proc.returncode = 0
        proc.poll.return_value = 0

        def _produce(timeout=None):
            Path(mock_popen.call_args[0][0][-1]).write_bytes(b'x' * 256)
            return 0

        proc.wait.side_effect = _produce
        return proc

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_progress_duration_overrides_source_duration(self, mock_dur, mock_popen):
        mock_popen.return_value = self._proc(mock_popen)
        output = str(self.workdir / 'out.mp4')
        pct = []
        self.conv.set_callbacks(on_progress_pct=lambda p: pct.append(p))
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', output]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', output, '.mp4',
                                       ConvertOptions(), progress_duration=10.0)
        self.assertTrue(result)
        self.assertTrue(pct)
        self.assertEqual(pct[0], 50)

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_without_progress_duration_uses_source(self, mock_dur, mock_popen):
        mock_popen.return_value = self._proc(mock_popen)
        output = str(self.workdir / 'out.mp4')
        pct = []
        self.conv.set_callbacks(on_progress_pct=lambda p: pct.append(p))
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', output]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', output, '.mp4', ConvertOptions())
        self.assertTrue(result)
        self.assertTrue(pct)
        self.assertLess(pct[0], 20)


class TestSubprocessTimeoutKills(unittest.TestCase):
    """超时分支必须 kill 收尸，不能留下孤儿 ffmpeg"""

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    @patch('subprocess.Popen')
    def test_extract_subtitles_timeout_kills(self, mock_popen):
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired('x', 1)
        mock_popen.return_value = proc
        self.assertFalse(self.conv.extract_subtitles('in.mp4', 0, 'out.srt'))
        proc.kill.assert_called_once()

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=10.0)
    def test_split_segments_timeout_kills(self, mock_dur, mock_popen):
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired('x', 1)
        mock_popen.return_value = proc
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, 'in.mp4')
            with open(source, 'wb') as fh:
                fh.write(b'x')
            self.assertEqual(self.conv.split_segments(source, tmp, 2), [])
        proc.kill.assert_called_once()


class TestProbeCancel(unittest.TestCase):
    """退出 / 切视频时探测子进程必须能被终止（雪碧图线程卡 communicate 崩溃）"""

    @patch('subprocess.Popen')
    def test_probe_cancel_active_kills_running(self, mock_popen):
        from core.probe import MediaProbe
        proc = MagicMock()
        proc.communicate.return_value = ('', '')
        proc.returncode = 0
        mock_popen.return_value = proc
        probe = MediaProbe(MagicMock())
        probe._run_capture(['ffprobe'], 5)
        # 运行中再发一个阻塞调用，cancel 应能 kill 它
        blocking = MagicMock()
        blocking.communicate.side_effect = subprocess.TimeoutExpired('x', 1)
        mock_popen.return_value = blocking
        import threading
        thread = threading.Thread(
            target=lambda: probe._run_capture(['ffprobe'], 5))
        thread.start()
        probe.cancel_active()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        blocking.kill.assert_called()

    def test_converter_cancel_probes_delegates(self):
        conv = MediaConverter()
        conv._probe = MagicMock()
        conv.cancel_probes()
        conv._probe.cancel_active.assert_called_once()


if __name__ == '__main__':
    unittest.main()
