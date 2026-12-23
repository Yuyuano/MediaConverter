#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行时路径（core.paths）测试

重点覆盖「程序目录不可写时回落用户数据目录」——Linux 装到 /usr、macOS 装到
/Applications 时，若不回落会直接启动失败。
"""

import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import paths
from core import platform_compat as pc


class ProgramDirTest(unittest.TestCase):
    """程序目录定位"""

    def tearDown(self):
        paths.reset_cache()

    def test_program_dir_source_mode(self):
        """源码运行时是项目根目录（包含 core/ 与 gui/）"""
        root = paths.program_dir()
        self.assertTrue((root / 'core').is_dir())
        self.assertTrue((root / 'gui').is_dir())

    def test_program_dir_frozen_uses_executable(self):
        exe = os.path.join(tempfile.gettempdir(), 'MediaConverter', 'MediaConverter.exe')
        with patch.object(paths.sys, 'frozen', True, create=True), \
                patch.object(paths.sys, 'executable', exe):
            self.assertEqual(paths.program_dir(), Path(tempfile.gettempdir()) / 'MediaConverter')


class DataRootTest(unittest.TestCase):
    """数据根目录：程序目录可写则用程序目录，否则回落"""

    def tearDown(self):
        paths.reset_cache()

    def test_default_is_program_dir(self):
        paths.reset_cache()
        self.assertEqual(paths.data_root(), paths.program_dir())

    def test_fallback_when_program_dir_readonly(self):
        """程序目录不可写（只读安装）时回落用户数据目录"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'usr' / 'share' / 'MediaConverter'
            user = Path(tmp) / 'userdata'

            def fake_writable(directory: Path) -> bool:
                return Path(directory) == user

            with patch.object(paths, 'program_dir', return_value=root), \
                    patch.object(paths, 'user_data_dir', return_value=user), \
                    patch.object(paths, '_ensure_writable', side_effect=fake_writable):
                paths.reset_cache()
                self.assertEqual(paths.data_root(), user)
                # 结果被缓存，不会再探针一次
                self.assertEqual(paths.data_root(), user)

    def _blocked_roots(self, tmp: str):
        """用「同名文件占位」让程序目录 / 用户目录都不可写（不依赖 chmod 权限）。"""
        root = Path(tmp) / 'ro' / 'app'
        user = Path(tmp) / 'ro-user'
        root.parent.mkdir(parents=True, exist_ok=True)
        root.write_text('x', encoding='utf-8')
        user.write_text('x', encoding='utf-8')
        return root, user

    def test_last_resort_private_temp_dir(self):
        """程序目录与用户目录都不可写时：在系统临时目录下创建独占私有目录，不直接用共享临时根"""
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / 'systmp'
            temp_root.mkdir()
            root, user = self._blocked_roots(tmp)
            with patch.object(paths, 'program_dir', return_value=root), \
                    patch.object(paths, 'user_data_dir', return_value=user), \
                    patch.object(paths.tempfile, 'gettempdir', return_value=str(temp_root)):
                paths.reset_cache()
                self.addCleanup(paths.reset_cache)
                first = paths.data_root()
                self.addCleanup(shutil.rmtree, first, True)
                self.assertNotEqual(first, temp_root)
                self.assertEqual(first.parent, temp_root)
                self.assertTrue(first.name.startswith(paths.APP_DIR_NAME))
                self.assertTrue(first.is_dir())
                if not pc.IS_WINDOWS:
                    self.assertEqual(stat.S_IMODE(first.stat().st_mode), 0o700)
                # 进程内稳定：再次调用返回同一目录，不会每次新建
                self.assertEqual(paths.data_root(), first)
                self.assertEqual(
                    [p for p in temp_root.iterdir() if p.is_dir()], [first])

    def test_reuses_safe_legacy_temp_dir(self):
        """旧版固定目录存在且属主 / 权限安全时复用，保留已有数据。"""
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / 'systmp'
            temp_root.mkdir()
            legacy = temp_root / paths.APP_DIR_NAME
            legacy.mkdir(mode=0o700)
            root, user = self._blocked_roots(tmp)
            with patch.object(paths, 'program_dir', return_value=root), \
                    patch.object(paths, 'user_data_dir', return_value=user), \
                    patch.object(paths.tempfile, 'gettempdir', return_value=str(temp_root)):
                paths.reset_cache()
                self.addCleanup(paths.reset_cache)
                self.assertEqual(paths.data_root(), legacy)

    def test_ignores_unsafe_legacy_temp_dir_without_deleting(self):
        """既有固定目录是符号链接时只告警忽略：改落 mkdtemp，且不删除既有目录内容。"""
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / 'systmp'
            temp_root.mkdir()
            outside = Path(tmp) / 'outside'
            outside.mkdir()
            marker = outside / 'keep.txt'
            marker.write_text('keep', encoding='utf-8')
            legacy = temp_root / paths.APP_DIR_NAME
            try:
                legacy.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('当前环境无法创建目录符号链接')
            root, user = self._blocked_roots(tmp)
            with patch.object(paths, 'program_dir', return_value=root), \
                    patch.object(paths, 'user_data_dir', return_value=user), \
                    patch.object(paths.tempfile, 'gettempdir', return_value=str(temp_root)):
                paths.reset_cache()
                self.addCleanup(paths.reset_cache)
                chosen = paths.data_root()
                self.addCleanup(shutil.rmtree, chosen, True)
                self.assertNotEqual(chosen, legacy)
                self.assertEqual(chosen.parent, temp_root)
                self.assertTrue(chosen.name.startswith(paths.APP_DIR_NAME))
                self.assertTrue(marker.is_file(), '不得删除既有不安全目录指向的内容')

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX 权限位语义')
    def test_ignores_world_writable_legacy_temp_dir(self):
        """POSIX 下组 / 其他人可写的既有目录不可信：只告警忽略，不删除。"""
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / 'systmp'
            temp_root.mkdir()
            legacy = temp_root / paths.APP_DIR_NAME
            legacy.mkdir()
            os.chmod(legacy, 0o777)
            root, user = self._blocked_roots(tmp)
            with patch.object(paths, 'program_dir', return_value=root), \
                    patch.object(paths, 'user_data_dir', return_value=user), \
                    patch.object(paths.tempfile, 'gettempdir', return_value=str(temp_root)):
                paths.reset_cache()
                self.addCleanup(paths.reset_cache)
                chosen = paths.data_root()
                self.addCleanup(shutil.rmtree, chosen, True)
                self.assertNotEqual(chosen, legacy)
                self.assertTrue(legacy.is_dir(), '既有目录只告警忽略，不得删除')


class UserDataDirTest(unittest.TestCase):
    """用户数据目录按平台约定"""

    def test_linux_xdg(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.dict(os.environ, {'XDG_DATA_HOME': os.path.join('/home/me/.local/share')}, clear=False):
            self.assertEqual(paths.user_data_dir(),
                             Path('/home/me/.local/share') / paths.APP_DIR_NAME)

    def test_linux_default_without_xdg(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.dict(os.environ, {'XDG_DATA_HOME': ''}, clear=False):
            self.assertEqual(paths.user_data_dir(),
                             Path.home() / '.local' / 'share' / paths.APP_DIR_NAME)

    def test_macos_application_support(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True):
            self.assertEqual(paths.user_data_dir(),
                             Path.home() / 'Library' / 'Application Support' / paths.APP_DIR_NAME)

    def test_windows_localappdata(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.dict(os.environ, {'LOCALAPPDATA': os.path.join(tempfile.gettempdir(), 'local')},
                           clear=False):
            self.assertEqual(paths.user_data_dir(),
                             Path(tempfile.gettempdir()) / 'local' / paths.APP_DIR_NAME)


class RuntimeDirsTest(unittest.TestCase):
    """history/ 与 tmp/ 的创建"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._patch_root = patch.object(paths, 'program_dir', return_value=self.root)
        self._patch_root.start()
        paths.reset_cache()

    def tearDown(self):
        self._patch_root.stop()
        paths.reset_cache()
        self._tmp.cleanup()

    def test_history_dir_created(self):
        directory = paths.history_dir()
        self.assertTrue(directory.is_dir())
        self.assertEqual(directory.parent, self.root)

    def test_tmp_dir_created(self):
        directory = paths.tmp_dir()
        self.assertTrue(directory.is_dir())
        self.assertEqual(directory.parent, self.root)

    def test_tmp_dir_falls_back_to_history(self):
        """tmp/ 建不出来时退到 history/"""
        real_mkdir = Path.mkdir

        def fake_mkdir(self, *args, **kwargs):
            if self.name == 'tmp':
                raise OSError('read-only')
            return real_mkdir(self, *args, **kwargs)

        with patch.object(Path, 'mkdir', fake_mkdir):
            self.assertEqual(paths.tmp_dir(), paths.history_dir())

    def test_tmp_dir_final_fallback_is_private(self):
        """data_root 下建不了 tmp 且 history 不可写时：落到应用私有临时目录，不返回共享临时根"""
        temp_root = self.root / 'systmp'
        temp_root.mkdir()
        blocker = self.root / 'blocked-root'
        blocker.write_text('x', encoding='utf-8')
        with patch.object(paths, 'data_root', return_value=blocker), \
                patch.object(paths.tempfile, 'gettempdir', return_value=str(temp_root)):
            result = paths.tmp_dir()
        self.assertTrue(result.is_dir())
        self.assertNotEqual(result, temp_root)
        self.assertEqual(result.name, 'tmp')
        self.assertNotEqual(result.parent, temp_root)   # 位于独占私有子目录下
        self.assertTrue(paths.is_within_directory(result, temp_root))


if __name__ == '__main__':
    unittest.main()
