"""安装包构建脚本（build_installer.py）测试

只校验命名 / 参数解析 / 前置条件检查，不真正调用 Inno Setup（CI 上通常没有）。
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import build_installer  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402


class TestInstallers(unittest.TestCase):
    """安装包命名与变体表"""

    def test_output_names(self):
        self.assertEqual(
            build_installer.output_name('gui-full'),
            f'MediaConverter-v{APP_VERSION}-full-setup.exe',
        )
        self.assertEqual(
            build_installer.output_name('gui-slim'),
            f'MediaConverter-v{APP_VERSION}-slim-setup.exe',
        )
        self.assertEqual(
            build_installer.output_name('tui-full'),
            f'MediaConverterTUI-v{APP_VERSION}-full-setup.exe',
        )
        self.assertEqual(
            build_installer.output_name('tui-slim'),
            f'MediaConverterTUI-v{APP_VERSION}-slim-setup.exe',
        )

    def test_parse_args(self):
        default = build_installer.parse_args([])
        self.assertEqual(default.variant, 'all')
        self.assertFalse(default.dry_run)
        self.assertIsNone(default.iscc)
        one = build_installer.parse_args(
            ['--variant', 'tui-slim', '--dry-run', '--iscc', 'X:/ISCC.exe'])
        self.assertEqual(one.variant, 'tui-slim')
        self.assertTrue(one.dry_run)
        self.assertEqual(one.iscc, 'X:/ISCC.exe')

    def test_find_iscc_missing_path_returns_none(self):
        self.assertIsNone(build_installer.find_iscc('Z:/definitely-missing/ISCC.exe'))

    def test_missing_prereqs_reported(self):
        """产物目录不存在时给出可执行的提示（含 build.py），不直接崩。"""
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(build_installer, 'ROOT', Path(tmp)):
                missing = build_installer.check_prereqs('gui-full')
        self.assertTrue(missing)
        self.assertTrue(any('build.py' in item for item in missing))

    def test_dry_run_does_not_compile(self):
        out = io.StringIO()
        # CI 上没有便携版产物目录：dry-run 不应依赖前置条件检查
        with patch.object(build_installer, 'find_iscc', return_value='ISCC.exe'), \
                patch.object(build_installer, 'check_prereqs', return_value=[]), \
                contextlib.redirect_stdout(out):
            code = build_installer.main(['--dry-run', '--variant', 'gui-slim'])
        self.assertEqual(code, 0)
        self.assertIn('/DAPP_VERSION=' + APP_VERSION, out.getvalue())

    def test_missing_iscc_returns_2(self):
        out = io.StringIO()
        with patch.object(build_installer, 'find_iscc', return_value=None), \
                contextlib.redirect_stdout(out):
            code = build_installer.main([])
        self.assertEqual(code, 2)
        self.assertIn('ISCC', out.getvalue())


if __name__ == '__main__':
    unittest.main()
