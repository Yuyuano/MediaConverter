#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI「关于 + 自动更新」测试

覆盖范围：

- F1 打开 / Esc 关闭关于窗；关于内容包含版本、作者、仓库、许可证、构建类型；
- 手动检查更新：发现新版本 / 已是最新 / 检查失败 三种状态与「查看更新」按钮；
- UpdateModal：「下次再说」（会话级去重）、「不再提醒」（写 ``UpdateSettings``）、
  「立即更新」（浏览器模式 / 源码运行打开下载页；便携版下载 + ``apply_update`` + 退出）；
- 启动自动检查：发现新版本推 UpdateModal；忙碌时降级 notify；同一版本只提醒一次；
  检查失败静默。

所有网络 / 下载 / 安装调用全部 mock，设置文件只写用例自建的临时目录，
不产生真实网络请求，也不写项目的 ``history/`` 与 ``tmp/``。
"""

import json
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from textual.widgets import Button, Static  # noqa: E402

from core import platform_compat as pc  # noqa: E402
from core import updater  # noqa: E402
from core.constants import APP_REPO_URL, APP_VERSION  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from tui.app import AboutModal, MediaConverterTUI, UpdateModal  # noqa: E402
from tui.i18n import configure_language, reset_language  # noqa: E402
from platform_fixtures import windows_platform  # noqa: E402

UPDATE_ENV = 'MEDIACONVERTER_NO_UPDATE_CHECK'


def _posix(macos: bool = False):
    """模拟非 Windows 平台（应用内自动更新不可用）"""
    return patch.multiple(
        pc,
        IS_WINDOWS=False,
        IS_MACOS=macos,
        IS_LINUX=not macos,
        AUTO_UPDATE_SUPPORTED=False,
    )
BOOTSTRAP_OK = {'ok': True, 'ffmpeg': 'ffmpeg.exe', 'source': 'system',
                'gpu_type': None, 'gpu_name': ''}


class FakeConverter:
    """轻量假 converter：只实现 TUI 启动与结果表用到的接口"""

    def __init__(self):
        self.ffmpeg_path = 'ffmpeg.exe'
        self.ffprobe_path = 'ffprobe.exe'
        self.gpu_type = None
        self.gpu_name = ''
        self.history = SimpleNamespace(get_recent=lambda count=20: [])
        self.callbacks = {}

    def init(self):
        return True

    def set_callbacks(self, **kwargs):
        self.callbacks = kwargs

    def cleanup(self):
        pass

    def get_default_opts(self, fmt, media_type='video'):
        return ConvertOptions()


def _release(version='5.7.0', assets=True):
    """构造一个 ReleaseInfo（默认带 TUI Full 便携版 zip 附件）"""
    asset_list = []
    if assets:
        asset_list = [{
            'name': f'MediaConverterTUI-v{version}-full.zip',
            'browser_download_url': f'https://example.com/MediaConverterTUI-v{version}-full.zip',
            'size': 2048,
            'content_type': 'application/zip',
        }]
    return updater.parse_release({
        'tag_name': f'v{version}',
        'name': f'MediaConverter v{version}',
        'body': f'## v{version}\n- 测试更新条目',
        'html_url': f'https://github.com/Yuyuano/MediaConverter/releases/tag/v{version}',
        'published_at': '2026-12-06T10:00:00Z',
        'assets': asset_list,
    })


def _update_result(version='5.7.0', assets=True):
    """发现新版本的检查结果"""
    return updater.UpdateCheckResult(True, APP_VERSION, latest=_release(version, assets))


def _latest_result(version=APP_VERSION):
    """已是最新版本的检查结果"""
    return updater.UpdateCheckResult(True, APP_VERSION, latest=_release(version, assets=False))


def _failure_result(message='无法连接 GitHub：测试断网'):
    """检查失败的结果"""
    return updater.UpdateCheckResult(False, APP_VERSION, error=message)


def _source_build(tmp: Path) -> updater.BuildInfo:
    """源码运行（不支持自动替换文件）"""
    return updater.BuildInfo(
        ui='tui', variant='source', frozen=False, installed=False,
        program_dir=Path(tmp), exe_path=None,
    )


def _portable_build(tmp: Path) -> updater.BuildInfo:
    """TUI Full 便携版（下载 zip 后由更新器覆盖）"""
    return updater.BuildInfo(
        ui='tui', variant='full', frozen=True, installed=False,
        program_dir=Path(tmp), exe_path=Path(tmp) / 'MediaConverterTUI.exe',
    )


def _settings(tmp: Path, **overrides) -> updater.UpdateSettings:
    """临时目录里的更新设置（绝不碰项目 history/update.json）"""
    settings = updater.UpdateSettings.load(Path(tmp) / 'update.json')
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


@asynccontextmanager
async def _app(settings: updater.UpdateSettings):
    """启动 headless App（bootstrap 用假结果，避免真实探测 FFmpeg）"""
    converter = FakeConverter()
    app = MediaConverterTUI(converter=converter, update_settings=settings)
    with patch('tui.app.bootstrap', return_value=dict(BOOTSTRAP_OK)):
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            yield app, pilot


async def _wait_until(pilot, predicate, attempts=400, delay=0.05):
    """轮询等待条件成立（跨线程投递需要事件循环转几圈）

    CI runner 上线程调度可能偶发延迟数秒，默认最多等 20 秒；调用方应检查
    返回值，超时失败时给出可读断言，而不是继续读取过期界面状态。
    """
    for _ in range(attempts):
        if predicate():
            return True
        await pilot.pause(delay)
    return predicate()


def _about_status(modal) -> str:
    """读取关于窗的更新状态文本"""
    return str(modal.query_one('#about-update', Static).content)


async def _click_check(pilot, modal) -> bool:
    """点击「检查更新」（等按钮从 Textual 点击动画中恢复后再点）

    Textual Button 在 ``active_effect_duration`` 期间带 ``-active`` class 并忽略
    新点击；连续快速点击会在测试里表现为“第二次点击没反应”，必须等动画结束。
    """
    button = modal.query_one('#about-check', Button)
    ready = await _wait_until(
        pilot, lambda: (not button.disabled) and not button.has_class('-active'))
    if ready:
        await pilot.click('#about-check')
    return ready


class _UpdateCase(unittest.IsolatedAsyncioTestCase):
    """所有用例的基类：默认关闭自动检查（避免真实网络），提供临时设置目录"""

    def setUp(self):
        self._previous_env = os.environ.get(UPDATE_ENV)
        os.environ[UPDATE_ENV] = '1'
        reset_language()
        configure_language('zh')
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()
        if self._previous_env is None:
            os.environ.pop(UPDATE_ENV, None)
        else:
            os.environ[UPDATE_ENV] = self._previous_env
        reset_language()

    def _settings_file(self) -> dict:
        """读取本用例写入的 update.json"""
        path = self.tmp / 'update.json'
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding='utf-8'))


class TestAboutModal(_UpdateCase):
    """F1 关于窗：内容 / 手动检查更新 / 已忽略版本恢复"""

    async def test_f1_opens_about_modal_with_expected_content(self):
        """F1 打开关于窗，内容含 5.6.1 / 遇缘 / 仓库 URL / GPLv3 / 源码运行"""
        async with _app(_settings(self.tmp, auto_check=False)) as (app, pilot):
            await pilot.press('f1')
            await pilot.pause()
            self.assertIsInstance(app.screen, AboutModal)
            modal = app.screen
            title = str(modal.query_one('.title', Static).content)
            info = str(modal.query_one('#about-info', Static).content)
            self.assertIn(APP_VERSION, title)
            self.assertIn('遇缘', info)
            self.assertIn(APP_REPO_URL, info)
            self.assertIn('GPLv3', info)
            # 源码运行时构建类型为「源码运行」
            self.assertIn('源码运行', info)

    async def test_escape_closes_about_modal(self):
        """Esc 关闭关于窗，不退出 App"""
        async with _app(_settings(self.tmp, auto_check=False)) as (app, pilot):
            await pilot.press('f1')
            await pilot.pause()
            self.assertIsInstance(app.screen, AboutModal)
            await pilot.press('escape')
            await pilot.pause()
            self.assertNotIsInstance(app.screen, AboutModal)
            self.assertFalse(getattr(app, '_exit', False))

    async def test_about_modal_buttons_not_clipped(self):
        """按钮一行放得下，不越过关于窗右边界（文字不被裁切）"""
        async with _app(_settings(self.tmp, auto_check=False)) as (app, pilot):
            await pilot.press('f1')
            await pilot.pause()
            modal = app.screen
            box = modal.query_one('#about-box')
            for button_id in ('#about-repo', '#about-check', '#about-releases', '#about-close'):
                button = modal.query_one(button_id, Button)
                self.assertGreater(button.region.width, 0, button_id)
                self.assertLessEqual(
                    button.region.right, box.region.right,
                    f'{button_id} 超出关于窗右边界（按钮文字会被裁切）',
                )

    async def test_manual_check_shows_update_then_latest_then_failure(self):
        """手动检查：有更新 → 已最新 → 失败，三种状态就地回填"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            await pilot.press('f1')
            await pilot.pause()
            modal = app.screen
            self.assertIsInstance(modal, AboutModal)

            result_update = _update_result()
            with patch('core.updater.check_for_update', return_value=result_update) as check:
                clicked = await _click_check(pilot, modal)
                ready = await _wait_until(
                    pilot, lambda: '新版本' in _about_status(modal))
            self.assertTrue(clicked, '「检查更新」按钮未进入可点击状态')
            self.assertTrue(ready, f'检查更新后状态未刷新：{_about_status(modal)!r}')
            self.assertTrue(check.called)
            status = _about_status(modal)
            self.assertIn('5.7.0', status)
            self.assertIn('新版本', status)
            self.assertTrue(modal.query_one('#about-view', Button).display)
            # 手动检查成功后记录检查时间
            self.assertGreater(settings.last_check, 0)
            self.assertIn('last_check', self._settings_file())

            result_latest = _latest_result()
            with patch('core.updater.check_for_update', return_value=result_latest):
                clicked = await _click_check(pilot, modal)
                ready = await _wait_until(
                    pilot, lambda: '最新版本' in _about_status(modal))
            self.assertTrue(clicked, '「检查更新」按钮未进入可点击状态')
            self.assertTrue(ready, f'再次检查后状态未刷新：{_about_status(modal)!r}')
            status = _about_status(modal)
            self.assertIn('最新版本', status)
            self.assertFalse(modal.query_one('#about-view', Button).display)

            result_failure = _failure_result()
            with patch('core.updater.check_for_update', return_value=result_failure):
                clicked = await _click_check(pilot, modal)
                ready = await _wait_until(
                    pilot, lambda: '检查失败' in _about_status(modal))
            self.assertTrue(clicked, '「检查更新」按钮未进入可点击状态')
            self.assertTrue(ready, f'失败检查后状态未刷新：{_about_status(modal)!r}')
            status = _about_status(modal)
            self.assertIn('检查失败', status)
            self.assertIn('测试断网', status)
            self.assertFalse(modal.query_one('#about-view', Button).display)

    async def test_view_update_opens_update_modal(self):
        """「查看更新」打开 UpdateModal（源码运行 → 浏览器手动更新）"""
        async with _app(_settings(self.tmp, auto_check=False)) as (app, pilot):
            await pilot.press('f1')
            await pilot.pause()
            modal = app.screen
            with patch('core.updater.check_for_update', return_value=_update_result()):
                clicked = await _click_check(pilot, modal)
                ready = await _wait_until(
                    pilot, lambda: '新版本' in _about_status(modal))
            self.assertTrue(clicked, '「检查更新」按钮未进入可点击状态')
            self.assertTrue(ready, f'检查更新后状态未刷新：{_about_status(modal)!r}')
            await pilot.click('#about-view')
            await pilot.pause()
            self.assertIsInstance(app.screen, UpdateModal)
            self.assertEqual(app.screen._version, '5.7.0')

    async def test_ignored_version_row_and_restore(self):
        """已有忽略版本时显示提示与「恢复提醒」，点击后清空"""
        settings = _settings(self.tmp, auto_check=False)
        settings.ignore_version('5.7.0')
        async with _app(settings) as (app, pilot):
            await pilot.press('f1')
            await pilot.pause()
            modal = app.screen
            row = modal.query_one('#about-ignored-row')
            self.assertTrue(row.display)
            ignored = str(modal.query_one('#about-ignored', Static).content)
            self.assertIn('5.7.0', ignored)
            await pilot.click('#about-restore')
            await pilot.pause()
            self.assertEqual(settings.ignored_version, '')
            self.assertFalse(modal.query_one('#about-ignored-row').display)
            self.assertEqual(self._settings_file().get('ignored_version'), '')


class TestUpdateModalActions(_UpdateCase):
    """UpdateModal：下次再说 / 不再提醒 / 立即更新 / 复用已下载包"""

    async def test_modal_shows_version_notes_and_buttons_not_clipped(self):
        """更新窗展示版本 / 发布时间 / 更新说明，按钮一行不越界"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            modal = UpdateModal(_update_result(), settings, _source_build(self.tmp))
            app.push_screen(modal)
            await pilot.pause()
            self.assertIn('5.7.0', str(modal.query_one('.title', Static).content))
            subtitle = str(modal.query_one('#update-subtitle', Static).content)
            self.assertIn(APP_VERSION, subtitle)
            self.assertIn('2026-12-06', subtitle)
            self.assertIn('测试更新条目', str(modal.query_one('#update-notes', Static).content))
            box = modal.query_one('#update-box')
            for button_id in ('#update-apply', '#update-later', '#update-never', '#update-page'):
                button = modal.query_one(button_id, Button)
                self.assertGreater(button.region.width, 0, button_id)
                self.assertLessEqual(
                    button.region.right, box.region.right,
                    f'{button_id} 超出更新窗右边界（按钮文字会被裁切）',
                )

    async def test_later_dismisses_and_marks_session_skipped(self):
        """「下次再说」只记会话级去重，不写盘"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app.push_screen(UpdateModal(_update_result(), settings, _source_build(self.tmp)))
            await pilot.pause()
            self.assertIsInstance(app.screen, UpdateModal)
            await pilot.click('#update-later')
            await pilot.pause()
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertIn('5.7.0', app._notified_versions)
            self.assertEqual(settings.ignored_version, '')

    async def test_escape_equals_later_without_quitting(self):
        """Esc 等同「下次再说」，不退出 App"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app.push_screen(UpdateModal(_update_result(), settings, _source_build(self.tmp)))
            await pilot.pause()
            await pilot.press('escape')
            await pilot.pause()
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertIn('5.7.0', app._notified_versions)
            self.assertFalse(getattr(app, '_exit', False))

    async def test_never_remind_persists_ignored_version(self):
        """「不再提醒」把版本写进 UpdateSettings（临时 update.json）"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app.push_screen(UpdateModal(_update_result(), settings, _source_build(self.tmp)))
            await pilot.pause()
            await pilot.click('#update-never')
            await pilot.pause()
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertEqual(settings.ignored_version, '5.7.0')
            self.assertEqual(self._settings_file().get('ignored_version'), '5.7.0')

    async def test_apply_on_source_run_opens_download_page(self):
        """源码运行点「立即更新」→ 用浏览器打开 Release 页面，不下载不退出"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            modal = UpdateModal(_update_result(), settings, _source_build(self.tmp))
            app.push_screen(modal)
            await pilot.pause()
            with patch('core.updater.open_url', return_value=True) as opened, \
                    patch('core.updater.download_update') as download, \
                    patch.object(app, 'exit') as quit_mock:
                await pilot.click('#update-apply')
                await pilot.pause()
            opened.assert_called_once_with(modal._result.page_url)
            self.assertFalse(download.called)
            self.assertFalse(quit_mock.called)
            self.assertIsInstance(app.screen, UpdateModal)

    async def test_apply_in_browser_mode_opens_page(self):
        """浏览器模式（browser_on_update）同样只打开下载页"""
        settings = _settings(self.tmp, auto_check=False, browser_on_update=True)
        async with _app(settings) as (app, pilot):
            modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
            app.push_screen(modal)
            await pilot.pause()
            with patch('core.updater.open_url', return_value=True) as opened, \
                    patch('core.updater.download_update') as download:
                await pilot.click('#update-apply')
                await pilot.pause()
            opened.assert_called_once_with(modal._result.page_url)
            self.assertFalse(download.called)

    async def test_apply_portable_downloads_applies_and_exits(self):
        """便携版点「立即更新」→ 下载 → apply_update → 退出 App"""
        # 应用内更新只支持 Windows，POSIX runner 上必须钉成 Windows
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v5.7.0-full.zip'
        package.write_bytes(b'zip')

        def fake_download(asset, dest_dir=None, timeout=90.0, progress=None, cancel=None,
                          assets=None, expected_sha256=None):
            if progress is not None:
                progress(1024, 2048)
            return package

        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                app.push_screen(modal)
                await pilot.pause()
                self.assertEqual(str(modal.query_one('#update-apply', Button).label),
                                 '下载并更新')
                with patch('core.updater.download_update', side_effect=fake_download) as download, \
                        patch('core.updater.apply_update') as apply_mock, \
                        patch.object(app, 'exit') as quit_mock:
                    await pilot.click('#update-apply')
                    await _wait_until(pilot, lambda: apply_mock.called and quit_mock.called)
                self.assertTrue(download.called)
                self.assertTrue(apply_mock.called)
                args = apply_mock.call_args.args
                self.assertEqual(Path(args[0]), package)
                self.assertEqual(args[1], modal._build_info)
                self.assertEqual(args[2], os.getpid())
                self.assertTrue(quit_mock.called)
                self.assertEqual(settings.downloaded_version, '5.7.0')

    async def test_apply_blocked_while_conversion_running(self):
        """转换 / 安装任务进行中不得启动更新器：主进程被线程拖住会空等。"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v5.7.0-full.zip'
        package.write_bytes(b'zip')
        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                app.push_screen(modal)
                await pilot.pause()
                modal._package_path = package
                app._busy = True
                try:
                    with patch('core.updater.apply_update') as apply_mock, \
                            patch.object(app, 'exit') as quit_mock, \
                            patch.object(modal, 'notify') as notify:
                        modal._apply_now()
                        await pilot.pause()
                    self.assertFalse(apply_mock.called, '任务进行中不得启动更新器')
                    self.assertFalse(quit_mock.called, '任务进行中不得退出 App')
                    self.assertTrue(notify.called, '应提示用户先结束任务')
                    status = str(modal.query_one('#update-package', Static).content)
                    self.assertIn('任务进行中', status)
                    self.assertFalse(modal._applying)
                finally:
                    app._busy = False

    async def test_auto_download_reuses_existing_package(self):
        """已有下载包时打开即复用，不再下载"""
        settings = _settings(self.tmp, auto_check=False, auto_download=True)
        package = self.tmp / 'MediaConverterTUI-v5.7.0-full.zip'
        package.write_bytes(b'zip')
        settings.remember_download('5.7.0', package)
        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                with patch('core.updater.download_update') as download:
                    app.push_screen(modal)
                    await _wait_until(pilot, lambda: modal._package_path is not None)
                self.assertFalse(download.called)
                self.assertEqual(modal._package_path, package)
                self.assertIn('更新包已就绪', str(modal.query_one('#update-package', Static).content))
                self.assertEqual(str(modal.query_one('#update-apply', Button).label), '立即更新')


class TestAutoUpdateCheck(_UpdateCase):
    """启动自动检查：推窗 / 降级通知 / 会话去重 / 失败静默"""

    async def test_startup_auto_check_pushes_update_modal(self):
        """auto_check=True 且满足节流时，启动后自动检查并推 UpdateModal"""
        # 自动检查只在 Windows 平台启用，POSIX runner 上必须钉成 Windows
        settings = _settings(self.tmp, auto_check=True, last_check=0.0)
        with windows_platform(), patch.dict(os.environ, {UPDATE_ENV: '0'}), \
                patch('core.updater.check_for_update', return_value=_update_result()) as check:
            async with _app(settings) as (app, pilot):
                pushed = await _wait_until(pilot, lambda: isinstance(app.screen, UpdateModal))
                self.assertTrue(pushed, '自动检查发现新版本后应弹出 UpdateModal')
                self.assertTrue(check.called)
                self.assertIn('5.7.0', app._notified_versions)
        # 自动检查成功后写回检查时间（仅临时设置文件）
        self.assertGreater(settings.last_check, 0)
        self.assertIn('last_check', self._settings_file())

    async def test_auto_check_disabled_does_not_check(self):
        """auto_check=False 时启动不检查"""
        settings = _settings(self.tmp, auto_check=False)
        with patch.dict(os.environ, {UPDATE_ENV: '0'}), \
                patch('core.updater.check_for_update') as check:
            async with _app(settings) as (app, pilot):
                await _wait_until(pilot, lambda: app._runtime_ready)
                await pilot.pause()
                self.assertFalse(check.called)
                self.assertNotIsInstance(app.screen, UpdateModal)

    async def test_auto_check_runs_even_if_checked_recently(self):
        """每次启动都检查：last_check 很近也不阻止（不再做 24h 节流）"""
        settings = _settings(self.tmp, auto_check=True, last_check=1_800_000_000.0)
        with windows_platform(), patch.dict(os.environ, {UPDATE_ENV: '0'}), \
                patch('core.updater.check_for_update', return_value=_latest_result()) as check:
            async with _app(settings) as (app, pilot):
                checked = await _wait_until(pilot, lambda: check.called)
                self.assertTrue(checked, '最近检查过也必须再次检查')

    async def test_auto_check_busy_degrades_to_notify(self):
        """忙碌时自动检查只 notify，不打断当前流程"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app._busy = True
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await pilot.pause()
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertTrue(notify.called)
            self.assertIn('5.7.0', str(notify.call_args.args[0]))
            self.assertIn('5.7.0', app._notified_versions)
            app._busy = False

    async def test_modal_open_degrades_to_notify(self):
        """已有模态窗（如安装询问）时同样降级为 notify"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app.push_screen(AboutModal(settings, _source_build(self.tmp)))
            await pilot.pause()
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await pilot.pause()
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertTrue(notify.called)
            await pilot.press('escape')
            await pilot.pause()

    async def test_same_version_only_reminds_once_per_session(self):
        """同一版本一次会话内只提醒一次（第二次不再推窗/通知）"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app._on_auto_update_result(_update_result())
            await _wait_until(pilot, lambda: isinstance(app.screen, UpdateModal))
            await pilot.press('escape')
            await pilot.pause()
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await pilot.pause()
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertFalse(notify.called)

    async def test_auto_check_skips_ignored_version(self):
        """被忽略的版本不再自动提醒"""
        settings = _settings(self.tmp, auto_check=False)
        settings.ignore_version('5.7.0')
        async with _app(settings) as (app, pilot):
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await pilot.pause()
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertFalse(notify.called)

    async def test_auto_check_failure_is_silent(self):
        """自动检查失败只写 debug 日志，不打扰用户、不更新节流时间"""
        settings = _settings(self.tmp, auto_check=False, last_check=0.0)
        async with _app(settings) as (app, pilot):
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_failure_result())
                await pilot.pause()
            self.assertFalse(notify.called)
            self.assertEqual(settings.last_check, 0.0)
            self.assertNotIsInstance(app.screen, UpdateModal)


class TestUpdatePlatformFallback(_UpdateCase):
    """非 Windows：应用内自动更新降级为「打开下载页」"""

    def _modal(self, settings: updater.UpdateSettings) -> UpdateModal:
        """构造便携版更新窗（非 Windows 下应只提供手动下载）"""
        return UpdateModal(_update_result(), settings, _portable_build(self.tmp))

    async def test_posix_apply_now_opens_page_without_applying(self):
        """_apply_now 在非 Windows 不调用 apply_update，只打开 Release 页面"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v5.7.0-full.zip'
        package.write_bytes(b'zip')
        async with _app(settings) as (app, pilot):
            modal = self._modal(settings)
            app.push_screen(modal)
            await pilot.pause()
            with _posix(), \
                    patch('core.updater.open_url', return_value=True) as opened, \
                    patch('core.updater.apply_update') as apply_mock, \
                    patch.object(app, 'exit') as quit_mock:
                modal._package_path = package
                modal._apply_now()
                await pilot.pause()
            opened.assert_called_once_with(modal._result.page_url)
            self.assertFalse(apply_mock.called, '非 Windows 平台不得调用 apply_update')
            self.assertFalse(quit_mock.called, '非 Windows 平台不退出程序')
            self.assertIsInstance(app.screen, UpdateModal)

    async def test_posix_apply_now_open_failure_warns(self):
        """浏览器打不开时给出可复制地址，仍不调用 apply_update"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v5.7.0-full.zip'
        package.write_bytes(b'zip')
        async with _app(settings) as (app, pilot):
            modal = self._modal(settings)
            app.push_screen(modal)
            await pilot.pause()
            with _posix(), \
                    patch('core.updater.open_url', return_value=False), \
                    patch('core.updater.apply_update') as apply_mock, \
                    patch.object(app, 'notify') as notify:
                modal._package_path = package
                modal._apply_now()
                await pilot.pause()
            self.assertFalse(apply_mock.called)
            self.assertTrue(notify.called)
            status = str(modal.query_one('#update-package', Static).content)
            self.assertIn(modal._result.page_url, status)

    async def test_posix_modal_is_browser_mode_and_no_asset(self):
        """非 Windows 更新窗：不挑更新包、按钮为「打开下载页」、不自动下载"""
        settings = _settings(self.tmp, auto_check=False, auto_download=True)
        with _posix():
            async with _app(settings) as (app, pilot):
                modal = self._modal(settings)
                with patch('core.updater.download_update') as download:
                    app.push_screen(modal)
                    await pilot.pause()
                self.assertIsNone(modal._asset, '非 Windows 不应选中任何更新包')
                self.assertFalse(download.called)
                self.assertEqual(
                    str(modal.query_one('#update-apply', Button).label),
                    '打开下载页',
                )
                self.assertIn('下载页', str(modal.query_one('#update-package', Static).content))

    async def test_posix_apply_click_opens_page_not_download(self):
        """非 Windows 点「立即更新」只打开下载页，不下载、不退出"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        with _posix():
            async with _app(settings) as (app, pilot):
                modal = self._modal(settings)
                app.push_screen(modal)
                await pilot.pause()
                with patch('core.updater.open_url', return_value=True) as opened, \
                        patch('core.updater.download_update') as download, \
                        patch('core.updater.apply_update') as apply_mock, \
                        patch.object(app, 'exit') as quit_mock:
                    await pilot.click('#update-apply')
                    await pilot.pause()
                opened.assert_called_once_with(modal._result.page_url)
                self.assertFalse(download.called)
                self.assertFalse(apply_mock.called)
                self.assertFalse(quit_mock.called)


if __name__ == '__main__':
    unittest.main()
