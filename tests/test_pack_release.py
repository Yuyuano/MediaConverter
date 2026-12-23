"""发布包打包（pack_release.py）测试

覆盖：包名规则、归档格式（Windows .zip / POSIX .tar.gz）、归档内路径分隔符、
可执行权限位保留，以及 packaging/ 目录下 shell 脚本的静态约定（LF 换行、
`set -euo pipefail`、AppRun / hdiutil 等关键步骤、`${VAR}` 花括号写法、
版本号取自 `core.constants.APP_VERSION`）。
"""

import contextlib
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent

import core.platform_compat as pc  # noqa: E402
import pack_release  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402
from pack_release import (  # noqa: E402
    PACKAGES,
    arcname_for,
    archive_suffix,
    make_archive,
    make_tar_gz,
    make_zip,
    normalize_version,
    package_name,
    pack,
    product_source,
)

# 裸变量紧跟非 ASCII 字符（中文 / 全角括号等）——macOS bash 3.2 的解析陷阱，
# 见 TestPackagingScripts.test_scripts_brace_variables_before_non_ascii
_BARE_VAR_BEFORE_NON_ASCII = re.compile(r'\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7F])')


@contextlib.contextmanager
def fake_platform(windows: bool = False, macos: bool = False, linux: bool = False):
    """把 core.platform_compat 的平台常量切到指定平台（pack_release 只在调用时读取）"""
    with patch.object(pc, 'IS_WINDOWS', windows), \
            patch.object(pc, 'IS_MACOS', macos), \
            patch.object(pc, 'IS_LINUX', linux), \
            patch.object(pc, 'EXE_SUFFIX', '.exe' if windows else ''):
        yield


class TestPackReleaseNaming(unittest.TestCase):
    """发布包命名规则（CI 与 README「下载发布包」表格必须一致；README 用 ``<版本>`` 占位符）。"""

    def test_package_name_matrix(self):
        expected = {
            'MediaConverter': 'MediaConverter-v5.5.1-full.zip',
            'MediaConverter-slim': 'MediaConverter-v5.5.1-slim.zip',
            'MediaConverterTUI': 'MediaConverterTUI-v5.5.1-full.zip',
            'MediaConverterTUI-slim': 'MediaConverterTUI-v5.5.1-slim.zip',
        }
        for folder, name in expected.items():
            self.assertEqual(package_name(folder, 'v5.5.1', suffix='.zip'), name)

    def test_package_name_windows_default_is_zip(self):
        """Windows 产物零回归：默认扩展名仍是 .zip"""
        with fake_platform(windows=True):
            self.assertEqual(archive_suffix(), '.zip')
            self.assertEqual(package_name('MediaConverter', 'v9.9.9'),
                             'MediaConverter-v9.9.9-full.zip')

    def test_package_name_posix_is_tar_gz(self):
        for kwargs in ({'linux': True}, {'macos': True}):
            with fake_platform(**kwargs):
                self.assertEqual(archive_suffix(), '.tar.gz')
                self.assertEqual(
                    package_name('MediaConverterTUI-slim', 'v9.9.9'),
                    'MediaConverterTUI-v9.9.9-slim.tar.gz',
                )

    def test_unknown_folder_rejected(self):
        with self.assertRaises(KeyError):
            package_name('NotAProduct', 'v5.5.1')

    def test_normalize_version_adds_v_prefix(self):
        self.assertEqual(normalize_version('5.5.1'), 'v5.5.1')
        self.assertEqual(normalize_version('v5.5.1'), 'v5.5.1')
        self.assertEqual(normalize_version(None), f'v{APP_VERSION}')
        self.assertEqual(normalize_version(''), f'v{APP_VERSION}')


class TestArchiveNames(unittest.TestCase):
    """归档内路径必须使用 '/' 分隔（Windows 的 str(Path) 会写反斜杠）"""

    def test_arcname_uses_forward_slashes(self):
        name = arcname_for('MediaConverter', Path('_internal') / 'ffmpeg.exe')
        self.assertEqual(name, 'MediaConverter/_internal/ffmpeg.exe')
        self.assertNotIn('\\', name)

    def test_arcname_uses_forward_slashes_for_nested_path(self):
        """跨平台：用 Path(a, b, c) 构造的分段在归档里一律用 '/' 连接"""
        name = arcname_for('MediaConverter-slim',
                           Path('_internal', 'sub', 'libav.so.60'))
        self.assertEqual(name, 'MediaConverter-slim/_internal/sub/libav.so.60')
        self.assertNotIn('\\', name)

    @unittest.skipUnless(sys.platform == 'win32',
                         '反斜杠只有 Windows 的 Path 才会解析成分隔符；POSIX 上它是合法文件名字符')
    def test_arcname_accepts_backslash_input(self):
        name = arcname_for('MediaConverter-slim', Path(r'_internal\sub\libav.so.60'))
        self.assertEqual(name, 'MediaConverter-slim/_internal/sub/libav.so.60')
        self.assertNotIn('\\', name)

    def test_arcname_top_level_file(self):
        self.assertEqual(arcname_for('MediaConverterTUI', Path('MediaConverterTUI.exe')),
                         'MediaConverterTUI/MediaConverterTUI.exe')


class TestPackReleasePacking(unittest.TestCase):
    """归档内容：保留产物目录作为顶层前缀，文件内容原样保留。"""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _make_product(self, root: Path, folder: str, files: dict) -> Path:
        product = root / folder
        product.mkdir(parents=True)
        for rel, content in files.items():
            target = product / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding='utf-8')
        return product

    def test_make_zip_keeps_top_level_folder_and_content(self):
        product = self._make_product(self.tmp, 'MediaConverter', {
            'MediaConverter.exe': 'exe',
            '_internal/ffmpeg.exe': 'ffmpeg',
        })
        zip_path = self.tmp / 'out' / 'MediaConverter-v5.5.1-full.zip'

        make_zip(product, zip_path)

        self.assertTrue(zip_path.exists())
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
        # 顶层必须是产物目录本身（解压后得到 MediaConverter/ 目录）
        self.assertTrue(all(name.startswith('MediaConverter/') for name in names), names)
        self.assertIn('MediaConverter/MediaConverter.exe', names)
        self.assertIn('MediaConverter/_internal/ffmpeg.exe', names)
        with zipfile.ZipFile(zip_path) as zf:
            self.assertEqual(zf.read('MediaConverter/MediaConverter.exe'), b'exe')

    def test_make_zip_names_never_contain_backslash(self):
        """回归：zip 内 arcname 曾是 str(Path)，Windows 上会写反斜杠"""
        product = self._make_product(self.tmp, 'MediaConverter', {
            '_internal/sub/a.dll': 'a',
            'x/y/z.so': 'z',
        })
        zip_path = self.tmp / 'out' / 'x.zip'
        make_zip(product, zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
        self.assertTrue(names)
        for name in names:
            self.assertNotIn('\\', name, f'归档内路径不能用反斜杠: {name}')

    def test_make_tar_gz_keeps_top_level_folder_and_content(self):
        product = self._make_product(self.tmp, 'MediaConverterTUI', {
            'MediaConverterTUI': 'bin',
            '_internal/lib.so.60': 'so',
        })
        tar_path = self.tmp / 'out' / 'MediaConverterTUI-v9.9.9-full.tar.gz'

        make_tar_gz(product, tar_path)

        self.assertTrue(tar_path.exists())
        with tarfile.open(tar_path) as tf:
            names = tf.getnames()
            self.assertIn('MediaConverterTUI/MediaConverterTUI', names)
            self.assertIn('MediaConverterTUI/_internal/lib.so.60', names)
            self.assertIn('MediaConverterTUI', names)
            for name in names:
                self.assertNotIn('\\', name)
            member = tf.getmember('MediaConverterTUI/_internal/lib.so.60')
            with tf.extractfile(member) as handle:
                self.assertEqual(handle.read(), b'so')

    def test_tar_gz_preserves_executable_bit(self):
        """POSIX 发布包用 tar.gz 就是为了保留可执行权限位

        Windows 主机没有真正的可执行位（``os.chmod`` 只切只读属性），因此在
        模拟 POSIX 平台时伪造 ``lstat`` 的权限位：验证 tar 记录的就是源文件
        的权限（``archive_mode`` 的 POSIX 分支），其余字段仍用真实值。
        """
        product = self._make_product(self.tmp, 'MediaConverter', {'MediaConverter': 'bin'})
        exe = product / 'MediaConverter'
        os.chmod(exe, 0o755)
        tar_path = self.tmp / 'out' / 'MediaConverter-v9.9.9-full.tar.gz'

        real_lstat = os.lstat
        target = str(exe)

        def fake_lstat(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            if os.fspath(path) == target:
                # 只覆盖权限位，size / mtime 等保持真实值（tar 还要读文件内容）
                return os.stat_result((result.st_mode | 0o755,) + tuple(result)[1:])
            return result

        with patch('os.lstat', side_effect=fake_lstat):
            make_tar_gz(product, tar_path)

        with tarfile.open(tar_path) as tf:
            member = tf.getmember('MediaConverter/MediaConverter')
        self.assertTrue(member.mode & 0o111, f'可执行位丢失: {oct(member.mode)}')

    def test_make_archive_dispatches_by_suffix(self):
        product = self._make_product(self.tmp, 'MediaConverter-slim', {'MediaConverter-slim': 'bin'})
        zip_path = self.tmp / 'out' / 'a.zip'
        tar_path = self.tmp / 'out' / 'a.tar.gz'
        make_archive(product, zip_path)
        make_archive(product, tar_path)
        self.assertTrue(zipfile.is_zipfile(zip_path))
        self.assertTrue(tarfile.is_tarfile(tar_path))

    def test_pack_produces_platform_archives(self):
        for folder, _template in PACKAGES:
            self._make_product(self.tmp, folder, {f'{folder}.exe': folder})
        dist = self.tmp / 'dist-release'

        produced = pack(self.tmp, dist, 'v9.9.9')

        self.assertEqual(len(produced), 4)
        expected = sorted(package_name(folder, 'v9.9.9') for folder, _t in PACKAGES)
        self.assertEqual(sorted(p.name for p in produced), expected)
        for path in produced:
            self.assertTrue(path.exists())
            self.assertGreater(path.stat().st_size, 0)

    def test_pack_posix_produces_tar_gz(self):
        for folder, _template in PACKAGES:
            self._make_product(self.tmp, folder, {folder: folder})
        dist = self.tmp / 'dist-release'
        with fake_platform(linux=True):
            produced = pack(self.tmp, dist, 'v9.9.9')
        names = sorted(p.name for p in produced)
        self.assertTrue(all(name.endswith('.tar.gz') for name in names), names)
        self.assertIn('MediaConverter-v9.9.9-full.tar.gz', names)
        for path in produced:
            self.assertTrue(tarfile.is_tarfile(path))

    def test_pack_skips_missing_products(self):
        """CI 只构建部分变体（如 Linux 只跑 slim）时不能整体失败"""
        for folder in ('MediaConverter-slim', 'MediaConverterTUI-slim'):
            self._make_product(self.tmp, folder, {folder: folder})
        dist = self.tmp / 'dist-release'

        with fake_platform(linux=True):
            produced = pack(self.tmp, dist, 'v9.9.9')

        self.assertEqual(len(produced), 2)
        self.assertEqual(
            sorted(p.name for p in produced),
            ['MediaConverter-v9.9.9-slim.tar.gz', 'MediaConverterTUI-v9.9.9-slim.tar.gz'],
        )

    def test_pack_raises_when_no_products_at_all(self):
        with self.assertRaises(FileNotFoundError):
            pack(self.tmp, self.tmp / 'dist-release', 'v9.9.9')

    def test_pack_macos_app_bundle(self):
        """macOS GUI 产物是 .app 包：按 .app 打包，归档名仍不带 .app"""
        bundle = self.tmp / 'MediaConverter-slim.app' / 'Contents' / 'MacOS'
        bundle.mkdir(parents=True)
        (bundle / 'MediaConverter-slim').write_text('bin', encoding='utf-8')
        dist = self.tmp / 'dist-release'

        with fake_platform(macos=True):
            produced = pack(self.tmp, dist, 'v9.9.9')

        self.assertEqual([p.name for p in produced], ['MediaConverter-v9.9.9-slim.tar.gz'])
        with tarfile.open(produced[0]) as tf:
            names = tf.getnames()
        self.assertIn('MediaConverter-slim.app', names)
        self.assertIn('MediaConverter-slim.app/Contents/MacOS/MediaConverter-slim', names)

    def test_pack_macos_mixed_app_and_directory(self):
        """macOS 上 GUI 是 .app、TUI 是普通目录，两者都要能打包"""
        bundle = self.tmp / 'MediaConverter.app' / 'Contents' / 'MacOS'
        bundle.mkdir(parents=True)
        (bundle / 'MediaConverter').write_text('bin', encoding='utf-8')
        self._make_product(self.tmp, 'MediaConverterTUI-slim', {'MediaConverterTUI-slim': 'bin'})
        dist = self.tmp / 'dist-release'

        with fake_platform(macos=True):
            produced = pack(self.tmp, dist, 'v9.9.9')

        self.assertEqual(
            sorted(p.name for p in produced),
            ['MediaConverter-v9.9.9-full.tar.gz', 'MediaConverterTUI-v9.9.9-slim.tar.gz'],
        )

    def test_product_source_prefers_plain_directory(self):
        """目录与 .app 同时存在时优先普通目录"""
        self._make_product(self.tmp, 'MediaConverter', {'MediaConverter': 'bin'})
        self.assertEqual(product_source(self.tmp, 'MediaConverter'),
                         self.tmp / 'MediaConverter')
        self.assertIsNone(product_source(self.tmp, 'MediaConverterTUI'))


class TestPackagingScripts(unittest.TestCase):
    """packaging/ 下的发布脚本静态检查（本机无 bash / Linux，只能查结构约定）"""

    def _read(self, relative: str) -> str:
        path = ROOT / relative
        self.assertTrue(path.is_file(), f'缺少文件: {relative}')
        return path.read_text(encoding='utf-8')

    def _checkout_forces_crlf(self) -> bool:
        """本次 checkout 是否会把文本文件转成 CRLF（``core.autocrlf=true``）

        Windows 上 ``core.autocrlf=true`` 时 git 在 checkout 阶段把 blob（LF）
        写成 CRLF，工作树里的 ``.sh`` 因此带 ``\\r\\n`` —— 这与脚本内容无关，
        不能当作脚本用 CRLF 的证据。
        """
        try:
            result = subprocess.run(
                ['git', 'config', '--get', 'core.autocrlf'],
                cwd=str(ROOT), capture_output=True, text=True, timeout=10,
                **pc.no_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 and result.stdout.strip().lower() == 'true'

    def test_shell_scripts_use_lf_and_env_bash(self):
        crlf_from_checkout = self._checkout_forces_crlf()
        for relative in ('packaging/linux/build_appimage.sh', 'packaging/macos/make_dmg.sh'):
            data = (ROOT / relative).read_bytes()
            if not crlf_from_checkout:
                self.assertNotIn(b'\r\n', data, f'{relative} 必须用 LF 换行')
            text = data.decode('utf-8').replace('\r\n', '\n')
            self.assertTrue(text.startswith('#!/usr/bin/env bash'), relative)
            self.assertIn('set -euo pipefail', text, relative)

    def test_scripts_brace_variables_before_non_ascii(self):
        """裸变量紧跟非 ASCII 字符时必须写成 ``${VAR}``

        macOS 自带的 bash 3.2 会把紧跟变量的多字节字符（中文 / 全角括号）首字节
        当成变量名的一部分，例如 ``$OUT_NAME（...）`` 报 ``OUT_NAME<乱码>: unbound
        variable``（CI 上真实踩过），所以 ``$VAR`` 后面紧跟中文一律不合格。
        """
        for relative in ('packaging/linux/build_appimage.sh', 'packaging/macos/make_dmg.sh'):
            with self.subTest(script=relative):
                text = self._read(relative)
                offenders = [
                    line.strip()
                    for line in text.splitlines()
                    if _BARE_VAR_BEFORE_NON_ASCII.search(line)
                ]
                self.assertEqual(offenders, [],
                                 f'{relative} 有裸变量紧跟非 ASCII 字符，请改用 ${{VAR}}')

    def test_build_appimage_script_contract(self):
        text = self._read('packaging/linux/build_appimage.sh')
        # 用法：<app-dir> <out-dir>，参数个数不对时打印用法并以非 0 退出
        self.assertIn('APP_DIR=$1', text)
        self.assertIn('OUT_DIR=$2', text)
        self.assertIn('if [ "$#" -ne 2 ]', text)
        # AppDir 结构
        self.assertIn('usr/bin', text)
        self.assertIn('usr/share/icons/hicolor/256x256/apps', text)
        self.assertIn('usr/share/applications', text)
        self.assertIn('AppRun', text)
        self.assertIn('chmod 755', text)
        # appimagetool：可用环境变量覆盖，找不到时给下载地址并非 0 退出。
        # 无 FUSE 的 CI / 容器里用 --appimage-extract-and-run 解包运行。
        self.assertIn('APPIMAGETOOL', text)
        self.assertIn('--appimage-extract-and-run', text)
        self.assertIn('https://github.com/AppImage/appimagetool/releases', text)
        self.assertIn('exit 1', text)

    def test_desktop_entry_contract(self):
        text = self._read('packaging/linux/mediaconverter.desktop')
        self.assertIn('[Desktop Entry]', text)
        lines = {line.split('=', 1)[0]: line.split('=', 1)[1]
                 for line in text.splitlines()
                 if '=' in line and not line.startswith('[')}
        self.assertEqual(lines['Exec'], 'MediaConverter %F')
        self.assertEqual(lines['Icon'], 'mediaconverter')
        self.assertEqual(lines['Categories'], 'AudioVideo;Audio;Video;')
        self.assertEqual(lines['Terminal'], 'false')
        self.assertEqual(lines['Type'], 'Application')

    def test_make_dmg_script_contract(self):
        text = self._read('packaging/macos/make_dmg.sh')
        self.assertIn('uname -s', text)
        self.assertIn('Darwin', text)
        self.assertIn('APP_PATH=$1', text)
        self.assertIn('OUT_DIR=$2', text)
        self.assertIn('hdiutil create', text)
        self.assertIn('-format UDZO', text)
        self.assertIn('-srcfolder', text)
        self.assertIn('-ov', text)

    def test_usage_documents_version_source_not_env_override(self):
        """usage 不再宣传 APP_VERSION 环境变量；版本号唯一来源是 core/constants.py。"""
        for relative in ('packaging/linux/build_appimage.sh', 'packaging/macos/make_dmg.sh'):
            with self.subTest(script=relative):
                text = self._read(relative)
                start = text.index("cat <<'EOF'")
                end = text.index('\nEOF', start)
                usage = text[start:end]
                self.assertNotIn('APP_VERSION', usage,
                                 'usage 里不能残留 APP_VERSION 环境变量覆盖说明')
                self.assertIn('不支持环境变量覆盖', usage)
                self.assertIn('core/constants.py', usage)

    def test_make_dmg_signs_inside_out_and_supports_notarization(self):
        """dmg 签名由内到外且不用 --deep；可选 notarize（有凭据才执行）。"""
        text = self._read('packaging/macos/make_dmg.sh')
        code = '\n'.join(line for line in text.splitlines()
                         if not line.lstrip().startswith('#'))
        self.assertNotIn('--deep', code)
        self.assertIn('MACOS_SIGN_IDENTITY', text)
        self.assertIn('sign_nested_code', text)
        self.assertIn('--entitlements', text)
        self.assertIn('notarytool submit', text)
        self.assertIn('stapler staple', text)
        self.assertIn('codesign --verify --strict', text)

    def test_build_appimage_passes_pinned_runtime(self):
        """appimagetool 构建时传入已校验的固定 runtime，避免联网拉取 latest。"""
        text = self._read('packaging/linux/build_appimage.sh')
        self.assertIn('APPIMAGETOOL_RUNTIME', text)
        self.assertIn('--runtime-file', text)
        self.assertIn('--appimage-extract-and-run', text)

    def test_scripts_read_version_from_project(self):
        """版本号唯一来源是 core/constants.py：Info.plist 默认 0.0.0 不能进包名

        两个脚本都先 ``from core.constants import APP_VERSION``；make_dmg 只有在
        项目版本读不到时才退回 PlistBuddy 读 Info.plist，所以项目读取必须在前。
        """
        for relative in ('packaging/linux/build_appimage.sh', 'packaging/macos/make_dmg.sh'):
            with self.subTest(script=relative):
                self.assertIn('core.constants import APP_VERSION', self._read(relative))

        text = self._read('packaging/macos/make_dmg.sh')
        self.assertLess(text.index('core.constants import APP_VERSION'),
                        text.index('PlistBuddy'),
                        '应先读项目 APP_VERSION，读不到才退回 Info.plist')

    def test_gen_icon_script_contract(self):
        text = self._read('packaging/gen_icon.py')
        self.assertIn('ico', text)
        self.assertIn('Miku.ico', text)
        self.assertIn('build', text)
        self.assertIn('MediaConverter-256.png', text)
        self.assertIn('QT_QPA_PLATFORM', text)
        self.assertIn('offscreen', text)


class TestMainEntry(unittest.TestCase):
    """main() 的退出码与提示"""

    def test_main_reports_missing_products(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(pack_release, 'ROOT', Path(tmp)), \
                    contextlib.redirect_stdout(out):
                code = pack_release.main(['--dist', str(Path(tmp) / 'dist-release')])
        self.assertEqual(code, 1)
        self.assertIn('build.py', out.getvalue())


if __name__ == '__main__':
    unittest.main()
