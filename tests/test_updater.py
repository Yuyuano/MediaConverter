"""core/updater.py 单元测试：版本比较 / Release 解析 / 设置 / 下载 / 更新脚本。

全部网络与外部进程都 mock，不产生真实请求；文件只写入测试自建临时目录。
"""
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from core import updater  # noqa: E402
from core import updater_script  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402
from platform_fixtures import WindowsBehaviorMixin, windows_platform  # noqa: E402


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


def _release_payload(version='9.9.9', assets=None):
    return {
        'tag_name': f'v{version}',
        'name': f'MediaConverter v{version}',
        'body': f'## v{version}\n- 新功能',
        'html_url': f'https://github.com/Yuyuano/MediaConverter/releases/tag/v{version}',
        'published_at': '2026-12-06T10:00:00Z',
        'assets': assets if assets is not None else [
            {
                'name': f'MediaConverter-v{version}-full.zip',
                'browser_download_url': (
                    f'https://github.com/Yuyuano/MediaConverter/releases/download/'
                    f'v{version}/MediaConverter-v{version}-full.zip'),
                'size': 1234,
                'content_type': 'application/zip',
            },
            {
                'name': f'MediaConverter-v{version}-full-setup.exe',
                'browser_download_url': (
                    f'https://github.com/Yuyuano/MediaConverter/releases/download/'
                    f'v{version}/MediaConverter-v{version}-full-setup.exe'),
                'size': 4321,
                'content_type': 'application/octet-stream',
            },
        ],
    }


def _sha256(payload: bytes) -> str:
    """测试用 SHA256（小写 hex）。"""
    return hashlib.sha256(payload).hexdigest()


def _feed_xml(entries=None) -> str:
    """构造 GitHub ``releases.atom`` 片段（条目顺序故意打乱，还带预发布版本）。"""
    if entries is None:
        entries = [
            ('v5.6.4', '2026-12-01T08:00:00Z'),
            ('v5.8.0-beta.1', '2026-12-09T08:00:00Z'),
            ('v9.9.9', '2026-12-08T08:39:46Z'),
        ]
    body = []
    for tag, updated in entries:
        body.append(
            '  <entry>\n'
            f'    <id>tag:github.com,2008:Repository/1148831442/{tag}</id>\n'
            f'    <updated>{updated}</updated>\n'
            '    <link rel="alternate" type="text/html" '
            f'href="https://github.com/Yuyuano/MediaConverter/releases/tag/{tag}"/>\n'
            f'    <title>MediaConverter {tag}</title>\n'
            '    <content type="html">&lt;h1&gt;更新内容&lt;/h1&gt;'
            '&lt;ul&gt;&lt;li&gt;修复若干问题&lt;/li&gt;&lt;/ul&gt;</content>\n'
            '  </entry>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">\n'
        '  <id>tag:github.com,2008:/Yuyuano/MediaConverter/releases</id>\n'
        '  <title>Release notes from MediaConverter</title>\n'
        + '\n'.join(body) + '\n</feed>\n'
    )


def _asset(name, size=100, digest=''):
    return updater.ReleaseAsset(
        name=name,
        url=f'https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/{name}',
        size=size, digest=digest)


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
        self.assertGreater(updater.compare_versions('9.9.9', '5.6.1'), 0)
        self.assertLess(updater.compare_versions('5.6.1', '9.9.9'), 0)
        self.assertEqual(updater.compare_versions('v5.6.1', '5.6.1'), 0)
        self.assertEqual(updater.compare_versions('5.6', '5.6.0'), 0)
        self.assertGreater(updater.compare_versions('5.10.0', '5.9.9'), 0)
        with self.assertRaises(ValueError):
            updater.compare_versions('abc', '5.6.1')

    def test_is_newer(self):
        self.assertTrue(updater.is_newer('9.9.9', APP_VERSION))
        self.assertFalse(updater.is_newer('5.6.1', '5.6.1'))
        self.assertFalse(updater.is_newer('bad', APP_VERSION))

    def test_release_result_properties(self):
        latest = updater.ReleaseInfo(
            version='9.9.9', tag='v9.9.9', title='', notes='', page_url='',
            published_at='')
        available = updater.UpdateCheckResult(True, '5.6.1', latest=latest)
        self.assertTrue(available.update_available)
        self.assertEqual(available.latest_version, '9.9.9')
        # 空 page_url 回退到 releases 列表页
        self.assertEqual(available.page_url, updater.APP_RELEASES_URL)
        failed = updater.UpdateCheckResult(False, '5.6.1', error='网络错误')
        self.assertFalse(failed.update_available)
        self.assertEqual(failed.latest_version, '')


class TestReleaseParsing(unittest.TestCase):
    def test_parse_release(self):
        info = updater.parse_release(_release_payload())
        self.assertEqual(info.version, '9.9.9')
        self.assertEqual(info.tag, 'v9.9.9')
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
        self.assertEqual(result.latest_version, '9.9.9')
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
            result = updater.check_for_update(allow_feed_fallback=False)
        self.assertFalse(result.ok)
        self.assertIn('受限', result.error)
        self.assertTrue(result.rate_limited)

        not_found = urllib.error.HTTPError('https://x', 404, 'Not Found', {}, None)
        with patch.object(updater, '_http_get_json', side_effect=not_found):
            result = updater.check_for_update(allow_feed_fallback=False)
        self.assertFalse(result.ok)
        self.assertIn('Release', result.error)
        self.assertFalse(result.rate_limited)

    def test_check_for_update_network_error(self):
        with patch.object(updater, '_http_get_json',
                          side_effect=urllib.error.URLError('offline')):
            result = updater.check_for_update(allow_feed_fallback=False)
        self.assertFalse(result.ok)
        self.assertIn('无法连接', result.error)

    def test_rate_limited_falls_back_to_release_feed(self):
        """API 被限流（403）时改用不消耗配额的 Atom 源，仍能发现新版本。"""
        error = urllib.error.HTTPError('https://x', 403, 'Forbidden', {}, None)
        with patch.object(updater, '_http_get_json', side_effect=error), \
                patch.object(updater, '_http_get_text', return_value=_feed_xml()) as feed:
            result = updater.check_for_update('5.6.1')
        feed.assert_called_once_with(updater.RELEASES_FEED_URL, 15.0)
        self.assertTrue(result.ok)
        self.assertTrue(result.update_available)
        self.assertEqual(result.latest_version, '9.9.9')
        # Atom 源没有附件列表：Windows 端会退化为「打开下载页」手动下载
        self.assertEqual(result.latest.assets, ())

    def test_network_error_falls_back_to_release_feed(self):
        """api.github.com 连不上（被墙 / DNS 失败）时同样降级到 Atom 源。"""
        with patch.object(updater, '_http_get_json',
                          side_effect=urllib.error.URLError('blocked')), \
                patch.object(updater, '_http_get_text', return_value=_feed_xml()):
            result = updater.check_for_update('5.6.1')
        self.assertTrue(result.ok)
        self.assertEqual(result.latest_version, '9.9.9')

    def test_rate_limited_when_feed_also_fails(self):
        error = urllib.error.HTTPError('https://x', 429, 'Too Many Requests', {}, None)
        with patch.object(updater, '_http_get_json', side_effect=error), \
                patch.object(updater, '_http_get_text',
                             side_effect=urllib.error.URLError('offline')):
            result = updater.check_for_update('5.6.1')
        self.assertFalse(result.ok)
        self.assertTrue(result.rate_limited)
        self.assertIn('60', result.error)

    def test_check_for_update_parse_error(self):
        with patch.object(updater, '_http_get_json', return_value={'tag_name': ''}):
            result = updater.check_for_update()
        self.assertFalse(result.ok)


class TestReleaseFeedParsing(unittest.TestCase):
    """Release Atom 源（API 限流时的降级来源）解析。"""

    def test_parse_feed_picks_highest_stable_version(self):
        info = updater.parse_release_feed(_feed_xml())
        self.assertEqual(info.version, '9.9.9')
        self.assertEqual(info.tag, 'v9.9.9')
        self.assertEqual(info.published_at, '2026-12-08T08:39:46Z')
        self.assertEqual(
            info.page_url,
            'https://github.com/Yuyuano/MediaConverter/releases/tag/v9.9.9')
        self.assertIn('修复若干问题', info.notes)
        self.assertNotIn('<li>', info.notes)
        # Atom 源没有附件列表，下载动作由 UI 退化为「打开下载页」
        self.assertEqual(info.assets, ())

    def test_parse_feed_skips_prerelease(self):
        with self.assertRaises(ValueError):
            updater.parse_release_feed(
                _feed_xml([('v5.8.0-beta.1', '2026-12-09T08:00:00Z')]))

    def test_parse_feed_rejects_garbage(self):
        with self.assertRaises(ValueError):
            updater.parse_release_feed('not xml at all')


class TestBuildInfo(WindowsBehaviorMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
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


class TestUpdateSettings(WindowsBehaviorMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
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
        settings.ignored_version = '9.9.9'
        settings.last_check = 123.0
        settings.downloaded_version = '9.9.9'
        settings.downloaded_path = str(self.dir / 'x.zip')
        settings.save()

        self.assertTrue(self.path.is_file())
        payload = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertFalse(payload['auto_check'])
        loaded = updater.UpdateSettings.load(self.path)
        self.assertFalse(loaded.auto_check)
        self.assertFalse(loaded.auto_download)
        self.assertTrue(loaded.browser_on_update)
        self.assertEqual(loaded.ignored_version, '9.9.9')

    def test_corrupt_file_falls_back_to_defaults(self):
        self.path.write_text('{ not json', encoding='utf-8')
        settings = updater.UpdateSettings.load(self.path)
        self.assertTrue(settings.auto_check)
        self.assertEqual(settings.ignored_version, '')

    def test_should_auto_check_once_per_day_throttled_six_hours(self):
        """每天首次启动检查一次；距上次尝试不足 6 小时不再检查。"""
        settings = updater.UpdateSettings.load(self.path)
        now = time.time()
        settings.last_attempt = now - 60
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}):
            self.assertFalse(settings.should_auto_check())
            self.assertFalse(updater.should_auto_check(settings))
            settings.last_attempt = now - updater.AUTO_CHECK_INTERVAL + 60
            self.assertFalse(settings.should_auto_check())
            settings.last_attempt = now - updater.AUTO_CHECK_INTERVAL - 60
            self.assertTrue(settings.should_auto_check())
            self.assertTrue(updater.should_auto_check(settings))
        settings.auto_check = False
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}):
            self.assertFalse(settings.should_auto_check())

    def test_attempt_counts_for_throttle_but_not_last_check(self):
        """失败也计入 6 小时节流，但不污染「关于」里的上次检查时间。"""
        settings = updater.UpdateSettings.load(self.path)
        settings.mark_attempted(1_800_000_000.0)
        loaded = updater.UpdateSettings.load(self.path)
        self.assertEqual(loaded.last_attempt, 1_800_000_000.0)
        self.assertEqual(loaded.last_check, 0.0)

    def test_mark_checked_sets_both_timestamps(self):
        settings = updater.UpdateSettings.load(self.path)
        settings.mark_checked(1_800_000_000.0)
        loaded = updater.UpdateSettings.load(self.path)
        self.assertEqual(loaded.last_check, 1_800_000_000.0)
        self.assertEqual(loaded.last_attempt, 1_800_000_000.0)

    def test_mark_checked_persists(self):
        settings = updater.UpdateSettings.load(self.path)
        settings.mark_checked(1_800_000_000.0)
        loaded = updater.UpdateSettings.load(self.path)
        self.assertEqual(loaded.last_check, 1_800_000_000.0)

    def test_ignore_and_clear(self):
        settings = updater.UpdateSettings.load(self.path)
        settings.ignore_version('v9.9.9')
        self.assertTrue(settings.is_ignored('9.9.9'))
        self.assertEqual(settings.ignored_version, '9.9.9')
        self.assertTrue(updater.UpdateSettings.load(self.path).is_ignored('9.9.9'))
        settings.clear_ignored_version()
        self.assertFalse(settings.is_ignored('9.9.9'))

    def test_download_memory(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'x')
        settings = updater.UpdateSettings.load(self.path)
        settings.remember_download('9.9.9', package)
        self.assertEqual(settings.existing_download('v9.9.9'), package)
        self.assertIsNone(settings.existing_download('5.8.0'))
        package.unlink()
        self.assertIsNone(settings.existing_download('9.9.9'))

    def test_should_auto_check_env_gate(self):
        settings = updater.UpdateSettings.load(self.path)
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}):
            self.assertTrue(updater.should_auto_check(settings))
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': '1'}):
            self.assertFalse(updater.should_auto_check(settings))
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': '0'}):
            self.assertTrue(updater.should_auto_check(settings))

    def test_rate_limit_backoff_pauses_auto_check(self):
        """被限流后暂停自动检查：不写 last_check，但退避窗口内不再自动请求。"""
        settings = updater.UpdateSettings.load(self.path)
        self.assertFalse(settings.auto_check_deferred())
        settings.defer_auto_check(600)
        self.assertTrue(settings.auto_check_deferred())
        loaded = updater.UpdateSettings.load(self.path)
        self.assertTrue(loaded.auto_check_deferred())
        with patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}):
            self.assertFalse(loaded.should_auto_check())
        # 退避不影响手动检查，也不写「上次检查时间」
        self.assertEqual(loaded.last_check, 0.0)

    def test_mark_checked_clears_backoff(self):
        settings = updater.UpdateSettings.load(self.path)
        settings.defer_auto_check(600)
        settings.mark_checked(1_800_000_000.0)
        self.assertFalse(settings.auto_check_deferred())
        self.assertFalse(updater.UpdateSettings.load(self.path).auto_check_deferred())


class TestAssetSelection(WindowsBehaviorMixin, unittest.TestCase):
    def test_expected_names(self):
        self.assertEqual(
            updater.expected_asset_name('9.9.9', _build(installed=True)),
            'MediaConverter-v9.9.9-full-setup.exe')
        self.assertEqual(
            updater.expected_asset_name('9.9.9', _build(variant='slim')),
            'MediaConverter-v9.9.9-slim.zip')
        self.assertEqual(
            updater.expected_asset_name('9.9.9', _build(ui='tui')),
            'MediaConverterTUI-v9.9.9-full.zip')
        self.assertEqual(
            updater.expected_asset_name('9.9.9', _build(variant='source')), '')

    def test_find_update_asset_installed(self):
        assets = (
            _asset('MediaConverter-v9.9.9-full.zip'),
            _asset('MediaConverter-v9.9.9-full-setup.exe'),
        )
        found = updater.find_update_asset(assets, '9.9.9', _build(installed=True))
        self.assertEqual(found.name, 'MediaConverter-v9.9.9-full-setup.exe')

    def test_find_update_asset_portable_fallback(self):
        assets = (
            _asset('MediaConverter-v9.9.9-full.zip'),
            _asset('MediaConverter-v9.9.9-full-setup.exe'),
        )
        # 版本号必须严格等于 latest：容错匹配不能把旧版本包当成更新包
        self.assertIsNone(updater.find_update_asset(assets, '5.7.1', _build()))
        found = updater.find_update_asset(assets, '9.9.9', _build())
        self.assertIsNotNone(found)
        self.assertTrue(found.name.endswith('.zip'))

    def test_find_update_asset_tui_not_confused_with_gui(self):
        assets = (
            _asset('MediaConverter-v9.9.9-full.zip'),
            _asset('MediaConverterTUI-v9.9.9-full.zip'),
        )
        found = updater.find_update_asset(assets, '9.9.9', _build(ui='tui'))
        self.assertEqual(found.name, 'MediaConverterTUI-v9.9.9-full.zip')

    def test_find_update_asset_no_match(self):
        self.assertIsNone(updater.find_update_asset(
            (_asset('something.zip'),), '9.9.9', _build()))
        self.assertIsNone(updater.find_update_asset(
            (_asset('MediaConverter-v9.9.9-full.zip'),), '9.9.9',
            _build(variant='source')))

    def test_update_asset_for(self):
        latest = updater.ReleaseInfo(
            version='9.9.9', tag='v9.9.9', title='', notes='', page_url='',
            published_at='', assets=(_asset('MediaConverter-v9.9.9-full.zip'),))
        result = updater.UpdateCheckResult(True, '5.6.1', latest=latest)
        self.assertIsNotNone(updater.update_asset_for(result, _build()))
        self.assertIsNone(updater.update_asset_for(
            updater.UpdateCheckResult(True, '9.9.9', latest=latest), _build()))


class TestDownload(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_download_success_with_progress(self):
        payload = b'abcdef'
        response = _FakeResponse([b'abc', b'def', b''], {'Content-Length': '6'})
        progress = []
        with patch.object(updater, '_open_stream', return_value=response):
            target = updater.download_update(
                _asset('update.zip', 6, digest=f'sha256:{_sha256(payload)}'),
                dest_dir=self.dir,
                progress=lambda done, total: progress.append((done, total)))
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), payload)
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
        asset = updater.ReleaseAsset(
            name='../evil.zip',
            url='https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/e',
            digest=f'sha256:{_sha256(b"x")}')
        with patch.object(updater, '_open_stream', return_value=response):
            target = updater.download_update(asset, dest_dir=self.dir)
        self.assertEqual(target.parent, self.dir)
        self.assertEqual(target.name, 'evil.zip')


class TestDownloadIntegrity(unittest.TestCase):
    """更新包 SHA256 校验（fail-closed）：下载期拒绝、缓存复用/安装前复核。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.payload = b'PK\x03\x04 fake zip payload'
        self.digest = _sha256(self.payload)

    def tearDown(self):
        self._tmp.cleanup()

    def _download(self, asset, assets=None, expected=None):
        response = _FakeResponse(
            [self.payload, b''], {'Content-Length': str(len(self.payload))})
        with patch.object(updater, '_open_stream', return_value=response):
            return updater.download_update(
                asset, dest_dir=self.dir, assets=assets, expected_sha256=expected)

    def test_normalize_sha256_forms(self):
        self.assertEqual(updater.normalize_sha256(self.digest), self.digest)
        self.assertEqual(
            updater.normalize_sha256(f'SHA256:{self.digest.upper()}'), self.digest)
        self.assertEqual(updater.normalize_sha256(''), '')
        self.assertEqual(updater.normalize_sha256('not-a-hash'), '')

    def test_parse_sums_variants(self):
        text = (
            f'{self.digest}  MediaConverter-v9.9.9-full.zip\n'
            f'{self.digest} *TUI.zip\n'
            '# 注释行\n'
            'badline\n'
        )
        table = updater.parse_sums(text)
        self.assertEqual(table['mediaconverter-v9.9.9-full.zip'], self.digest)
        self.assertEqual(table['tui.zip'], self.digest)
        self.assertEqual(len(table), 2)

    def test_download_accepts_matching_digest(self):
        target = self._download(_asset('a.zip', digest=f'sha256:{self.digest}'))
        self.assertEqual(target.read_bytes(), self.payload)

    def test_download_rejects_mismatched_digest(self):
        with self.assertRaises(updater.UpdateError):
            self._download(_asset('a.zip', digest='f' * 64))
        self.assertFalse((self.dir / 'a.zip').exists())
        self.assertFalse((self.dir / 'a.zip.part').exists())

    def test_download_fails_closed_without_digest(self):
        """拿不到可信校验值时不安装（而不是放行）——fail-closed。"""
        with self.assertRaises(updater.UpdateError) as ctx:
            self._download(_asset('a.zip'))
        self.assertIn('校验', str(ctx.exception))
        self.assertFalse((self.dir / 'a.zip').exists())

    def test_download_uses_sha256sums_asset(self):
        sums_asset = updater.ReleaseAsset(
            name='SHA256SUMS.txt',
            url='https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/SHA256SUMS.txt')
        target_asset = _asset('a.zip')
        sums_text = f'{self.digest}  a.zip\n'.encode('utf-8')

        def fake_open(url, _timeout):
            if str(url).endswith('SHA256SUMS.txt'):
                return _FakeResponse([sums_text, b''], {})
            return _FakeResponse(
                [self.payload, b''], {'Content-Length': str(len(self.payload))})

        with patch.object(updater, '_open_stream', side_effect=fake_open):
            target = updater.download_update(
                target_asset, dest_dir=self.dir,
                assets=(sums_asset, target_asset))
        self.assertEqual(target.read_bytes(), self.payload)

    def test_download_rejects_when_sums_lacks_entry(self):
        sums_asset = updater.ReleaseAsset(
            name='SHA256SUMS.txt',
            url='https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/SHA256SUMS.txt')
        with patch.object(updater, '_open_stream',
                          return_value=_FakeResponse([b'deadbeef  other.zip\n', b''], {})):
            with self.assertRaises(updater.UpdateError):
                updater.download_update(
                    _asset('a.zip'), dest_dir=self.dir, assets=(sums_asset,))

    def test_resolve_prefers_sha256sums_over_api_digest(self):
        """SHA256SUMS 是独立附件：与 API digest 同时存在时优先核对该附件。"""
        sums_asset = updater.ReleaseAsset(
            name='SHA256SUMS.txt',
            url='https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/SHA256SUMS.txt')
        asset = _asset('a.zip', digest=f'sha256:{self.digest}')
        with patch.object(updater, '_fetch_text',
                          return_value=f'{self.digest}  a.zip\n') as fetch:
            self.assertEqual(
                updater.resolve_expected_sha256((sums_asset, asset), asset),
                self.digest)
        fetch.assert_called_once()

    def test_resolve_rejects_conflicting_digest_and_sums(self):
        """API digest 与 SHA256SUMS 不一致 → fail-closed（拒绝安装）。"""
        sums_asset = updater.ReleaseAsset(
            name='SHA256SUMS.txt',
            url='https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/SHA256SUMS.txt')
        asset = _asset('a.zip', digest=f'sha256:{self.digest}')
        with patch.object(updater, '_fetch_text',
                          return_value=f'{"e" * 64}  a.zip\n'):
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.resolve_expected_sha256((sums_asset, asset), asset)
        self.assertIn('不一致', str(ctx.exception))

    def test_resolve_falls_back_to_api_digest_when_sums_unreadable(self):
        """SHA256SUMS 读取失败时仍可用 API digest（可用性兜底，仍 fail-closed）。"""
        sums_asset = updater.ReleaseAsset(
            name='SHA256SUMS.txt',
            url='https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/SHA256SUMS.txt')
        asset = _asset('a.zip', digest=f'sha256:{self.digest}')
        with patch.object(updater, '_fetch_text',
                          side_effect=urllib.error.URLError('offline')):
            self.assertEqual(
                updater.resolve_expected_sha256((sums_asset, asset), asset),
                self.digest)

    def test_resolve_uses_api_digest_without_sums_asset(self):
        asset = _asset('a.zip', digest=f'sha256:{self.digest}')
        self.assertEqual(
            updater.resolve_expected_sha256((asset,), asset), self.digest)

    def test_existing_download_rejects_tampered_cache(self):
        package = self.dir / 'pkg.zip'
        package.write_bytes(b'good')
        settings = updater.UpdateSettings.load(self.dir / 'update.json')
        settings.remember_download('9.9.9', package)
        self.assertIsNotNone(settings.existing_download('9.9.9'))
        package.write_bytes(b'evil')
        with patch.object(updater, 'updates_dir', return_value=self.dir):
            self.assertIsNone(settings.existing_download('9.9.9'))
        self.assertFalse(package.exists())

    def test_existing_download_does_not_delete_outside_cache(self):
        """配置被改成任意路径时，哈希不符只清记录，绝不删除程序外的文件。"""
        package = self.dir / 'important.zip'
        package.write_bytes(b'good')
        settings = updater.UpdateSettings.load(self.dir / 'update.json')
        settings.remember_download('9.9.9', package)
        package.write_bytes(b'evil')
        self.assertIsNone(settings.existing_download('9.9.9'))
        self.assertTrue(package.exists())

    def test_existing_download_rejects_missing_hash_record(self):
        """旧版 settings 没记录指纹 → 无法复核，宁可不复用。"""
        package = self.dir / 'pkg.zip'
        package.write_bytes(b'good')
        settings = updater.UpdateSettings.load(self.dir / 'update.json')
        settings.downloaded_version = '9.9.9'
        settings.downloaded_path = str(package)
        settings.downloaded_sha256 = ''
        self.assertIsNone(settings.existing_download('9.9.9'))


class TestUpdateScript(WindowsBehaviorMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.build = _build(program_dir=self.dir / 'MediaConverter')
        self.package = self.dir / 'MediaConverter-v9.9.9-full.zip'
        self.package.write_bytes(b'zip')

    def tearDown(self):
        self._tmp.cleanup()

    def test_portable_script(self):
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(
                self.package, self.build, wait_pid=1234)
        # 可见进度窗口：先解压到暂存目录，而不是无窗口 Expand-Archive + robocopy
        self.assertIn('System.Windows.Forms.ProgressBar', script)
        self.assertIn('ZipFileExtensions]::ExtractToFile', script)
        self.assertIn('history', script)
        self.assertIn("'tmp'", script)
        self.assertIn('Start-Process', script)
        self.assertIn('$WaitPid = 1234', script)
        self.assertIn(str(self.package), script)
        self.assertIn('MediaConverter.exe', script)
        # 日志格式串里的 {0}/{1} 是 PowerShell 占位符，不能被模板替换吞掉
        self.assertIn("'[{0}] {1}'", script)
        # zip-slip 防护：拒绝绝对路径 / .. 段，并确认目标仍在程序目录内
        self.assertIn('IsPathRooted', script)
        self.assertIn('跳过越界条目', script)

    def test_portable_script_stages_then_swaps_with_rollback(self):
        """便携版：解压到 tmp\\updater-stage → 校验主程序 → 备份换入 → 失败回滚。"""
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(
                self.package, self.build, wait_pid=1)
        self.assertIn("'tmp\\updater-stage'", script)
        self.assertIn("'tmp\\updater-backup'", script)
        # 解压阶段的目标必须是暂存目录，绝不是程序目录本身
        self.assertIn('Join-Path $StageDir $relative', script)
        self.assertNotIn('Join-Path $AppDir $relative', script.split('暂存校验')[0])
        # 暂存里找不到主程序时拒绝覆盖（此时原目录还没动）
        self.assertIn('更新包内缺少主程序', script)
        # 失败回滚：新文件退回暂存、旧文件从备份恢复
        self.assertIn('回滚', script)
        self.assertIn('$applied', script)
        self.assertIn('$backedUp', script)

    def test_script_has_wait_timeout(self):
        """更新器不能无限等主程序退出（TUI 转换中曾会永久卡在等待）。"""
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(
                self.package, self.build, wait_pid=1)
        self.assertIn(
            f'$WaitTimeout = {updater_script.UPDATER_WAIT_TIMEOUT_SECONDS}', script)
        self.assertIn('等待主程序退出超时', script)
        self.assertIn('AddSeconds($WaitTimeout)', script)

    def test_script_restarts_original_on_failure(self):
        """更新失败 / 被取消时要重新拉起原版本，不能让用户面对「程序不见了」。"""
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(
                self.package, self.build, wait_pid=1)
        self.assertIn('Restart-AppIfNeeded', script)
        self.assertIn('已重新启动原版本', script)
        self.assertIn('原版本主程序不存在', script)

    def test_installer_script(self):
        build = _build(installed=True, program_dir=self.dir / 'MediaConverter')
        package = self.dir / 'MediaConverter-v9.9.9-full-setup.exe'
        package.write_bytes(b'exe')
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(package, build, wait_pid=42)
        # 显式安装：不带 /SILENT，安装向导由用户操作
        self.assertNotIn('/SILENT', script)
        self.assertIn('/CLOSEAPPLICATIONS', script)
        self.assertIn('Start-Process -FilePath $Package', script)
        self.assertNotIn('ExtractToFile', script)
        self.assertIn('MediaConverter.exe', script)
        self.assertIn('安装程序返回码', script)
        self.assertIn('Remove-Item -LiteralPath $Package', script)
        # 更新器窗口不能置顶，且拉起安装向导前必须先隐藏，避免挡住 Inno Setup
        self.assertIn('$form.TopMost = $false', script)
        self.assertIn('$Window.Form.Hide()', script)
        self.assertLess(script.index('$Window.Form.Hide()'),
                        script.index('Start-Process -FilePath $Package'))
        self.assertIn('$Window.Form.Show()', script)

    def test_installer_script_pins_dir_and_verifies_install(self):
        """安装版：/DIR 钉住当前目录 + 装完校验主程序确实被替换 + 取消要重启旧版。"""
        build = _build(installed=True, program_dir=self.dir / 'MediaConverter')
        package = self.dir / 'MediaConverter-v9.9.9-full-setup.exe'
        package.write_bytes(b'exe')
        with patch.object(updater, 'updates_dir', return_value=self.dir / 'updates'):
            script = updater.build_update_script(package, build, wait_pid=42)
        # /DIR 通过 Get-InnoDirArgument 处理盘符根（结尾反斜杠双写）
        self.assertIn('Get-InnoDirArgument $AppDir', script)
        self.assertIn("$Dir.TrimEnd('\\')", script)
        self.assertIn('Get-FileHash -LiteralPath $Executable -Algorithm SHA256', script)
        # 不再用 mtime 前进判定「是否装上」（可复现构建 / 重发旧构建会误判）
        self.assertNotIn('LastWriteTimeUtc', script)
        self.assertIn('没有被更新', script)
        self.assertIn('用户取消了安装', script)
        self.assertIn('Restart-AppIfNeeded', script)

    def test_script_escapes_quotes(self):
        build = _build(program_dir=Path("C:/O'Brien/App"))
        with patch.object(updater, 'updates_dir', return_value=self.dir):
            script = updater.build_update_script(self.package, build, wait_pid=1)
        self.assertIn("O''Brien", script)

    def test_fallback_exe_name_keeps_variant_suffix(self):
        """``exe_path`` 缺省时要按 PyInstaller ``--name`` 补 ``-slim``。

        否则更新后 ``Start-Process`` 指向不存在的 ``MediaConverter.exe``，
        便携 slim 版更新完不会重启（安装版进程名探测也会永久落空）。
        """
        for ui, variant, expected in (
            ('gui', 'slim', 'MediaConverter-slim.exe'),
            ('gui', 'full', 'MediaConverter.exe'),
            ('tui', 'slim', 'MediaConverterTUI-slim.exe'),
            ('tui', 'full', 'MediaConverterTUI.exe'),
        ):
            build = _build(ui=ui, variant=variant, program_dir=self.dir / 'App')
            with patch.object(updater, 'updates_dir', return_value=self.dir):
                script = updater.build_update_script(self.package, build, wait_pid=1)
            self.assertIn(expected, script, f'{ui}/{variant} 的主程序名不对')

    def test_source_build_rejected(self):
        with self.assertRaises(ValueError):
            updater.build_update_script(
                self.package, _build(variant='source'), wait_pid=1)


@unittest.skipUnless(os.name == 'nt', '自动更新启动仅支持 Windows')
class TestApplyUpdate(WindowsBehaviorMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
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
            script_path = updater.apply_update(package, self.build, wait_pid=99,
                                              expected_sha256=_sha256(package.read_bytes()))
        self.assertTrue(script_path.is_file())
        raw = script_path.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'), '更新脚本必须是 UTF-8 BOM')
        self.assertIn('ExtractToFile', script_path.read_text(encoding='utf-8-sig'))
        popen.assert_called_once()
        args = popen.call_args.args[0]
        # 必须用系统 PowerShell 的绝对路径（不再裸名依赖搜索顺序）
        self.assertTrue(str(args[0]).lower().endswith('powershell.exe'))
        self.assertTrue(Path(args[0]).is_absolute(), args[0])
        self.assertNotEqual(args[0], 'powershell.exe')
        self.assertIn(str(script_path), args)
        # cwd 设为 PowerShell 自己的系统目录，不再是可被低权限用户写入的 updates_dir
        self.assertEqual(popen.call_args.kwargs.get('cwd'), str(Path(args[0]).parent))
        self.assertNotEqual(popen.call_args.kwargs.get('cwd'), str(self.updates))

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

    def test_apply_rejects_hash_mismatch_before_writing_script(self):
        """安装前复核：哈希不符时既不写 .ps1，也不启动 PowerShell。"""
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            with self.assertRaises(updater.UpdateError):
                updater.apply_update(package, self.build, wait_pid=1,
                                     expected_sha256='f' * 64)
        popen.assert_not_called()
        self.assertFalse((self.updates / 'apply_update.ps1').exists())

    def test_apply_accepts_matching_hash(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            script_path = updater.apply_update(
                package, self.build, wait_pid=1,
                expected_sha256=f'sha256:{_sha256(b"zip")}')
        self.assertTrue(script_path.is_file())
        popen.assert_called_once()

    def test_apply_rejects_malformed_hash(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        with patch.object(updater, 'updates_dir', return_value=self.updates):
            with self.assertRaises(updater.UpdateError):
                updater.apply_update(package, self.build, wait_pid=1,
                                     expected_sha256='not-a-hash')

    def test_apply_launch_flags_exclude_detached_process(self):
        """回归：带 DETACHED_PROCESS 的 powershell.exe 会静默退出，更新器不执行。

        实测 Windows 10/11 上 Windows PowerShell 5.1 与 PowerShell 7 都会在
        启动阶段直接退出（退出码 0），既不写 apply_update.log 也不弹窗口，
        最终表现为主程序关闭后什么都没发生。因此只能用 CREATE_NO_WINDOW
        （子进程有自己的隐藏控制台），绝不能带 DETACHED_PROCESS。
        """
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            updater.apply_update(package, self.build, wait_pid=99,
                                 expected_sha256=_sha256(package.read_bytes()))
        flags = popen.call_args.kwargs.get('creationflags', 0)
        self.assertTrue(
            flags & getattr(updater.subprocess, 'CREATE_NO_WINDOW', 0),
            '更新器必须用 CREATE_NO_WINDOW 隐藏控制台（WinForms 窗口仍可见）')
        self.assertFalse(
            flags & getattr(updater.subprocess, 'DETACHED_PROCESS', 0),
            'DETACHED_PROCESS 会让 powershell.exe 静默退出，更新器根本不运行')

    def test_apply_raises_when_updater_dies_immediately(self):
        """更新器一启动就退出时必须抛错，调用方不得静默退出程序。"""
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        dead = Mock()
        dead.poll.return_value = 0
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen', return_value=dead):
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.apply_update(package, self.build, wait_pid=99,
                                     expected_sha256=_sha256(package.read_bytes()))
        self.assertIn('立即退出', str(ctx.exception))

    def test_apply_raises_when_updater_dies_during_probe(self):
        """存活探测窗口内退出（启动慢一点的失败）同样要报错。"""
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        flaky = Mock()
        flaky.poll.side_effect = [None, 0]
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen', return_value=flaky):
            with self.assertRaises(updater.UpdateError):
                updater.apply_update(package, self.build, wait_pid=99,
                                     expected_sha256=_sha256(package.read_bytes()))

    def test_apply_tolerates_popen_without_poll(self):
        """Popen 替身没有可判断的退出码时按「已启动」处理（保持测试/兼容性）。"""
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        unknown = Mock()
        unknown.poll.return_value = Mock()      # 非 int：无法判断，按存活处理
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen', return_value=unknown):
            script_path = updater.apply_update(package, self.build, wait_pid=99,
                                              expected_sha256=_sha256(package.read_bytes()))
        self.assertTrue(script_path.is_file())

    def test_apply_rejects_missing_hash_value(self):
        """没有校验值就不允许启动更新器（fail-closed）。"""
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        with patch.object(updater, 'updates_dir', return_value=self.updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            with self.assertRaises(updater.UpdateError):
                updater.apply_update(package, self.build, wait_pid=99)
        popen.assert_not_called()


class TestNonWindowsDegradation(unittest.TestCase):
    """非 Windows 平台降级：不自动检查、不选 Windows 安装包、不生成 / 不执行 ps1。

    被测模块用 ``from core import platform_compat as pc`` 引用依赖，所以
    patch 对准 ``core.updater.auto_update_supported``（模块引用点）或
    ``core.platform_compat.auto_update_supported``（底层实现）都能生效。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.settings = updater.UpdateSettings.load(self.dir / 'update.json')
        self.build = _build(program_dir=self.dir / 'MediaConverter')

    @staticmethod
    def _unsupported():
        return patch.object(updater, 'auto_update_supported', return_value=False)

    def test_auto_update_supported_delegates_to_platform_compat(self):
        with patch('core.platform_compat.auto_update_supported', return_value=False):
            self.assertFalse(updater.auto_update_supported())
        with patch('core.platform_compat.auto_update_supported', return_value=True):
            self.assertTrue(updater.auto_update_supported())

    def test_platform_display_name(self):
        with patch('core.platform_compat.current_platform', return_value='linux'):
            self.assertEqual(updater.platform_display_name(), 'Linux')
        with patch('core.platform_compat.current_platform', return_value='macos'):
            self.assertEqual(updater.platform_display_name(), 'macOS')
        with patch('core.platform_compat.current_platform', return_value='windows'):
            self.assertEqual(updater.platform_display_name(), 'Windows')

    def test_should_auto_check_false_on_non_windows(self):
        self.settings.auto_check = True
        self.settings.last_check = 0.0
        with self._unsupported():
            self.assertFalse(self.settings.should_auto_check())
            self.assertFalse(updater.should_auto_check(self.settings))
        # 未发生检查 → 不能写检查时间（否则平台受限会静默吃掉一次检查窗口）
        self.assertEqual(self.settings.last_check, 0.0)

    def test_should_auto_check_false_via_platform_compat_flag(self):
        with patch('core.platform_compat.AUTO_UPDATE_SUPPORTED', False):
            self.assertFalse(self.settings.should_auto_check())

    def test_installed_detection_ignores_windows_uninstaller(self):
        app_dir = self.dir / 'MediaConverter'
        app_dir.mkdir()
        (app_dir / 'unins000.exe').write_bytes(b'x')
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, '_MEIPASS', str(self.dir / 'none'), create=True), \
                patch('core.platform_compat.IS_WINDOWS', False):
            info = updater.detect_build_info('gui', program_dir=app_dir)
        self.assertTrue(info.frozen)
        # 非 Windows 绝不能因为 unins*.exe 被判成安装版
        self.assertFalse(info.installed)
        self.assertEqual(info.variant, 'slim')
        with self._unsupported():
            self.assertEqual(info.package_extension, '')

    def test_bundled_ffmpeg_without_exe_suffix(self):
        meipass = self.dir / '_internal'
        meipass.mkdir()
        (meipass / 'ffmpeg').write_bytes(b'x')
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, '_MEIPASS', str(meipass), create=True), \
                patch('core.platform_compat.IS_WINDOWS', False), \
                patch('core.platform_compat.FFMPEG_EXE', 'ffmpeg'):
            info = updater.detect_build_info(
                'gui', program_dir=self.dir / 'MediaConverter',
                executable=self.dir / 'MediaConverter' / 'MediaConverter')
        self.assertEqual(info.variant, 'full')
        self.assertFalse(info.installed)

    def test_expected_asset_name_empty_on_non_windows(self):
        with self._unsupported():
            self.assertEqual(
                updater.expected_asset_name('9.9.9', _build(installed=True)), '')
            self.assertEqual(updater.expected_asset_name('9.9.9', _build()), '')

    def test_never_selects_windows_installer(self):
        assets = (
            _asset('MediaConverter-v9.9.9-full-setup.exe'),
            _asset('MediaConverter-v9.9.9-full.zip'),
        )
        latest = updater.ReleaseInfo(
            version='9.9.9', tag='v9.9.9', title='', notes='', page_url='',
            published_at='', assets=assets)
        result = updater.UpdateCheckResult(True, '5.6.1', latest=latest)
        with self._unsupported():
            self.assertIsNone(updater.find_update_asset(
                assets, '9.9.9', _build(installed=True)))
            self.assertIsNone(updater.find_update_asset(assets, '9.9.9', _build()))
            self.assertIsNone(updater.update_asset_for(result, _build()))

    def test_build_update_script_raises_without_writing_ps1(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        updates = self.dir / 'updates'
        with self._unsupported(), \
                patch.object(updater, 'updates_dir', return_value=updates):
            with self.assertRaises(updater.UpdateError) as caught:
                updater.build_update_script(package, self.build, wait_pid=1)
        self.assertIn('手动下载', str(caught.exception))
        self.assertFalse((updates / 'apply_update.ps1').exists())
        self.assertFalse(updates.exists())

    def test_apply_update_never_starts_powershell(self):
        package = self.dir / 'update.zip'
        package.write_bytes(b'zip')
        updates = self.dir / 'updates'
        with self._unsupported(), \
                patch.object(updater, 'updates_dir', return_value=updates), \
                patch.object(updater.subprocess, 'Popen') as popen:
            with self.assertRaises(updater.UpdateError) as caught:
                updater.apply_update(package, self.build, wait_pid=1)
        self.assertIn('仅支持 Windows', str(caught.exception))
        popen.assert_not_called()
        self.assertFalse((updates / 'apply_update.ps1').exists())


class TestHelpers(unittest.TestCase):
    def test_open_url(self):
        trusted = 'https://github.com/Yuyuano/MediaConverter/releases'
        with patch.object(updater.webbrowser, 'open', return_value=True):
            self.assertTrue(updater.open_url(trusted))
        with patch.object(updater.webbrowser, 'open', return_value=False):
            self.assertFalse(updater.open_url(trusted))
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


class TestUpdateHardening(unittest.TestCase):
    """2026-12-09 审查：安装时复核 / 断流异常 / 版本容错。"""

    def test_portable_script_verifies_hash_before_use(self):
        """安装/解压前脚本必须自己复核 SHA256（Python 校验与使用之间有等待窗口）。"""
        with windows_platform():
            script = updater.build_update_script(
                Path('C:/updates/pkg.zip'), _build(), wait_pid=1,
                expected_sha256='a' * 64)
        self.assertIn('$ExpectedSha', script)
        self.assertIn('Get-FileHash', script)
        self.assertIn('Assert-PackageHash', script)
        self.assertIn('a' * 64, script)

    def test_download_maps_incomplete_read_to_update_error(self):
        """chunked 断流抛 IncompleteRead 时不能把原始异常抛给 UI/线程。"""
        import http.client
        from core import updater as upd

        class _BadResponse:
            headers = {'Content-Length': '10'}

            def read(self, _n):
                raise http.client.IncompleteRead(b'ab', 100)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(upd, '_open_stream', return_value=_BadResponse()):
            with self.assertRaises(upd.UpdateError):
                upd.download_update(
                    upd.ReleaseAsset(
                        'x.zip',
                        'https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/x.zip'),
                    dest_dir=Path(tmp), expected_sha256='a' * 64)


if __name__ == '__main__':
    unittest.main()
