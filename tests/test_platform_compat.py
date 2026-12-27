#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨平台兼容层（core.platform_compat）测试

用例通过 ``patch.object`` 伪造平台标志，因此 Windows / Linux / macOS 三条分支
在任意平台上都能跑（CI 三平台矩阵都会执行同一份用例）。
"""

import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from core import platform_compat as pc


class PlatformConstantTest(unittest.TestCase):
    """平台常量与可执行名"""

    def test_current_platform_is_known(self):
        self.assertIn(pc.current_platform(),
                      (pc.PLATFORM_WINDOWS, pc.PLATFORM_MACOS,
                       pc.PLATFORM_LINUX, pc.PLATFORM_OTHER))

    def test_executable_suffix(self):
        # platform_compat 是唯一平台判断出口：期望值也从同一份平台标志推导，
        # 这样在本机模拟其它平台的套件里仍然成立（不能读 os.name）
        expected = '.exe' if pc.IS_WINDOWS else ''
        self.assertEqual(pc.EXE_SUFFIX, expected)
        self.assertEqual(pc.FFMPEG_EXE, 'ffmpeg' + expected)
        self.assertEqual(pc.FFPROBE_EXE, 'ffprobe' + expected)

    def test_auto_update_only_on_windows(self):
        self.assertEqual(pc.auto_update_supported(), pc.IS_WINDOWS)

    def test_is_posix_is_inverse_of_windows(self):
        self.assertEqual(pc.is_posix(), not pc.is_windows())

    def test_gui_font_family_never_empty(self):
        self.assertTrue(pc.gui_font_family().strip())
        self.assertTrue(pc.monospace_font_family().strip())

    def test_gui_font_family_per_platform(self):
        with patch.object(pc, 'IS_WINDOWS', True), patch.object(pc, 'IS_MACOS', False):
            self.assertIn('Segoe UI', pc.gui_font_family())
        with patch.object(pc, 'IS_WINDOWS', False), patch.object(pc, 'IS_MACOS', True):
            self.assertIn('PingFang SC', pc.gui_font_family())
        with patch.object(pc, 'IS_WINDOWS', False), patch.object(pc, 'IS_MACOS', False):
            self.assertIn('Noto Sans', pc.gui_font_family())


class LibmpvNamesTest(unittest.TestCase):
    """libmpv 运行库文件名：三平台返回值与原先 preview_pipeline 内联逻辑一致"""

    def test_windows_names(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc, 'IS_LINUX', False):
            self.assertEqual(pc.libmpv_names(),
                             ('libmpv-2.dll', 'mpv-2.dll', 'mpv-1.dll'))

    def test_macos_names(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(pc, 'IS_LINUX', False):
            self.assertEqual(pc.libmpv_names(), ('libmpv.dylib',))

    def test_linux_names(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc, 'IS_LINUX', True):
            self.assertEqual(pc.libmpv_names(),
                             ('libmpv.so', 'libmpv.so.2', 'libmpv.so.1'))

    def test_other_platform_falls_back_to_linux_names(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc, 'IS_LINUX', False):
            self.assertEqual(pc.libmpv_names(),
                             ('libmpv.so', 'libmpv.so.2', 'libmpv.so.1'))

    def test_returns_tuple(self):
        self.assertIsInstance(pc.libmpv_names(), tuple)


class SubprocessFlagsTest(unittest.TestCase):
    """子进程标志：Windows 隐藏控制台 / POSIX 不需要"""

    def test_no_window_kwargs_on_windows(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True):
            self.assertEqual(pc.no_window_kwargs(), {'creationflags': 0x08000000})

    def test_no_window_kwargs_on_posix(self):
        with patch.object(pc, 'IS_WINDOWS', False):
            self.assertEqual(pc.no_window_kwargs(), {})

    def test_detached_kwargs_on_windows(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(subprocess, 'DETACHED_PROCESS', 0x8, create=True), \
                patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200, create=True):
            self.assertEqual(pc.detached_kwargs(), {'creationflags': 0x208})

    def test_detached_kwargs_on_posix(self):
        with patch.object(pc, 'IS_WINDOWS', False):
            self.assertEqual(pc.detached_kwargs(), {'start_new_session': True})

    def test_updater_launch_kwargs_on_windows(self):
        """更新器必须用 CREATE_NO_WINDOW，**绝不能**带 DETACHED_PROCESS。

        带 DETACHED_PROCESS 启动的 powershell.exe 会在启动阶段以退出码 0 静默
        退出（不执行脚本、不写日志、不弹窗口），更新器等于完全失效。
        """
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True), \
                patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200, create=True), \
                patch.object(subprocess, 'DETACHED_PROCESS', 0x8, create=True):
            flags = pc.updater_launch_kwargs()['creationflags']
        self.assertEqual(flags, 0x08000200)
        self.assertFalse(flags & 0x8, 'DETACHED_PROCESS 会让 PowerShell 静默退出')

    def test_updater_launch_kwargs_on_posix(self):
        with patch.object(pc, 'IS_WINDOWS', False):
            self.assertEqual(pc.updater_launch_kwargs(), {})

    def test_no_window_new_process_group_kwargs_on_windows(self):
        """F-009：通用「无窗口 + 新进程组」helper 禁用 DETACHED_PROCESS。"""
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True), \
                patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200, create=True), \
                patch.object(subprocess, 'DETACHED_PROCESS', 0x8, create=True):
            kwargs = pc.no_window_new_process_group_kwargs()
        self.assertEqual(kwargs, {'creationflags': 0x08000200})
        self.assertFalse(kwargs['creationflags'] & 0x8,
                         '不能带 DETACHED_PROCESS（会让 PowerShell 静默退出）')

    def test_no_window_new_process_group_kwargs_on_posix(self):
        with patch.object(pc, 'IS_WINDOWS', False):
            self.assertEqual(pc.no_window_new_process_group_kwargs(), {})

    def test_decode_console_output(self):
        self.assertEqual(pc.decode_console_output(b'hello'), 'hello')
        self.assertEqual(pc.decode_console_output(b''), '')
        self.assertEqual(pc.decode_console_output('中文'.encode('utf-8')), '中文')


class OpenPathTest(unittest.TestCase):
    """文件管理器打开 / 定位"""

    def test_open_path_windows_uses_startfile(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc.os, 'startfile', create=True) as startfile:
            self.assertTrue(pc.open_path(r'C:\tmp'))
        startfile.assert_called_once_with(r'C:\tmp')

    def test_open_path_windows_startfile_missing(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc.os, 'startfile', side_effect=OSError('nope'), create=True):
            self.assertFalse(pc.open_path(r'C:\nope'))

    def test_open_path_macos_uses_open(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(pc, '_spawn_detached', return_value=True) as spawn:
            self.assertTrue(pc.open_path('/tmp'))
        spawn.assert_called_once_with(['open', '/tmp'])

    def test_open_path_linux_uses_xdg_open(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc, '_spawn_detached', return_value=False) as spawn:
            self.assertFalse(pc.open_path('/tmp'))
        spawn.assert_called_once_with(['xdg-open', '/tmp'])

    def test_open_path_empty(self):
        self.assertFalse(pc.open_path(''))

    def test_reveal_path_windows_selects_file(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(Path, 'exists', return_value=True), \
                patch.object(pc, '_spawn_detached', return_value=True) as spawn:
            self.assertTrue(pc.reveal_path(r'C:\tmp\a.mp4'))
        self.assertIn('/select,', spawn.call_args[0][0])

    def test_reveal_path_macos_uses_open_r(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(Path, 'exists', return_value=True), \
                patch.object(pc, '_spawn_detached', return_value=True) as spawn:
            self.assertTrue(pc.reveal_path('/tmp/a.mp4'))
        self.assertEqual(spawn.call_args[0][0][:2], ['open', '-R'])

    def test_reveal_path_missing_file_opens_parent(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(Path, 'exists', return_value=False), \
                patch.object(pc, 'open_path', return_value=True) as opened:
            self.assertTrue(pc.reveal_path('/nonexistent/a.mp4'))
        opened.assert_called_once()

    def test_spawn_detached_handles_oserror(self):
        with patch.object(pc.subprocess, 'Popen', side_effect=OSError('boom')):
            self.assertFalse(pc._spawn_detached(['xdg-open', '/tmp']))


class PackageManagerTest(unittest.TestCase):
    """包管理器识别与安装命令"""

    def test_windows_winget(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc.shutil, 'which', side_effect=lambda n: 'winget' if n == 'winget' else None):
            self.assertEqual(pc.package_manager(), 'winget')

    def test_windows_without_winget(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc.shutil, 'which', return_value=None):
            self.assertIsNone(pc.package_manager())

    def test_macos_brew(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(pc.shutil, 'which', side_effect=lambda n: '/opt/homebrew/bin/brew' if n == 'brew' else None):
            self.assertEqual(pc.package_manager(), 'brew')

    def test_linux_detects_apt(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc.shutil, 'which', side_effect=lambda n: '/usr/bin/apt-get' if n == 'apt-get' else None):
            self.assertEqual(pc.package_manager(), 'apt')

    def test_linux_prefers_apt_over_dnf(self):
        def which(name):
            return '/usr/bin/' + name if name in ('apt-get', 'dnf') else None

        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc.shutil, 'which', side_effect=which):
            self.assertEqual(pc.package_manager(), 'apt')

    def test_linux_without_package_manager(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc.shutil, 'which', return_value=None):
            self.assertIsNone(pc.package_manager())

    def test_install_command_winget(self):
        with patch.object(pc, 'package_manager', return_value='winget'):
            command = pc.ffmpeg_install_command()
        self.assertEqual(command[:2], ['winget', 'install'])
        self.assertIn('Gyan.FFmpeg', command)

    def test_install_command_brew(self):
        with patch.object(pc, 'package_manager', return_value='brew'):
            self.assertEqual(pc.ffmpeg_install_command(), ['brew', 'install', 'ffmpeg'])

    def test_install_command_apt(self):
        with patch.object(pc, 'package_manager', return_value='apt'):
            self.assertEqual(pc.ffmpeg_install_command(),
                             ['sudo', 'apt-get', 'install', '-y', 'ffmpeg'])

    def test_install_command_pacman(self):
        with patch.object(pc, 'package_manager', return_value='pacman'):
            self.assertEqual(pc.ffmpeg_install_command(),
                             ['sudo', 'pacman', '-S', '--needed', 'ffmpeg'])

    def test_install_command_without_manager(self):
        with patch.object(pc, 'package_manager', return_value=None):
            self.assertEqual(pc.ffmpeg_install_command(), [])

    def test_install_hint_chinese(self):
        with patch.object(pc, 'package_manager', return_value='brew'):
            hint = pc.ffmpeg_install_hint('zh')
        self.assertIn('brew install ffmpeg', hint)

    def test_install_hint_english(self):
        with patch.object(pc, 'package_manager', return_value='apt'):
            hint = pc.ffmpeg_install_hint('en')
        self.assertIn('Install it with', hint)

    def test_install_hint_without_manager_macos(self):
        with patch.object(pc, 'package_manager', return_value=None), \
                patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True):
            self.assertIn('Homebrew', pc.ffmpeg_install_hint('zh'))

    def test_install_hint_without_manager_linux(self):
        with patch.object(pc, 'package_manager', return_value=None), \
                patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False):
            hint = pc.ffmpeg_install_hint('zh')
        self.assertIn('FFMPEG_PATH', hint)


class SystemDirsTest(unittest.TestCase):
    """各平台 FFmpeg 常见安装目录"""

    def test_windows_dirs(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.dict(os.environ, {'LOCALAPPDATA': r'C:\Users\me\AppData\Local',
                                        'ProgramFiles': r'C:\Program Files',
                                        'USERPROFILE': r'C:\Users\me'}):
            dirs = [str(p) for p in pc.system_ffmpeg_dirs()]
        self.assertTrue(any('WinGet' in d for d in dirs))
        self.assertTrue(any('scoop' in d for d in dirs))
        self.assertTrue(any('chocolatey' in d for d in dirs))

    @staticmethod
    def _posix(paths):
        """把 Path 列表归一化成 POSIX 形式（Windows 上跑 Linux 分支时路径分隔符是 ``\\``）"""
        return [str(p).replace('\\', '/') for p in paths]

    def test_macos_dirs(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True):
            dirs = self._posix(pc.system_ffmpeg_dirs())
        self.assertIn('/opt/homebrew/bin', dirs)
        self.assertIn('/usr/local/bin', dirs)
        self.assertIn('/opt/local/bin', dirs)

    def test_linux_dirs(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False):
            dirs = self._posix(pc.system_ffmpeg_dirs())
        self.assertIn('/usr/bin', dirs)
        self.assertIn('/usr/local/bin', dirs)
        self.assertIn('/snap/bin', dirs)


class BuildHelpersTest(unittest.TestCase):
    """打包 / 命令回显辅助函数"""

    def test_app_executable(self):
        with patch.object(pc, 'EXE_SUFFIX', '.exe'):
            self.assertEqual(pc.app_executable('MediaConverter'), 'MediaConverter.exe')
            self.assertEqual(pc.app_executable('MediaConverter.exe'), 'MediaConverter.exe')
        with patch.object(pc, 'EXE_SUFFIX', ''):
            self.assertEqual(pc.app_executable('MediaConverter'), 'MediaConverter')

    def test_path_sep(self):
        self.assertEqual(pc.path_sep(), os.pathsep)

    def test_shell_join_windows(self):
        with patch.object(pc, 'IS_WINDOWS', True):
            self.assertEqual(pc.shell_join(['ffmpeg', '-i', 'a b.mp4']), 'ffmpeg -i "a b.mp4"')

    def test_shell_join_posix(self):
        with patch.object(pc, 'IS_WINDOWS', False):
            self.assertEqual(pc.shell_join(['ffmpeg', '-i', 'a b.mp4']), "ffmpeg -i 'a b.mp4'")


class LanguageTest(unittest.TestCase):
    """系统语言探测"""

    def test_language_from_locale(self):
        self.assertEqual(pc._language_from_locale('zh_CN.UTF-8'), 'zh')
        self.assertEqual(pc._language_from_locale('zh-Hans-CN'), 'zh')
        self.assertEqual(pc._language_from_locale('en_US.UTF-8'), 'en')
        self.assertEqual(pc._language_from_locale('POSIX'), '')
        self.assertEqual(pc._language_from_locale(''), '')

    def test_user_language_env_override(self):
        with patch.dict(os.environ, {'LANGUAGE': '', 'LC_ALL': '', 'LC_MESSAGES': '',
                                     'LANG': 'zh_CN.UTF-8'}, clear=False):
            self.assertEqual(pc.user_language(), 'zh')

    def test_user_language_falls_back_to_system(self):
        with patch.dict(os.environ, {'LANGUAGE': '', 'LC_ALL': '', 'LC_MESSAGES': '',
                                     'LANG': ''}, clear=False), \
                patch.object(pc, '_windows_ui_language', return_value='zh'), \
                patch.object(pc, 'IS_WINDOWS', True):
            self.assertEqual(pc.user_language(), 'zh')

    def test_user_language_defaults_to_english(self):
        with patch.dict(os.environ, {'LANGUAGE': '', 'LC_ALL': '', 'LC_MESSAGES': '',
                                     'LANG': ''}, clear=False), \
                patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(pc, '_macos_ui_language', return_value=''):
            self.assertEqual(pc.user_language(), 'en')

    def test_windows_ui_language_handles_missing_windll(self):
        with patch.object(pc, 'ctypes', object()):
            self.assertEqual(pc._windows_ui_language(), '')


if __name__ == '__main__':
    unittest.main()
