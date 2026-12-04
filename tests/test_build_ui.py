#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打包脚本（build.py）多 UI × 多变体支持测试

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


def _args(ui: str, variant: str = 'full', binaries=None) -> list:
    return build.pyinstaller_args(ui, variant, [] if binaries is None else binaries)


class TestVariants(unittest.TestCase):
    """UI × 变体的产物命名与参数差异"""

    def test_output_name_matrix(self):
        self.assertEqual(build.output_name('gui', 'full'), 'MediaConverter')
        self.assertEqual(build.output_name('gui', 'slim'), 'MediaConverter-slim')
        self.assertEqual(build.output_name('tui', 'full'), 'MediaConverterTUI')
        self.assertEqual(build.output_name('tui', 'slim'), 'MediaConverterTUI-slim')

    def test_gui_full_args(self):
        args = _args('gui', 'full', [('C:/ffmpeg/ffmpeg.exe', '.')])
        self.assertEqual(args[0], 'main.py')
        self.assertIn('--name=MediaConverter', args)
        self.assertIn('--windowed', args)
        self.assertIn('--add-binary=C:/ffmpeg/ffmpeg.exe;.', args)

    def test_gui_slim_args(self):
        args = _args('gui', 'slim')
        self.assertEqual(args[0], 'main.py')
        self.assertIn('--name=MediaConverter-slim', args)
        self.assertIn('--windowed', args)
        self.assertIn('--add-data=ico;ico', args)
        self.assertFalse(any(a.startswith('--add-binary') for a in args),
                         'slim 版不能内置 ffmpeg')

    def test_tui_full_args(self):
        args = _args('tui', 'full', [('C:/ffmpeg/ffmpeg.exe', '.'), ('C:/ffmpeg/ffprobe.exe', '.')])
        self.assertEqual(args[0], 'tui.py')
        self.assertIn('--name=MediaConverterTUI', args)
        self.assertNotIn('--windowed', args)
        self.assertIn('--collect-all=textual', args)
        self.assertIn('--collect-all=rich', args)
        self.assertIn('--add-binary=C:/ffmpeg/ffmpeg.exe;.', args)
        self.assertIn('--add-binary=C:/ffmpeg/ffprobe.exe;.', args)

    def test_tui_slim_args(self):
        args = _args('tui', 'slim')
        self.assertIn('--name=MediaConverterTUI-slim', args)
        self.assertNotIn('--windowed', args)
        self.assertIn('--collect-all=textual', args)
        self.assertFalse(any(a.startswith('--add-binary') for a in args))

    def test_common_flags(self):
        for ui in ('gui', 'tui'):
            for variant in ('slim', 'full'):
                args = _args(ui, variant)
                self.assertIn('--clean', args)
                self.assertIn('--noconfirm', args)

    def test_invalid_ui_rejected(self):
        with self.assertRaises(ValueError):
            build.pyinstaller_args('unknown')

    def test_invalid_variant_rejected(self):
        with self.assertRaises(ValueError):
            build.pyinstaller_args('gui', 'weird')

    def test_build_importable_without_pyinstaller(self):
        """PyInstaller 必须是延迟导入，build.py 才能被测试/工具 import"""
        source = (ROOT / 'build.py').read_text(encoding='utf-8')
        self.assertIn('import PyInstaller.__main__', source)
        head = source.split('def build_ui')[0]
        self.assertNotIn('import PyInstaller.__main__', head)


class TestParseArgs(unittest.TestCase):
    """命令行解析"""

    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('MC_UI', None)
            os.environ.pop('MC_VARIANT', None)
            args = build.parse_args([])
        self.assertEqual(args.ui, 'gui')
        self.assertEqual(args.variant, 'full')
        self.assertFalse(args.dry_run)

    def test_explicit(self):
        args = build.parse_args(['--ui', 'tui', '--variant', 'slim'])
        self.assertEqual((args.ui, args.variant), ('tui', 'slim'))
        args = build.parse_args(['--ui', 'both', '--variant', 'both'])
        self.assertEqual((args.ui, args.variant), ('both', 'both'))

    def test_env_variables(self):
        with patch.dict(os.environ, {'MC_UI': 'tui', 'MC_VARIANT': 'slim'}):
            args = build.parse_args([])
        self.assertEqual((args.ui, args.variant), ('tui', 'slim'))

    def test_dry_run_flag(self):
        self.assertTrue(build.parse_args(['--dry-run']).dry_run)


class TestDryRun(unittest.TestCase):
    """--dry-run：只打印参数，不准备 FFmpeg、不调用 PyInstaller"""

    def test_dry_run_full_matrix(self):
        out = io.StringIO()
        with patch.object(build, 'prepare_ffmpeg', side_effect=AssertionError('不应准备 FFmpeg')):
            with patch.object(build, 'collect_binaries', return_value=[]):
                with contextlib.redirect_stdout(out):
                    code = build.main(['--ui', 'both', '--variant', 'both', '--dry-run'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        for token in ('MediaConverter', 'MediaConverter-slim',
                      'MediaConverterTUI', 'MediaConverterTUI-slim',
                      '--collect-all=textual'):
            self.assertIn(token, text)

    def test_dry_run_slim_only(self):
        out = io.StringIO()
        with patch.object(build, 'collect_binaries', return_value=[]):
            with contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'gui', '--variant', 'slim', '--dry-run'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('MediaConverter-slim', text)
        self.assertNotIn('--add-binary', text)


class TestNames(unittest.TestCase):
    """入口与基础名称"""

    def test_entries(self):
        self.assertEqual(build.UI_NAME['gui'], 'MediaConverter')
        self.assertEqual(build.UI_NAME['tui'], 'MediaConverterTUI')
        self.assertEqual(build.UI_ENTRY['tui'], 'tui.py')
        self.assertEqual(build.UI_ENTRY['gui'], 'main.py')
        self.assertEqual(build.VARIANTS, ('slim', 'full'))


if __name__ == '__main__':
    unittest.main()
