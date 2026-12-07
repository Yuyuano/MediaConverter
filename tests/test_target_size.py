# -*- coding: utf-8 -*-
"""``core.target_size`` 的回归测试。

验收核心：抽出的纯函数与原 GUI 内联算法 **逐位等价**。这里把原公式原样
内联为 oracle（照抄 ``gui/pages/convert_page.py`` 的历史实现），对一批输入
做对照断言，任何系数 / 截断 / 钳制方式的改动都会被立刻发现。
"""
import unittest

from core.target_size import (
    AUDIO_KBPS,
    MIN_VIDEO_KBPS,
    SIZE_OVERHEAD,
    target_size_to_bitrate,
)


def _oracle(duration_seconds, target_mb, floor_kbps=64):
    """原 gui/pages/convert_page.py 里的内联算法（逐字照抄，作为对照基准）。"""
    target_bits = int((target_mb * 8 * 1024 * 1024) / duration_seconds * 0.9)
    bitrate_k = max(64, target_bits // 1024)
    return max(floor_kbps, bitrate_k)


class TestTargetSizeToBitrate(unittest.TestCase):

    def test_constants_are_the_historic_experience_values(self):
        self.assertEqual(AUDIO_KBPS, 128)
        self.assertEqual(MIN_VIDEO_KBPS, 64)
        self.assertEqual(SIZE_OVERHEAD, 0.9)

    def test_matches_original_formula_on_grid(self):
        """一批典型目标大小 × 时长：结果必须与 oracle 完全相等。"""
        cases = [(target_mb, duration)
                 for target_mb in (1, 10, 50, 100, 10000)
                 for duration in (0.5, 10, 60, 3600)]
        for target_mb, duration in cases:
            with self.subTest(target_mb=target_mb, duration=duration):
                self.assertEqual(
                    target_size_to_bitrate(duration, target_mb),
                    _oracle(duration, target_mb),
                )

    def test_matches_original_formula_on_awkward_floats(self):
        """非整数输入（小数时长 / 小数目标）覆盖 int() 截断与浮点舍入路径。"""
        cases = [
            (3.7, 1.0),
            (0.123, 0.5),
            (59.94, 42.42),
            (1234.5, 2048.25),
            (7200.0, 1.0),
            (0.002, 100000.0),
            (86400.0, 70000.0),
        ]
        for duration, target_mb in cases:
            with self.subTest(duration=duration, target_mb=target_mb):
                self.assertEqual(
                    target_size_to_bitrate(duration, target_mb),
                    _oracle(duration, target_mb),
                )

    def test_truncation_is_bit_exact_not_rounded(self):
        """100MB / 60s 恰好解出 12288k：证明走的是 int() 截断而非四舍五入。"""
        self.assertEqual(target_size_to_bitrate(60.0, 100), 12288)
        self.assertEqual(target_size_to_bitrate(60.0, 100), _oracle(60.0, 100))

    def test_small_target_clamps_to_minimum(self):
        """目标过小（含 0）解出的码率必须钳到 64k，且与 oracle 一致。"""
        cases = [(0, duration) for duration in (0.5, 60, 3600)]
        # 每秒钟只给 1KB 预算 → 解出约 7k，必然触发下限
        cases += [(0.001 * duration, duration) for duration in (1, 10, 60, 3600)]
        for target_mb, duration in cases:
            with self.subTest(target_mb=target_mb, duration=duration):
                value = target_size_to_bitrate(duration, target_mb)
                self.assertEqual(value, MIN_VIDEO_KBPS)
                self.assertEqual(value, _oracle(duration, target_mb))

    def test_non_positive_duration_returns_floor(self):
        """时长 <= 0 不做除法：直接返回下限（GUI 对 0 时长会提前告警返回）。"""
        for duration in (0, 0.0, -0.5, -1, -3600):
            for target_mb in (0.5, 100, 10000):
                with self.subTest(duration=duration, target_mb=target_mb):
                    self.assertEqual(
                        target_size_to_bitrate(duration, target_mb),
                        MIN_VIDEO_KBPS,
                    )
        self.assertEqual(target_size_to_bitrate(0, 100, floor_kbps=256), 256)
        self.assertEqual(target_size_to_bitrate(-10, 100, floor_kbps=1), 1)

    def test_audio_kbps_is_declaration_only(self):
        """音频码率不参与预算扣减（原算法把整份预算都给视频轨）。"""
        for audio in (32, 64, AUDIO_KBPS, 320):
            with self.subTest(audio_kbps=audio):
                self.assertEqual(
                    target_size_to_bitrate(60.0, 100, audio_kbps=audio),
                    _oracle(60.0, 100),
                )
                self.assertEqual(
                    target_size_to_bitrate(10.0, 1, audio_kbps=audio),
                    _oracle(10.0, 1),
                )

    def test_custom_floor_kbps(self):
        """自定义下限：钳制值跟随 floor_kbps，公式本身不变。"""
        self.assertEqual(target_size_to_bitrate(60.0, 0.001, floor_kbps=320), 320)
        self.assertEqual(target_size_to_bitrate(60.0, 0.001, floor_kbps=1), 1)
        self.assertEqual(target_size_to_bitrate(60.0, 0.001, floor_kbps=1, audio_kbps=64), 1)
        # 正常目标不受下限影响，仍与 oracle 等价
        self.assertEqual(target_size_to_bitrate(60.0, 100, floor_kbps=1), _oracle(60.0, 100))
        self.assertEqual(target_size_to_bitrate(60.0, 100, floor_kbps=1), 12288)

    def test_result_is_int_kbps(self):
        for duration, target_mb in ((0.5, 1), (60, 100), (3600, 10000)):
            with self.subTest(duration=duration, target_mb=target_mb):
                self.assertIsInstance(target_size_to_bitrate(duration, target_mb), int)


if __name__ == '__main__':
    unittest.main()
