"""tui/log_bridge.py 控制台日志闸门的引用计数与状态恢复。

此前这条逻辑零测试覆盖：`_mute_depth` 只在 `on_unmount` 递减，
嵌套静音、重复恢复、`logging.lastResort` 的往返都靠"看起来对"。
这里把它锁住，避免多实例 / 嵌入场景下静默丢失日志。
"""
import logging
import os
import sys
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest.mock import patch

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


class TestLogLevel(unittest.TestCase):
    """install_tui_logging：默认 INFO，仅 MEDIACONVERTER_DEBUG=1 时 DEBUG（与 main.py 对齐）"""

    def setUp(self):
        self._root = logging.getLogger()
        self._before_handlers = list(self._root.handlers)
        self._before_level = self._root.level
        self._last_resort = logging.lastResort
        self._app_logger = logging.getLogger('MediaConverter')
        self._app_logger_level = self._app_logger.level
        self._app_logger.setLevel(logging.NOTSET)
        self._console_enabled = log_bridge.is_console_enabled()
        log_bridge.set_console_enabled(False)
        # 清掉其它用例 / 入口遗留的 RotatingFileHandler，保证 log_file 生效
        self._removed_handlers = []
        for handler in list(self._root.handlers):
            if isinstance(handler, RotatingFileHandler):
                self._root.removeHandler(handler)
                self._removed_handlers.append(handler)
        self._tmp = tempfile.TemporaryDirectory()
        self._log_path = Path(self._tmp.name) / 'converter.log'

    def tearDown(self):
        for handler in list(self._root.handlers):
            if handler not in self._before_handlers:
                self._root.removeHandler(handler)
                try:
                    handler.close()
                except (OSError, ValueError):
                    pass
        for handler in self._removed_handlers:
            if handler not in self._root.handlers:
                self._root.addHandler(handler)
        self._root.setLevel(self._before_level)
        self._app_logger.setLevel(self._app_logger_level)
        logging.lastResort = self._last_resort
        log_bridge.set_console_enabled(self._console_enabled)
        self._tmp.cleanup()

    def _install(self, debug_value=None, level=logging.INFO):
        """在指定 MEDIACONVERTER_DEBUG 环境下安装日志并返回 root"""
        overrides = {} if debug_value is None else {log_bridge.DEBUG_ENV: debug_value}
        with patch.dict(os.environ, overrides, clear=False):
            if debug_value is None:
                os.environ.pop(log_bridge.DEBUG_ENV, None)
            return log_bridge.install_tui_logging(
                log_file=self._log_path, level=level)

    def _file_handler(self, root):
        for handler in root.handlers:
            if isinstance(handler, RotatingFileHandler):
                return handler
        return None

    def _console_handler(self, root):
        for handler in root.handlers:
            if (isinstance(handler, logging.StreamHandler)
                    and not isinstance(handler, logging.FileHandler)
                    and handler.stream is log_bridge.get_console_stream()):
                return handler
        return None

    def _log_and_read(self, root) -> str:
        """写 DEBUG + INFO 两条记录并读回落盘文件"""
        handler = self._file_handler(root)
        self.assertIsNotNone(handler)
        logger = logging.getLogger('MediaConverter')
        logger.debug('debug-marker')
        logger.info('info-marker')
        handler.flush()
        return self._log_path.read_text(encoding='utf-8')

    def test_default_level_is_info_and_file_handler_follows_root(self):
        """默认 root=INFO：DEBUG 不落盘；文件 handler 为 NOTSET（跟随 root）"""
        root = self._install(None)
        self.assertEqual(root.level, logging.INFO)
        file_handler = self._file_handler(root)
        self.assertIsNotNone(file_handler)
        self.assertEqual(file_handler.level, logging.NOTSET,
                         '文件 handler 必须跟随 root 级别')
        console_handler = self._console_handler(root)
        self.assertIsNotNone(console_handler)
        self.assertEqual(console_handler.level, logging.INFO, '控制台默认级别不变')

        text = self._log_and_read(root)
        self.assertIn('info-marker', text)
        self.assertNotIn('debug-marker', text,
                         '默认 INFO 不应把 DEBUG 写进 history/converter.log')

    def test_debug_env_enables_debug_level(self):
        """MEDIACONVERTER_DEBUG=1：root 降到 DEBUG，DEBUG 落盘"""
        root = self._install('1')
        self.assertEqual(root.level, logging.DEBUG)
        with patch.dict(os.environ, {log_bridge.DEBUG_ENV: '1'}):
            self.assertEqual(log_bridge.root_log_level(), logging.DEBUG)
        text = self._log_and_read(root)
        self.assertIn('info-marker', text)
        self.assertIn('debug-marker', text)

    def test_only_exact_one_enables_debug(self):
        """只认精确值 '1'；true / yes / 0 / 空串都保持 INFO"""
        for value in ('true', 'yes', '0', '', 'ON'):
            with self.subTest(value=value):
                root = self._install(value)
                self.assertEqual(root.level, logging.INFO, value)

    def test_console_handler_level_follows_argument(self):
        """控制台 handler 级别由 level 参数决定，不随 root DEBUG 变化"""
        root = self._install('1', level=logging.WARNING)
        self.assertEqual(root.level, logging.DEBUG)
        console_handler = self._console_handler(root)
        self.assertIsNotNone(console_handler)
        self.assertEqual(console_handler.level, logging.WARNING)
        self.assertEqual(self._file_handler(root).level, logging.NOTSET)


if __name__ == '__main__':
    unittest.main()
