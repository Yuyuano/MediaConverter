"""core/updater.py 单元测试：版本比较 / Release 解析 / 设置 / 下载 / 更新脚本。

全部网络与外部进程都 mock，不产生真实请求；文件只写入测试自建临时目录。
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core import updater
from core.constants import APP_VERSION


class _FakeResponse:
    """最小化的 urlopen 响应替身（支持 read / headers / 上下文管理器）。"""

    def __init__(self, chunks, headers=None):
        self._chunks = list(chunks)
        self.headers = headers or {}

    def read(self, _size=-1):
        return self._chunks.pop(0) if self._chunks else b''

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _release_payload(version='5.7.0', assets=None):
    return {
        'tag_name': f'v{version}',
        'name': f'MediaConverter v{version}',
        'body': f'## v{version}\n- 新功能',
        'html_url': f'https://github.com/Yuyuano/MediaConverter/releases/tag/v{version}',
        'published_at': '2026-12-06T10:00:00Z',
        'assets': assets if assets is not None else [
            {
                'name': f'MediaConverter-v{version}-full.zip',
                'browser_download_url': f'https://example.com/MediaConverter-v{version}-full.zip',
                'size': 1234,
                'content_type': 'application/zip',
            },
            {
                'name': f'MediaConverter-v{version}-full-setup.exe',
                'browser_download_url': f'https://example.com/MediaConverter-v{version}-full-setup.exe',
                'size': 4321,
                'content_type': 'application/octet-stream',
            },
        ],
    }


def _asset(name, size=100):
    return updater.ReleaseAsset(
        name=name, url=f'https://example.com/{name}', size=size)


def _build(ui='gui', variant='full', installed=False, program_dir=None):
    return updater.BuildInfo(
        ui=ui,
        variant=variant,
        frozen=not (variant == 'source'),
        installed=installed,
        program_dir=Path(program_dir) if program_dir else Path(tempfile.gettempdir()),
        exe_path=None,
    )


class TestVersionParsing(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(updater.parse_version('v5.6.1'), (5, 6, 1))
        self.assertEqual(updater.parse_version('5.6.1'), (5, 6, 1))
        self.assertEqual(
            updater.parse_version('MediaConverter v5.6.1-beta'), (5, 6, 1))
        self.assertEqual(updater.parse_version(None), ())
        self.assertEqual(updater.parse_version('no-version'), ())

    def test_normalize_version(self):
        self.assertEqual(updater.normalize_version('v5.6.1'), '5.6.1')
        self.assertEqual(updater.normalize_version('5.6'), '5.6')
        self.assertEqual(updater.normalize_version(''), '')

    def test_compare_versions(self):
        self.assertGreater(updater.compare_versions('5.7.0', '5.6.1'), 0)
        self.assertLess(updater.compare_versions('5.6.1', '5.7.0'), 0)
        self.assertEqual(updater.compare_versions('v5.6.1', '5.6.1'), 0)
        self.assertEqual(updater.compare_versions('5.6', '5.6.0'), 0)
        self.assertGreater(updater.compare_versions('5.10.0', '5.9.9'), 0)
        with self.assertRaises(ValueError):
            updater.compare_versions('abc', '5.6.1')

    def test_is_newer(self):
        self.assertTrue(updater.is_newer('5.7.0', APP_VERSION))
        self.assertFalse(updater.is_newer('5.6.1', '5.6.1'))
        self.assertFalse(updater.is_newer('bad', APP_VERSION))

    def test_release_result_properties(self):
        latest = updater.ReleaseInfo(
            version='5.7.0', tag='v5.7.0', title='', notes='', page_url='',
            published_at='')
        available = updater.UpdateCheckResult(True, '5.6.1', latest=latest)
        self.assertTrue(available.update_available)
        self.assertEqual(available.latest_version, '5.7.0')
        # 空 page_url 回退到 releases 列表页
        self.assertEqual(available.page_url, updater.APP_RELEASES_URL)
        failed = updater.UpdateCheckResult(False, '5.6.1', error='网络错误')
        self.assertFalse(failed.update_available)
        self.assertEqual(failed.latest_version, '')


class TestReleaseParsing(unittest.TestCase):
    def test_parse_release(self):
        info = updater.parse_release(_release_payload())
        self.assertEqual(info.version, '5.7.0')
        self.assertEqual(info.tag, 'v5.7.0')
        self.assertIn('新功能', info.notes)
        self.assertEqual(len(info.assets), 2)
        self.assertEqual(info.assets[0].size, 1234)

    def test_parse_release_rejects_invalid(self):
        with self.assertRaises(ValueError):
            updater.parse_release([])
        with self.assertRaises(ValueError):
            updater.parse_release({'tag_name': ''})

    def test_check_for_update_success(self):
        with patch.object(updater, '_http_get_json',
                          return_value=_release_payload()) as mocked:
            result = updater.check_for_update('5.6.1', timeout=3.0)
        self.assertTrue(result.ok)
        self.assertTrue(result.update_available)
        self.assertEqual(result.latest_version, '5.7.0')
        mocked.assert_called_once()

    def test_check_for_update_already_latest(self):
        with patch.object(updater, '_http_get_json',
                          return_value=_release_payload('5.6.1')):
            result = updater.check_for_update('5.6.1')
        self.assertTrue(result.ok)
        self.assertFalse(result.update_available)

    def test_check_for_update_http_errors(self):
        error = urllib.error.HTTPError('https://x', 403, 'Forbidden', {}, None)
        with patch.object(updater, '_http_get_json', side_effect=error):
            result = updater.check_for_update()
        self.assertFalse(result.ok)
        self.assertIn('受限', result.error)

        not_found = urllib.error.HTTPError('https://x', 404, 'Not Found', {}, None)
        with patch.object(updater, '_http_get_json', side_effect=not_found):
            result = updater.check_for_update()
        self.assertFalse(result.ok)
        self.assertIn('Release', result.error)

    def test_check_for_update_network_error(self):
        with patch.object(updater, '_http_get_json',
                          side_effect=urllib.error.URLError('offline')):
            result = updater.check_for_update()
        self.assertFalse(result.ok)
        self.assertIn('无法连接', result.error)

    def test_check_for_update_parse_error(self):
        with patch.object(updater, '_http_get_json', return_value={'tag_name': ''}):
            result = updater.check_for_update()
        self.assertFalse(result.ok)


class TestBuildInfo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_source_build(self):
        info = updater.detect_build_info('gui', program_dir=self.tmp)
        self.assertTrue(info.is_source)
        self.assertFalse(info.frozen)
        self.assertEqual(info.variant, 'source')
        self.assertEqual(info.package_extension, '')

    def test_portable_full_build(self):
        meipass = self.tmp / '_internal'
        meipass.mkdir()
        (meipass / 'ffmpeg.exe').write_bytes(b'x')
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, '_MEIPASS', str(meipass), create=True):
            info = updater.detect_build_info(
                'gui', program_dir=self.tmp / 'MediaConverter',
                executable=self.tmp / 'MediaConverter' / 'MediaConverter.exe')
        self.assertTrue(info.frozen)
        self.assertFalse(info.installed)
        self.assertEqual(info.variant, 'full')
        self.assertEqual(info.package_extension, '.zip')

    def test_installed_slim_build(self):
        app_dir = self.tmp / 'MediaConverter-slim'
        app_dir.mkdir()
        (app_dir / 'unins000.exe').write_bytes(b'x')
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, '_MEIPASS', str(self.tmp / 'none'), create=True):
            info = updater.detect_build_info('gui', program_dir=app_dir)
        self.assertTrue(info.frozen)
        self.assertTrue(info.installed)
        self.assertEqual(info.variant, 'slim')
        self.assertEqual(info.package_extension, '.exe')

    def test_tui_ui_name(self):
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, '_MEIPASS', str(self.tmp / 'none'), create=True):
            info = updater.detect_build_info('tui', program_dir=self.tmp / 'MediaConverterTUI')
        self.assertEqual(info.ui, 'tui')


class TestUpdateSettings(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / 'update.json'

    def tearDown(self):
        self._tmp.cleanup()

    def test_defaults(self):
        settings = updater.UpdateSettings.load(self.path)
        self.assertTrue(settings.auto_check)
        self.assertTrue(settings.auto_download)
        self.assertFalse(settings.browser_on_update)
        self.assertEqual(settings.ignored_version, '')
        self.assertEqual(settings.last_check, 0.0)

    def test_save_and_load_roundtrip(self):
        settings = updater.UpdateSettings.load(self.path)
        settings.auto_check = False
        settings.auto_download = False
        settings.browser_on_update = True
        settings.ignored_version = '5.7.0'
        settings.last_check = 123.0
        settings.downloaded_version = '5.7.0'
        settings.downloaded_path = str(self.dir / 'x.zip')
        settings.save()

        self.assertTrue(self.path.is_file())
        payload = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertFalse(payload['auto_check'])
        loaded = updater.UpdateSettings.load(self.path)
        self.assertFalse(loaded.auto_check)
        self.assertFalse(loaded.auto_download)
        self.assertTrue(loaded.browser_on_update)
        self.assertEqual(loaded.ignored_version, '5.7.0')

    def test_corrupt_file_falls_back_to_defaults(self):
        self.path.write_text('{ not json', encoding='utf-8')
        settings = updater.UpdateSettings.load(self.path)
        self.assertTrue(settings.auto_check)
        self.assertEqual(settings.ignored_version, '')

    def test_auto_check_throttle(self):
        settings = updater.UpdateSettings.load(self.path)
        now = 1_800_000_000.0
        self.assertTrue(settings.should_auto_check(now))
        settings.last_check = now - 3600
        self.assertFalse(settings.should_auto_check(now))
        settings.last_check = now - updater.CHECK_INTERVAL_SECONDS - 1
        self.assertTrue(settings.should_auto_check(now))
        settings.auto_check = False
        self.assertFalse(settings.should_auto_check(now))

    def test_mark_checked_persists(self):
        settings = updater.UpdateSettings.load(self.path)
        settings.mark_checked(1_800_000_000.0)
        loaded = updater.UpdateSettings.load(self.path)
        self.assertEqual(loaded.last_check, 1_800_000_000.0)

    def test_ignore_and_clear(self):
        settings = updater.UpdateSettings.load(self.path)
        settings.ignore_version('v5.7.0')
        self.assertTrue(settings.is_ignored('5.7.0'))
        self.assertEqual(settings.ignored_version, '5.7.0')
        self.assertTrue(updater.UpdateSettings.load(self.path).is_ignored('5.7.0'))
        settings.clear_ignored_version()
        self.assertFalse(settings.is_ignored('5.7.0'))

    def test_download_memory(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'x')
        settings = updater.UpdateSettings.load(self.path)
        settings.remember_download('5.7.0', package)
        self.assertEqual(settings.existing_download('v5.7.0'), package)
        self.assertIsNone(settings.existing_download('5.8.0'))
        package.unlink()
        self.assertIsNone(settings.existing_download('5.7.0'))

    def test_should_auto_check_env_gate(self):
        settings = updater.UpdateSettings.load(self.path)
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}):
            self.assertTrue(updater.should_auto_check(settings, now=1_800_000_000.0))
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': '1'}):
            self.assertFalse(updater.should_auto_check(settings, now=1_800_000_000.0))
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': '0'}):
            self.assertTrue(updater.should_auto_check(settings, now=1_800_000_000.0))


class TestAssetSelection(unittest.TestCase):
    def test_expected_names(self):
        self.assertEqual(
            updater.expected_asset_name('5.7.0', _build(installed=True)),
            'MediaConverter-v5.7.0-full-setup.exe')
        self.assertEqual(
            updater.expected_asset_name('5.7.0', _build(variant='slim')),
            'MediaConverter-v5.7.0-slim.zip')
        self.assertEqual(
            updater.expected_asset_name('5.7.0', _build(ui='tui')),
            'MediaConverterTUI-v5.7.0-full.zip')
        self.assertEqual(
            updater.expected_asset_name('5.7.0', _build(variant='source')), '')

    def test_find_update_asset_installed(self):
        assets = (
            _asset('MediaConverter-v5.7.0-full.zip'),
            _asset('MediaConverter-v5.7.0-full-setup.exe'),
        )
        found = updater.find_update_asset(assets, '5.7.0', _build(installed=True))
        self.assertEqual(found.name, 'MediaConverter-v5.7.0-full-setup.exe')

    def test_find_update_asset_portable_fallback(self):
        assets = (
            _asset('MediaConverter-v5.7.0-full.zip'),
            _asset('MediaConverter-v5.7.0-full-setup.exe'),
        )
        found = updater.find_update_asset(assets, '5.7.1', _build())
        self.assertIsNotNone(found)
        self.assertTrue(found.name.endswith('.zip'))

    def test_find_update_asset_tui_not_confused_with_gui(self):
        assets = (
            _asset('MediaConverter-v5.7.0-full.zip'),
            _asset('MediaConverterTUI-v5.7.0-full.zip'),
        )
        found = updater.find_update_asset(assets, '5.7.0', _build(ui='tui'))
        self.assertEqual(found.name, 'MediaConverterTUI-v5.7.0-full.zip')

    def test_find_update_asset_no_match(self):
        self.assertIsNone(updater.find_update_asset(
            (_asset('something.zip'),), '5.7.0', _build()))
        self.assertIsNone(updater.find_update_asset(
            (_asset('MediaConverter-v5.7.0-full.zip'),), '5.7.0',
            _build(variant='source')))

    def test_update_asset_for(self):
        latest = updater.ReleaseInfo(
            version='5.7.0', tag='v5.7.0', title='', notes='', page_url='',
            published_at='', assets=(_asset('MediaConverter-v5.7.0-full.zip'),))
        result = updater.UpdateCheckResult(True, '5.6.1', latest=latest)
        self.assertIsNotNone(updater.update_asset_for(result, _build()))
        self.assertIsNone(updater.update_asset_for(
            updater.UpdateCheckResult(True, '5.7.0', latest=latest), _build()))


class TestDownload(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_download_success_with_progress(self):
        response = _FakeResponse([b'abc', b'def', b''], {'Content-Length': '6'})
        progress = []
        with patch.object(updater, '_open_stream', return_value=response):
            target = updater.download_update(
                _asset('update.zip', 6), dest_dir=self.dir,
                progress=lambda done, total: progress.append((done, total)))
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), b'abcdef')
        self.assertFalse(target.with_name('update.zip.part').exists())
        self.assertEqual(progress[-1], (6, 6))

    def test_download_incomplete_raises(self):
        response = _FakeResponse([b'abc', b''], {'Content-Length': '10'})
        with patch.object(updater, '_open_stream', return_value=response):
            with self.assertRaises(updater.UpdateError):
                updater.download_update(_asset('update.zip'), dest_dir=self.dir)
        self.assertFalse((self.dir / 'update.zip').exists())
        self.assertFalse((self.dir / 'update.zip.part').exists())

    def test_download_cancelled_before_start(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(updater.UpdateCancelled):
            updater.download_update(
                _asset('update.zip'), dest_dir=self.dir, cancel=cancel)

    def test_download_cancelled_midway(self):
        cancel = threading.Event()

        def progress(done, total):
            cancel.set()

        response = _FakeResponse([b'abc', b'def', b''], {'Content-Length': '6'})
        with patch.object(updater, '_open_stream', return_value=response):
            with self.assertRaises(updater.UpdateCancelled):
                updater.download_update(
                    _asset('update.zip'), dest_dir=self.dir,
                    progress=progress, cancel=cancel)
        self.assertFalse((self.dir / 'update.zip.part').exists())

    def test_download_network_error(self):
        with patch.object(updater, '_open_stream',
                          side_effect=urllib.error.URLError('offline')):
            with self.assertRaises(updater.UpdateError):
                updater.download_update(_asset('update.zip'), dest_dir=self.dir)

    def test_download_rejects_path_traversal_name(self):
        response = _FakeResponse([b'x', b''], {'Content-Length': '1'})
        asset = updater.ReleaseAsset(name='../evil.zip', url='https://example.com/e')
        with patch.object(updater, '_open_stream', return_value=response):
            target = updater.download_update(asset, dest_dir=self.dir)
        self.assertEqual(target.parent, self.dir)
        self.assertEqual(target.name, 'evil.zip')


class TestUpdateScript(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.build = _build(program_dir=self.dir / 'MediaConverter')
        self.package = self.dir / 'MediaConverter-v5.7.0-full.zip'
        self.package.write_bytes(b'zip')

    def tearDown(self):
        self._tmp.cleanup()

    def test_portable_script(self):
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(
                self.package, self.build, wait_pid=1234)
        self.assertIn('Expand-Archive', script)
        self.assertIn('robocopy', script)
        self.assertIn('history', script)
        self.assertIn("'tmp'", script)
        self.assertIn('Start-Process', script)
        self.assertIn('$WaitPid = 1234', script)
        self.assertIn(str(self.package), script)
        self.assertIn('MediaConverter.exe', script)
        # 日志格式串里的 {0}/{1} 是 PowerShell 占位符，不能被 f-string 吞掉
        self.assertIn("'[{0}] {1}'", script)

    def test_installer_script(self):
        build = _build(installed=True, program_dir=self.dir / 'MediaConverter')
        package = self.dir / 'MediaConverter-v5.7.0-full-setup.exe'
        package.write_bytes(b'exe')
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(package, build, wait_pid=42)
        self.assertIn('/SILENT', script)
        self.assertIn('/CLOSEAPPLICATIONS', script)
        self.assertNotIn('Expand-Archive', script)
        # 静默安装完成后重新启动新版本，并清理已用的安装包
        self.assertIn('MediaConverter.exe', script)
        self.assertIn("throw ('安装程序返回码 '", script)
        self.assertIn('Remove-Item -LiteralPath $Package', script)

    def test_script_escapes_quotes(self):
        build = _build(program_dir=Path("C:/O'Brien/App"))
        with patch.object(updater, 'updates_dir', return_value=self.dir):
            script = updater.build_update_script(self.package, build, wait_pid=1)
        self.assertIn("O''Brien", script)

    def test_source_build_rejected(self):
        with self.assertRaises(ValueError):
            updater.build_update_script(
                self.package, _build(variant='source'), wait_pid=1)


@unittest.skipUnless(os.name == 'nt', '自动更新启动仅支持 Windows')
class TestApplyUpdate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.updates = self.dir / 'updates'
        self.build = _build(program_dir=self.dir / 'MediaConverter')

    def tearDown(self):
        self._tmp.cleanup()

    def test_apply_portable_writes_script_and_starts_powershell(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            script_path = updater.apply_update(package, self.build, wait_pid=99)
        self.assertTrue(script_path.is_file())
        raw = script_path.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'), '更新脚本必须是 UTF-8 BOM')
        self.assertIn('Expand-Archive', script_path.read_text(encoding='utf-8-sig'))
        popen.assert_called_once()
        args = popen.call_args.args[0]
        self.assertEqual(args[0], 'powershell.exe')
        self.assertIn(str(script_path), args)

    def test_apply_rejects_mismatched_package(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        installed = _build(installed=True, program_dir=self.dir / 'MediaConverter')
        with self.assertRaises(updater.UpdateError):
            updater.apply_update(package, installed, wait_pid=1)

    def test_apply_rejects_missing_package(self):
        with self.assertRaises(updater.UpdateError):
            updater.apply_update(self.dir / 'missing.zip', self.build, wait_pid=1)

    def test_apply_rejects_source_build(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        with self.assertRaises(updater.UpdateError):
            updater.apply_update(package, _build(variant='source'), wait_pid=1)


class TestHelpers(unittest.TestCase):
    def test_open_url(self):
        with patch.object(updater.webbrowser, 'open', return_value=True):
            self.assertTrue(updater.open_url('https://example.com'))
        with patch.object(updater.webbrowser, 'open', return_value=False):
            self.assertFalse(updater.open_url('https://example.com'))
        self.assertFalse(updater.open_url(''))

    def test_format_bytes(self):
        self.assertEqual(updater.format_bytes(0), '—')
        self.assertEqual(updater.format_bytes('bad'), '—')
        self.assertEqual(updater.format_bytes(512), '512 B')
        self.assertEqual(updater.format_bytes(1024 * 1024 * 3), '3.0 MB')

    def test_format_check_time(self):
        self.assertEqual(updater.format_check_time(0), '')
        self.assertEqual(updater.format_check_time('bad'), '')
        self.assertRegex(updater.format_check_time(1_800_000_000.0),
                         r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$')


if __name__ == '__main__':
    unittest.main()
