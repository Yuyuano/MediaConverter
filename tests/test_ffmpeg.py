import unittest
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

from core.ffmpeg import (
    FFmpegManager,
    GPUStatus,
    clear_gpu_cache,
    GPU_OK,
    GPU_NO_HARDWARE,
    GPU_ENCODER_MISSING,
    GPU_DRIVER_TOO_OLD,
    GPU_DRIVER_MISSING,
    GPU_RUNTIME_MISSING,
    GPU_VERIFY_FAILED,
)

# 用户日志里的真实 NVENC 失败输出（驱动 13.0 < 要求的 13.1 / 610.00）
NVENC_DRIVER_TOO_OLD = (
    '[h264_nvenc @ 0000026fb6479f00] Driver does not support the required nvenc API version. '
    'Required: 13.1 Found: 13.0\n'
    '[h264_nvenc @ 0000026fb6479f00] The minimum required Nvidia driver for nvenc is 610.00 or newer\n'
    '[vost#0:0/h264_nvenc @ 0000026fb645e640] [enc:h264_nvenc @ 0000026fb63f21c0] '
    'Error while opening encoder - maybe incorrect parameters such as bit_rate, rate, width or height.'
)


class TestFFmpegManager(unittest.TestCase):

    def setUp(self):
        clear_gpu_cache()
        self.mgr = FFmpegManager()

    def test_init_not_frozen(self):
        mgr = FFmpegManager()
        self.assertFalse(mgr.ffmpeg_path)
        self.assertFalse(mgr.ffprobe_path)
        self.assertIsNone(mgr.gpu_type)
        self.assertIsNone(mgr.hwaccel)

    @patch('subprocess.run')
    @patch('pathlib.Path.exists', return_value=True)
    def test_find_ffmpeg_success(self, mock_exists, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='ffmpeg version 7.0')
        mgr = FFmpegManager()
        mgr.base_dir = Path("/fake")
        with patch('core.ffmpeg_setup.candidate_paths', return_value=['/fake/ffmpeg']):
            result = mgr.find_ffmpeg()
        self.assertEqual(result, '/fake/ffmpeg')

    @patch('subprocess.run')
    @patch('pathlib.Path.exists', return_value=False)
    def test_find_ffmpeg_not_found_locally(self, mock_exists, mock_run):
        mock_run.side_effect = subprocess.SubprocessError()
        mgr = FFmpegManager()
        mgr.base_dir = Path("/fake")
        with patch('core.ffmpeg_setup.candidate_paths', return_value=[]):
            result = mgr.find_ffmpeg()
        self.assertIsNone(result)

    @patch('subprocess.run')
    def test_detect_gpu_nvidia(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='encoders\nh264_nvenc\nh264_amf\n')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        gpu_type, hwaccel = mgr.detect_gpu()
        self.assertEqual(gpu_type, 'nvidia')
        self.assertEqual(hwaccel, 'cuda')

    @patch('subprocess.run')
    def test_detect_gpu_amd(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='encoders\nh264_amf\n')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        gpu_type, hwaccel = mgr.detect_gpu()
        self.assertEqual(gpu_type, 'amd')
        self.assertEqual(hwaccel, 'd3d11va')

    @patch('subprocess.run')
    def test_detect_gpu_intel(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='encoders\nh264_qsv\n')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        gpu_type, hwaccel = mgr.detect_gpu()
        self.assertEqual(gpu_type, 'intel')
        self.assertEqual(hwaccel, 'qsv')

    @patch('subprocess.run')
    def test_detect_gpu_none(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='encoders\n')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        gpu_type, hwaccel = mgr.detect_gpu()
        self.assertIsNone(gpu_type)
        self.assertIsNone(hwaccel)

    @patch('subprocess.run')
    def test_detect_gpu_encoder_unusable_falls_back_to_cpu(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stdout='encoders\nh264_nvenc\n')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        gpu_type, hwaccel = mgr.detect_gpu()
        self.assertIsNone(gpu_type)
        self.assertIsNone(hwaccel)

    @patch('subprocess.run')
    def test_verify_gpu_encoder_uses_min_128_frame(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        self.assertTrue(mgr._verify_gpu_encoder('h264_nvenc'))
        calls = [c.args[0] for c in mock_run.call_args_list]
        self.assertTrue(any('color=size=256x256:rate=1:duration=1' in cmd for cmd in calls),
                        "NVENC 要求最小帧 128x128，实测帧不得低于此值")

    @patch('subprocess.run')
    def test_verify_gpu_encoder_logs_stderr_on_failure(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=1, stdout='',
            stderr='InitializeEncoder failed: invalid param (8)'
        )
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        with self.assertLogs('MediaConverter', level='DEBUG'):
            self.assertFalse(mgr._verify_gpu_encoder('h264_nvenc'))

    @patch('subprocess.run')
    def test_detect_gpu_no_ffmpeg(self, mock_run):
        mgr = FFmpegManager()
        gpu_type, hwaccel = mgr.detect_gpu()
        self.assertIsNone(gpu_type)
        self.assertIsNone(hwaccel)

    def test_gpu_name_property(self):
        mgr = FFmpegManager()
        self.assertEqual(mgr.gpu_name, '')
        mgr.gpu_type = 'nvidia'
        self.assertEqual(mgr.gpu_name, 'NVIDIA (NVENC)')
        mgr.gpu_type = 'amd'
        self.assertEqual(mgr.gpu_name, 'AMD (AMF)')
        mgr.gpu_type = 'intel'
        self.assertEqual(mgr.gpu_name, 'Intel (QSV)')

    @patch('subprocess.run')
    def test_get_version(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0, stdout='ffmpeg version 7.0.1-full_build-2024'
        )
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        ver = mgr.get_version()
        self.assertEqual(ver, '7.0.1-full_build-2024')

    @patch('subprocess.run')
    def test_get_version_no_stdout(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        ver = mgr.get_version()
        self.assertEqual(ver, 'unknown')


    @patch('subprocess.run')
    def test_find_ffmpeg_env_var(self, mock_run):
        """FFMPEG_PATH 优先于本机与内置版本"""
        import os
        import tempfile

        mock_run.return_value = MagicMock(returncode=0, stdout='ffmpeg version 7.0')
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'ffmpeg.exe'
            exe.write_bytes(b'')
            with patch.dict(os.environ, {'FFMPEG_PATH': tmp}, clear=False), \
                    patch('core.ffmpeg_setup.system_candidates', return_value=[]):
                mgr = FFmpegManager()
                mgr.base_dir = Path("/fake")
                result = mgr.find_ffmpeg()
        self.assertIn(tmp, result)


class TestGPUStatusDetection(unittest.TestCase):
    """GPU 检测结论（GPUStatus）：必须区分"没显卡"与"有显卡但不可用" """

    def setUp(self):
        clear_gpu_cache()
        self.mgr = FFmpegManager()
        self.mgr.ffmpeg_path = '/fake/ffmpeg'

    def _detect(self, encoders_text, verify_truthy, hardware, per_vendor=('', '')):
        with patch.object(self.mgr, '_list_encoders', return_value=encoders_text), \
                patch.object(self.mgr, '_verify_gpu_encoder_detail',
                             side_effect=lambda enc: verify_truthy(enc)), \
                patch.object(self.mgr, '_probe_gpu_hardware', return_value=hardware), \
                patch.object(self.mgr, '_probe_hardware_for', return_value=per_vendor):
            return self.mgr.detect_gpu(), self.mgr.gpu_status

    def test_usable_nvenc(self):
        _, status = self._detect(
            'h264_nvenc\n', lambda enc: (True, ''),
            ('nvidia', 'NVIDIA GeForce RTX 3060', '566.36'),
            per_vendor=('NVIDIA GeForce RTX 3060', '566.36'))
        self.assertTrue(status.usable)
        self.assertEqual(status.reason, GPU_OK)
        self.assertEqual(status.encoder, 'h264_nvenc')
        self.assertEqual(status.hwaccel, 'cuda')
        self.assertEqual(status.hardware_name, 'NVIDIA GeForce RTX 3060')
        self.assertEqual(self.mgr.gpu_type, 'nvidia')
        self.assertEqual(self.mgr.hwaccel, 'cuda')

    def test_driver_too_old_keeps_hardware_info(self):
        """用户日志的原始场景：驱动版本过旧 → 必须识别出 NVIDIA 硬件并给出原因"""
        (gpu_type, hwaccel), status = self._detect(
            'h264_nvenc\nh264_amf\nh264_qsv\n',
            lambda enc: (False, NVENC_DRIVER_TOO_OLD),
            ('nvidia', 'NVIDIA GeForce RTX 4060', '566.36'))
        self.assertIsNone(gpu_type)
        self.assertIsNone(hwaccel)
        self.assertFalse(status.usable)
        self.assertEqual(status.reason, GPU_DRIVER_TOO_OLD)
        self.assertEqual(status.hardware_type, 'nvidia')
        self.assertEqual(status.hardware_name, 'NVIDIA GeForce RTX 4060')
        self.assertEqual(status.driver_version, '566.36')
        self.assertEqual(status.required_version, '610.00')
        self.assertIn('610.00', status.message)
        self.assertIn('NVIDIA GeForce RTX 4060', status.message)
        self.assertIn('更新显卡驱动', status.advice)

    def test_driver_too_old_without_hardware_probe(self):
        """WMI/nvidia-smi 都取不到型号时，FFmpeg 的"驱动过旧"仍要归类为可修复问题"""
        _, status = self._detect(
            'h264_nvenc\n',
            lambda enc: (False, NVENC_DRIVER_TOO_OLD),
            (None, '', ''))
        self.assertEqual(status.reason, GPU_DRIVER_TOO_OLD)
        self.assertEqual(status.required_version, '610.00')
        self.assertFalse(status.usable)

    def test_driver_missing_without_hardware_is_plain_cpu_fallback(self):
        """真的没有 NVIDIA 显卡（nvcuda 加载失败且探测不到硬件）→ 只提示 CPU 回退"""
        _, status = self._detect(
            'h264_nvenc\n',
            lambda enc: (False, 'Cannot load nvcuda.dll'),
            (None, '', ''))
        self.assertEqual(status.reason, GPU_NO_HARDWARE)
        self.assertFalse(status.usable)
        self.assertIn('CPU', status.message)

    def test_encoder_missing_but_hardware_present(self):
        """本机有显卡，但 FFmpeg 构建里没有对应编码器"""
        _, status = self._detect(
            'libx264\n', lambda enc: (True, ''),
            ('nvidia', 'NVIDIA GeForce RTX 3060', '566.36'))
        self.assertEqual(status.reason, GPU_ENCODER_MISSING)
        self.assertEqual(status.hardware_name, 'NVIDIA GeForce RTX 3060')
        self.assertIn('硬件编码器', status.message)
        self.assertFalse(status.usable)

    def test_amd_runtime_missing(self):
        _, status = self._detect(
            'h264_amf\n',
            lambda enc: (False, '[AMF @ 0x1] DLL amfrt64.dll failed to open'),
            ('amd', 'AMD Radeon RX 6600', '31.0.12027.9001'))
        self.assertEqual(status.reason, GPU_RUNTIME_MISSING)
        self.assertEqual(status.hardware_type, 'amd')
        self.assertIn('AMD', status.message)

    def test_intel_qsv_failure(self):
        _, status = self._detect(
            'h264_qsv\n',
            lambda enc: (False, '[h264_qsv @ 0x1] Error creating a MFX session: -9.'),
            ('intel', 'Intel(R) UHD Graphics 630', '27.20.100.9316'))
        self.assertEqual(status.reason, GPU_RUNTIME_MISSING)
        self.assertEqual(status.hardware_type, 'intel')

    def test_verify_failed_generic(self):
        _, status = self._detect(
            'h264_nvenc\n',
            lambda enc: (False, 'some unknown encoder failure'),
            ('nvidia', 'NVIDIA GeForce RTX 3060', '566.36'))
        self.assertEqual(status.reason, GPU_VERIFY_FAILED)
        self.assertIn('实测失败', status.message)

    def test_status_cached_between_instances(self):
        """同一 ffmpeg 二进制的检测结论必须复用缓存（3 个页面不重复实测）"""
        with patch.object(self.mgr, '_list_encoders', return_value='') as listed, \
                patch.object(self.mgr, '_probe_gpu_hardware', return_value=(None, '', '')):
            self.mgr.detect_gpu()
            self.mgr.detect_gpu()
        self.assertEqual(listed.call_count, 1)

    def test_gpu_status_defaults_without_ffmpeg(self):
        mgr = FFmpegManager()
        self.assertEqual(mgr.gpu_status.reason, GPU_NO_HARDWARE)
        self.assertFalse(mgr.gpu_status.usable)
        self.assertFalse(mgr.gpu_status.hardware_detected)

    def test_gpu_status_as_dict_roundtrip(self):
        status = GPUStatus(hardware_type='nvidia', hardware_name='RTX 4060',
                           reason=GPU_DRIVER_TOO_OLD, required_version='610.00')
        data = status.as_dict()
        self.assertEqual(data['hardware_type'], 'nvidia')
        self.assertEqual(data['required_version'], '610.00')
        self.assertEqual(GPUStatus(**data), status)
        self.assertTrue(status.hardware_detected)
        self.assertEqual(status.display_name, 'RTX 4060')
        self.assertEqual(status.vendor_label, 'NVIDIA')

    def test_classify_failure_patterns(self):
        classify = FFmpegManager._classify_gpu_failure
        self.assertEqual(classify('h264_nvenc', NVENC_DRIVER_TOO_OLD)[0], GPU_DRIVER_TOO_OLD)
        self.assertEqual(classify('h264_nvenc', NVENC_DRIVER_TOO_OLD)[1], '610.00')
        self.assertEqual(classify('h264_nvenc', 'Cannot load nvcuda.dll')[0], GPU_DRIVER_MISSING)
        self.assertEqual(classify('h264_amf', 'DLL amfrt64.dll failed to open')[0],
                         GPU_RUNTIME_MISSING)
        self.assertEqual(classify('h264_qsv', 'Error creating a MFX session: -9')[0],
                         GPU_RUNTIME_MISSING)
        self.assertEqual(classify('h264_nvenc', 'boom')[0], GPU_VERIFY_FAILED)


if __name__ == '__main__':
    unittest.main()
