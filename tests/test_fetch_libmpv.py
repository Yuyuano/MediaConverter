#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scripts/fetch_libmpv.py`` 的契约测试（不联网、不下载大文件）。

覆盖：
- 固定版本常量（URL 不是 latest、SHA256 为 64 位 hex、许可证常量成对）；
- 只挑选 ``libmpv-2.dll`` / ``LICENSE*`` / ``README*`` 安装，忽略头文件 / 导入库；
- 伪造 7z 输出验证解压调用与输出目录，7z / py7zr 失败时的报错；
- 下载 SHA256 / 大小校验、失败路径返回非 0、临时压缩包与解压目录清理；
- ``--sha256`` 输出正确、``--check`` 只探测不下载。
"""

import contextlib
import hashlib
import importlib.util
import io
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / 'scripts' / 'fetch_libmpv.py'


def _load_script_module():
    """按文件路径加载脚本模块（scripts/ 不是 Python 包）"""
    spec = importlib.util.spec_from_file_location('fetch_libmpv', SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch = _load_script_module()


class _FakeResponse:
    """模拟 urllib.request.urlopen 的响应（内存流）"""

    def __init__(self, payload: bytes = b'', status: int = 200):
        self._stream = io.BytesIO(payload)
        self.status = status
        self.headers = {'Content-Length': str(len(payload))}

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class TestConstants(unittest.TestCase):
    """固定版本常量必须是「具体版本 + 64 位 SHA256」，不能是占位 / latest"""

    def test_version_is_non_empty(self):
        self.assertTrue(isinstance(fetch.LIBMPV_VERSION, str))
        self.assertTrue(fetch.LIBMPV_VERSION.strip())
        self.assertTrue(fetch.LIBMPV_BUILD.strip())

    def test_url_is_pinned_not_latest(self):
        url = fetch.LIBMPV_URL
        self.assertTrue(url.startswith('https://'), url)
        self.assertIn(fetch.LIBMPV_BUILD, url)
        self.assertIn('.7z', url)
        self.assertNotIn('latest', url.lower())
        # 必须指向 mpv-dev（libmpv 运行库），不是只带 mpv.exe 的播放器包
        self.assertIn('mpv-dev-x86_64-', url)

    def test_sha256_format(self):
        self.assertRegex(fetch.LIBMPV_SHA256, r'^[0-9a-f]{64}$')

    def test_archive_size_is_positive(self):
        self.assertGreater(fetch.LIBMPV_ARCHIVE_SIZE, 0)
        self.assertLess(fetch.LIBMPV_ARCHIVE_SIZE, 500 * 1024 * 1024)

    def test_license_files_are_pinned(self):
        self.assertTrue(fetch.LICENSE_FILES)
        for filename, url, sha256 in fetch.LICENSE_FILES:
            with self.subTest(filename=filename):
                self.assertTrue(filename.lower().startswith(('license', 'readme', 'copyright')))
                self.assertTrue(url.startswith('https://'), url)
                self.assertRegex(sha256, r'^[0-9a-f]{64}$')

    def test_validate_constants_accepts_shipped_values(self):
        fetch._validate_constants()  # 不抛异常即通过

    def test_validate_constants_rejects_placeholder_sha(self):
        with patch.object(fetch, 'LIBMPV_SHA256', ''):
            with self.assertRaises(fetch.FetchError):
                fetch._validate_constants()

    def test_validate_constants_rejects_latest_url(self):
        with patch.object(fetch, 'LIBMPV_URL', 'https://example.com/latest/mpv-dev-x86_64.7z'):
            with self.assertRaises(fetch.FetchError):
                fetch._validate_constants()

    def test_validate_constants_rejects_empty_version(self):
        with patch.object(fetch, 'LIBMPV_VERSION', '  '):
            with self.assertRaises(fetch.FetchError):
                fetch._validate_constants()


class TestAssetFiltering(unittest.TestCase):
    """只安装 libmpv-2.dll / LICENSE* / README*，README.md 不覆盖项目文档"""

    def test_is_wanted_asset(self):
        for name in ('libmpv-2.dll', 'LIBMPV-2.DLL', 'LICENSE.GPL',
                     'license.txt', 'README.md', 'README'):
            with self.subTest(name=name):
                self.assertTrue(fetch.is_wanted_asset(name))
        for name in ('libmpv.dll.a', 'client.h', 'mpv.exe', 'mpv-2.dll', 'settings.json'):
            with self.subTest(name=name):
                self.assertFalse(fetch.is_wanted_asset(name))

    def _build_extract_tree(self, root: Path) -> Path:
        extract = root / 'extract'
        (extract / 'include' / 'mpv').mkdir(parents=True)
        (extract / 'libmpv-2.dll').write_bytes(b'dll-bytes')
        (extract / 'libmpv.dll.a').write_bytes(b'import-lib')
        (extract / 'include' / 'mpv' / 'client.h').write_bytes(b'header')
        (extract / 'LICENSE.GPL').write_text('GPLv2 text', encoding='utf-8')
        (extract / 'README.md').write_text('upstream readme', encoding='utf-8')
        return extract

    def test_copy_assets_only_wanted_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            extract = self._build_extract_tree(root)
            dest = root / 'libmpv'
            dest.mkdir()
            (dest / 'README.md').write_text('project docs', encoding='utf-8')

            copied = fetch.copy_assets(extract, dest)

            self.assertEqual(sorted(copied),
                             ['LICENSE.GPL', 'README.upstream.md', 'libmpv-2.dll'])
            self.assertEqual((dest / 'libmpv-2.dll').read_bytes(), b'dll-bytes')
            self.assertTrue((dest / 'LICENSE.GPL').is_file())
            self.assertEqual((dest / 'README.md').read_text(encoding='utf-8'),
                             'project docs', '项目 README.md 不能被上游文档覆盖')
            self.assertEqual((dest / 'README.upstream.md').read_text(encoding='utf-8'),
                             'upstream readme')
            self.assertFalse((dest / 'libmpv.dll.a').exists())
            self.assertFalse((dest / 'client.h').exists())

    def test_copy_assets_without_dll_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            extract = root / 'extract'
            extract.mkdir()
            (extract / 'LICENSE.GPL').write_text('GPLv2 text', encoding='utf-8')
            with self.assertRaises(fetch.FetchError) as ctx:
                fetch.copy_assets(extract, root / 'libmpv')
            self.assertIn('libmpv-2.dll', str(ctx.exception))


class TestExtraction(unittest.TestCase):
    """7z / py7zr 依次尝试；错误信息要能指导安装 7-Zip"""

    def test_find_7z_uses_shutil_which(self):
        with patch.object(fetch.shutil, 'which',
                          side_effect=lambda name: 'C:/tools/7z.exe' if name == '7z' else None):
            self.assertEqual(fetch.find_7z(), 'C:/tools/7z.exe')

    def test_find_7z_returns_none_without_tool(self):
        with patch.object(fetch.shutil, 'which', return_value=None), \
                patch.object(fetch.os, 'name', 'posix'):
            self.assertIsNone(fetch.find_7z())

    def test_find_7z_falls_back_to_program_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / '7-Zip' / '7z.exe'
            candidate.parent.mkdir(parents=True)
            candidate.write_bytes(b'')
            with patch.object(fetch.shutil, 'which', return_value=None), \
                    patch.object(fetch.os, 'name', 'nt'), \
                    patch.dict(fetch.os.environ, {'ProgramFiles': tmp}, clear=False):
                self.assertEqual(fetch.find_7z(), str(candidate))

    def test_extract_archive_uses_fake_7z_output(self):
        """伪造 7z 输出：命令必须是 ``x <archive> -o<dir> -y``，产物落在目标目录"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / 'mpv-dev-x86_64.7z'
            archive.write_bytes(b'fake-archive')
            target = root / 'extract'
            calls = []

            def fake_run(command, **_kwargs):
                calls.append(command)
                output_dir = Path(command[3][2:])  # '-o<dir>'
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / 'libmpv-2.dll').write_bytes(b'dll')
                return subprocess.CompletedProcess(command, 0, 'Everything is Ok', '')

            with patch.object(fetch, 'find_7z', return_value='C:/fake/7z.exe'), \
                    patch.object(fetch.subprocess, 'run', side_effect=fake_run):
                fetch.extract_archive(archive, target)

            self.assertTrue((target / 'libmpv-2.dll').is_file())
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], 'x')
            self.assertEqual(calls[0][2], str(archive))
            self.assertEqual(calls[0][3], f'-o{target}')
            self.assertIn('-y', calls[0])

    def test_extract_archive_falls_back_to_py7zr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / 'mpv-dev-x86_64.7z'
            archive.write_bytes(b'fake')
            target = root / 'extract'

            def fake_py7zr(_archive, out_dir):
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / 'libmpv-2.dll').write_bytes(b'dll')

            with patch.object(fetch, 'find_7z', return_value=None), \
                    patch.object(fetch, '_extract_with_py7zr', side_effect=fake_py7zr):
                fetch.extract_archive(archive, target)
            self.assertTrue((target / 'libmpv-2.dll').is_file())

    def test_extract_archive_failure_reports_both_backends(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / 'bad.7z'
            archive.write_bytes(b'fake')

            def fake_run(command, **_kwargs):
                return subprocess.CompletedProcess(command, 2, '', 'Unsupported method')

            with patch.object(fetch, 'find_7z', return_value='7z'), \
                    patch.object(fetch.subprocess, 'run', side_effect=fake_run), \
                    patch.object(fetch, '_extract_with_py7zr',
                                 side_effect=fetch.FetchError('未安装 py7zr')):
                with self.assertRaises(fetch.FetchError) as ctx:
                    fetch.extract_archive(archive, Path(tmp) / 'extract')
            message = str(ctx.exception)
            self.assertIn('解压失败', message)
            self.assertIn('Unsupported method', message)
            self.assertIn('py7zr', message)


class TestDownload(unittest.TestCase):
    """下载：返回 SHA256、大小校验、失败清理半成品"""

    def test_download_returns_sha256(self):
        payload = b'libmpv-archive-bytes'
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'archive.7z'
            with patch.object(fetch.urllib.request, 'urlopen',
                              side_effect=lambda *_a, **_k: _FakeResponse(payload)):
                actual = fetch.download_file(
                    'https://example.com/a.7z', target, expected_size=len(payload))
            self.assertEqual(actual, hashlib.sha256(payload).hexdigest())
            self.assertEqual(target.read_bytes(), payload)

    def test_download_size_mismatch_fails_and_removes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'archive.7z'
            with patch.object(fetch.urllib.request, 'urlopen',
                              side_effect=lambda *_a, **_k: _FakeResponse(b'abc')):
                with self.assertRaises(fetch.FetchError) as ctx:
                    fetch.download_file(
                        'https://example.com/a.7z', target, expected_size=999)
            self.assertIn('大小不符', str(ctx.exception))
            self.assertFalse(target.exists())

    def test_download_network_error_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'archive.7z'
            with patch.object(fetch.urllib.request, 'urlopen',
                              side_effect=OSError('connection refused')):
                with self.assertRaises(fetch.FetchError) as ctx:
                    fetch.download_file('https://example.com/a.7z', target)
            self.assertIn('下载失败', str(ctx.exception))
            self.assertIn('connection refused', str(ctx.exception))

    def test_download_progress_output(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'archive.7z'
            with patch.object(fetch.urllib.request, 'urlopen',
                              side_effect=lambda *_a, **_k: _FakeResponse(b'x' * 10)), \
                    contextlib.redirect_stdout(out):
                fetch.download_file('https://example.com/a.7z', target, show_progress=True)
        self.assertIn('下载进度', out.getvalue())


class TestInstallPipeline(unittest.TestCase):
    """install_libmpv：成功安装 + 临时目录清理；失败不留下半成品"""

    def test_install_success_and_cleanup(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / 'libmpv'
            dest.mkdir()
            stale = dest / '.libmpv-fetch-stale'
            stale.mkdir()
            (stale / 'leftover.7z').write_bytes(b'old')
            temp_root = root / 'fetch-temp'
            temp_root.mkdir()
            mkdtemp_calls = []

            def fake_mkdtemp(*_args, **kwargs):
                mkdtemp_calls.append(kwargs)
                return str(temp_root)

            def fake_download(url, target, **_kwargs):
                self.assertEqual(url, fetch.LIBMPV_URL)
                Path(target).write_bytes(b'fake-7z')
                return fetch.LIBMPV_SHA256

            def fake_extract(archive, target):
                self.assertTrue(Path(archive).is_file(), '解压前压缩包应已下载')
                target = Path(target)
                (target / 'include' / 'mpv').mkdir(parents=True)
                (target / 'libmpv-2.dll').write_bytes(b'dll' * 8)
                (target / 'include' / 'mpv' / 'client.h').write_bytes(b'header')

            def fake_licenses(dest_dir):
                paths = []
                for name in ('LICENSE.GPL', 'Copyright'):
                    path = Path(dest_dir) / name
                    path.write_text(name, encoding='utf-8')
                    paths.append(path)
                return paths

            with patch.object(fetch.tempfile, 'mkdtemp', side_effect=fake_mkdtemp), \
                    patch.object(fetch, 'download_file', side_effect=fake_download), \
                    patch.object(fetch, 'extract_archive', side_effect=fake_extract), \
                    patch.object(fetch, 'fetch_licenses', side_effect=fake_licenses), \
                    patch.object(fetch, 'LIBMPV_DLL_MIN_SIZE', 0), \
                    contextlib.redirect_stdout(out):
                installed = fetch.install_libmpv(dest)

            self.assertEqual(mkdtemp_calls[0].get('dir'), str(dest),
                             '临时下载/解压目录必须在 --dest 下（不写用户临时目录）')
            self.assertFalse(temp_root.exists(), '下载压缩包与解压目录必须清理')
            self.assertFalse(stale.exists(), '上次异常退出的临时目录应被清理')
            self.assertTrue((dest / 'libmpv-2.dll').is_file())
            self.assertFalse((dest / 'client.h').exists())
            self.assertTrue((dest / 'LICENSE.GPL').is_file())
            self.assertEqual({path.name for path in installed},
                             {'libmpv-2.dll', 'LICENSE.GPL', 'Copyright'})
            text = out.getvalue()
            self.assertIn('SHA256 校验通过', text)
            self.assertIn('libmpv 安装完成', text)

    def test_install_sha256_mismatch_fails_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / 'libmpv'
            temp_root = root / 'fetch-temp'
            temp_root.mkdir()

            def fake_download(_url, target, **_kwargs):
                Path(target).write_bytes(b'fake-7z')
                return '0' * 64

            with patch.object(fetch.tempfile, 'mkdtemp', return_value=str(temp_root)), \
                    patch.object(fetch, 'download_file', side_effect=fake_download), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(fetch.FetchError) as ctx:
                    fetch.install_libmpv(dest)
            self.assertIn('SHA256 不匹配', str(ctx.exception))
            self.assertFalse(temp_root.exists())
            self.assertFalse((dest / 'libmpv-2.dll').exists())

    def test_install_without_dll_in_archive_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / 'libmpv'
            temp_root = root / 'fetch-temp'
            temp_root.mkdir()

            def fake_download(_url, target, **_kwargs):
                Path(target).write_bytes(b'fake-7z')
                return fetch.LIBMPV_SHA256

            def fake_extract(_archive, target):
                Path(target).mkdir(parents=True, exist_ok=True)
                (Path(target) / 'LICENSE.GPL').write_text('gpl', encoding='utf-8')

            with patch.object(fetch.tempfile, 'mkdtemp', return_value=str(temp_root)), \
                    patch.object(fetch, 'download_file', side_effect=fake_download), \
                    patch.object(fetch, 'extract_archive', side_effect=fake_extract), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(fetch.FetchError) as ctx:
                    fetch.install_libmpv(dest)
            self.assertIn('libmpv-2.dll', str(ctx.exception))
            self.assertFalse(temp_root.exists())

    def test_install_rejects_suspiciously_small_dll(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / 'libmpv'
            temp_root = root / 'fetch-temp'
            temp_root.mkdir()

            def fake_download(_url, target, **_kwargs):
                Path(target).write_bytes(b'fake-7z')
                return fetch.LIBMPV_SHA256

            def fake_extract(_archive, target):
                Path(target).mkdir(parents=True, exist_ok=True)
                (Path(target) / 'libmpv-2.dll').write_bytes(b'tiny')

            with patch.object(fetch.tempfile, 'mkdtemp', return_value=str(temp_root)), \
                    patch.object(fetch, 'download_file', side_effect=fake_download), \
                    patch.object(fetch, 'extract_archive', side_effect=fake_extract), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(fetch.FetchError) as ctx:
                    fetch.install_libmpv(dest)
            self.assertIn('大小异常', str(ctx.exception))
            self.assertFalse(temp_root.exists())


class TestCheckMode(unittest.TestCase):
    """--check：只打印常量 + HEAD 探测，不下载压缩包"""

    def test_check_prints_constants_and_does_not_download(self):
        out = io.StringIO()
        with patch.object(fetch, '_probe_url') as probe, \
                patch.object(fetch, 'download_file',
                             side_effect=AssertionError('--check 不应下载压缩包')), \
                contextlib.redirect_stdout(out):
            code = fetch.main(['--check'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        probe.assert_called_once_with(fetch.LIBMPV_URL)
        self.assertIn(fetch.LIBMPV_VERSION, text)
        self.assertIn(fetch.LIBMPV_URL, text)
        self.assertIn(fetch.LIBMPV_SHA256, text)
        self.assertIn('URL 可达', text)

    def test_check_unreachable_returns_nonzero(self):
        out = io.StringIO()
        with patch.object(fetch, '_probe_url',
                          side_effect=fetch.FetchError('URL 不可达（HTTP 404）')), \
                contextlib.redirect_stdout(out):
            code = fetch.main(['--check'])
        self.assertEqual(code, 1)
        self.assertIn('HTTP 404', out.getvalue())

    def test_check_rejects_invalid_constants(self):
        out = io.StringIO()
        with patch.object(fetch, 'LIBMPV_SHA256', 'not-a-hash'), \
                contextlib.redirect_stdout(out):
            code = fetch.main(['--check'])
        self.assertEqual(code, 1)
        self.assertIn('LIBMPV_SHA256', out.getvalue())


class TestSha256Mode(unittest.TestCase):
    """--sha256 FILE：输出与 hashlib 一致的哈希（维护常量用）"""

    def test_sha256_prints_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mpv-dev-x86_64.7z'
            payload = b'pinned archive content'
            path.write_bytes(payload)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = fetch.main(['--sha256', str(path)])
        self.assertEqual(code, 0)
        self.assertIn(hashlib.sha256(payload).hexdigest(), out.getvalue())
        self.assertIn(path.name, out.getvalue())

    def test_sha256_missing_file_returns_nonzero(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = fetch.main(['--sha256', str(ROOT / 'no-such-archive.7z')])
        self.assertEqual(code, 1)
        self.assertIn('文件不存在', out.getvalue())


class TestMainEntry(unittest.TestCase):
    """main() 退出码 / --dest 解析 / 互斥参数"""

    def test_main_success_returns_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp) / 'libmpv-2.dll'
            dll.write_bytes(b'dll')
            out = io.StringIO()
            with patch.object(fetch, 'install_libmpv', return_value=[dll]), \
                    contextlib.redirect_stdout(out):
                code = fetch.main(['--dest', tmp])
        self.assertEqual(code, 0)
        self.assertIn('已就绪', out.getvalue())

    def test_main_failure_returns_nonzero(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(fetch, 'install_libmpv',
                          side_effect=fetch.FetchError('模拟下载失败')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fetch.main(['--dest', 'unused'])
        self.assertEqual(code, 1)
        self.assertIn('模拟下载失败', err.getvalue())

    def test_main_os_error_returns_nonzero(self):
        err = io.StringIO()
        with patch.object(fetch, 'install_libmpv', side_effect=OSError('disk full')), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            code = fetch.main(['--dest', 'unused'])
        self.assertEqual(code, 1)
        self.assertIn('disk full', err.getvalue())

    def test_dest_default_and_override(self):
        self.assertEqual(fetch.parse_args([]).dest, fetch.DEFAULT_DEST)
        self.assertEqual(fetch.parse_args(['--dest', 'custom']).dest, Path('custom'))

    def test_check_and_sha256_are_mutually_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fetch.parse_args(['--check', '--sha256', 'x.7z'])

    def test_script_cli_help(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--help'],
            capture_output=True, text=True, cwd=str(ROOT), timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('--dest', proc.stdout)
        self.assertIn('--check', proc.stdout)
        self.assertIn('--sha256', proc.stdout)


if __name__ == '__main__':
    unittest.main()
