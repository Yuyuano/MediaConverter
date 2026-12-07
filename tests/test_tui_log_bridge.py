"""tui/log_bridge.py 控制台日志闸门的引用计数与状态恢复。

此前这条逻辑零测试覆盖：`_mute_depth` 只在 `on_unmount` 递减，
嵌套静音、重复恢复、`logging.lastResort` 的往返都靠"看起来对"。
这里把它锁住，避免多实例 / 嵌入场景下静默丢失日志。
"""
import logging
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tui import log_bridge  # noqa: E402


class TestConsoleLoggingMuteRefcount(unittest.TestCase):
    def setUp(self):
        self._last_resort = logging.lastResort
        self._root_level = logging.getLogger().level
        # 从干净状态开始：上一次用例若漏了 restore，会污染本次断言
        log_bridge.restore_console_logging()
        log_bridge.restore_console_logging()

    def tearDown(self):
        log_bridge.restore_console_logging()
        log_bridge.restore_console_logging()
        logging.lastResort = self._last_resort
        logging.getLogger().setLevel(self._root_level)

    def test_mute_restores_previous_last_resort(self):
        """静音期 lastResort 被换成 NullHandler，恢复后必须还原成原对象。"""
        sentinel = logging.NullHandler()
        logging.lastResort = sentinel
        log_bridge.mute_console_logging()
        self.assertIsInstance(logging.lastResort, logging.NullHandler)
        self.assertIsNot(logging.lastResort, sentinel)
        log_bridge.restore_console_logging()
        self.assertIs(logging.lastResort, sentinel)

    def test_nested_mute_requires_matching_restores(self):
        """嵌套静音（两个 App 同进程）必须逐层恢复，不能一次全放。"""
        outer = log_bridge.mute_console_logging()
        self.assertEqual(outer['depth'], 1)
        inner = log_bridge.mute_console_logging()
        self.assertTrue(inner.get('nested'))
        self.assertEqual(inner['depth'], 2)

        log_bridge.restore_console_logging()
        self.assertEqual(log_bridge._mute_depth, 1)
        log_bridge.restore_console_logging()
        self.assertEqual(log_bridge._mute_depth, 0)

    def test_unbalanced_restore_is_safe(self):
        """多余的恢复（深度已为 0）不抛异常、不把计数压成负数。"""
        self.assertEqual(log_bridge._mute_depth, 0)
        log_bridge.restore_console_logging()
        log_bridge.restore_console_logging()
        self.assertEqual(log_bridge._mute_depth, 0)

    def test_console_gate_toggle_returns_previous(self):
        """set_console_enabled 返回旧值，便于调用方按需还原。"""
        previous = log_bridge.set_console_enabled(False)
        try:
            self.assertFalse(log_bridge.is_console_enabled())
        finally:
            log_bridge.set_console_enabled(previous)
        self.assertTrue(log_bridge.is_console_enabled())


if __name__ == '__main__':
    unittest.main()
