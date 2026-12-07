#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行时路径（core.paths）测试

重点覆盖「程序目录不可写时回落用户数据目录」——Linux 装到 /usr、macOS 装到
/Applications 时，若不回落会直接启动失败。
"""

import os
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

    def test_last_resort_temp_dir(self):
        """程序目录与用户目录都不可写时退到系统临时目录下的应用子目录"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'ro' / 'app'
            user = Path(tmp) / 'ro-user'
            temp_fallback = Path(tempfile.gettempdir()) / 'MediaConverter'

            def fake_writable(directory: Path) -> bool:
                return Path(directory) == temp_fallback

            with patch.object(paths, 'program_dir', return_value=root), \
                    patch.object(paths, 'user_data_dir', return_value=user), \
                    patch.object(paths, '_ensure_writable', side_effect=fake_writable):
                paths.reset_cache()
                self.assertEqual(paths.data_root(), temp_fallback)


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


if __name__ == '__main__':
    unittest.main()
