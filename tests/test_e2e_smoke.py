#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实 FFmpeg 冒烟脚本（scripts/e2e_smoke.py）的静态契约与健壮性。

脚本本身需要真实 ffmpeg，不进 CI 执行；这里只锁两件事：
1. 能干净导入（不留导入期副作用）；
2. 没有 FFmpeg 时**优雅退出**而不是抛栈。
"""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

import e2e_smoke  # noqa: E402


class TestE2ESmokeHelpers(unittest.TestCase):
    def setUp(self):
        e2e_smoke.FAILED.clear()

    def tearDown(self):
        e2e_smoke.FAILED.clear()

    def test_check_marks_pass(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            passed = e2e_smoke.check('某检查', True, '细节')
        self.assertTrue(passed)
        self.assertIn('[PASS]', buffer.getvalue())
        self.assertIn('细节', buffer.getvalue())
        self.assertEqual(e2e_smoke.FAILED, [])

    def test_check_records_failure(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            passed = e2e_smoke.check('坏检查', False, '原因')
        self.assertFalse(passed)
        self.assertIn('[FAIL]', buffer.getvalue())
        self.assertEqual(e2e_smoke.FAILED, ['坏检查'])

    def test_ffmpeg_helpers_are_defined(self):
        """脚本依赖的辅助函数都在（防止重构后 main 里 NameError）。"""
        for name in ('check', 'main', '_ffmpeg', '_make_inputs', '_convert'):
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(e2e_smoke, name)))


class TestE2ESmokeWithoutFFmpeg(unittest.TestCase):
    def setUp(self):
        e2e_smoke.FAILED.clear()

    def tearDown(self):
        e2e_smoke.FAILED.clear()

    def test_main_exits_cleanly_when_ffmpeg_missing(self):
        """没有 FFmpeg 时返回 1 并给中文提示，不抛异常。"""

        class _NoFFmpeg:
            ffmpeg_path = None

            def init(self):
                return False

        buffer = io.StringIO()
        with patch.object(e2e_smoke, 'MediaConverter', return_value=_NoFFmpeg()), \
                contextlib.redirect_stdout(buffer):
            code = e2e_smoke.main()
        self.assertEqual(code, 1)
        self.assertIn('FFmpeg 不可用', buffer.getvalue())


if __name__ == '__main__':
    unittest.main()
