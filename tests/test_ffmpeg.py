import hashlib
import json
import os
import tempfile
import unittest
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).parent))

import core.ffmpeg as ffmpeg_mod
from core import platform_compat as pc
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
from platform_fixtures import WindowsBehaviorMixin, windows_platform  # noqa: E402


@contextmanager
def _platform(platform_name):
    """临时把跨平台兼容层的平台标志切到指定平台（仅影响被测模块的判断）"""
    with patch.multiple(
        'core.platform_compat',
        IS_WINDOWS=platform_name == 'windows',
        IS_MACOS=platform_name == 'macos',
        IS_LINUX=platform_name == 'linux',
    ):
        yield


def _which_only(*names):
    """构造 shutil.which 替身：只有 names 里的程序能定位到"""
    mapping = {name: name for name in names}

    def fake_which(cmd, *args, **kwargs):
        return mapping.get(cmd)

    return fake_which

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
        # NVENC / AMF / QSV 是 Windows 候选表语义，POSIX runner 上必须钉成 Windows
        with windows_platform():
            gpu_type, hwaccel = mgr.detect_gpu()
        self.assertEqual(gpu_type, 'nvidia')
        self.assertEqual(hwaccel, 'cuda')

    @patch('subprocess.run')
    def test_detect_gpu_amd(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='encoders\nh264_amf\n')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        with windows_platform():
            gpu_type, hwaccel = mgr.detect_gpu()
        self.assertEqual(gpu_type, 'amd')
        self.assertEqual(hwaccel, 'd3d11va')

    @patch('subprocess.run')
    def test_detect_gpu_intel(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='encoders\nh264_qsv\n')
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        with windows_platform():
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
            # 文件名按平台：Windows 是 ffmpeg.exe，POSIX 是 ffmpeg
            exe = Path(tmp) / pc.FFMPEG_EXE
            exe.write_bytes(b'')
            with patch.dict(os.environ, {'FFMPEG_PATH': tmp}, clear=False), \
                    patch('core.ffmpeg_setup.system_candidates', return_value=[]):
                mgr = FFmpegManager()
                mgr.base_dir = Path("/fake")
                result = mgr.find_ffmpeg()
        self.assertIn(tmp, result)


class TestGPUStatusDetection(WindowsBehaviorMixin, unittest.TestCase):
    """GPU 检测结论（GPUStatus）：必须区分"没显卡"与"有显卡但不可用"

    这些用例描述的是 NVENC / AMF / QSV 语义（Windows 候选表），因此在
    Linux / macOS runner 上必须把平台标志钉成 Windows。
    """

    def setUp(self):
        super().setUp()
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


class TestPlatformGpuCandidates(unittest.TestCase):
    """硬件编码候选表必须按平台切换（Windows 行为保持完全不变）"""

    def test_windows_candidates_unchanged(self):
        with _platform('windows'):
            candidates = ffmpeg_mod._gpu_candidates()
        self.assertEqual(candidates, ffmpeg_mod._GPU_CANDIDATES_WINDOWS)
        vendors = {vendor: (encoders, hwaccel) for vendor, encoders, hwaccel in candidates}
        self.assertEqual(vendors['nvidia'][1], 'cuda')
        self.assertEqual(vendors['amd'][1], 'd3d11va')
        self.assertEqual(vendors['intel'][1], 'qsv')
        self.assertIn('h264_nvenc', vendors['nvidia'][0])
        self.assertIn('h264_amf', vendors['amd'][0])
        self.assertIn('h264_qsv', vendors['intel'][0])

    def test_macos_candidates_videotoolbox(self):
        with _platform('macos'):
            candidates = ffmpeg_mod._gpu_candidates()
        self.assertEqual(candidates, ffmpeg_mod._GPU_CANDIDATES_MACOS)
        self.assertEqual(len(candidates), 1)
        vendor, encoders, hwaccel = candidates[0]
        self.assertEqual(vendor, 'apple')
        self.assertEqual(hwaccel, 'videotoolbox')
        self.assertIn('h264_videotoolbox', encoders)
        self.assertIn('hevc_videotoolbox', encoders)

    def test_linux_candidates_nvenc_vaapi_qsv(self):
        with _platform('linux'):
            candidates = ffmpeg_mod._gpu_candidates()
        self.assertEqual(candidates, ffmpeg_mod._GPU_CANDIDATES_LINUX)
        vendors = {vendor: (encoders, hwaccel) for vendor, encoders, hwaccel in candidates}
        self.assertEqual(vendors['nvidia'][1], 'cuda')
        self.assertEqual(vendors['vaapi'][1], 'vaapi')
        self.assertEqual(vendors['intel'][1], 'qsv')
        self.assertIn('h264_vaapi', vendors['vaapi'][0])
        self.assertIn('hevc_vaapi', vendors['vaapi'][0])
        self.assertIn('av1_vaapi', vendors['vaapi'][0])

    def test_display_names_and_encoder_family(self):
        with _platform('macos'):
            status = GPUStatus(hardware_type='apple', encoder='h264_videotoolbox')
            self.assertEqual(status.display_name, 'Apple (VideoToolbox)')
            self.assertEqual(status.vendor_label, 'Apple')
            self.assertEqual(ffmpeg_mod._hardware_encoder_family(), 'videotoolbox')
        with _platform('linux'):
            self.assertEqual(ffmpeg_mod._hardware_encoder_family(), 'nvenc/vaapi/qsv')
        with _platform('windows'):
            self.assertEqual(ffmpeg_mod._hardware_encoder_family(), 'nvenc/amf/qsv')


class TestPlatformGpuDetection(unittest.TestCase):
    """按平台参数化：macOS / Linux 的检测分支（全部 mock，不执行真实程序）"""

    def setUp(self):
        clear_gpu_cache()
        self.mgr = FFmpegManager()
        self.mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_detect_macos_videotoolbox_usable(self):
        with _platform('macos'), \
                patch.object(self.mgr, '_list_encoders',
                             return_value=' V..... h264_videotoolbox\n V..... hevc_videotoolbox\n'), \
                patch.object(self.mgr, '_verify_gpu_encoder_detail',
                             return_value=(True, '')) as verify, \
                patch.object(self.mgr, '_probe_hardware_for',
                             return_value=('Apple M2', '14.5')):
            gpu_type, hwaccel = self.mgr.detect_gpu()
            status = self.mgr.gpu_status
        self.assertEqual((gpu_type, hwaccel), ('apple', 'videotoolbox'))
        self.assertTrue(status.usable)
        self.assertEqual(status.reason, GPU_OK)
        self.assertEqual(status.encoder, 'h264_videotoolbox')
        self.assertEqual(status.hardware_name, 'Apple M2')
        self.assertEqual(status.driver_version, '14.5')
        # 仍然是 1 帧 lavfi 实测，不是仅凭 -encoders 列表判定
        verify.assert_called_once_with('h264_videotoolbox')

    def test_detect_linux_vaapi_usable(self):
        with _platform('linux'), \
                patch.object(self.mgr, '_list_encoders',
                             return_value=' V..... h264_vaapi\n V..... hevc_vaapi\n'), \
                patch.object(self.mgr, '_verify_gpu_encoder_detail',
                             return_value=(True, '')), \
                patch.object(self.mgr, '_probe_hardware_for',
                             return_value=('AMD Radeon RX 6600', '')):
            gpu_type, hwaccel = self.mgr.detect_gpu()
            status = self.mgr.gpu_status
        self.assertEqual((gpu_type, hwaccel), ('vaapi', 'vaapi'))
        self.assertTrue(status.usable)
        self.assertEqual(status.encoder, 'h264_vaapi')
        self.assertEqual(status.hardware_name, 'AMD Radeon RX 6600')

    def test_detect_linux_nvenc_usable(self):
        with _platform('linux'), \
                patch.object(self.mgr, '_list_encoders',
                             return_value=' V..... h264_nvenc\n'), \
                patch.object(self.mgr, '_verify_gpu_encoder_detail',
                             return_value=(True, '')), \
                patch.object(self.mgr, '_probe_hardware_for',
                             return_value=('NVIDIA GeForce RTX 3060', '535.104')):
            gpu_type, hwaccel = self.mgr.detect_gpu()
            status = self.mgr.gpu_status
        self.assertEqual((gpu_type, hwaccel), ('nvidia', 'cuda'))
        self.assertEqual(status.encoder, 'h264_nvenc')

    def test_linux_vaapi_failure_reports_runtime_missing(self):
        """Linux 有 AMD 显卡但 VAAPI 加载失败：不能报「FFmpeg 缺编码器」"""
        with _platform('linux'), \
                patch.object(self.mgr, '_list_encoders', return_value=' V..... h264_vaapi\n'), \
                patch.object(self.mgr, '_verify_gpu_encoder_detail',
                             return_value=(False, 'Failed to initialise VAAPI connection: -1 '
                                                   '(unknown libva error).')), \
                patch.object(self.mgr, '_probe_gpu_hardware',
                             return_value=('amd', 'AMD Radeon RX 6600', '')), \
                patch.object(self.mgr, '_probe_hardware_for', return_value=('', '')):
            gpu_type, hwaccel = self.mgr.detect_gpu()
            status = self.mgr.gpu_status
        self.assertIsNone(gpu_type)
        self.assertIsNone(hwaccel)
        self.assertFalse(status.usable)
        self.assertEqual(status.reason, GPU_RUNTIME_MISSING)
        self.assertEqual(status.hardware_type, 'vaapi')
        self.assertEqual(status.hardware_name, 'AMD Radeon RX 6600')

    def test_macos_videotoolbox_failure_keeps_hardware(self):
        with _platform('macos'), \
                patch.object(self.mgr, '_list_encoders', return_value=' h264_videotoolbox\n'), \
                patch.object(self.mgr, '_verify_gpu_encoder_detail',
                             return_value=(False, 'VTCompressionSessionCreate failed: -12905')), \
                patch.object(self.mgr, '_probe_gpu_hardware',
                             return_value=('apple', 'Apple M1', '13.6')), \
                patch.object(self.mgr, '_probe_hardware_for', return_value=('', '')):
            gpu_type, _ = self.mgr.detect_gpu()
            status = self.mgr.gpu_status
        self.assertIsNone(gpu_type)
        self.assertEqual(status.reason, GPU_VERIFY_FAILED)
        self.assertEqual(status.hardware_name, 'Apple M1')
        self.assertIn('Apple M1', status.message)

    def test_match_candidate_type(self):
        match = FFmpegManager._match_candidate_type
        with _platform('windows'):
            self.assertEqual(match('nvidia', {'nvidia': ('x', '')}), 'nvidia')
            self.assertIsNone(match('nvidia', {'amd': ('x', '')}))
        with _platform('macos'):
            self.assertEqual(match('amd', {'apple': ('x', '')}), 'apple')
            self.assertIsNone(match('amd', {'nvidia': ('x', '')}))
        with _platform('linux'):
            self.assertEqual(match('amd', {'vaapi': ('x', '')}), 'vaapi')
            self.assertEqual(match('intel', {'intel': ('x', ''),
                                             'vaapi': ('y', '')}), 'intel')
            self.assertEqual(match('intel', {'vaapi': ('y', '')}), 'vaapi')


class TestPlatformHardwareProbe(unittest.TestCase):
    """硬件型号/驱动探测按平台分支（探测失败必须返回空结构、不抛异常）"""

    def setUp(self):
        clear_gpu_cache()
        self.mgr = FFmpegManager()

    def test_macos_system_profiler_parse(self):
        output = json.dumps({'SPDisplaysDataType': [{
            'sppci_model': 'Apple M2 Pro',
            'spdisplays_vendor': 'Apple',
        }]})
        run_result = MagicMock(returncode=0, stdout=output, stderr='')
        with _platform('macos'), \
                patch('core.ffmpeg.shutil.which', side_effect=_which_only('system_profiler')), \
                patch('core.ffmpeg.platform.mac_ver', return_value=('14.5', ('', '', ''), '')), \
                patch('subprocess.run', return_value=run_result) as run:
            vendor, name, driver = self.mgr._probe_gpu_hardware()
        self.assertEqual((vendor, name, driver), ('apple', 'Apple M2 Pro', '14.5'))
        cmd = run.call_args[0][0]
        self.assertIn('SPDisplaysDataType', cmd)
        self.assertIn('-json', cmd)

    def test_macos_virtual_adapter_filtered(self):
        output = json.dumps({'SPDisplaysDataType': [{
            'sppci_model': 'Apple Paravirtual device',
        }]})
        run_result = MagicMock(returncode=0, stdout=output, stderr='')
        with _platform('macos'), \
                patch('core.ffmpeg.shutil.which', side_effect=_which_only('system_profiler')), \
                patch('core.ffmpeg.platform.mac_ver', return_value=('14.5', ('', '', ''), '')), \
                patch('subprocess.run', return_value=run_result):
            self.assertEqual(self.mgr._probe_macos_adapters(), [])
            self.assertEqual(self.mgr._probe_gpu_hardware(), (None, '', ''))

    def test_linux_lspci_parse(self):
        output = ('00:14.0 USB controller [0c03]: Intel Corporation Alder Lake PCH '
                  'USB 3.2 xHCI Host Controller [8086:51ed] (rev 01)\n'
                  '01:00.0 VGA compatible controller [0300]: Advanced Micro Devices, Inc. '
                  '[AMD/ATI] Navi 23 [Radeon RX 6600] [1002:73ff] (rev c1)\n')
        run_result = MagicMock(returncode=0, stdout=output, stderr='')
        with _platform('linux'), \
                patch('core.ffmpeg.shutil.which', side_effect=_which_only('lspci')), \
                patch('subprocess.run', return_value=run_result) as run:
            adapters = self.mgr._probe_lspci_adapters()
            vendor, name, driver = self.mgr._probe_gpu_hardware()
        self.assertEqual(len(adapters), 1)
        self.assertIn('Radeon RX 6600', name)
        self.assertNotIn('1002:73ff', name)
        self.assertEqual((vendor, driver), ('amd', ''))
        self.assertIn('-nn', run.call_args[0][0])

    def test_linux_nvidia_smi_fallback_path(self):
        run_result = MagicMock(
            returncode=0, stdout='NVIDIA GeForce RTX 3060, 535.104.05\n', stderr='')

        def fake_exists(path_obj):
            # Windows 上 Path('/usr/bin/...') 会被归一化成反斜杠，这里统一比较
            return str(path_obj).replace('\\', '/').lstrip('/') == 'usr/bin/nvidia-smi'

        with _platform('linux'), \
                patch('core.ffmpeg.shutil.which', return_value=None), \
                patch('pathlib.Path.exists', autospec=True, side_effect=fake_exists), \
                patch('subprocess.run', return_value=run_result) as run:
            name, driver = self.mgr._probe_nvidia_smi()
        self.assertEqual((name, driver), ('NVIDIA GeForce RTX 3060', '535.104.05'))
        self.assertIn('nvidia-smi', run.call_args[0][0][0])

    def test_probe_failure_returns_empty_structure(self):
        with _platform('linux'), \
                patch('core.ffmpeg.shutil.which', return_value=None), \
                patch('pathlib.Path.exists', return_value=False):
            self.assertEqual(self.mgr._probe_gpu_hardware(), (None, '', ''))
            self.assertEqual(self.mgr._probe_hardware_for('nvidia'), ('', ''))
            self.assertEqual(self.mgr._probe_hardware_for('apple'), ('', ''))

    def test_probe_subprocess_error_is_swallowed(self):
        with _platform('macos'), \
                patch('core.ffmpeg.shutil.which', side_effect=_which_only('system_profiler')), \
                patch('subprocess.run', side_effect=subprocess.TimeoutExpired('x', 15)):
            self.assertEqual(self.mgr._probe_macos_adapters(), [])
            self.assertEqual(self.mgr._probe_gpu_hardware(), (None, '', ''))


class TestPosixFailureClassification(unittest.TestCase):
    """失败归类必须覆盖 POSIX 关键词（VAAPI / libva / VideoToolbox）"""

    def test_vaapi_libva_missing(self):
        reason, required = FFmpegManager._classify_gpu_failure(
            'h264_vaapi', 'Cannot load libva.so.2: cannot open shared object file')
        self.assertEqual(reason, GPU_RUNTIME_MISSING)
        self.assertEqual(required, '')

    def test_vaapi_no_display(self):
        reason, _ = FFmpegManager._classify_gpu_failure(
            'hevc_vaapi', 'No VA display found for device /dev/dri/renderD128.')
        self.assertEqual(reason, GPU_RUNTIME_MISSING)

    def test_vaapi_encoder_name_alone(self):
        reason, _ = FFmpegManager._classify_gpu_failure('av1_vaapi', 'boom')
        self.assertEqual(reason, GPU_RUNTIME_MISSING)

    def test_videotoolbox_session_failure(self):
        reason, _ = FFmpegManager._classify_gpu_failure(
            'h264_videotoolbox', '[h264_videotoolbox @ 0x1] VTCompressionSessionCreate failed')
        self.assertEqual(reason, GPU_VERIFY_FAILED)

    def test_linux_libcuda_missing(self):
        reason, _ = FFmpegManager._classify_gpu_failure(
            'h264_nvenc', 'Cannot load libcuda.so.1')
        self.assertEqual(reason, GPU_DRIVER_MISSING)


class TestVAAPIEncoderVerification(unittest.TestCase):
    """VAAPI 实测需要 -vaapi_device + hwupload，不能沿用软件帧命令"""

    def setUp(self):
        clear_gpu_cache()
        self.mgr = FFmpegManager()
        self.mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_vaapi_devices_helper(self):
        """设备发现集中在一个函数里，供 converter 构建 VAAPI 命令复用"""
        with patch.object(ffmpeg_mod, '_VAAPI_DEVICE_PATHS', ('/a/renderD128', '/b')), \
                patch('pathlib.Path.exists', return_value=True):
            self.assertEqual(ffmpeg_mod.vaapi_devices(), ['/a/renderD128', '/b'])
        with patch.object(ffmpeg_mod, '_VAAPI_DEVICE_PATHS', ('/a/renderD128',)), \
                patch('pathlib.Path.exists', return_value=False):
            self.assertEqual(ffmpeg_mod.vaapi_devices(), [])

    def test_no_render_node_returns_no_va_display(self):
        with patch.object(ffmpeg_mod, '_VAAPI_DEVICE_PATHS', ('/definitely/not/here',)), \
                patch('pathlib.Path.exists', return_value=False):
            ok, detail = self.mgr._verify_gpu_encoder_detail('h264_vaapi')
        self.assertFalse(ok)
        self.assertIn('no VA display', detail)

    def test_vaapi_verify_uses_device_and_hwupload(self):
        ok_result = MagicMock(returncode=0, stdout='', stderr='')
        with patch.object(ffmpeg_mod, '_VAAPI_DEVICE_PATHS', ('/fake/renderD128',)), \
                patch('pathlib.Path.exists', return_value=True), \
                patch('subprocess.run', return_value=ok_result) as run:
            ok, detail = self.mgr._verify_gpu_encoder_detail('h264_vaapi')
        self.assertTrue(ok)
        self.assertEqual(detail, '')
        cmd = run.call_args[0][0]
        self.assertIn('-vaapi_device', cmd)
        self.assertIn('/fake/renderD128', cmd)
        self.assertTrue(any('hwupload' in str(part) for part in cmd))

    def test_vaapi_verify_failure_detail_classified(self):
        fail_result = MagicMock(
            returncode=1, stdout='',
            stderr='Failed to initialise VAAPI connection: -1 (unknown libva error).')
        with patch.object(ffmpeg_mod, '_VAAPI_DEVICE_PATHS', ('/fake/renderD128',)), \
                patch('pathlib.Path.exists', return_value=True), \
                patch('subprocess.run', return_value=fail_result):
            ok, detail = self.mgr._verify_gpu_encoder_detail('h264_vaapi')
        self.assertFalse(ok)
        self.assertEqual(
            FFmpegManager._classify_gpu_failure('h264_vaapi', detail)[0],
            GPU_RUNTIME_MISSING)


class TestFfmpegHashLocation(unittest.TestCase):
    """SHA256 指纹必须写到 history/（Linux 可能装在只读前缀）"""

    def test_hash_file_written_to_history_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_ffmpeg = root / 'ffmpeg'
            fake_ffmpeg.write_bytes(b'fake-binary-content')
            history = root / 'history'
            mgr = FFmpegManager()
            mgr.ffmpeg_path = str(fake_ffmpeg)
            mgr.app_dir = root  # 旧实现会把指纹写进程序目录
            with patch('core.ffmpeg.history_dir', return_value=history):
                mgr._verify_ffmpeg_hash()
                hash_file = history / 'ffmpeg.sha256'
                self.assertTrue(hash_file.exists())
                self.assertEqual(
                    hash_file.read_text(encoding='utf-8').strip(),
                    hashlib.sha256(b'fake-binary-content').hexdigest())
                self.assertFalse((root / 'ffmpeg.sha256').exists())
                # 二次校验会补写 mtime-size 快速指纹，不应再报变更
                mgr._verify_ffmpeg_hash()
                lines = hash_file.read_text(encoding='utf-8').strip().splitlines()
                self.assertEqual(len(lines), 2)

    def test_hash_verification_without_ffmpeg_is_noop(self):
        mgr = FFmpegManager()
        with patch('core.ffmpeg.history_dir') as history:
            mgr._verify_ffmpeg_hash()
        history.assert_not_called()


class TestFilterAvailability(unittest.TestCase):
    """可选滤镜（libplacebo）可用性探测与缓存。"""

    def test_parse_filter_names_from_filters_output(self):
        text = (
            "Filters:\r\n"
            "  T.. = Timeline support\r\n"
            " TS aap               AA->A      Apply Affine\r\n"
            " .. libplacebo        N->V       GPU filters\r\n"
            " .. minterpolate      V->V       Frame rate\r\n"
        )
        names = FFmpegManager._parse_filter_names(text)
        self.assertIn('libplacebo', names)
        self.assertIn('minterpolate', names)
        self.assertIn('aap', names)

    def test_has_filter_caches_result_and_no_path(self):
        mgr = FFmpegManager()
        self.assertFalse(mgr.has_filter('libplacebo'))
        mgr.ffmpeg_path = '/fake/ffmpeg'
        ok = MagicMock(returncode=0, stdout=' .. libplacebo N->V desc\n')
        with patch('subprocess.run', return_value=ok) as run:
            self.assertTrue(mgr.has_filter('libplacebo'))
            self.assertTrue(mgr.has_filter('libplacebo'))
            run.assert_called_once()
            self.assertFalse(mgr.has_filter('nonexistent'))


if __name__ == '__main__':
    unittest.main()
