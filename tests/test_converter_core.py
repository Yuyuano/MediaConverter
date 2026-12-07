import os
import unittest
import subprocess
import sys
from pathlib import Path
from queue import Empty
from unittest.mock import patch, MagicMock, PropertyMock

from core.converter import MediaConverter
from core.options import ConvertOptions


class TestMediaConverterHelpers(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'

    # ── _build_filter ──

    def test_build_filter_empty(self):
        opts = ConvertOptions()
        result = self.conv._build_filter(opts)
        self.assertEqual(result, [])

    def test_build_filter_width_only(self):
        opts = ConvertOptions(width=1920)
        result = self.conv._build_filter(opts)
        self.assertEqual(result, ['-vf', 'scale=1920:-1'])

    def test_build_filter_height_only(self):
        opts = ConvertOptions(height=1080)
        result = self.conv._build_filter(opts)
        self.assertEqual(result, ['-vf', 'scale=-1:1080'])

    def test_build_filter_both(self):
        opts = ConvertOptions(width=1920, height=1080)
        result = self.conv._build_filter(opts)
        self.assertEqual(result, ['-vf', 'scale=1920:1080'])

    def test_build_filter_fps_only(self):
        opts = ConvertOptions(fps=30)
        result = self.conv._build_filter(opts)
        self.assertEqual(result, ['-vf', 'fps=30'])

    def test_build_filter_combined(self):
        opts = ConvertOptions(width=1280, height=720, fps=60)
        result = self.conv._build_filter(opts)
        self.assertIn('scale=1280:720', result[1])
        self.assertIn('fps=60', result[1])

    # ── _get_gpu_encoder ──

    def test_get_gpu_encoder_nvidia_mp4(self):
        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        result = self.conv._get_gpu_encoder('.mp4')
        self.assertEqual(result, 'h264_nvenc')

    def test_get_gpu_encoder_amd(self):
        self.conv._ffmpeg_mgr.gpu_type = 'amd'
        result = self.conv._get_gpu_encoder('.mov')
        self.assertEqual(result, 'h264_amf')

    def test_get_gpu_encoder_intel(self):
        self.conv._ffmpeg_mgr.gpu_type = 'intel'
        result = self.conv._get_gpu_encoder('.mkv')
        self.assertEqual(result, 'h264_qsv')

    def test_get_gpu_encoder_unsupported_format(self):
        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        result = self.conv._get_gpu_encoder('.webm')
        self.assertIsNone(result)

    def test_get_gpu_encoder_none(self):
        result = self.conv._get_gpu_encoder('.mp4')
        self.assertIsNone(result)

    # ── _map_gpu_preset ──

    def test_map_gpu_preset_nvidia(self):
        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        self.assertEqual(self.conv._map_gpu_preset('ultrafast'), 'p1')
        self.assertEqual(self.conv._map_gpu_preset('medium'), 'p5')
        self.assertEqual(self.conv._map_gpu_preset('veryslow'), 'p7')
        self.assertEqual(self.conv._map_gpu_preset('unknown'), 'p4')

    def test_map_gpu_preset_non_nvidia(self):
        self.conv._ffmpeg_mgr.gpu_type = 'amd'
        self.assertEqual(self.conv._map_gpu_preset('medium'), 'balanced')
        self.conv._ffmpeg_mgr.gpu_type = 'intel'
        self.assertEqual(self.conv._map_gpu_preset('medium'), 'medium')

    # ── _get_gpu_quality_args ──

    def test_gpu_quality_nvidia(self):
        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        result = self.conv._get_gpu_quality_args(23)
        self.assertEqual(result, ['-cq', '23'])

    def test_gpu_quality_amd(self):
        self.conv._ffmpeg_mgr.gpu_type = 'amd'
        result = self.conv._get_gpu_quality_args(23)
        self.assertEqual(result, ['-qp_i', '23', '-qp_p', '23'])

    def test_gpu_quality_intel(self):
        self.conv._ffmpeg_mgr.gpu_type = 'intel'
        result = self.conv._get_gpu_quality_args(23)
        self.assertEqual(result, ['-global_quality', '23'])

    def test_gpu_quality_default(self):
        result = self.conv._get_gpu_quality_args(23)
        self.assertEqual(result, ['-crf', '23'])

    # ── parse_ffmpeg_progress ──

    def test_parse_progress(self):
        line = 'frame=100 fps=30 time=00:00:30.50 bitrate=1000k'
        pct = self.conv._parse_ffmpeg_progress(line, 60.0)
        self.assertAlmostEqual(pct, 50, delta=1)

    def test_parse_progress_no_duration(self):
        line = 'frame=100 fps=30 time=00:00:30.50 bitrate=1000k'
        pct = self.conv._parse_ffmpeg_progress(line, 0.0)
        self.assertIsNone(pct)

    def test_parse_progress_exceeds_100(self):
        line = 'frame=999 time=02:00:00.00'
        pct = self.conv._parse_ffmpeg_progress(line, 10.0)
        self.assertEqual(pct, 100)


class TestMediaConverterBuildVideoOpts(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    # ── _build_video_opts ──

    def test_video_opts_mp4_default(self):
        opts = ConvertOptions()
        result = self.conv._build_video_opts('.mp4', opts)
        self.assertIn('-c:v', result)
        self.assertIn('libx264', result)
        self.assertIn('-c:a', result)
        self.assertIn('aac', result)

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

    def test_video_opts_with_quality(self):
        opts = ConvertOptions(quality=20)
        result = self.conv._build_video_opts('.mp4', opts)
        self.assertIn('-crf', result)
        self.assertIn('20', result)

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

    def test_image_opts_jpg(self):
        opts = ConvertOptions(quality=5)
        result = self.conv._build_image_opts('.jpg', opts)
        self.assertIn('-q:v', result)
        self.assertNotIn('yuvj420p', result)

    def test_image_opts_png(self):
        opts = ConvertOptions(quality=5)
        result = self.conv._build_image_opts('.png', opts)
        self.assertIn('-compression_level', result)

    def test_image_opts_webp(self):
        opts = ConvertOptions(quality=85)
        result = self.conv._build_image_opts('.webp', opts)
        self.assertIn('-q:v', result)
        self.assertIn('85', result)

    def test_image_opts_with_resize(self):
        opts = ConvertOptions(width=800, height=600)
        result = self.conv._build_image_opts('.jpg', opts)
        self.assertTrue(any('scale=800:600' in a for a in result))

    # ── _build_audio_opts ──

    def test_audio_opts_mp3(self):
        result = self.conv._build_audio_opts('.mp3', ConvertOptions())
        self.assertIn('-c:a', result)
        self.assertIn('libmp3lame', result)

    def test_audio_opts_wav(self):
        result = self.conv._build_audio_opts('.wav', ConvertOptions())
        self.assertIn('pcm_s16le', result)

    def test_audio_opts_flac(self):
        result = self.conv._build_audio_opts('.flac', ConvertOptions())
        self.assertIn('flac', result)

    def test_audio_opts_custom_bitrate(self):
        opts = ConvertOptions(audio_bitrate='320k')
        result = self.conv._build_audio_opts('.mp3', opts)
        self.assertIn('320k', result)


class TestMediaConverterConvert(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    @patch('os.path.getsize', return_value=1024000)
    def test_convert_video_to_video(self, mock_size, mock_exists, mock_run):
        opts = ConvertOptions(quality=23, preset='medium')
        result = self.conv.convert('input.mp4', 'output.avi', opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_image_to_image(self, mock_exists, mock_run):
        opts = ConvertOptions(quality=5)
        result = self.conv.convert('input.jpg', 'output.png', opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_video_to_image(self, mock_exists, mock_run):
        opts = ConvertOptions()
        result = self.conv.convert('input.mp4', 'output.jpg', opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_video_to_audio(self, mock_exists, mock_run):
        opts = ConvertOptions()
        result = self.conv.convert('input.mp4', 'output.mp3', opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_audio_to_audio(self, mock_exists, mock_run):
        opts = ConvertOptions(audio_bitrate='320k')
        result = self.conv.convert('input.wav', 'output.mp3', opts)
        self.assertTrue(result)

    def test_convert_file_not_found(self):
        result = self.conv.convert('/nonexistent/file.mp4', '/tmp/out.mp4')
        self.assertFalse(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_image_to_video(self, mock_exists, mock_run):
        opts = ConvertOptions(trim_duration='10')
        result = self.conv.convert('input.jpg', 'output.mp4', opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_with_trim(self, mock_exists, mock_run):
        opts = ConvertOptions(start_time='00:01:00', trim_duration='00:00:30')
        result = self.conv.convert('input.mp4', 'output.mp4', opts)
        self.assertTrue(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_with_gpu(self, mock_exists, mock_run):
        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        self.conv._ffmpeg_mgr._hwaccel = 'cuda'
        opts = ConvertOptions(use_gpu=True)
        result = self.conv.convert('input.mp4', 'output.mp4', opts)
        self.assertTrue(result)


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

    @patch('subprocess.Popen')
    @patch('os.path.getsize', return_value=1024)
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_success(self, mock_dur, mock_size, mock_popen):
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['frame=100 time=00:00:30.00 speed=2.0x\n'])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_popen.return_value = mock_proc
        self.conv.history = MagicMock()

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
        self.assertTrue(result)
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

    @patch('subprocess.Popen', side_effect=OSError("file not found"))
    def test_run_ffmpeg_exception(self, mock_popen):
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
        self.assertFalse(result)

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_eta_emitted(self, mock_dur, mock_popen):
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['frame=100 time=00:00:30.00 speed=2.0x\n'])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_popen.return_value = mock_proc

        eta_signals = []
        self.conv.set_callbacks(on_eta=lambda eta: eta_signals.append(eta))
        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
        self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
        self.assertTrue(any('ETA' in e for e in eta_signals))

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_run_ffmpeg_process_cleaned_up(self, mock_dur, mock_popen):
        mock_proc = MagicMock()
        mock_proc.stdout = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0
        mock_popen.return_value = mock_proc

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']
        self.conv._run_ffmpeg(cmd, 'in.mp4', 'out.mp4', '.mp4', ConvertOptions())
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
    @patch('os.path.exists', return_value=True)
    def test_convert_rejected_after_cancel_without_reset(self, mock_exists, mock_popen):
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


class TestMediaConverterDetectCrop(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_detect_crop_no_ffmpeg(self):
        self.conv._ffmpeg_mgr.ffmpeg_path = None
        result = self.conv.detect_crop('input.mp4')
        self.assertIsNone(result)

    @patch('subprocess.run')
    def test_detect_crop_success(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stderr='some lines\n[cropdetect @ 0x55] crop=1280:720:0:30\nmore lines'
        )
        result = self.conv.detect_crop('input.mp4')
        self.assertEqual(result, {'w': 1280, 'h': 720, 'x': 0, 'y': 30})

    @patch('subprocess.run', side_effect=OSError("fail"))
    def test_detect_crop_exception(self, mock_run):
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

    @patch('subprocess.run')
    def test_thumbnail_success(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        result = self.conv.extract_thumbnail('in.mp4', 'out.jpg', time_sec=5.0)
        self.assertTrue(result)
        cmd = mock_run.call_args[0][0]
        self.assertIn('-ss', cmd)
        self.assertIn('5.0', cmd)

    @patch('subprocess.run')
    def test_thumbnail_failure(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1)
        result = self.conv.extract_thumbnail('in.mp4', 'out.jpg')
        self.assertFalse(result)


class TestMediaConverterConcatVideos(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'

    def test_concat_too_few_files(self):
        result = self.conv.concat_videos(['single.mp4'], 'out.mp4')
        self.assertFalse(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('core.converter.MediaConverter.get_file_summary')
    def test_concat_success(self, mock_summary, mock_run):
        mock_summary.return_value = {'duration': 10.0, 'valid': True}
        result = self.conv.concat_videos(['a.mp4', 'b.mp4'], 'out.mp4')
        self.assertTrue(result)
        mock_run.assert_called_once()

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('core.converter.MediaConverter.get_file_summary')
    def test_concat_computes_total_duration(self, mock_summary, mock_run):
        mock_summary.return_value = {'duration': 15.5, 'valid': True}
        self.conv.concat_videos(['a.mp4', 'b.mp4'], 'out.mp4')
        call_args = mock_run.call_args
        opts = call_args[0][4]
        self.assertEqual(opts.trim_duration, '31.0')


class TestMediaConverterConvertErrorPaths(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'

    def test_convert_no_ffmpeg(self):
        conv = MediaConverter()
        result = conv.convert('in.mp4', 'out.mp4', ConvertOptions())
        self.assertFalse(result)

    @patch('os.path.exists', return_value=True)
    def test_convert_invalid_output_dir(self, mock_exists):
        opts = ConvertOptions(output_dir='..\\..\\Windows')
        result = self.conv.convert('in.mp4', 'out.mp4', opts)
        self.assertFalse(result)

    @patch('core.converter.MediaConverter._run_ffmpeg', return_value=True)
    @patch('os.path.exists', return_value=True)
    def test_convert_stream_copy(self, mock_exists, mock_run):
        opts = ConvertOptions(stream_copy=True)
        result = self.conv.convert('in.mp4', 'out.mp4', opts)
        self.assertTrue(result)
        cmd = mock_run.call_args[0][0]
        self.assertIn('-c:v', cmd)
        self.assertIn('copy', cmd)


class TestBuildCommand(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'

    @patch('os.path.exists', return_value=True)
    def test_build_command_success(self, mock_exists):
        opts = ConvertOptions(quality=23)
        cmd = self.conv.build_command('in.mp4', 'out.mp4', opts)
        self.assertIsNotNone(cmd)
        self.assertIn('out.mp4', cmd)

    def test_build_command_no_ffmpeg(self):
        conv = MediaConverter()
        cmd = conv.build_command('in.mp4', 'out.mp4', ConvertOptions())
        self.assertIsNone(cmd)

    def test_build_command_input_missing(self):
        cmd = self.conv.build_command('/nonexistent.mp4', 'out.mp4', ConvertOptions())
        self.assertIsNone(cmd)

    @patch('os.path.exists', return_value=True)
    def test_build_command_invalid_output_dir(self, mock_exists):
        # 用 os.path.join 构造穿越路径：POSIX 上反斜杠是合法文件名字符，
        # 硬编码 '..\\..\\Windows' 不会被判成路径穿越
        opts = ConvertOptions(output_dir=os.path.join('..', '..', 'Windows'))
        cmd = self.conv.build_command('in.mp4', 'out.mp4', opts)
        self.assertIsNone(cmd)

    @patch('os.path.exists', return_value=True)
    def test_build_command_vaapi_injects_device(self, mock_exists):
        """Linux VAAPI：必须在 -i 之前注入 -vaapi_device，否则 FFmpeg 报无法打开设备"""
        self.conv._ffmpeg_mgr._hwaccel = 'vaapi'
        with patch('core.converter.vaapi_devices', return_value=['/dev/dri/renderD128']):
            cmd = self.conv.build_command('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))
        self.assertIn('-vaapi_device', cmd)
        self.assertEqual(cmd[cmd.index('-vaapi_device') + 1], '/dev/dri/renderD128')
        self.assertLess(cmd.index('-vaapi_device'), cmd.index('-i'))

    @patch('os.path.exists', return_value=True)
    def test_build_command_vaapi_without_render_node(self, mock_exists):
        """没有渲染节点时不注入设备参数（让 FFmpeg 报错并走 CPU 回退）"""
        self.conv._ffmpeg_mgr._hwaccel = 'vaapi'
        with patch('core.converter.vaapi_devices', return_value=[]):
            cmd = self.conv.build_command('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))
        self.assertNotIn('-vaapi_device', cmd)

    @patch('os.path.exists', return_value=True)
    def test_build_command_cuda_has_no_vaapi_device(self, mock_exists):
        """Windows / NVIDIA 路径不允许出现 VAAPI 专有参数"""
        self.conv._ffmpeg_mgr._hwaccel = 'cuda'
        cmd = self.conv.build_command('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))
        self.assertNotIn('-vaapi_device', cmd)
        self.assertIn('-hwaccel', cmd)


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
        mock_proc.wait.return_value = 0  # wait() 才能拿到真实返回码
        mock_popen.return_value = mock_proc
        Path(self.out).write_bytes(b'x' * 4096)

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', self.out]
        result = self.conv._run_ffmpeg(cmd, 'in.mp4', self.out, '.mp4', ConvertOptions())

        self.assertTrue(result)
        self.assertTrue(mock_proc.wait.called, "必须在读取结束后显式 wait() 回收返回码")
        self.conv.history.add_record.assert_called_once()

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_unknown_returncode_with_output_file_counts_as_success(self, mock_dur, mock_popen):
        """返回码真的取不到（None）但输出文件确实生成 → 判定完成，不再误报失败"""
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

        self.assertTrue(result)
        self.assertTrue(any(lvl == 'warning' and '转换完成' in msg for lvl, msg in logs))
        self.conv.history.add_record.assert_called_once()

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
        Path(self.out).write_bytes(b'new content that is longer')
        self.assertTrue(MediaConverter._output_produced(self.out, before))
        missing = str(Path(self._tmp.name) / 'nope.mp4')
        self.assertIsNone(MediaConverter._output_snapshot(missing))
        self.assertFalse(MediaConverter._output_produced(missing, None))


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
        with patch('os.path.exists', return_value=True), \
                patch('core.converter.MediaConverter.build_command', return_value=['ffmpeg']), \
                patch('core.converter.MediaConverter._run_ffmpeg', return_value=True):
            self.conv.convert('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))
            self.conv.convert('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))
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

    def _fake_build(self, *_args, **_kwargs):
        opts = _args[2]
        return self.gpu_cmd if opts.use_gpu else self.cpu_cmd

    @patch('os.path.exists', return_value=True)
    def test_gpu_failure_retries_with_cpu(self, mock_exists):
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
            result = self.conv.convert('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))

        self.assertTrue(result)
        self.assertEqual(len(calls), 2)
        self.assertIn('-hwaccel', calls[0][0])
        self.assertNotIn('-hwaccel', calls[1][0])
        self.assertIn('libx264', calls[1][0])
        self.assertTrue(any('自动改用 CPU' in msg for _, msg in logs))

    @patch('os.path.exists', return_value=True)
    def test_no_retry_when_gpu_not_requested(self, mock_exists):
        calls = []

        def fake_run(cmd, *args, **kwargs):
            calls.append(list(cmd))
            return False

        with patch.object(self.conv, 'build_command', side_effect=self._fake_build), \
                patch.object(self.conv, '_run_ffmpeg', side_effect=fake_run):
            result = self.conv.convert('in.mp4', 'out.mp4', ConvertOptions(use_gpu=False))
        self.assertFalse(result)
        self.assertEqual(len(calls), 1)

    @patch('os.path.exists', return_value=True)
    def test_no_retry_for_disk_or_permission_errors(self, mock_exists):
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
            result = self.conv.convert('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))
        self.assertFalse(result)
        self.assertEqual(len(calls), 1, "磁盘/权限问题换 CPU 也不会成功，不该重试")

    @patch('os.path.exists', return_value=True)
    def test_no_retry_after_cancel(self, mock_exists):
        calls = []

        def fake_run(cmd, *args, **kwargs):
            calls.append(list(cmd))
            self.conv._cancel_event.set()
            return False

        with patch.object(self.conv, 'build_command', side_effect=self._fake_build), \
                patch.object(self.conv, '_run_ffmpeg', side_effect=fake_run):
            result = self.conv.convert('in.mp4', 'out.mp4', ConvertOptions(use_gpu=True))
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


if __name__ == '__main__':
    unittest.main()
