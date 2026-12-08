"""core/app_settings.py 单元测试：默认值 / 落盘 / 损坏回退 / 原子写 / 迁移。

只写测试自建临时目录，不碰项目真实的 ``history/``。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from core.app_settings import AppSettings, settings_path  # noqa: E402


class TestAppSettings(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / 'settings.json'

    def test_default_is_close_to_tray_on(self):
        """「关闭窗口时缩小到托盘」默认开启，且还没问过用户。"""
        settings = AppSettings.load(self.path)
        self.assertTrue(settings.close_to_tray)
        self.assertFalse(settings.close_tray_asked)

    def test_missing_file_uses_defaults(self):
        self.assertFalse(self.path.exists())
        settings = AppSettings.load(self.path)
        self.assertTrue(settings.close_to_tray)
        self.assertFalse(settings.close_tray_asked)

    def test_set_and_reload(self):
        settings = AppSettings.load(self.path)
        settings.set_close_to_tray(False)
        loaded = AppSettings.load(self.path)
        self.assertFalse(loaded.close_to_tray)
        self.assertTrue(loaded.close_tray_asked)      # 明确设置过就算问过了
        raw = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertIs(raw['close_to_tray'], False)
        self.assertIs(raw['close_tray_asked'], True)

    def test_set_without_remember(self):
        settings = AppSettings.load(self.path)
        settings.set_close_to_tray(False, remember=False)
        loaded = AppSettings.load(self.path)
        self.assertFalse(loaded.close_to_tray)
        self.assertFalse(loaded.close_tray_asked)     # 下次关闭仍会询问

    def test_mark_asked_persists(self):
        AppSettings.load(self.path).mark_close_tray_asked()
        self.assertTrue(AppSettings.load(self.path).close_tray_asked)
        self.assertTrue(AppSettings.load(self.path).close_to_tray)

    def test_legacy_minimize_key_is_migrated(self):
        """早期未发布版本写的是 minimize_to_tray，读取时迁移到 close_to_tray。"""
        self.path.write_text('{"minimize_to_tray": false}', encoding='utf-8')
        self.assertFalse(AppSettings.load(self.path).close_to_tray)

    def test_corrupt_file_falls_back_to_defaults(self):
        self.path.write_text('{ not json', encoding='utf-8')
        self.assertTrue(AppSettings.load(self.path).close_to_tray)
        # 类型不对（字符串）按默认值处理，不做真值转换
        self.path.write_text('{"close_to_tray": "yes"}', encoding='utf-8')
        self.assertTrue(AppSettings.load(self.path).close_to_tray)
        # 顶层不是对象
        self.path.write_text('[1, 2, 3]', encoding='utf-8')
        self.assertTrue(AppSettings.load(self.path).close_to_tray)

    def test_save_creates_parent_directory(self):
        target = self.dir / 'nested' / 'settings.json'
        AppSettings.load(target).set_close_to_tray(False)
        self.assertTrue(target.is_file())

    def test_save_failure_does_not_raise(self):
        blocker = self.dir / 'blocked'
        blocker.write_text('x', encoding='utf-8')      # 用文件占住目录位置
        settings = AppSettings.load(blocker / 'settings.json')
        settings.set_close_to_tray(False)              # 不可写只告警
        self.assertFalse((blocker / 'settings.json').exists())

    def test_settings_path_lives_under_history(self):
        path = settings_path()
        self.assertEqual(path.name, 'settings.json')
        self.assertEqual(path.parent.name, 'history')


if __name__ == '__main__':
    unittest.main()
