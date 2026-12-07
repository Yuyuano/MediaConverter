"""安装包构建脚本（build_installer.py）测试

只校验命名 / 参数解析 / 前置条件检查 / 平台早退，不真正调用 Inno Setup
（CI 上通常没有，Linux/macOS 上也不需要）。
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
import core.platform_compat as pc  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402


@contextlib.contextmanager
def fake_platform(windows: bool = False, macos: bool = False, linux: bool = False):
    """把 core.platform_compat 的平台常量切到指定平台"""
    with patch.object(pc, 'IS_WINDOWS', windows), \
            patch.object(pc, 'IS_MACOS', macos), \
            patch.object(pc, 'IS_LINUX', linux), \
            patch.object(pc, 'EXE_SUFFIX', '.exe' if windows else ''):
        yield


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

    @unittest.skipUnless(pc.IS_WINDOWS, 'Inno Setup 只在 Windows 上编译')
    def test_dry_run_does_not_compile(self):
        out = io.StringIO()
        # CI 上没有便携版产物目录：dry-run 不应依赖前置条件检查
        with patch.object(build_installer, 'find_iscc', return_value='ISCC.exe'), \
                patch.object(build_installer, 'check_prereqs', return_value=[]), \
                contextlib.redirect_stdout(out):
            code = build_installer.main(['--dry-run', '--variant', 'gui-slim'])
        self.assertEqual(code, 0)
        self.assertIn('/DAPP_VERSION=' + APP_VERSION, out.getvalue())

    @unittest.skipUnless(pc.IS_WINDOWS, 'Inno Setup 只在 Windows 上编译')
    def test_missing_iscc_returns_2(self):
        out = io.StringIO()
        with patch.object(build_installer, 'find_iscc', return_value=None), \
                contextlib.redirect_stdout(out):
            code = build_installer.main([])
        self.assertEqual(code, 2)
        self.assertIn('ISCC', out.getvalue())


class TestNonWindowsEarlyExit(unittest.TestCase):
    """非 Windows：Inno Setup 不可用，必须友好退出（返回 0）"""

    def test_linux_exits_zero_without_touching_iscc(self):
        out = io.StringIO()
        with fake_platform(linux=True), \
                patch.object(build_installer, 'find_iscc',
                             side_effect=AssertionError('非 Windows 不应查找 ISCC')), \
                contextlib.redirect_stdout(out):
            code = build_installer.main([])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('仅', text)
        self.assertIn('Windows', text)
        self.assertIn('build_appimage.sh', text)

    def test_macos_exits_zero(self):
        out = io.StringIO()
        with fake_platform(macos=True), \
                patch.object(build_installer, 'find_iscc',
                             side_effect=AssertionError('非 Windows 不应查找 ISCC')), \
                contextlib.redirect_stdout(out):
            code = build_installer.main(['--variant', 'gui-full'])
        self.assertEqual(code, 0)
        self.assertIn('make_dmg.sh', out.getvalue())


class TestCompileVariant(unittest.TestCase):
    """编译命令：/DAPP_VERSION 传参 + no_window_kwargs 抑制控制台窗口"""

    def test_compile_variant_passes_no_window_kwargs(self):
        recorded = {}

        class _Result:
            returncode = 0
            stdout = ''
            stderr = ''

        def fake_run(cmd, **kwargs):
            recorded['cmd'] = cmd
            recorded['kwargs'] = kwargs
            return _Result()

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            target = out_dir / build_installer.output_name('gui-full')
            target.write_text('setup', encoding='utf-8')
            with patch.object(build_installer, 'OUTPUT_DIR', out_dir), \
                    patch.object(build_installer.subprocess, 'run', side_effect=fake_run), \
                    contextlib.redirect_stdout(io.StringIO()):
                ok = build_installer.compile_variant('ISCC.exe', 'gui-full')

        self.assertTrue(ok)
        self.assertEqual(recorded['cmd'][1], f'/DAPP_VERSION={APP_VERSION}')
        # 平台条件参数必须原样透传给 subprocess.run（Windows 为 CREATE_NO_WINDOW）
        for key, value in pc.no_window_kwargs().items():
            self.assertIn(key, recorded['kwargs'])
            self.assertEqual(recorded['kwargs'][key], value)
        if pc.IS_WINDOWS:
            self.assertIn('creationflags', recorded['kwargs'])

    def test_compile_failure_reports_tail(self):
        class _Result:
            returncode = 1
            stdout = 'Line A\nLine B failure'
            stderr = ''

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(build_installer, 'OUTPUT_DIR', Path(tmp)), \
                    patch.object(build_installer.subprocess, 'run', return_value=_Result()), \
                    contextlib.redirect_stdout(out):
                self.assertFalse(build_installer.compile_variant('ISCC.exe', 'gui-slim'))
        text = out.getvalue()
        self.assertIn('编译失败', text)
        self.assertIn('Line B failure', text)


if __name__ == '__main__':
    unittest.main()
