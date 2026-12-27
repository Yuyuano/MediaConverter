"""审查报告回归：更新器 / 下载链 / 代理 / winget / fetch_libmpv 的安全加固。

全部网络、PowerShell、winget 与 7z 调用都 mock；文件只写测试自建临时目录。
对应 ``docs/reviews/2026-12-21-audit.md`` 的「P1 更新器与下载链」8 条与「P2 更新器与
下载链」相关条目；覆盖关系见 ``docs/reviews/2026-12-21-audit-updater.md``。
"""
import hashlib
import os
import stat
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from core import paths  # noqa: E402
from core import updater  # noqa: E402
from core import updater_script  # noqa: E402
from core.constants import APP_RELEASES_URL  # noqa: E402
from platform_fixtures import windows_platform  # noqa: E402


class _Resp:
    """最小 urlopen 响应替身：按块返回，支持 read / headers / 上下文管理。"""

    def __init__(self, chunks, headers=None):
        self._chunks = list(chunks)
        self.headers = headers or {}

    def read(self, _size=-1):
        return self._chunks.pop(0) if self._chunks else b''

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _trusted(name):
    return f'https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/{name}'


def _asset(name='a.zip', size=0, digest=''):
    return updater.ReleaseAsset(name=name, url=_trusted(name), size=size, digest=digest)


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _build(ui='gui', variant='full', installed=False, program_dir='.'):
    return updater.BuildInfo(
        ui=ui, variant=variant, frozen=True, installed=installed,
        program_dir=Path(program_dir), exe_path=None)


def _feed(href='https://github.com/Yuyuano/MediaConverter/releases/tag/v9.9.9',
          prolog=''):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        + prolog
        + '<feed xmlns="http://www.w3.org/2005/Atom">\n'
        '  <entry>\n'
        '    <id>tag:github.com,2008:Repository/1/v9.9.9</id>\n'
        f'    <link rel="alternate" type="text/html" href="{href}"/>\n'
        '    <title>MediaConverter v9.9.9</title>\n'
        '    <updated>2026-12-08T08:39:46Z</updated>\n'
        '    <content type="html">notes</content>\n'
        '  </entry>\n'
        '</feed>\n')


class TestUrlWhitelist(unittest.TestCase):
    """P1-4 / P2-4 / P2 构建#7：出口白名单只允许 GitHub HTTPS。"""

    def test_trusted_github_urls_accepted(self):
        for url in (
            'https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/a.zip',
            'https://api.github.com/repos/Yuyuano/MediaConverter/releases/latest',
            'https://objects.githubusercontent.com/github-production-release-asset/x',
            'https://release-assets.githubusercontent.com/x',
            'https://raw.githubusercontent.com/mpv-player/mpv/master/LICENSE.GPL',
            'https://codeload.github.com/Yuyuano/MediaConverter/zip/refs/tags/v9.9.9',
        ):
            with self.subTest(url=url):
                self.assertTrue(updater.is_trusted_update_url(url))

    def test_untrusted_urls_rejected(self):
        for url in (
            'http://github.com/Yuyuano/MediaConverter/releases',
            'https://example.com/update.zip',
            'https://github.com.evil.example/update.zip',
            'https://evil.example/https://github.com/x',
            'file:///etc/passwd',
            'javascript:alert(1)',
            'https://user:pass@github.com/x',
            '//github.com/x',
            '',
        ):
            with self.subTest(url=url):
                self.assertFalse(updater.is_trusted_update_url(url))

    def test_open_url_refuses_untrusted(self):
        with patch.object(updater.webbrowser, 'open', return_value=True) as opened:
            self.assertFalse(updater.open_url('https://evil.example/x'))
            self.assertFalse(updater.open_url('http://github.com/x'))
            self.assertFalse(updater.open_url('file:///etc/passwd'))
        opened.assert_not_called()

    def test_open_url_allows_trusted(self):
        with patch.object(updater.webbrowser, 'open', return_value=True) as opened:
            self.assertTrue(updater.open_url(
                'https://github.com/Yuyuano/MediaConverter/releases'))
        opened.assert_called_once()

    def test_http_helpers_reject_untrusted_urls(self):
        with self.assertRaises(updater.UpdateError):
            updater._http_get_json('https://evil.example/api', 1.0)
        with self.assertRaises(updater.UpdateError):
            updater._http_get_text('http://api.github.com/feed', 1.0)
        with self.assertRaises(updater.UpdateError):
            updater._open_stream('https://evil.example/a.zip', 1.0)
        with self.assertRaises(updater.UpdateError):
            updater._fetch_text('https://evil.example/SHA256SUMS.txt', 1.0)

    def test_redirect_handler_rejects_downgrade_and_untrusted_host(self):
        handler = updater._TrustedRedirectHandler()
        request = urllib.request.Request('https://github.com/x')
        for target in ('http://github.com/x', 'https://evil.example/x',
                       'file:///etc/passwd'):
            with self.subTest(target=target):
                with self.assertRaises(urllib.error.URLError):
                    handler.redirect_request(
                        request, None, 302, 'Found', {}, target)

    def test_redirect_handler_allows_trusted_target(self):
        handler = updater._TrustedRedirectHandler()
        request = urllib.request.Request('https://github.com/x')
        redirected = handler.redirect_request(
            request, None, 302, 'Found', {},
            'https://objects.githubusercontent.com/asset')
        self.assertEqual(
            redirected.full_url, 'https://objects.githubusercontent.com/asset')


class TestReleaseParsingHardening(unittest.TestCase):
    """P1-5 / P2-2 / P2-5 / P2 构建#7：Atom 防实体膨胀、响应限长、URL 过滤。"""

    def _payload(self, assets, html_url='https://github.com/Yuyuano/MediaConverter/releases/tag/v9.9.9'):
        return {
            'tag_name': 'v9.9.9',
            'name': 'MediaConverter v9.9.9',
            'body': 'notes',
            'html_url': html_url,
            'published_at': '2026-12-08T08:39:46Z',
            'assets': assets,
        }

    def test_parse_release_drops_untrusted_asset_urls(self):
        payload = self._payload([
            {'name': 'good.zip', 'browser_download_url': _trusted('good.zip'), 'size': 10},
            {'name': 'http.zip', 'browser_download_url': 'http://github.com/x/http.zip', 'size': 10},
            {'name': 'evil.zip', 'browser_download_url': 'https://evil.example/evil.zip', 'size': 10},
            {'name': 'file.zip', 'browser_download_url': 'file:///etc/passwd', 'size': 10},
        ])
        info = updater.parse_release(payload)
        self.assertEqual([a.name for a in info.assets], ['good.zip'])

    def test_parse_release_untrusted_page_url_falls_back(self):
        payload = self._payload([], html_url='https://evil.example/releases/tag/v9.9.9')
        info = updater.parse_release(payload)
        self.assertEqual(info.page_url, APP_RELEASES_URL)

    def test_parse_feed_rejects_doctype_entity(self):
        bomb = _feed(prolog='<!DOCTYPE lolz [<!ENTITY lol "lol">]>\n')
        with self.assertRaises(ValueError) as ctx:
            updater.parse_release_feed(bomb)
        self.assertIn('DOCTYPE', str(ctx.exception))

    def test_parse_feed_rejects_oversize_input(self):
        with patch.object(updater, 'MAX_FEED_BYTES', 10):
            with self.assertRaises(ValueError):
                updater.parse_release_feed(_feed())

    def test_parse_feed_untrusted_link_falls_back(self):
        info = updater.parse_release_feed(_feed(href='https://evil.example/tag/v9.9.9'))
        self.assertEqual(info.version, '9.9.9')
        self.assertEqual(info.page_url, APP_RELEASES_URL)

    def test_read_limited_rejects_oversize_metadata(self):
        with self.assertRaises(ValueError):
            updater._read_limited(_Resp([b'x' * 11]), 10, '测试响应')

    def test_http_get_json_oversize_raises_value_error(self):
        with patch.object(updater, '_urlopen', return_value=_Resp([b'x' * 50])), \
                patch.object(updater, 'MAX_META_BYTES', 10):
            with self.assertRaises(ValueError):
                updater._http_get_json('https://api.github.com/repos/x', 1.0)

    def test_fetch_text_oversize_raises_value_error(self):
        with patch.object(updater, '_open_stream', return_value=_Resp([b'x' * 50])), \
                patch.object(updater, 'MAX_META_BYTES', 10):
            with self.assertRaises(ValueError):
                updater._fetch_text(_trusted('SHA256SUMS.txt'), 1.0)


class TestDownloadHardening(unittest.TestCase):
    """P1-1/3/4 + P2-1/2/3/6 + P2 构建#7：上限、时限、唯一临时文件与原子发布。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.payload = b'PK\x03\x04 fake zip payload'
        self.digest = _sha(self.payload)

    def _download(self, asset, response, **kwargs):
        with patch.object(updater, '_open_stream', return_value=response):
            return updater.download_update(asset, dest_dir=self.dir, **kwargs)

    def test_rejects_untrusted_asset_url_before_opening(self):
        asset = updater.ReleaseAsset(
            'a.zip', 'https://evil.example/a.zip', digest=f'sha256:{self.digest}')
        with patch.object(updater, '_open_stream') as opener:
            with self.assertRaises(updater.UpdateError):
                updater.download_update(asset, dest_dir=self.dir)
        opener.assert_not_called()
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_malformed_content_length_does_not_escape_core_api(self):
        """畸形 Content-Length 不再让 ValueError 逃出 download_update 契约"""
        response = _Resp([self.payload, b''], {'Content-Length': 'not-a-number'})
        target = self._download(
            _asset(digest=f'sha256:{self.digest}'), response)
        self.assertEqual(target.read_bytes(), self.payload)

    def test_rejects_declared_size_over_limit_before_opening(self):
        asset = _asset(size=200, digest=f'sha256:{self.digest}')
        with patch.object(updater, '_open_stream') as opener:
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.download_update(asset, dest_dir=self.dir, max_bytes=100)
        opener.assert_not_called()
        self.assertIn('过大', str(ctx.exception))

    def test_rejects_content_length_over_limit(self):
        response = _Resp([b'x'], {'Content-Length': '100000'})
        with self.assertRaises(updater.UpdateError):
            self._download(_asset(digest=f'sha256:{self.digest}'), response,
                           max_bytes=100)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_aborts_when_stream_exceeds_limit(self):
        response = _Resp([b'x' * 60, b'y' * 60, b''], {'Content-Length': '0'})
        with self.assertRaises(updater.UpdateError) as ctx:
            self._download(_asset(digest=f'sha256:{_sha(b"x" * 60 + b"y" * 60)}'),
                           response, max_bytes=100)
        self.assertIn('上限', str(ctx.exception))
        self.assertEqual(list(self.dir.iterdir()), [], '超限后必须清理临时文件')

    def test_overall_deadline_aborts_slow_stream(self):
        response = _Resp([self.payload, b''])
        with patch.object(updater.time, 'monotonic', side_effect=[100.0, 101.0]):
            with self.assertRaises(updater.UpdateError) as ctx:
                self._download(_asset(digest=f'sha256:{self.digest}'), response,
                               overall_timeout=0.5)
        self.assertIn('超时', str(ctx.exception))
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_predictable_part_symlink_is_not_followed(self):
        """预置 <name>.part 符号链接不再被跟随写（改用 mkstemp 唯一临时文件）"""
        victim = self.dir / 'victim.bin'
        victim.write_bytes(b'keep')
        legacy_part = self.dir / 'a.zip.part'
        try:
            os.symlink(victim, legacy_part)
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        response = _Resp([self.payload, b''], {'Content-Length': str(len(self.payload))})
        target = self._download(_asset(digest=f'sha256:{self.digest}'), response)
        self.assertEqual(target.read_bytes(), self.payload)
        self.assertEqual(victim.read_bytes(), b'keep', '符号链接目标不能被写入')
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()
                   if p.name not in ('a.zip.part', 'victim.bin')),
            ['a.zip'])

    def test_target_symlink_is_rejected(self):
        victim = self.dir / 'victim.bin'
        victim.write_bytes(b'keep')
        try:
            os.symlink(victim, self.dir / 'a.zip')
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        response = _Resp([self.payload, b''], {'Content-Length': str(len(self.payload))})
        with self.assertRaises(updater.UpdateError) as ctx:
            self._download(_asset(digest=f'sha256:{self.digest}'), response)
        self.assertIn('符号链接', str(ctx.exception))
        self.assertEqual(victim.read_bytes(), b'keep')

    def test_success_leaves_no_part_files(self):
        response = _Resp([self.payload, b''], {'Content-Length': str(len(self.payload))})
        target = self._download(_asset(digest=f'sha256:{self.digest}'), response)
        self.assertEqual(target.read_bytes(), self.payload)
        self.assertEqual([p.name for p in self.dir.iterdir()], ['a.zip'])

    def test_malformed_explicit_expected_sha256_fails_closed(self):
        """显式传入非法期望哈希时直接拒绝，不悄悄回退到自动解析"""
        response = _Resp([self.payload, b''], {'Content-Length': str(len(self.payload))})
        with self.assertRaises(updater.UpdateError) as ctx:
            self._download(_asset(digest=f'sha256:{self.digest}'), response,
                           expected_sha256='not-a-hash')
        self.assertIn('格式无效', str(ctx.exception))
        self.assertEqual(list(self.dir.iterdir()), [])


class TestSettingsCacheHardening(unittest.TestCase):
    """P2-6：缓存哈希读失败 / 符号链接时清除脏记录，避免每次启动重算。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_read_failure_clears_stale_cache_record(self):
        package = self.dir / 'pkg.zip'
        package.write_bytes(b'good')
        settings = updater.UpdateSettings.load(self.dir / 'update.json')
        settings.remember_download('9.9.9', package)
        with patch.object(updater, 'file_sha256', side_effect=OSError('disk error')):
            self.assertIsNone(settings.existing_download('9.9.9'))
        loaded = updater.UpdateSettings.load(self.dir / 'update.json')
        self.assertEqual(loaded.downloaded_version, '')
        self.assertEqual(loaded.downloaded_path, '')
        self.assertEqual(loaded.downloaded_sha256, '')

    def test_symlink_candidate_is_not_reused(self):
        package = self.dir / 'pkg.zip'
        package.write_bytes(b'good')
        other = self.dir / 'other.zip'
        other.write_bytes(b'good')
        settings = updater.UpdateSettings.load(self.dir / 'update.json')
        settings.remember_download('9.9.9', package)
        package.unlink()
        try:
            os.symlink(other, package)
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        self.assertIsNone(settings.existing_download('9.9.9'))
        self.assertEqual(updater.UpdateSettings.load(
            self.dir / 'update.json').downloaded_version, '')
        self.assertTrue(other.exists(), '不得删除符号链接指向的外部文件')

    def test_updates_dir_is_private_on_posix(self):
        if os.name == 'nt':
            self.skipTest('POSIX 权限位语义')
        paths.override_data_root(self.dir / 'data')
        self.addCleanup(paths.reset_cache)
        directory = updater.updates_dir()
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)


class TestManualChecksumHint(unittest.TestCase):
    """P2-23：非 Windows 手动下载路径展示可核对的 SHA256 锚点。"""

    def _result(self, assets):
        latest = updater.ReleaseInfo(
            version='9.9.9', tag='v9.9.9', title='', notes='',
            page_url='', published_at='', assets=tuple(assets))
        return updater.UpdateCheckResult(True, '5.7.5', latest=latest)

    def test_shows_digests_when_present(self):
        digest = 'a' * 64
        hint = updater.manual_checksum_hint(self._result([
            updater.ReleaseAsset('MediaConverter-v9.9.9-full.zip', _trusted('x'),
                                 size=1, digest=f'sha256:{digest}'),
        ]))
        self.assertIn('MediaConverter-v9.9.9-full.zip', hint)
        self.assertIn(digest, hint)

    def test_points_to_sums_asset_when_no_digest(self):
        sums = updater.ReleaseAsset('SHA256SUMS.txt', _trusted('SHA256SUMS.txt'))
        hint = updater.manual_checksum_hint(self._result([sums]))
        self.assertIn('SHA256SUMS.txt', hint)
        self.assertIn('SHA256', hint)

    def test_explains_when_no_checksum_available(self):
        hint = updater.manual_checksum_hint(self._result([]))
        self.assertIn('未提供 SHA256', hint)


class TestUpdateScriptHardening(unittest.TestCase):
    """P1-2/6/7/8 + P2-7/11/12/13/14/15：脚本模板与生成/启动。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.package = self.dir / 'MediaConverter-v9.9.9-full.zip'
        self.package.write_bytes(b'zip')
        self.build = _build(program_dir=self.dir / 'MediaConverter')

    def _portable(self, **kwargs):
        kwargs.setdefault('wait_pid', 1)
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            return updater.build_update_script(self.package, self.build, **kwargs)

    def _installer(self, **kwargs):
        build = _build(installed=True, program_dir=self.dir / 'MediaConverter')
        package = self.dir / 'MediaConverter-v9.9.9-full-setup.exe'
        package.write_bytes(b'exe')
        kwargs.setdefault('wait_pid', 1)
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            return updater.build_update_script(package, build, **kwargs)

    def test_wait_pid_must_be_positive(self):
        with windows_platform():
            for bad in (0, -1, -123, None, 'abc'):
                with self.subTest(wait_pid=bad):
                    with self.assertRaises(ValueError):
                        self._portable(wait_pid=bad)
            for token in ('$WaitPid -le 0', '主进程 PID 无效'):
                self.assertIn(token, self._portable())

    def test_ps_quote_rejects_control_characters(self):
        self.assertEqual(updater_script._ps_quote("O'Brien"), "'O''Brien'")
        for bad in ('a\nb', 'a\rb', 'a\x00b'):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    updater_script._ps_quote(bad)

    def test_portable_script_reparse_and_zip_bomb_guards(self):
        with windows_platform():
            script = self._portable(expected_sha256='a' * 64)
        for token in (
            'Assert-NoReparsePoint', 'ReparsePoint', 'Assert-SafeParents',
            '$MaxEntries = 20000', '$MaxTotalBytes = 2147483648',
            '$extractedBytes', '条目数过多', '体积过大', '重解析点',
        ):
            self.assertIn(token, script)
        # 清理旧暂存目录之前必须先做重解析点检查（PowerShell 5.1 删 junction 会删到目标）
        self.assertLess(script.index('Assert-NoReparsePoint'),
                        script.index('Remove-Item -LiteralPath $stale'))

    def test_portable_script_waits_with_pid_identity_and_cancel(self):
        with windows_platform():
            script = self._portable()
        for token in (
            'Test-AppRunning', '$current.StartTime -ne $waitStartTime',
            '$form.Add_FormClosing', '$script:CancelRequested',
            '$script:AllowClose', '正在取消更新',
        ):
            self.assertIn(token, script)
        self.assertNotIn('Get-Process -Name', script)

    def test_installer_script_dir_quoting_hash_and_timeout(self):
        with windows_platform():
            script = self._installer()
        self.assertIn('Get-InnoDirArgument $AppDir', script)
        self.assertIn('$innoDirArg', script)
        self.assertIn("$Dir.TrimEnd('\\')", script)
        self.assertNotIn("'/DIR=\"' + $AppDir + '\"'", script)
        # 装完校验改为比较内容哈希，不再依赖 mtime 前进
        self.assertIn('Get-FileHash -LiteralPath $Executable -Algorithm SHA256', script)
        self.assertNotIn('LastWriteTimeUtc', script)
        # 安装向导等待有上限、可取消，但不 kill 安装进程
        self.assertIn('$installDeadline', script)
        self.assertIn('$InstallTimeout', script)
        self.assertNotIn('$proc.Kill', script)
        self.assertIn('Test-AppRunning', script)

    def test_powershell_resolution_prefers_system32(self):
        root = self.dir / 'Windows'
        pwsh = root / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
        pwsh.parent.mkdir(parents=True)
        pwsh.write_bytes(b'')
        with patch.dict(os.environ, {'SystemRoot': str(root), 'WINDIR': ''}, clear=False), \
                patch.object(updater_script.shutil, 'which', return_value=None):
            self.assertEqual(updater_script._powershell_executable(), str(pwsh))

    def test_powershell_fails_closed_without_absolute_path(self):
        with patch.dict(os.environ, {'SystemRoot': '', 'WINDIR': ''}, clear=False), \
                patch.object(updater_script.shutil, 'which', return_value=None):
            with self.assertRaises(updater.UpdateError):
                updater_script._powershell_executable()

    def test_powershell_fallback_uses_absolute_which(self):
        fake = str(self.dir / 'powershell.exe')
        Path(fake).write_bytes(b'')
        with patch.dict(os.environ, {'SystemRoot': '', 'WINDIR': ''}, clear=False), \
                patch.object(updater_script.shutil, 'which',
                             side_effect=lambda name: fake if name == 'powershell.exe' else None):
            self.assertEqual(updater_script._powershell_executable(), fake)

    def test_apply_update_uses_absolute_powershell_and_safe_cwd(self):
        fake_pwsh = self.dir / 'powershell.exe'
        fake_pwsh.write_bytes(b'')
        updates = self.dir / 'updates'
        with windows_platform(), \
                patch.object(updater, 'updates_dir', return_value=updates), \
                patch.object(updater_script, '_powershell_executable',
                             return_value=str(fake_pwsh)), \
                patch.object(updater.subprocess, 'Popen') as popen:
            script_path = updater.apply_update(
                self.package, self.build, wait_pid=123,
                expected_sha256=_sha(self.package.read_bytes()))
        self.assertTrue(script_path.is_file())
        args = popen.call_args.args[0]
        self.assertEqual(args[0], str(fake_pwsh))
        self.assertEqual(popen.call_args.kwargs.get('cwd'), str(fake_pwsh.parent))
        self.assertNotEqual(popen.call_args.kwargs.get('cwd'), str(updates))

    def test_apply_update_can_defer_rehash_to_script(self):
        """F-005：verify_hash=False 跳过 UI 线程重复哈希，脚本仍持期望值并复核。"""
        fake_pwsh = self.dir / 'powershell.exe'
        fake_pwsh.write_bytes(b'')
        updates = self.dir / 'updates'
        digest = _sha(self.package.read_bytes())
        with windows_platform(), \
                patch.object(updater, 'updates_dir', return_value=updates), \
                patch.object(updater_script, '_powershell_executable',
                             return_value=str(fake_pwsh)), \
                patch.object(updater.subprocess, 'Popen') as popen, \
                patch.object(updater, 'file_sha256') as sha_mock:
            script_path = updater.apply_update(
                self.package, self.build, wait_pid=123,
                expected_sha256=digest, verify_hash=False)
        self.assertTrue(script_path.is_file())
        self.assertTrue(popen.called)
        sha_mock.assert_not_called()
        script = script_path.read_text(encoding='utf-8-sig')
        self.assertIn(digest, script)
        self.assertIn('Get-FileHash -LiteralPath $Package -Algorithm SHA256', script)

    def test_apply_update_verify_hash_false_still_requires_expected(self):
        """F-005：跳过 Python 侧重算也不得放松 fail-closed 的校验值要求。"""
        updates = self.dir / 'updates'
        with windows_platform(), \
                patch.object(updater, 'updates_dir', return_value=updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            for bad in ('', 'not-a-hash'):
                with self.subTest(expected=bad):
                    with self.assertRaises(updater.UpdateError):
                        updater.apply_update(
                            self.package, self.build, wait_pid=123,
                            expected_sha256=bad, verify_hash=False)
        popen.assert_not_called()
        self.assertFalse((updates / 'apply_update.ps1').exists())

    def test_apply_update_rejects_invalid_wait_pid(self):
        updates = self.dir / 'updates'
        with windows_platform(), \
                patch.object(updater, 'updates_dir', return_value=updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            for bad in (0, -1, None, 'abc'):
                with self.subTest(wait_pid=bad):
                    with self.assertRaises(updater.UpdateError):
                        updater.apply_update(
                            self.package, self.build, wait_pid=bad,
                            expected_sha256=_sha(self.package.read_bytes()))
        popen.assert_not_called()
        self.assertFalse((updates / 'apply_update.ps1').exists())


if __name__ == '__main__':
    unittest.main()
