#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFmpeg 来源探测与 winget 自动安装（core.ffmpeg_setup）测试

全部用例通过 mock 隔离真实环境：不真的调用 winget、不写项目 history/、
不依赖本机是否安装 FFmpeg。
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core import ffmpeg_setup  # noqa: E402
from core import platform_compat as pc  # noqa: E402


class TestCandidates(unittest.TestCase):
    """候选路径优先级与来源"""

    def test_env_candidate_accepts_dir_and_file(self):
        """FFMPEG_PATH 既支持目录也支持可执行文件"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / ffmpeg_setup.FFMPEG_EXE
            exe.write_bytes(b'')
            with patch.dict(os.environ, {'FFMPEG_PATH': tmp}, clear=False):
                self.assertEqual(ffmpeg_setup.env_candidate(), str(exe))
            with patch.dict(os.environ, {'FFMPEG_PATH': str(exe)}, clear=False):
                self.assertEqual(ffmpeg_setup.env_candidate(), str(exe))

    def test_env_candidate_missing(self):
        """FFMPEG_PATH 指向不存在的路径时返回 None"""
        with patch.dict(os.environ, {'FFMPEG_PATH': 'C:/definitely/not/here'}, clear=False):
            self.assertIsNone(ffmpeg_setup.env_candidate())
        with patch.dict(os.environ, {'FFMPEG_PATH': ''}, clear=False):
            self.assertIsNone(ffmpeg_setup.env_candidate())

    def test_candidate_order_env_system_bundled(self):
        """顺序必须是 env → 本机 → 内置"""
        with patch.object(ffmpeg_setup, 'env_candidate', return_value='/env/ffmpeg'), \
                patch.object(ffmpeg_setup, 'system_candidates', return_value=['/sys/ffmpeg']), \
                patch.object(ffmpeg_setup, 'bundled_candidates', return_value=['/bundled/ffmpeg']):
            self.assertEqual(
                ffmpeg_setup.candidate_paths(),
                ['/env/ffmpeg', '/sys/ffmpeg', '/bundled/ffmpeg'],
            )

    def test_bundled_candidates_include_app_dir(self):
        """内置候选包含程序目录与 ffmpeg 子目录"""
        with patch.object(ffmpeg_setup, 'program_dir', return_value=Path('C:/app')):
            candidates = ffmpeg_setup.bundled_candidates()
        self.assertIn(str(Path('C:/app') / ffmpeg_setup.FFMPEG_EXE), candidates)
        self.assertIn(str(Path('C:/app') / 'ffmpeg' / ffmpeg_setup.FFMPEG_EXE), candidates)

    def test_system_candidates_include_winget_links(self):
        """WinGet Links 是安装后无需刷新 PATH 也能找到的关键位置（仅 Windows）"""
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {'LOCALAPPDATA': tmp, 'ProgramFiles': tmp}, clear=False), \
                    patch.object(pc, 'IS_WINDOWS', True):
                candidates = ffmpeg_setup.system_candidates()
        self.assertTrue(any('WinGet' in c and 'Links' in c for c in candidates))

    def test_system_candidates_macos_homebrew(self):
        """macOS 上 Homebrew 目录必须在候选里（PATH 未刷新也能找到）"""
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(pc.shutil, 'which', return_value=None):
            candidates = [c.replace('\\', '/') for c in ffmpeg_setup.system_candidates()]
        self.assertTrue(any('/opt/homebrew/bin' in c for c in candidates))
        self.assertTrue(any('/usr/local/bin' in c for c in candidates))

    def test_system_candidates_linux_dirs(self):
        """Linux 上 /usr/bin、/snap/bin 等目录必须在候选里"""
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc.shutil, 'which', return_value=None):
            candidates = [c.replace('\\', '/') for c in ffmpeg_setup.system_candidates()]
        self.assertTrue(any(c.startswith('/usr/bin/') for c in candidates))
        self.assertTrue(any(c.startswith('/snap/bin/') for c in candidates))

    def test_find_ffprobe_near_sibling(self):
        """优先取与 ffmpeg 同目录的 ffprobe"""
        with tempfile.TemporaryDirectory() as tmp:
            ffmpeg = Path(tmp) / ffmpeg_setup.FFMPEG_EXE
            probe = Path(tmp) / ffmpeg_setup.FFPROBE_EXE
            ffmpeg.write_bytes(b'')
            probe.write_bytes(b'')
            self.assertEqual(ffmpeg_setup.find_ffprobe_near(str(ffmpeg)), str(probe))

    def test_find_ffprobe_near_missing(self):
        """同目录没有 ffprobe 时回退 PATH（这里 patch 成 None）"""
        with patch('shutil.which', return_value=None):
            self.assertIsNone(ffmpeg_setup.find_ffprobe_near('/no/such/ffmpeg'))


class TestDetect(unittest.TestCase):
    """detect_ffmpeg 的来源判定"""

    def test_detect_env(self):
        with patch.object(ffmpeg_setup, 'env_candidate', return_value='/env/ffmpeg'), \
                patch.object(ffmpeg_setup, 'find_ffprobe_near', return_value='/env/ffprobe'):
            result = ffmpeg_setup.detect_ffmpeg()
        self.assertEqual(result['source'], ffmpeg_setup.SOURCE_ENV)
        self.assertEqual(result['path'], '/env/ffmpeg')
        self.assertEqual(result['ffprobe'], '/env/ffprobe')

    def test_detect_system(self):
        with patch.object(ffmpeg_setup, 'env_candidate', return_value=None), \
                patch.object(ffmpeg_setup, 'system_candidates', return_value=['/sys/ffmpeg']), \
                patch.object(ffmpeg_setup, '_is_ffmpeg_file', return_value=True), \
                patch.object(ffmpeg_setup, 'find_ffprobe_near', return_value='/sys/ffprobe'):
            result = ffmpeg_setup.detect_ffmpeg()
        self.assertEqual(result['source'], ffmpeg_setup.SOURCE_SYSTEM)
        self.assertEqual(result['path'], '/sys/ffmpeg')

    def test_detect_bundled(self):
        with patch.object(ffmpeg_setup, 'env_candidate', return_value=None), \
                patch.object(ffmpeg_setup, 'system_candidates', return_value=['/sys/ffmpeg']), \
                patch.object(ffmpeg_setup, 'bundled_candidates', return_value=['/bundled/ffmpeg']), \
                patch.object(ffmpeg_setup, '_is_ffmpeg_file',
                             side_effect=lambda p: Path(p) == Path('/bundled/ffmpeg')), \
                patch.object(ffmpeg_setup, 'find_ffprobe_near', return_value='/bundled/ffprobe'):
            result = ffmpeg_setup.detect_ffmpeg()
        self.assertEqual(result['source'], ffmpeg_setup.SOURCE_BUNDLED)

    def test_detect_none(self):
        with patch.object(ffmpeg_setup, 'env_candidate', return_value=None), \
                patch.object(ffmpeg_setup, 'system_candidates', return_value=[]), \
                patch.object(ffmpeg_setup, 'bundled_candidates', return_value=[]), \
                patch.object(ffmpeg_setup, 'winget_available', return_value=True):
            result = ffmpeg_setup.detect_ffmpeg()
        self.assertIsNone(result['source'])
        self.assertIsNone(result['path'])
        self.assertTrue(result['winget'])


class TestWinget(unittest.TestCase):
    """winget 可用性与安装命令"""

    def test_winget_command(self):
        command = ffmpeg_setup.winget_install_command()
        self.assertEqual(command[0], 'winget')
        self.assertIn('--id', command)
        self.assertIn(ffmpeg_setup.WINGET_PACKAGE_ID, command)
        for flag in ('--exact', '--source', '--accept-package-agreements',
                     '--accept-source-agreements', '--silent'):
            self.assertIn(flag, command)
        # 固定只用官方 winget 源（防第三方源提供同名包）
        self.assertEqual(command[command.index('--source') + 1], 'winget')

    def test_winget_command_uses_resolved_executable(self):
        command = ffmpeg_setup.winget_install_command('C:/WindowsApps/winget.exe')
        self.assertEqual(command[0], 'C:/WindowsApps/winget.exe')

    def test_winget_available(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, '_winget_absolute_candidates', return_value=[]), \
                patch('shutil.which',
                      return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'):
            self.assertTrue(ffmpeg_setup.winget_available())
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, '_winget_absolute_candidates', return_value=[]), \
                patch('shutil.which', return_value=None):
            self.assertFalse(ffmpeg_setup.winget_available())

    def test_winget_available_false_on_posix(self):
        """非 Windows 平台即便 PATH 里有个叫 winget 的东西也不该认（仅 Windows 语义）"""
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch('shutil.which', return_value='/usr/bin/winget'):
            self.assertFalse(ffmpeg_setup.winget_available())

    def test_winget_prefers_absolute_windowsapps_path(self):
        """优先解析 %LOCALAPPDATA%\\Microsoft\\WindowsApps\\winget.exe 绝对路径"""
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / 'Microsoft' / 'WindowsApps'
            local.mkdir(parents=True)
            exe = local / 'winget.exe'
            exe.write_bytes(b'')
            with patch.object(pc, 'IS_WINDOWS', True), \
                    patch.dict(os.environ, {'LOCALAPPDATA': tmp}, clear=False), \
                    patch('shutil.which', return_value='C:/evil/winget.exe'):
                self.assertEqual(ffmpeg_setup.winget_executable(), str(exe))

    def test_winget_rejects_untrusted_path_fallback(self):
        """PATH 回退只接受系统管理的 WindowsApps / WinGet\\Links 路径"""
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, '_winget_absolute_candidates', return_value=[]), \
                patch('shutil.which', return_value='C:/evil/winget.exe'):
            self.assertIsNone(ffmpeg_setup.winget_executable())
            self.assertFalse(ffmpeg_setup.winget_available())
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, '_winget_absolute_candidates', return_value=[]), \
                patch('shutil.which',
                      return_value='C:/Users/Test/AppData/Local/Microsoft/WinGet/Links/winget.exe'):
            self.assertTrue(ffmpeg_setup.winget_available())

    def test_winget_dirs_skip_empty_localappdata(self):
        """LOCALAPPDATA 为空时不能拼出相对路径（Path('') / 'Microsoft' / ...）"""
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.dict(os.environ, {'LOCALAPPDATA': '', 'ProgramFiles': ''}, clear=False):
            self.assertEqual(ffmpeg_setup.winget_link_dirs(), [])
            self.assertIsNone(ffmpeg_setup.winget_package_dir())
            self.assertEqual(ffmpeg_setup._winget_absolute_candidates(), [])
            candidates = ffmpeg_setup.system_candidates()
        self.assertFalse(any('WinGet' in c and not os.path.isabs(c) for c in candidates))

    @patch('subprocess.Popen')
    def test_install_success_streams_logs(self, mock_popen):
        process = MagicMock()
        process.stdout = iter(['Installing...\n', 'done\n'])
        process.wait.return_value = 0
        mock_popen.return_value = process
        logs = []
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'), \
                patch.object(ffmpeg_setup, 'detect_ffmpeg',
                             return_value={'path': 'C:/ffmpeg/bin/ffmpeg.exe'}):
            ok = ffmpeg_setup.install_ffmpeg_via_winget(on_log=logs.append)
        self.assertTrue(ok)
        self.assertTrue(any('Installing' in line for line in logs))
        self.assertTrue(any('winget 安装完成' in line for line in logs))
        command = mock_popen.call_args.args[0]
        self.assertEqual(
            command[0], 'C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe')
        self.assertIn('--source', command)

    @patch('subprocess.Popen')
    def test_install_returns_false_when_ffmpeg_still_missing(self, mock_popen):
        """winget 退出码 0 但探测不到 FFmpeg：不能报成功（需重启 / 手动配置）"""
        process = MagicMock()
        process.stdout = iter(['done\n'])
        process.wait.return_value = 0
        mock_popen.return_value = process
        logs = []
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'), \
                patch.object(ffmpeg_setup, 'detect_ffmpeg', return_value={'path': None}):
            ok = ffmpeg_setup.install_ffmpeg_via_winget(on_log=logs.append)
        self.assertFalse(ok)
        self.assertTrue(any('未探测到 FFmpeg' in line for line in logs))

    @patch('subprocess.Popen')
    def test_install_cancel_terminates_tree(self, mock_popen):
        """cancel 置位后中止安装并收割进程"""
        process = MagicMock()
        process.stdout = iter([])
        process.wait.return_value = 0
        mock_popen.return_value = process
        cancel = threading.Event()
        cancel.set()
        logs = []
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'), \
                patch.object(ffmpeg_setup, 'detect_ffmpeg') as detect:
            ok = ffmpeg_setup.install_ffmpeg_via_winget(
                on_log=logs.append, timeout=5, cancel=cancel)
        self.assertFalse(ok)
        self.assertTrue(any('已取消' in line for line in logs))
        detect.assert_not_called()

    @patch('subprocess.Popen')
    def test_install_timeout_ignores_blocked_stdout(self, mock_popen):
        """输出管道被阻塞（不产出 EOF）时整体超时仍然生效并终止进程树"""
        release = threading.Event()

        class _BlockingStream:
            def __iter__(self):
                release.wait(5)
                return iter(())

            def close(self):
                release.set()

        process = MagicMock()
        process.stdout = _BlockingStream()
        process.wait.return_value = 0
        mock_popen.return_value = process
        logs = []
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'), \
                patch.object(ffmpeg_setup, 'detect_ffmpeg') as detect:
            ok = ffmpeg_setup.install_ffmpeg_via_winget(on_log=logs.append, timeout=0.3)
        release.set()
        self.assertFalse(ok)
        self.assertTrue(any('超时' in line for line in logs))
        detect.assert_not_called()

    @patch('subprocess.Popen')
    def test_install_failure_returncode(self, mock_popen):
        process = MagicMock()
        process.stdout = iter(['error'])
        process.wait.return_value = 1
        mock_popen.return_value = process
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'):
            self.assertFalse(ffmpeg_setup.install_ffmpeg_via_winget())

    @patch('subprocess.Popen')
    def test_install_timeout_kills_process(self, mock_popen):
        process = MagicMock()
        process.stdout = iter([])
        process.wait.side_effect = subprocess.TimeoutExpired('winget', 1)
        mock_popen.return_value = process
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'):
            self.assertFalse(ffmpeg_setup.install_ffmpeg_via_winget(timeout=1))
        process.kill.assert_called_once()

    @patch('subprocess.Popen')
    def test_install_launch_flags_come_from_platform_compat(self, mock_popen):
        """F-009：winget 启动参数经 platform_compat helper，不在业务层拼 CREATE_*。"""
        process = MagicMock()
        process.stdout = iter(['done\n'])
        process.wait.return_value = 0
        mock_popen.return_value = process
        with patch.object(pc, 'no_window_new_process_group_kwargs',
                          wraps=pc.no_window_new_process_group_kwargs) as helper, \
                patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True), \
                patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200, create=True), \
                patch.object(subprocess, 'DETACHED_PROCESS', 0x8, create=True), \
                patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'), \
                patch.object(ffmpeg_setup, 'detect_ffmpeg',
                             return_value={'path': 'C:/ffmpeg/bin/ffmpeg.exe'}):
            ok = ffmpeg_setup.install_ffmpeg_via_winget()
        self.assertTrue(ok)
        helper.assert_called_once_with()
        flags = mock_popen.call_args.kwargs.get('creationflags', 0)
        self.assertEqual(flags, 0x08000200)
        self.assertFalse(flags & 0x8, 'winget 不能带 DETACHED_PROCESS')

    def test_install_without_winget(self):
        with patch.object(ffmpeg_setup, 'winget_available', return_value=False):
            self.assertFalse(ffmpeg_setup.install_ffmpeg_via_winget())

    def test_install_popen_error(self):
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(ffmpeg_setup, 'winget_executable',
                             return_value='C:/Users/Test/AppData/Local/Microsoft/WindowsApps/winget.exe'), \
                patch('subprocess.Popen', side_effect=OSError('no winget')):
            self.assertFalse(ffmpeg_setup.install_ffmpeg_via_winget())


class TestPromptState(unittest.TestCase):
    """安装询问只提醒一次（状态持久化）"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state_path = Path(self._tmp.name) / 'ffmpeg_setup.json'
        patcher = patch.object(ffmpeg_setup, 'state_file', return_value=self.state_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_state(self):
        self.assertFalse(ffmpeg_setup.load_prompt_state().get('asked'))

    def test_mark_prompted_persists_choice(self):
        ffmpeg_setup.mark_prompted('skipped')
        state = json.loads(self.state_path.read_text(encoding='utf-8'))
        self.assertTrue(state['asked'])
        self.assertEqual(state['choice'], 'skipped')
        self.assertIn('at', state)

    def test_reset_prompt_state(self):
        ffmpeg_setup.mark_prompted('install')
        self.assertTrue(self.state_path.exists())
        ffmpeg_setup.reset_prompt_state()
        self.assertFalse(self.state_path.exists())
        self.assertFalse(ffmpeg_setup.load_prompt_state().get('asked'))

    def test_should_prompt_when_missing_and_winget(self):
        with patch.object(ffmpeg_setup, 'detect_ffmpeg',
                          return_value={'path': None, 'winget': True}):
            self.assertTrue(ffmpeg_setup.should_prompt_install())
            ffmpeg_setup.mark_prompted('skipped')
            self.assertFalse(ffmpeg_setup.should_prompt_install(), '只应询问一次')

    def test_should_not_prompt_when_ffmpeg_found(self):
        with patch.object(ffmpeg_setup, 'detect_ffmpeg',
                          return_value={'path': 'C:/ffmpeg.exe', 'winget': True}):
            self.assertFalse(ffmpeg_setup.should_prompt_install())

    def test_should_not_prompt_without_winget(self):
        with patch.object(ffmpeg_setup, 'detect_ffmpeg',
                          return_value={'path': None, 'winget': False}):
            self.assertFalse(ffmpeg_setup.should_prompt_install())

    def test_corrupted_state_treated_as_unasked(self):
        self.state_path.write_text('not json', encoding='utf-8')
        self.assertFalse(ffmpeg_setup.load_prompt_state().get('asked'))


class TestDescribe(unittest.TestCase):
    """缺少 FFmpeg 时的提示文案"""

    def test_describe_mentions_winget_when_available(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, 'winget_available', return_value=True):
            text = ffmpeg_setup.describe_unavailable()
        self.assertIn('winget', text)

    def test_describe_without_winget(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, 'winget_available', return_value=False):
            text = ffmpeg_setup.describe_unavailable()
        # 文案里的可执行名必须来自 platform_compat（Windows 为 ffmpeg.exe），
        # 不能再硬编码字符串——否则 POSIX CI 上（IS_WINDOWS 被 patch）会失败。
        self.assertIn(pc.FFMPEG_EXE, text)

    def test_describe_macos_brew(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(pc, 'package_manager', return_value='brew'):
            text = ffmpeg_setup.describe_unavailable()
        self.assertIn('brew install ffmpeg', text)

    def test_describe_linux_apt(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', False), \
                patch.object(pc, 'package_manager', return_value='apt'):
            text = ffmpeg_setup.describe_unavailable()
        self.assertIn('apt-get install', text)
        self.assertIn('FFMPEG_PATH', text)


class TestPlatformInstallHelpers(unittest.TestCase):
    """跨平台安装辅助：自动安装仅在 Windows 提供，其它平台给命令提示"""

    def test_install_supported_windows_with_winget(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, 'winget_available', return_value=True):
            self.assertTrue(ffmpeg_setup.install_supported())

    def test_install_supported_false_on_posix(self):
        with patch.object(ffmpeg_setup, 'winget_available', return_value=True), \
                patch.object(pc, 'IS_WINDOWS', False):
            self.assertFalse(ffmpeg_setup.install_supported())

    def test_install_hint_available_posix_always(self):
        with patch.object(pc, 'IS_WINDOWS', False):
            self.assertTrue(ffmpeg_setup.install_hint_available())

    def test_install_hint_available_windows_needs_winget(self):
        with patch.object(pc, 'IS_WINDOWS', True), \
                patch.object(ffmpeg_setup, 'winget_available', return_value=False):
            self.assertFalse(ffmpeg_setup.install_hint_available())

    def test_install_command_text_macos(self):
        with patch.object(pc, 'IS_WINDOWS', False), \
                patch.object(pc, 'IS_MACOS', True), \
                patch.object(pc, 'package_manager', return_value='brew'):
            self.assertEqual(ffmpeg_setup.install_command_text(), 'brew install ffmpeg')

    def test_install_command_text_without_manager(self):
        with patch.object(pc, 'package_manager', return_value=None):
            self.assertEqual(ffmpeg_setup.install_command_text(), '')

    def test_detect_result_exposes_install_hint(self):
        """探测结果要给 UI 提供 install_hint 标记（决定是否弹一次提示）"""
        with patch.object(ffmpeg_setup, 'env_candidate', return_value=None), \
                patch.object(ffmpeg_setup, 'system_candidates', return_value=[]), \
                patch.object(ffmpeg_setup, 'bundled_candidates', return_value=[]), \
                patch.object(pc, 'IS_WINDOWS', False):
            result = ffmpeg_setup.detect_ffmpeg()
        self.assertIn('install_hint', result)
        self.assertTrue(result['install_hint'])

    def test_should_prompt_on_linux_without_winget(self):
        """Linux/macOS 没有 winget 也应该弹一次「怎么装 FFmpeg」的提示"""
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(ffmpeg_setup, 'state_file',
                              return_value=Path(tmp) / 'state.json'):
                with patch.object(ffmpeg_setup, 'detect_ffmpeg',
                                  return_value={'path': None, 'winget': False,
                                                'install_hint': True}):
                    self.assertTrue(ffmpeg_setup.should_prompt_install())
                    ffmpeg_setup.mark_prompted('skipped')
                    self.assertFalse(ffmpeg_setup.should_prompt_install())


if __name__ == '__main__':
    unittest.main()
