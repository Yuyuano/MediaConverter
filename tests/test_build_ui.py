#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打包脚本（build.py）多 UI × 多变体 × 多平台支持测试

只校验参数生成与命令行解析，不真正调用 PyInstaller（也不需要安装它）。

平台相关用例通过 patch ``core.platform_compat`` 的 ``IS_WINDOWS`` / ``IS_MACOS`` /
``IS_LINUX`` / ``EXE_SUFFIX`` 常量来模拟目标平台 —— ``build.py`` 只在调用时读取这些
常量（``pc.is_windows()`` / ``pc.path_sep()`` / ``pc.app_executable()``），所以能在
Windows 本机验证 Linux / macOS 的命令行参数。
"""

import contextlib
import io
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import build  # noqa: E402
import core.platform_compat as pc  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402


def _args(ui: str, variant: str = 'full', binaries=None) -> list:
    return build.pyinstaller_args(ui, variant, [] if binaries is None else binaries)


@contextlib.contextmanager
def fake_platform(windows: bool = False, macos: bool = False, linux: bool = False):
    """把 core.platform_compat 的平台常量切到指定平台

    ``path_sep()`` 的实现读的是本机 ``os.pathsep``，所以必须一并 patch，
    否则在 POSIX runner 上模拟 Windows 仍会拿到 ``:``（反之亦然）。

    Args:
        windows: 是否模拟 Windows
        macos: 是否模拟 macOS
        linux: 是否模拟 Linux
    """
    with patch.object(pc, 'IS_WINDOWS', windows), \
            patch.object(pc, 'IS_MACOS', macos), \
            patch.object(pc, 'IS_LINUX', linux), \
            patch.object(pc, 'EXE_SUFFIX', '.exe' if windows else ''), \
            patch.object(pc, 'path_sep', return_value=';' if windows else ':'):
        yield


class TestVariants(unittest.TestCase):
    """UI × 变体的产物命名与参数差异"""

    def test_output_name_matrix(self):
        self.assertEqual(build.output_name('gui', 'full'), 'MediaConverter')
        self.assertEqual(build.output_name('gui', 'slim'), 'MediaConverter-slim')
        self.assertEqual(build.output_name('tui', 'full'), 'MediaConverterTUI')
        self.assertEqual(build.output_name('tui', 'slim'), 'MediaConverterTUI-slim')

    def test_gui_full_args(self):
        with fake_platform(windows=True):
            args = _args('gui', 'full', [('C:/ffmpeg/ffmpeg.exe', '.')])
        self.assertEqual(args[0], 'main.py')
        self.assertIn('--name=MediaConverter', args)
        self.assertIn('--windowed', args)
        # Windows 产物零回归：分隔符仍是 ';'
        self.assertIn('--add-binary=C:/ffmpeg/ffmpeg.exe;.', args)

    def test_gui_slim_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 本机可能有真实 libmpv/：这里先把预览库目录指向不存在的路径，
            # 只验证「slim 不内置 FFmpeg」这一件事（libmpv 与变体无关，见下方用例）。
            with fake_platform(windows=True), \
                    patch.object(build, 'LIBMPV_DIR', Path(tmp) / 'libmpv'):
                args = _args('gui', 'slim')
        self.assertEqual(args[0], 'main.py')
        self.assertIn('--name=MediaConverter-slim', args)
        self.assertIn('--windowed', args)
        self.assertIn('--add-data=ico;ico', args)
        self.assertFalse(any('ffmpeg' in arg for arg in args
                             if arg.startswith('--add-binary')),
                         'slim 版不能内置 ffmpeg')

    def test_tui_full_args(self):
        with fake_platform(windows=True):
            args = _args('tui', 'full',
                         [('C:/ffmpeg/ffmpeg.exe', '.'), ('C:/ffmpeg/ffprobe.exe', '.')])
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


class TestPlatformArguments(unittest.TestCase):
    """PyInstaller 参数按平台生成：分隔符 / 图标 / 可执行名"""

    def test_add_binary_uses_platform_path_sep(self):
        """POSIX 的 --add-binary 分隔符是 ':'（硬编码 ';' 会让 Linux 构建报错）"""
        with patch.object(pc, 'path_sep', return_value=':'):
            args = _args('gui', 'full', [('C:/ffmpeg/ffmpeg', '.')])
        self.assertIn('--add-binary=C:/ffmpeg/ffmpeg:.', args)

    def test_add_data_uses_platform_path_sep(self):
        with patch.object(pc, 'path_sep', return_value=':'):
            args = _args('gui', 'slim')
        self.assertIn('--add-data=ico:ico', args)
        self.assertIn('--add-data=gui/styles:gui/styles', args)

    def test_windows_separator_stays_semicolon(self):
        with patch.object(pc, 'path_sep', return_value=';'):
            args = _args('tui', 'full', [('X:/ffmpeg/ffmpeg.exe', '.')])
        self.assertIn('--add-binary=X:/ffmpeg/ffmpeg.exe;.', args)

    def test_path_sep_is_os_pathsep(self):
        self.assertEqual(pc.path_sep(), os.pathsep)
        with fake_platform(windows=True):
            self.assertIn('--add-data=ico;ico', _args('gui', 'slim'))

    def test_executable_name_per_platform(self):
        with fake_platform(windows=True):
            self.assertEqual(build.executable_name('MediaConverter'), 'MediaConverter.exe')
        with fake_platform(macos=True):
            self.assertEqual(build.executable_name('MediaConverter'), 'MediaConverter')
        with fake_platform(linux=True):
            self.assertEqual(build.executable_name('MediaConverterTUI'), 'MediaConverterTUI')

    def test_ffmpeg_binary_names_per_platform(self):
        with fake_platform(windows=True):
            self.assertEqual(build.ffmpeg_binary_names(), ('ffmpeg.exe', 'ffprobe.exe'))
        with fake_platform(linux=True):
            self.assertEqual(build.ffmpeg_binary_names(), ('ffmpeg', 'ffprobe'))

    def test_icon_args_windows_uses_ico(self):
        with fake_platform(windows=True):
            args = build.icon_args()
        self.assertEqual(args, ['--icon', str(build.WINDOWS_ICON)])

    def test_icon_args_linux_omits_icon(self):
        """Linux 不传 --icon（图标交给 AppImage / .desktop）"""
        with fake_platform(linux=True):
            self.assertEqual(build.icon_args(), [])
            self.assertNotIn('--icon', _args('gui', 'slim'))

    def test_icon_args_macos_only_when_icns_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            icns = Path(tmp) / 'MediaConverter.icns'
            with fake_platform(macos=True), patch.object(build, 'ICNS_PATH', icns):
                self.assertEqual(build.icon_args(), [], '未生成 .icns 时不能把缺失路径传给 PyInstaller')
                icns.write_bytes(b'icns\x00\x00\x00\x10ic08\x00\x00\x00\x08')
                self.assertEqual(build.icon_args(), ['--icon', str(icns)])

    def test_gui_windowed_on_macos_for_app_bundle(self):
        """macOS 的 GUI 必须 --windowed 才会产出 .app"""
        with fake_platform(macos=True):
            self.assertIn('--windowed', _args('gui', 'slim'))

    def test_tui_keeps_console_on_macos(self):
        """TUI 在各平台都保留控制台（不传 --windowed）"""
        with fake_platform(macos=True):
            self.assertNotIn('--windowed', _args('tui', 'slim'))
        with fake_platform(windows=True):
            self.assertNotIn('--windowed', _args('tui', 'slim'))


class TestPlatformDefaults(unittest.TestCase):
    """缺省变体按平台：Windows full，Linux / macOS slim"""

    def test_windows_default_variant_is_full(self):
        with fake_platform(windows=True), patch.dict(os.environ, {}, clear=False):
            os.environ.pop('MC_VARIANT', None)
            self.assertEqual(build.default_variant(), 'full')
            self.assertEqual(build.parse_args([]).variant, 'full')

    def test_posix_default_variant_is_slim(self):
        for kwargs in ({'macos': True}, {'linux': True}):
            with fake_platform(**kwargs), patch.dict(os.environ, {}, clear=False):
                os.environ.pop('MC_VARIANT', None)
                self.assertEqual(build.default_variant(), 'slim')
                self.assertEqual(build.parse_args([]).variant, 'slim')

    def test_env_variable_overrides_platform_default(self):
        with fake_platform(linux=True), patch.dict(os.environ, {'MC_VARIANT': 'full'}):
            self.assertEqual(build.parse_args([]).variant, 'full')

    def test_empty_env_falls_back_to_platform_default(self):
        with fake_platform(linux=True), patch.dict(os.environ, {'MC_VARIANT': ''}):
            self.assertEqual(build.parse_args([]).variant, 'slim')


class TestBinaryFiltering(unittest.TestCase):
    """内置文件过滤：Windows 看 .exe/.dll，POSIX 看 ffmpeg/ffprobe/.so*/.dylib"""

    def _make_ffmpeg_dir(self, root: Path) -> Path:
        ffmpeg_dir = root / 'ffmpeg'
        ffmpeg_dir.mkdir(parents=True)
        for name in ('ffmpeg.exe', 'ffprobe.exe', 'ffmpeg', 'ffprobe',
                     'avcodec-60.dll', 'libavcodec.so.60', 'libavutil.dylib', 'readme.txt'):
            (ffmpeg_dir / name).write_text(name, encoding='utf-8')
        return ffmpeg_dir

    def test_collect_binaries_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_ffmpeg_dir(root)
            with fake_platform(windows=True), patch.object(build, 'ROOT', root):
                names = {Path(src).name for src, _dst in build.collect_binaries(verbose=False)}
        self.assertEqual(names, {'ffmpeg.exe', 'ffprobe.exe', 'avcodec-60.dll'})

    def test_collect_binaries_posix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_ffmpeg_dir(root)
            with fake_platform(linux=True), patch.object(build, 'ROOT', root):
                names = {Path(src).name for src, _dst in build.collect_binaries(verbose=False)}
        self.assertEqual(names, {'ffmpeg', 'ffprobe', 'libavcodec.so.60', 'libavutil.dylib'})

    def test_collect_binaries_missing_dir_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(build, 'ROOT', Path(tmp)):
                self.assertEqual(build.collect_binaries(verbose=False), [])


class TestFullVariantPerPlatform(unittest.TestCase):
    """Full 变体：Windows 可自动下载，POSIX 只接受本地二进制"""

    def test_posix_full_refuses_auto_download(self):
        """POSIX 上即使 FFMPEG_AUTO_DOWNLOAD=true 也不能下载，必须非 0 退出"""
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with fake_platform(macos=True), \
                    patch.object(build, 'ROOT', Path(tmp)), \
                    patch.object(build, 'AUTO_DOWNLOAD', True), \
                    patch.object(build, 'FFMPEG_SOURCE', ''), \
                    patch.object(build, 'download_ffmpeg',
                                 side_effect=AssertionError('POSIX 不允许自动下载')), \
                    patch('builtins.input', side_effect=AssertionError('POSIX 不应交互询问')), \
                    contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'gui', '--variant', 'full'])
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn('不支持自动下载', text)
        self.assertIn('--variant slim', text)

    def test_posix_full_without_local_binaries_returns_1(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with fake_platform(linux=True), \
                    patch.object(build, 'ROOT', Path(tmp)), \
                    patch.object(build, 'AUTO_DOWNLOAD', False), \
                    patch.object(build, 'FFMPEG_SOURCE', ''), \
                    contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'gui', '--variant', 'full'])
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn('Full 版需要本机已有的 ffmpeg', text)

    def test_posix_full_accepts_local_binaries(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ffmpeg_dir = root / 'ffmpeg'
            ffmpeg_dir.mkdir()
            for name in ('ffmpeg', 'ffprobe', 'libavcodec.so.60'):
                (ffmpeg_dir / name).write_text('bin', encoding='utf-8')
            with fake_platform(linux=True), \
                    patch.object(build, 'ROOT', root), \
                    patch.object(build, 'AUTO_DOWNLOAD', True), \
                    patch.object(build, 'FFMPEG_SOURCE', ''), \
                    contextlib.redirect_stdout(out):
                self.assertTrue(build.prepare_ffmpeg())
                binaries = build.collect_binaries(verbose=False)
        self.assertEqual({Path(src).name for src, _dst in binaries},
                         {'ffmpeg', 'ffprobe', 'libavcodec.so.60'})
        self.assertIn('使用现有的 ffmpeg 文件', out.getvalue())

    def test_posix_full_args_use_colon_separator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ffmpeg_dir = root / 'ffmpeg'
            ffmpeg_dir.mkdir()
            (ffmpeg_dir / 'ffmpeg').write_text('bin', encoding='utf-8')
            with fake_platform(linux=True), \
                    patch.object(build, 'ROOT', root), \
                    patch.object(pc, 'path_sep', return_value=':'):
                args = build.pyinstaller_args('gui', 'full')
        self.assertIn(f'--add-binary={ffmpeg_dir / "ffmpeg"}:.', args)

    def test_windows_full_still_downloads(self):
        """Windows 保持现有自动下载链路：无本地文件时会调用 download_ffmpeg"""
        out = io.StringIO()
        calls = {}

        def fake_download(target_dir):
            calls['called'] = True
            (target_dir / 'ffmpeg.exe').write_text('x', encoding='utf-8')
            (target_dir / 'ffprobe.exe').write_text('x', encoding='utf-8')
            return True

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with fake_platform(windows=True), \
                    patch.object(build, 'ROOT', root), \
                    patch.object(build, 'AUTO_DOWNLOAD', True), \
                    patch.object(build, 'FFMPEG_SOURCE', ''), \
                    patch.object(build, 'download_ffmpeg', side_effect=fake_download), \
                    contextlib.redirect_stdout(out):
                self.assertTrue(build.prepare_ffmpeg())
        self.assertTrue(calls.get('called'))

    def test_download_ffmpeg_is_windows_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            with fake_platform(linux=True), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertFalse(build.download_ffmpeg(Path(tmp)))
            self.assertIn('仅支持 Windows', out.getvalue())
            self.assertEqual(list(Path(tmp).iterdir()), [])


class TestFfmpegHashGate(unittest.TestCase):
    """P0-3：官方发布包内置的 FFmpeg 必须可校验，默认拒绝未设哈希的下载。"""

    def test_require_hash_defaults_to_true(self):
        env = dict(os.environ)
        env.pop('FFMPEG_REQUIRE_HASH', None)
        project = Path(__file__).parent.parent
        result = subprocess.run(
            [sys.executable, '-c', 'import build; print(build.FFMPEG_REQUIRE_HASH)'],
            cwd=str(project), env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'True')

    def test_download_refuses_missing_hash_before_network(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with fake_platform(windows=True), \
                    patch.object(build, 'FFMPEG_REQUIRE_HASH', True), \
                    patch.object(build, 'FFMPEG_SHA256', ''), \
                    patch.object(build.urllib.request, 'urlopen',
                                 side_effect=AssertionError('不应发起下载')) as urlopen, \
                    contextlib.redirect_stdout(out):
                self.assertFalse(build.download_ffmpeg(Path(tmp)))
        self.assertIn('拒绝打包', out.getvalue())
        urlopen.assert_not_called()

    def test_download_rejects_hash_mismatch(self):
        out = io.StringIO()

        class _Response:
            headers = {'Content-Length': '4'}

            def __init__(self):
                self._chunks = [b'abcd', b'']

            def read(self, _size=-1):
                return self._chunks.pop(0)

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            with fake_platform(windows=True), \
                    patch.object(build, 'FFMPEG_REQUIRE_HASH', True), \
                    patch.object(build, 'FFMPEG_SHA256', 'deadbeef'), \
                    patch.object(build.urllib.request, 'urlopen',
                                 return_value=_Response()), \
                    contextlib.redirect_stdout(out):
                self.assertFalse(build.download_ffmpeg(Path(tmp)))
        self.assertIn('SHA256 不匹配', out.getvalue())

    def test_release_workflow_pins_url_and_hash(self):
        workflow = (Path(__file__).parent.parent / '.github' / 'workflows' /
                    'release.yml').read_text(encoding='utf-8')
        self.assertIn('FFMPEG_URL:', workflow)
        # 必须是「具体 build 的固定包」，不能退回滚动 URL
        self.assertIn('builds/packages/ffmpeg-', workflow)
        self.assertNotIn('builds/ffmpeg-release-essentials.zip', workflow)
        self.assertIn('FFMPEG_SHA256:', workflow)
        self.assertIn('FFMPEG_REQUIRE_HASH: \'true\'', workflow)


class TestCopyDist(unittest.TestCase):
    """产物复制：主程序名 / macOS .app 包 / 缺失报错"""

    def _prepare_root(self, root: Path) -> None:
        (root / 'LICENSE').write_text('GPLv3', encoding='utf-8')

    def test_copy_dist_windows_uses_exe_suffix(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare_root(root)
            product = root / 'dist' / 'MediaConverter'
            product.mkdir(parents=True)
            (product / 'MediaConverter.exe').write_text('exe', encoding='utf-8')
            with fake_platform(windows=True), patch.object(build, 'ROOT', root), \
                    contextlib.redirect_stdout(out):
                self.assertTrue(build._copy_dist('MediaConverter'))
            self.assertTrue((root / 'MediaConverter' / 'MediaConverter.exe').is_file())
            self.assertTrue((root / 'MediaConverter' / 'LICENSE').is_file())
        self.assertIn('运行方式: MediaConverter/MediaConverter.exe', out.getvalue())

    def test_copy_dist_posix_uses_bare_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare_root(root)
            product = root / 'dist' / 'MediaConverter-slim'
            product.mkdir(parents=True)
            (product / 'MediaConverter-slim').write_text('bin', encoding='utf-8')
            with fake_platform(linux=True), patch.object(build, 'ROOT', root), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertTrue(build._copy_dist('MediaConverter-slim'))
            self.assertTrue((root / 'MediaConverter-slim' / 'MediaConverter-slim').is_file())
        self.assertIn('build_appimage.sh', out.getvalue())

    def test_copy_dist_macos_prefers_app_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare_root(root)
            bundle = root / 'dist' / 'MediaConverter.app' / 'Contents' / 'MacOS'
            bundle.mkdir(parents=True)
            (bundle / 'MediaConverter').write_text('bin', encoding='utf-8')
            with fake_platform(macos=True), patch.object(build, 'ROOT', root), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertTrue(build._copy_dist('MediaConverter'))
            final = root / 'MediaConverter.app'
            self.assertTrue((final / 'Contents' / 'MacOS' / 'MediaConverter').is_file())
            self.assertTrue((final / 'Contents' / 'Resources' / 'LICENSE').is_file())
        self.assertIn('make_dmg.sh', out.getvalue())

    def test_copy_dist_missing_executable_returns_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare_root(root)
            (root / 'dist' / 'MediaConverter').mkdir(parents=True)
            with fake_platform(windows=True), patch.object(build, 'ROOT', root), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertFalse(build._copy_dist('MediaConverter'))
        self.assertIn('打包失败', out.getvalue())

    def test_gui_copy_dist_includes_libmpv_licenses(self):
        """GUI 包随附 libmpv 的 GPLv2 许可证（TUI 不内置 libmpv，不复制）"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare_root(root)
            for product_name, exe_name in (('MediaConverter', 'MediaConverter.exe'),
                                           ('MediaConverterTUI', 'MediaConverterTUI.exe')):
                product = root / 'dist' / product_name
                product.mkdir(parents=True, exist_ok=True)
                (product / exe_name).write_text('exe', encoding='utf-8')
            libmpv = root / 'libmpv'
            libmpv.mkdir()
            (libmpv / 'libmpv-2.dll').write_bytes(b'dll')
            (libmpv / 'LICENSE.GPL').write_text('GPLv2 text', encoding='utf-8')
            (libmpv / 'Copyright').write_text('mpv copyright', encoding='utf-8')
            with fake_platform(windows=True), \
                    patch.object(build, 'ROOT', root), \
                    patch.object(build, 'LIBMPV_DIR', libmpv), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(build._copy_dist('MediaConverter', ui='gui'))
                self.assertTrue(build._copy_dist('MediaConverterTUI', ui='tui'))
            gui_dir = root / 'MediaConverter'
            tui_dir = root / 'MediaConverterTUI'
            self.assertEqual((gui_dir / 'LICENSE.GPL').read_text(encoding='utf-8'),
                             'GPLv2 text')
            self.assertEqual((gui_dir / 'Copyright').read_text(encoding='utf-8'),
                             'mpv copyright')
            self.assertFalse((tui_dir / 'LICENSE.GPL').exists(),
                             'TUI 不内置 libmpv，不需要 libmpv 许可证')


class TestParseArgs(unittest.TestCase):
    """命令行解析"""

    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('MC_UI', None)
            os.environ.pop('MC_VARIANT', None)
            args = build.parse_args([])
        self.assertEqual(args.ui, 'gui')
        self.assertEqual(args.variant, build.default_variant())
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
        with tempfile.TemporaryDirectory() as tmp:
            # libmpv 与 slim/full 无关：这里只想断言「没有 FFmpeg add-binary」
            with patch.object(build, 'LIBMPV_DIR', Path(tmp) / 'libmpv'), \
                    patch.object(build, 'collect_binaries', return_value=[]), \
                    contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'gui', '--variant', 'slim', '--dry-run'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('MediaConverter-slim', text)
        self.assertNotIn('--add-binary', text)

    def test_dry_run_posix_full_never_downloads(self):
        out = io.StringIO()
        with fake_platform(linux=True), \
                patch.object(build, 'prepare_ffmpeg',
                             side_effect=AssertionError('dry-run 不应准备 FFmpeg')), \
                patch.object(build, 'collect_binaries', return_value=[]), \
                patch.object(pc, 'path_sep', return_value=':'), \
                contextlib.redirect_stdout(out):
            code = build.main(['--ui', 'gui', '--variant', 'full', '--dry-run'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('--add-data=ico:ico', text)
        self.assertIn('不会自动下载', text)


class TestNames(unittest.TestCase):
    """入口与基础名称"""

    def test_entries(self):
        self.assertEqual(build.UI_NAME['gui'], 'MediaConverter')
        self.assertEqual(build.UI_NAME['tui'], 'MediaConverterTUI')
        self.assertEqual(build.UI_ENTRY['tui'], 'tui.py')
        self.assertEqual(build.UI_ENTRY['gui'], 'main.py')
        self.assertEqual(build.VARIANTS, ('slim', 'full'))


class TestMacosBundleVersion(unittest.TestCase):
    """macOS .app 的 Info.plist 版本号必须写成 APP_VERSION

    PyInstaller 生成的 Info.plist 默认 ``0.0.0``：不修正会导致「关于本机」显示错误版本、
    ``make_dmg.sh`` 读 plist 时产出 ``*-v0.0.0-*.dmg``（真实发布踩过）。
    """

    def _make_app(self, tmp: Path, version: str = '0.0.0') -> Path:
        contents = tmp / 'MediaConverter-slim.app' / 'Contents'
        contents.mkdir(parents=True)
        plist = {
            'CFBundleName': 'MediaConverter-slim',
            'CFBundleShortVersionString': version,
            'CFBundleVersion': version,
        }
        with open(contents / 'Info.plist', 'wb') as handle:
            plistlib.dump(plist, handle)
        return tmp / 'MediaConverter-slim.app'

    def test_stamps_version_into_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = self._make_app(Path(tmp))
            self.assertTrue(build._stamp_macos_bundle_version(app_dir))
            with open(app_dir / 'Contents' / 'Info.plist', 'rb') as handle:
                data = plistlib.load(handle)
        self.assertEqual(data['CFBundleShortVersionString'], APP_VERSION)
        self.assertEqual(data['CFBundleVersion'], APP_VERSION)
        self.assertEqual(data['CFBundleName'], 'MediaConverter-slim', '其他字段不能被破坏')

    def test_missing_plist_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(build._stamp_macos_bundle_version(Path(tmp) / 'NotAnApp.app'))

    def test_write_failure_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = self._make_app(Path(tmp))
            with patch.object(build.plistlib, 'dump', side_effect=OSError('read-only')), \
                    patch('sys.stdout', new_callable=io.StringIO) as out:
                self.assertFalse(build._stamp_macos_bundle_version(app_dir))
        self.assertIn('写入 .app 版本号失败', out.getvalue())


class TestLibMpvBundling(unittest.TestCase):
    """视频剪辑预览运行库：``libmpv/`` 存在才内置，缺失不阻断打包。

    发布要求：Windows GUI 的 **Slim 与 Full 都内置** libmpv（剪辑页预览开箱可用）；
    TUI 没有预览，永远不内置。``collect_libmpv_binaries()`` 本身行为不变。
    """

    def test_missing_dir_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(build, 'LIBMPV_DIR', Path(tmp) / 'libmpv'):
                self.assertEqual(build.collect_libmpv_binaries(), [])

    def test_collects_only_runtime_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            libmpv = Path(tmp) / 'libmpv'
            libmpv.mkdir()
            (libmpv / 'libmpv-2.dll').write_bytes(b'x')
            (libmpv / 'opengl32sw.dll').write_bytes(b'y')
            (libmpv / 'LICENSE.GPL').write_text('GPLv2', encoding='utf-8')
            (libmpv / 'readme.txt').write_text('docs', encoding='utf-8')
            with patch.object(build, 'LIBMPV_DIR', libmpv):
                names = {Path(src).name
                         for src, _dst in build.collect_libmpv_binaries()}
        self.assertEqual(names, {'libmpv-2.dll', 'opengl32sw.dll'},
                         'collect_libmpv_binaries 只收运行库，许可证/文档不能当二进制内置')

    def test_gui_slim_and_full_bundle_preview_library(self):
        """GUI 的 Slim 与 Full 都必须内置 libmpv（不区分变体）"""
        with tempfile.TemporaryDirectory() as tmp:
            libmpv = Path(tmp) / 'libmpv'
            libmpv.mkdir()
            library = libmpv / 'libmpv-2.dll'
            library.write_bytes(b'x')
            with patch.object(build, 'LIBMPV_DIR', libmpv), \
                    fake_platform(windows=True):
                full = _args('gui', 'full', [])
                slim = _args('gui', 'slim', [])
        expected = f'--add-binary={library};.'
        self.assertIn(expected, full)
        self.assertIn(expected, slim, 'GUI Slim 也必须内置 libmpv（预览开箱可用）')

    def test_tui_slim_and_full_never_bundle_preview_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            libmpv = Path(tmp) / 'libmpv'
            libmpv.mkdir()
            (libmpv / 'libmpv-2.dll').write_bytes(b'x')
            with patch.object(build, 'LIBMPV_DIR', libmpv), \
                    fake_platform(windows=True):
                for variant in ('slim', 'full'):
                    args = _args('tui', variant, [])
                    self.assertFalse(any('libmpv' in arg for arg in args),
                                     f'TUI 没有预览，{variant} 版不应内置 libmpv: {args}')

    def test_dry_run_prints_libmpv_for_gui_slim(self):
        """dry-run 也要体现 GUI Slim 会内置 libmpv"""
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            libmpv = Path(tmp) / 'libmpv'
            libmpv.mkdir()
            library = libmpv / 'libmpv-2.dll'
            library.write_bytes(b'x')
            with patch.object(build, 'LIBMPV_DIR', libmpv), \
                    patch.object(build, 'collect_binaries', return_value=[]), \
                    contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'gui', '--variant', 'slim', '--dry-run'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('将内置 libmpv', text)
        self.assertIn(f'--add-binary={library}{pc.path_sep()}.', text)

    def test_dry_run_tui_never_prints_libmpv(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            libmpv = Path(tmp) / 'libmpv'
            libmpv.mkdir()
            (libmpv / 'libmpv-2.dll').write_bytes(b'x')
            with patch.object(build, 'LIBMPV_DIR', libmpv), \
                    patch.object(build, 'collect_binaries', return_value=[]), \
                    contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'tui', '--variant', 'both', '--dry-run'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertNotIn('libmpv', text)

    def test_collects_only_license_files_for_packaging(self):
        with tempfile.TemporaryDirectory() as tmp:
            libmpv = Path(tmp) / 'libmpv'
            libmpv.mkdir()
            (libmpv / 'libmpv-2.dll').write_bytes(b'x')
            (libmpv / 'LICENSE.GPL').write_text('GPLv2', encoding='utf-8')
            (libmpv / 'Copyright').write_text('mpv', encoding='utf-8')
            (libmpv / 'README.md').write_text('docs', encoding='utf-8')
            with patch.object(build, 'LIBMPV_DIR', libmpv):
                names = {path.name for path in build.collect_libmpv_licenses()}
        self.assertEqual(names, {'LICENSE.GPL', 'Copyright'})


if __name__ == '__main__':
    unittest.main()
