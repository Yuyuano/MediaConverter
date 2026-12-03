#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打包脚本（build.py）多 UI 支持测试

只校验参数生成与命令行解析，不真正调用 PyInstaller（也不需要安装它）。
"""

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import build  # noqa: E402


def _args(ui: str, binaries=None) -> list:
    return build.pyinstaller_args(ui, binaries if binaries is not None else [])


class TestPyInstallerArgs(unittest.TestCase):
    """GUI / TUI 的打包参数差异"""

    def test_gui_entrypoint_and_windowed(self):
        args = _args('gui')
        self.assertIn('main.py', args)
        self.assertIn('--windowed', args)
        self.assertIn('--name=MediaConverter', args)
        self.assertIn('--add-data=ico;ico', args)
        self.assertEqual(args[0], 'main.py')

    def test_tui_entrypoint_is_console(self):
        args = _args('tui')
        self.assertIn('tui.py', args)
        self.assertEqual(args[0], 'tui.py')
        self.assertIn('--name=MediaConverterTUI', args)
        self.assertNotIn('--windowed', args)

    def test_tui_collects_textual_assets(self):
        args = _args('tui')
        self.assertIn('--collect-all=textual', args)
        self.assertIn('--collect-all=rich', args)
        self.assertNotIn('--add-data=gui/styles;gui/styles', args)

    def test_common_flags(self):
        for ui in ('gui', 'tui'):
            args = _args(ui)
            self.assertIn('--clean', args)
            self.assertIn('--noconfirm', args)

    def test_binaries_appended(self):
        binaries = [('C:/ffmpeg/ffmpeg.exe', '.'), ('C:/ffmpeg/avcodec.dll', '.')]
        args = _args('tui', binaries)
        self.assertIn('--add-binary=C:/ffmpeg/ffmpeg.exe;.', args)
        self.assertIn('--add-binary=C:/ffmpeg/avcodec.dll;.', args)

    def test_invalid_ui_rejected(self):
        with self.assertRaises(ValueError):
            build.pyinstaller_args('unknown')

    def test_build_importable_without_pyinstaller(self):
        """PyInstaller 必须是延迟导入，build.py 才能被测试/工具 import"""
        source = (ROOT / 'build.py').read_text(encoding='utf-8')
        self.assertIn('import PyInstaller.__main__', source)
        # 顶层不应出现 import PyInstaller
        tree_source = source.split('def build_ui')[0]
        self.assertNotIn('import PyInstaller.__main__', tree_source)


class TestParseArgs(unittest.TestCase):
    """命令行解析"""

    def test_default_gui(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('MC_UI', None)
            args = build.parse_args([])
        self.assertEqual(args.ui, 'gui')
        self.assertFalse(args.dry_run)

    def test_explicit_tui(self):
        self.assertEqual(build.parse_args(['--ui', 'tui']).ui, 'tui')
        self.assertEqual(build.parse_args(['--ui', 'both']).ui, 'both')

    def test_env_variable(self):
        with patch.dict(os.environ, {'MC_UI': 'tui'}):
            self.assertEqual(build.parse_args([]).ui, 'tui')

    def test_dry_run_flag(self):
        self.assertTrue(build.parse_args(['--dry-run']).dry_run)


class TestDryRun(unittest.TestCase):
    """--dry-run：只打印参数，不准备 FFmpeg、不调用 PyInstaller"""

    def test_dry_run_both(self):
        out = io.StringIO()
        with patch.object(build, 'prepare_ffmpeg', side_effect=AssertionError('不应准备 FFmpeg')):
            with patch.object(build, 'collect_binaries', return_value=[]):
                with contextlib.redirect_stdout(out):
                    code = build.main(['--ui', 'both', '--dry-run'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('main.py', text)
        self.assertIn('tui.py', text)
        self.assertIn('--collect-all=textual', text)

    def test_dry_run_gui_only(self):
        out = io.StringIO()
        with patch.object(build, 'collect_binaries', return_value=[]):
            with contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'gui', '--dry-run'])
        self.assertEqual(code, 0)
        self.assertNotIn('tui.py', out.getvalue())


class TestNames(unittest.TestCase):
    """产物命名"""

    def test_names(self):
        self.assertEqual(build.UI_NAME['gui'], 'MediaConverter')
        self.assertEqual(build.UI_NAME['tui'], 'MediaConverterTUI')
        self.assertEqual(build.UI_ENTRY['tui'], 'tui.py')
        self.assertEqual(build.UI_ENTRY['gui'], 'main.py')


if __name__ == '__main__':
    unittest.main()
