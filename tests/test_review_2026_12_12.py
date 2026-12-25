"""2026-12-12 外部评审问题复核后的回归测试（M0 前置修复）。

覆盖：
* 命令形状：``-ss``/``-t`` 位于 ``-i`` 之前（帧精确，按错误评审改成输出侧会显著变慢）；
  （原引用 `docs/reviews/2026-12-12-preview-edit-review-and-plan.md` 已在 v5.7 删除，
  该结论由本文件 ``TestCommandShape`` 锁定）
* GPU 重试判定用 token 精确匹配（路径子串不再误判）；
* 初始超时下限（慢滤镜初始化不被误杀）。
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.converter import (
    MediaConverter, _command_uses_gpu, _initial_timeout,
)
from core.options import ConvertOptions


class TestInitialTimeout(unittest.TestCase):

    def test_unknown_duration_uses_hour(self):
        self.assertEqual(_initial_timeout(0), 3600)
        self.assertEqual(_initial_timeout(-10), 3600)

    def test_short_task_gets_floor(self):
        self.assertEqual(_initial_timeout(10), 600)
        self.assertEqual(_initial_timeout(1), 600)

    def test_long_task_keeps_multiplier(self):
        # 2 小时视频：7200*10+120 = 72120s（评审文档写成 1200s 是算术错误）
        self.assertEqual(_initial_timeout(7200), 72120)

    def test_returns_int_for_log(self):
        self.assertIsInstance(_initial_timeout(10.5), int)


class TestGpuTokenDetection(unittest.TestCase):

    def test_detects_hwaccel_token(self):
        self.assertTrue(_command_uses_gpu(
            ['ffmpeg', '-hwaccel', 'cuda', '-i', 'in.mp4']))

    def test_detects_gpu_codec_token(self):
        self.assertTrue(_command_uses_gpu(
            ['ffmpeg', '-c:v', 'h264_nvenc', 'out.mp4']))

    def test_ignores_substring_in_path(self):
        # 路径里带 nvenc / -hwaccel 字样不能算「用过 GPU」
        self.assertFalse(_command_uses_gpu(
            ['C:/tools/nvenc/ffmpeg-hwaccel/ffmpeg.exe', '-y', '-i', 'in.mp4']))

    def test_plain_software_command(self):
        self.assertFalse(_command_uses_gpu(
            ['ffmpeg', '-y', '-i', 'in.mp4', '-c:v', 'libx264', 'out.mp4']))


class TestRetryHeuristics(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv.build_command = MagicMock(return_value=['fake'])
        self.conv._run_ffmpeg = MagicMock(return_value=True)

    def _failure(self, lines=None, timed_out=False):
        return {'timed_out': timed_out, 'returncode': 1,
                'explanation': '失败', 'lines': lines or [], 'produced': False}

    def test_skips_retry_when_command_has_no_gpu_tokens(self):
        opts = ConvertOptions(use_gpu=True)
        ok = self.conv._retry_with_cpu(
            ['ffmpeg', '-i', 'in.mp4', 'out.mp4'], self._failure(),
            'in.mp4', 'out.mp4', '.mp4', opts, True, None)
        self.assertFalse(ok)
        self.conv._run_ffmpeg.assert_not_called()

    def test_retries_when_gpu_used(self):
        opts = ConvertOptions(use_gpu=True)
        ok = self.conv._retry_with_cpu(
            ['ffmpeg', '-hwaccel', 'cuda', '-i', 'in.mp4', 'out.mp4'],
            self._failure(), 'in.mp4', 'out.mp4', '.mp4', opts, True, None)
        self.assertTrue(ok)
        self.conv._run_ffmpeg.assert_called_once()

    def test_does_not_retry_on_timeout(self):
        opts = ConvertOptions(use_gpu=True)
        ok = self.conv._retry_with_cpu(
            ['ffmpeg', '-hwaccel', 'cuda', '-i', 'in.mp4', 'out.mp4'],
            self._failure(timed_out=True), 'in.mp4', 'out.mp4', '.mp4',
            opts, True, None)
        self.assertFalse(ok)
        self.conv._run_ffmpeg.assert_not_called()

    def test_does_not_retry_on_non_gpu_error(self):
        opts = ConvertOptions(use_gpu=True)
        failure = self._failure(lines=['Permission denied'])
        ok = self.conv._retry_with_cpu(
            ['ffmpeg', '-hwaccel', 'cuda', '-i', 'in.mp4', 'out.mp4'],
            failure, 'in.mp4', 'out.mp4', '.mp4', opts, True, None)
        self.assertFalse(ok)
        self.conv._run_ffmpeg.assert_not_called()


class TestTrimCommandShapeRegression(unittest.TestCase):
    """把「-ss/-t 是输入侧选项」钉进测试，防止按错误评审再改回输出侧。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-shape-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.source = self.dir / 'in.mp4'
        self.source.write_bytes(b'x')
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_ss_t_before_input(self):
        cmd = self.conv.build_command(
            str(self.source), str(self.dir / 'out.mp4'),
            ConvertOptions(start_time='00:00:10.000',
                           trim_duration='00:00:05.000'))
        input_index = cmd.index('-i')
        self.assertLess(cmd.index('-ss'), input_index)
        self.assertLess(cmd.index('-t'), input_index)
        self.assertEqual(cmd.count('-ss'), 1)


if __name__ == '__main__':
    unittest.main()