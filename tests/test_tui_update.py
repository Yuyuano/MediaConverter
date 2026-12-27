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

性能约定（详见 ``tests/fakes.py``）：弹窗 / 按钮交互用例共享同一个 headless
App 会话（``AppHost``），用例之间由 :func:`_reset_update_app` 复位；只有需要验证
「App 启动那一刻」行为的用例（启动自动检查更新）才用 :func:`_fresh_app` 新建
一个 App。等待走事件驱动的 :func:`tests.fakes.wait_until`，不再固定轮询。
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from textual.widgets import Button, Static  # noqa: E402

from core import platform_compat as pc  # noqa: E402
from core import updater  # noqa: E402
from core.constants import APP_REPO_URL, APP_VERSION  # noqa: E402
from tui import modals_update  # noqa: E402
from tui.app import AboutModal, MediaConverterTUI, UpdateModal  # noqa: E402
from tui.i18n import configure_language, reset_language  # noqa: E402
from platform_fixtures import windows_platform  # noqa: E402
from tests.fakes import (  # noqa: E402
    AppHost,
    FakeConverter,
    TuiAppCase,
    close_screens,
    settle,
    wait_until,
)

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


# ==================== 共享 App 会话 ====================

_HOST = AppHost(name='tui-update-tests', size=(120, 40))
# 会话级临时设置：只落在临时目录，绝不读写项目的 history/update.json
_SESSION_TMP = tempfile.TemporaryDirectory()
_SESSION_SETTINGS = updater.UpdateSettings.load(Path(_SESSION_TMP.name) / 'update.json')


def _host() -> AppHost:
    """共享会话宿主（首次使用时启动；模块结束后由 ``tearDownModule`` 卸载）"""
    return _HOST.start()


@asynccontextmanager
async def _make_session():
    """挂载共享 App（bootstrap 用假结果，避免真实探测 FFmpeg）"""
    converter = FakeConverter()
    app = MediaConverterTUI(converter=converter, update_settings=_SESSION_SETTINGS)
    with patch('tui.app.bootstrap', return_value=dict(BOOTSTRAP_OK)):
        async with app.run_test(size=_HOST.size) as pilot:
            await wait_until(pilot, lambda: app._runtime_ready)
            yield app, pilot, converter


async def _reset_update_app(session, settings) -> None:
    """把共享 App 复位到用例开始前的状态（弹窗全部关闭、状态清空）"""
    app, pilot = session.app, session.pilot
    changed = False
    if len(app.screen_stack) > 1:
        await close_screens(app)
        changed = True
    if len(app.workers):
        await app.workers.wait_for_complete()
    app.push_screen = session.push_screen
    app.exit = session.exit
    app._exit = False
    app._busy = False
    app._installing_ffmpeg = False
    app._update_settings = settings
    # 启动自动检查已在模块开头付过一次；共享会话里不再触发真实网络
    app._auto_check_started = True
    app._notified_versions.clear()
    app._mounted = True
    if changed:
        await settle(pilot)


async def _press_button(modal, selector: str) -> None:
    """触发弹窗按钮动作（直接调用 ``Button.press``）

    ``pilot.click`` 会走一遍鼠标事件分发 + ``wait_for_screen``（整屏约 40 个
    控件）并触发 0.2s 点击动画，对「动作是否正确执行」类断言没有额外价值；
    按钮位置是否越界由 ``*_not_clipped`` 用例单独断言。这里直接触发
    ``Button.Pressed``，事件链与应用内点击完全一致。
    """
    modal.query_one(selector, Button).press()
    await settle(modal.app)


@asynccontextmanager
async def _app(settings: updater.UpdateSettings):
    """进入共享会话（每次用例注入自己的 UpdateSettings）"""
    session = await _host().acquire('default', _make_session)
    # 用例代码必须跑在 App 的 contextvars 里（active_app），否则推窗挂载会抛 LookupError
    with session.app._context():
        await _reset_update_app(session, settings)
        yield session.app, session.pilot


@asynccontextmanager
async def _fresh_app(settings: updater.UpdateSettings):
    """新建一个 headless App（验证「启动时」行为：启动自动检查更新）"""
    converter = FakeConverter()
    app = MediaConverterTUI(converter=converter, update_settings=settings)
    with patch('tui.app.bootstrap', return_value=dict(BOOTSTRAP_OK)):
        async with app.run_test(size=_HOST.size) as pilot:
            with app._context():
                yield app, pilot


def tearDownModule():
    """模块结束后卸载共享 App 并清理会话级临时设置目录"""
    _HOST.stop()
    _SESSION_TMP.cleanup()


def _release(version='9.9.9', assets=True):
    """构造一个 ReleaseInfo（默认带 TUI Full 便携版 zip 附件）"""
    asset_list = []
    if assets:
        asset_list = [{
            'name': f'MediaConverterTUI-v{version}-full.zip',
            # lead 授权的跨域夹具更新：updater 现对 API 返回的 URL 做 GitHub 主机白名单
            'browser_download_url': (
                f'https://github.com/Yuyuano/MediaConverter/releases/download/'
                f'v{version}/MediaConverterTUI-v{version}-full.zip'),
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


def _update_result(version='9.9.9', assets=True):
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


def _about_status(modal) -> str:
    """读取关于窗的更新状态文本"""
    return str(modal.query_one('#about-update', Static).content)


async def _click_check(pilot, modal) -> bool:
    """点击「检查更新」（等按钮从 Textual 点击动画中恢复后再点）

    Textual Button 在 ``active_effect_duration``（0.2s）期间带 ``-active`` class
    并忽略新点击；连续快速点击会在测试里表现为「第二次点击没反应」。点击后
    立刻摘掉该动画 class（不改变按钮的处理逻辑），避免每个用例白等 0.2s。
    """
    button = modal.query_one('#about-check', Button)
    ready = await wait_until(
        pilot, lambda: (not button.disabled) and not button.has_class('-active'))
    if ready:
        button.press()
        # 点击动画的 -active class 持续 0.2s 并会吞掉后续点击，这里直接摘掉
        button.remove_class('-active')
        await settle(pilot)
    return ready


async def _wait_modal(pilot, app, screen_type, selector: str = '') -> bool:
    """等待模态窗成为当前屏，并（可选）等关键控件完成布局

    Args:
        pilot: Textual Pilot
        app: App 实例
        screen_type: 期望的 Screen 类型
        selector: 关键控件选择器（等它的 ``region.width > 0``，保证可点击）

    Returns:
        bool: 是否就绪
    """
    if not await wait_until(pilot, lambda: isinstance(app.screen, screen_type)):
        return False
    if not selector:
        return True
    return await wait_until(
        pilot, lambda: app.screen.query_one(selector).region.width > 0)


async def _open_about(pilot, app) -> bool:
    """按 F1 打开关于窗，并等窗口与按钮完成挂载"""
    await pilot.press('f1')
    return await _wait_modal(pilot, app, AboutModal, '#about-check')


class _UpdateCase(TuiAppCase, unittest.TestCase):
    """所有用例的基类：默认关闭自动检查（避免真实网络），提供临时设置目录"""

    host = _HOST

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
            await _open_about(pilot, app)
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
            await _open_about(pilot, app)
            self.assertIsInstance(app.screen, AboutModal)
            await pilot.press('escape')
            await wait_until(
                pilot, lambda: not isinstance(app.screen, (AboutModal, UpdateModal)))
            self.assertNotIsInstance(app.screen, AboutModal)
            self.assertFalse(getattr(app, '_exit', False))

    async def test_about_modal_buttons_not_clipped(self):
        """按钮一行放得下，不越过关于窗右边界（文字不被裁切）"""
        async with _app(_settings(self.tmp, auto_check=False)) as (app, pilot):
            await _open_about(pilot, app)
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
            await _open_about(pilot, app)
            modal = app.screen
            self.assertIsInstance(modal, AboutModal)

            result_update = _update_result()
            with patch('core.updater.check_for_update', return_value=result_update) as check:
                clicked = await _click_check(pilot, modal)
                ready = await wait_until(
                    pilot, lambda: '新版本' in _about_status(modal))
            self.assertTrue(clicked, '「检查更新」按钮未进入可点击状态')
            self.assertTrue(ready, f'检查更新后状态未刷新：{_about_status(modal)!r}')
            self.assertTrue(check.called)
            status = _about_status(modal)
            self.assertIn('9.9.9', status)
            self.assertIn('新版本', status)
            self.assertTrue(modal.query_one('#about-view', Button).display)
            # 手动检查成功后记录检查时间
            self.assertGreater(settings.last_check, 0)
            self.assertIn('last_check', self._settings_file())

            result_latest = _latest_result()
            with patch('core.updater.check_for_update', return_value=result_latest):
                clicked = await _click_check(pilot, modal)
                ready = await wait_until(
                    pilot, lambda: '最新版本' in _about_status(modal))
            self.assertTrue(clicked, '「检查更新」按钮未进入可点击状态')
            self.assertTrue(ready, f'再次检查后状态未刷新：{_about_status(modal)!r}')
            status = _about_status(modal)
            self.assertIn('最新版本', status)
            self.assertFalse(modal.query_one('#about-view', Button).display)

            result_failure = _failure_result()
            with patch('core.updater.check_for_update', return_value=result_failure):
                clicked = await _click_check(pilot, modal)
                ready = await wait_until(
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
            await _open_about(pilot, app)
            modal = app.screen
            with patch('core.updater.check_for_update', return_value=_update_result()):
                clicked = await _click_check(pilot, modal)
                ready = await wait_until(
                    pilot, lambda: '新版本' in _about_status(modal))
            self.assertTrue(clicked, '「检查更新」按钮未进入可点击状态')
            self.assertTrue(ready, f'检查更新后状态未刷新：{_about_status(modal)!r}')
            await _press_button(modal, '#about-view')
            await wait_until(pilot, lambda: isinstance(app.screen, UpdateModal))
            self.assertIsInstance(app.screen, UpdateModal)
            self.assertEqual(app.screen._version, '9.9.9')

    async def test_ignored_version_row_and_restore(self):
        """已有忽略版本时显示提示与「恢复提醒」，点击后清空"""
        settings = _settings(self.tmp, auto_check=False)
        settings.ignore_version('9.9.9')
        async with _app(settings) as (app, pilot):
            await _open_about(pilot, app)
            modal = app.screen
            row = modal.query_one('#about-ignored-row')
            self.assertTrue(row.display)
            ignored = str(modal.query_one('#about-ignored', Static).content)
            self.assertIn('9.9.9', ignored)
            await _press_button(modal, '#about-restore')
            await wait_until(pilot, lambda: settings.ignored_version == '')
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
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            self.assertIn('9.9.9', str(modal.query_one('.title', Static).content))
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
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            self.assertIsInstance(app.screen, UpdateModal)
            await _press_button(app.screen, '#update-later')
            await wait_until(pilot, lambda: not isinstance(app.screen, UpdateModal))
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertIn('9.9.9', app._notified_versions)
            self.assertEqual(settings.ignored_version, '')

    async def test_escape_equals_later_without_quitting(self):
        """Esc 等同「下次再说」，不退出 App"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app.push_screen(UpdateModal(_update_result(), settings, _source_build(self.tmp)))
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            await pilot.press('escape')
            await wait_until(
                pilot, lambda: not isinstance(app.screen, (AboutModal, UpdateModal)))
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertIn('9.9.9', app._notified_versions)
            self.assertFalse(getattr(app, '_exit', False))

    async def test_never_remind_persists_ignored_version(self):
        """「不再提醒」把版本写进 UpdateSettings（临时 update.json）"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app.push_screen(UpdateModal(_update_result(), settings, _source_build(self.tmp)))
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            await _press_button(app.screen, '#update-never')
            await wait_until(pilot, lambda: not isinstance(app.screen, UpdateModal))
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertEqual(settings.ignored_version, '9.9.9')
            self.assertEqual(self._settings_file().get('ignored_version'), '9.9.9')

    async def test_apply_on_source_run_opens_download_page(self):
        """源码运行点「立即更新」→ 用浏览器打开 Release 页面，不下载不退出"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            modal = UpdateModal(_update_result(), settings, _source_build(self.tmp))
            app.push_screen(modal)
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            with patch('core.updater.open_url', return_value=True) as opened, \
                    patch('core.updater.download_update') as download, \
                    patch.object(app, 'exit') as quit_mock:
                await _press_button(modal, '#update-apply')
                await settle(pilot)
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
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            with patch('core.updater.open_url', return_value=True) as opened, \
                    patch('core.updater.download_update') as download:
                await _press_button(modal, '#update-apply')
                await settle(pilot)
            opened.assert_called_once_with(modal._result.page_url)
            self.assertFalse(download.called)

    async def test_apply_portable_downloads_applies_and_exits(self):
        """便携版点「立即更新」→ 下载 → apply_update → 退出 App"""
        # 应用内更新只支持 Windows，POSIX runner 上必须钉成 Windows
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v9.9.9-full.zip'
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
                await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                self.assertEqual(str(modal.query_one('#update-apply', Button).label),
                                 '下载并更新')
                with patch('core.updater.download_update', side_effect=fake_download) as download, \
                        patch('core.updater.apply_update') as apply_mock, \
                        patch.object(app, 'exit') as quit_mock:
                    await _press_button(modal, '#update-apply')
                    await wait_until(pilot, lambda: apply_mock.called and quit_mock.called)
                self.assertTrue(download.called)
                self.assertTrue(apply_mock.called)
                args = apply_mock.call_args.args
                self.assertEqual(Path(args[0]), package)
                self.assertEqual(args[1], modal._build_info)
                self.assertEqual(args[2], os.getpid())
                self.assertIs(apply_mock.call_args.kwargs.get('verify_hash'), False,
                              'TUI 不得在 UI 线程重复整包哈希（由更新器脚本安装前复核）')
                self.assertTrue(quit_mock.called)
                self.assertEqual(settings.downloaded_version, '9.9.9')

    async def test_apply_blocked_while_conversion_running(self):
        """转换 / 安装任务进行中不得启动更新器：主进程被线程拖住会空等。"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v9.9.9-full.zip'
        package.write_bytes(b'zip')
        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                app.push_screen(modal)
                await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                modal._package_path = package
                app._busy = True
                try:
                    with patch('core.updater.apply_update') as apply_mock, \
                            patch.object(app, 'exit') as quit_mock, \
                            patch.object(modal, 'notify') as notify:
                        modal._apply_now()
                        await settle(pilot)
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
        package = self.tmp / 'MediaConverterTUI-v9.9.9-full.zip'
        package.write_bytes(b'zip')
        settings.remember_download('9.9.9', package)
        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                with patch('core.updater.download_update') as download:
                    app.push_screen(modal)
                    await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                    await wait_until(pilot, lambda: modal._package_path is not None)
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
            async with _fresh_app(settings) as (app, pilot):
                pushed = await wait_until(pilot, lambda: isinstance(app.screen, UpdateModal))
                self.assertTrue(pushed, '自动检查发现新版本后应弹出 UpdateModal')
                self.assertTrue(check.called)
                self.assertIn('9.9.9', app._notified_versions)
        # 自动检查成功后写回检查时间（仅临时设置文件）
        self.assertGreater(settings.last_check, 0)
        self.assertIn('last_check', self._settings_file())

    async def test_auto_check_disabled_does_not_check(self):
        """auto_check=False 时启动不检查"""
        settings = _settings(self.tmp, auto_check=False)
        with patch.dict(os.environ, {UPDATE_ENV: '0'}), \
                patch('core.updater.check_for_update') as check:
            async with _fresh_app(settings) as (app, pilot):
                await wait_until(pilot, lambda: app._runtime_ready)
                await settle(pilot)
                self.assertFalse(check.called)
                self.assertNotIsInstance(app.screen, UpdateModal)

    async def test_auto_check_throttled_within_six_hours(self):
        """6 小时节流：刚检查/尝试过就不再请求（每天首次启动才检查一次）"""
        now = time.time()
        settings = _settings(self.tmp, auto_check=True,
                             last_check=now - 600, last_attempt=now - 600)
        with windows_platform(), patch.dict(os.environ, {UPDATE_ENV: '0'}), \
                patch('core.updater.check_for_update', return_value=_latest_result()) as check:
            async with _fresh_app(settings) as (app, pilot):
                await wait_until(pilot, lambda: app._runtime_ready)
                await settle(pilot)
                self.assertFalse(check.called, '6 小时内不应重复检查')

    async def test_auto_check_runs_after_throttle_window(self):
        """超过 6 小时（例如第二天第一次启动）会重新检查"""
        now = time.time()
        settings = _settings(self.tmp, auto_check=True,
                             last_check=now - 7 * 3600, last_attempt=now - 7 * 3600)
        with windows_platform(), patch.dict(os.environ, {UPDATE_ENV: '0'}), \
                patch('core.updater.check_for_update', return_value=_latest_result()) as check:
            async with _fresh_app(settings) as (app, pilot):
                checked = await wait_until(pilot, lambda: check.called)
                self.assertTrue(checked, '超过 6 小时应重新检查')

    async def test_auto_check_busy_degrades_to_notify(self):
        """忙碌时自动检查只 notify，不打断当前流程"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app._busy = True
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await settle(pilot)
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertTrue(notify.called)
            self.assertIn('9.9.9', str(notify.call_args.args[0]))
            self.assertIn('9.9.9', app._notified_versions)
            app._busy = False

    async def test_modal_open_degrades_to_notify(self):
        """已有模态窗（如安装询问）时同样降级为 notify"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app.push_screen(AboutModal(settings, _source_build(self.tmp)))
            await _wait_modal(pilot, app, AboutModal, '#about-check')
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await settle(pilot)
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertTrue(notify.called)
            await pilot.press('escape')
            await wait_until(
                pilot, lambda: not isinstance(app.screen, (AboutModal, UpdateModal)))

    async def test_same_version_only_reminds_once_per_session(self):
        """同一版本一次会话内只提醒一次（第二次不再推窗/通知）"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            app._on_auto_update_result(_update_result())
            await wait_until(pilot, lambda: isinstance(app.screen, UpdateModal))
            await pilot.press('escape')
            await wait_until(
                pilot, lambda: not isinstance(app.screen, (AboutModal, UpdateModal)))
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await settle(pilot)
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertFalse(notify.called)

    async def test_auto_check_skips_ignored_version(self):
        """被忽略的版本不再自动提醒"""
        settings = _settings(self.tmp, auto_check=False)
        settings.ignore_version('9.9.9')
        async with _app(settings) as (app, pilot):
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_update_result())
                await settle(pilot)
            self.assertNotIsInstance(app.screen, UpdateModal)
            self.assertFalse(notify.called)

    async def test_auto_check_failure_is_silent(self):
        """自动检查失败只写 debug 日志，不打扰用户、不更新节流时间"""
        settings = _settings(self.tmp, auto_check=False, last_check=0.0)
        async with _app(settings) as (app, pilot):
            with patch.object(app, 'notify') as notify:
                app._on_auto_update_result(_failure_result())
                await settle(pilot)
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
        package = self.tmp / 'MediaConverterTUI-v9.9.9-full.zip'
        package.write_bytes(b'zip')
        async with _app(settings) as (app, pilot):
            modal = self._modal(settings)
            app.push_screen(modal)
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            with _posix(), \
                    patch('core.updater.open_url', return_value=True) as opened, \
                    patch('core.updater.apply_update') as apply_mock, \
                    patch.object(app, 'exit') as quit_mock:
                modal._package_path = package
                modal._apply_now()
                await settle(pilot)
            opened.assert_called_once_with(modal._result.page_url)
            self.assertFalse(apply_mock.called, '非 Windows 平台不得调用 apply_update')
            self.assertFalse(quit_mock.called, '非 Windows 平台不退出程序')
            self.assertIsInstance(app.screen, UpdateModal)

    async def test_posix_apply_now_open_failure_warns(self):
        """浏览器打不开时给出可复制地址，仍不调用 apply_update"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v9.9.9-full.zip'
        package.write_bytes(b'zip')
        async with _app(settings) as (app, pilot):
            modal = self._modal(settings)
            app.push_screen(modal)
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            with _posix(), \
                    patch('core.updater.open_url', return_value=False), \
                    patch('core.updater.apply_update') as apply_mock, \
                    patch.object(app, 'notify') as notify:
                modal._package_path = package
                modal._apply_now()
                await settle(pilot)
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
                    await _wait_modal(pilot, app, UpdateModal, '#update-apply')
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
                await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                with patch('core.updater.open_url', return_value=True) as opened, \
                        patch('core.updater.download_update') as download, \
                        patch('core.updater.apply_update') as apply_mock, \
                        patch.object(app, 'exit') as quit_mock:
                    await _press_button(modal, '#update-apply')
                    await settle(pilot)
                opened.assert_called_once_with(modal._result.page_url)
                self.assertFalse(download.called)
                self.assertFalse(apply_mock.called)
                self.assertFalse(quit_mock.called)


class TestUpdateReviewFixes(_UpdateCase):
    """审查修复回归：后台哈希 / 可取消下载 / 错误文案 / 远程文本 markup"""

    async def test_existing_package_hash_check_runs_off_ui_thread(self):
        """复用缓存包前的整文件 SHA256 必须在后台线程计算（P1 TUI #4）"""
        settings = _settings(self.tmp, auto_check=False, auto_download=True)
        package = self.tmp / 'MediaConverterTUI-v9.9.9-full.zip'
        package.write_bytes(b'zip')
        settings.remember_download('9.9.9', package)
        seen_threads = []
        real_sha = updater.file_sha256

        def recording_sha(path, *args, **kwargs):
            seen_threads.append(threading.get_ident())
            return real_sha(path, *args, **kwargs)

        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                with patch('core.updater.file_sha256', side_effect=recording_sha):
                    app.push_screen(modal)
                    await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                    ready = await wait_until(pilot, lambda: modal._package_path is not None)
                self.assertTrue(ready)
                self.assertEqual(modal._package_path, package)
                self.assertTrue(seen_threads, '复用缓存前应重算整文件 SHA256')
                self.assertTrue(
                    all(tid != app._thread_id for tid in seen_threads),
                    '缓存包 SHA256 不能在 UI 线程计算',
                )

    async def test_downloaded_package_hash_recorded_off_ui_thread(self):
        """下载完成后的 SHA256 在下载线程计算，UI 线程只落盘记录（P1 TUI #4）"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        package = self.tmp / 'MediaConverterTUI-v9.9.9-full.zip'
        package.write_bytes(b'zip')
        seen_threads = []
        real_sha = updater.file_sha256

        def recording_sha(path, *args, **kwargs):
            seen_threads.append(threading.get_ident())
            return real_sha(path, *args, **kwargs)

        def fake_download(asset, dest_dir=None, timeout=90.0, progress=None, cancel=None,
                          assets=None, expected_sha256=None):
            return package

        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                app.push_screen(modal)
                await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                with patch('core.updater.download_update', side_effect=fake_download), \
                        patch('core.updater.apply_update') as apply_mock, \
                        patch.object(app, 'exit'), \
                        patch('core.updater.file_sha256', side_effect=recording_sha):
                    await _press_button(modal, '#update-apply')
                    self.assertTrue(await wait_until(pilot, lambda: apply_mock.called))
                self.assertTrue(seen_threads, '下载完成后应计算整文件 SHA256')
                self.assertTrue(
                    all(tid != app._thread_id for tid in seen_threads),
                    '下载包 SHA256 不能在 UI 线程计算',
                )
                self.assertEqual(settings.downloaded_sha256, real_sha(package))

    async def test_download_cancel_button_stops_download_and_keeps_modal(self):
        """下载中「下次再说」变成「取消下载」：置位 cancel 事件并保留弹窗（P1 TUI #5）"""
        settings = _settings(self.tmp, auto_check=False, auto_download=False)
        started = threading.Event()
        cancel_seen = threading.Event()

        def fake_download(asset, dest_dir=None, timeout=90.0, progress=None, cancel=None,
                          assets=None, expected_sha256=None):
            started.set()
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    cancel_seen.set()
                    raise updater.UpdateCancelled()
                time.sleep(0.01)
            raise AssertionError('download was not cancelled')

        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                with patch('core.updater.download_update', side_effect=fake_download) as download:
                    app.push_screen(modal)
                    await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                    await _press_button(modal, '#update-apply')
                    self.assertTrue(await wait_until(pilot, started.is_set))
                    self.assertTrue(await wait_until(
                        pilot,
                        lambda: str(modal.query_one('#update-later', Button).label) == '取消下载'))
                    self.assertTrue(modal._downloading)
                    await _press_button(modal, '#update-later')
                    self.assertTrue(await wait_until(pilot, cancel_seen.is_set))
                    self.assertTrue(await wait_until(pilot, lambda: not modal._downloading))
                    self.assertIsInstance(app.screen, UpdateModal, '取消下载后弹窗应保留')
                    status = str(modal.query_one('#update-package', Static).content)
                    self.assertIn('已取消', status)
                    self.assertEqual(
                        str(modal.query_one('#update-later', Button).label), '下次再说')
                    cancel_event = download.call_args.kwargs.get('cancel')
                    self.assertIsNotNone(cancel_event, 'download_update 必须收到 cancel 事件')
                await pilot.press('escape')
                await wait_until(pilot, lambda: not isinstance(app.screen, UpdateModal))

    async def test_escape_while_downloading_cancels_and_closes(self):
        """下载中按 Esc 关闭弹窗：取消事件置位，下载线程停止写 tmp/updates（P1 TUI #5）"""
        settings = _settings(self.tmp, auto_check=False, auto_download=True)
        started = threading.Event()
        cancel_seen = threading.Event()

        def fake_download(asset, dest_dir=None, timeout=90.0, progress=None, cancel=None,
                          assets=None, expected_sha256=None):
            started.set()
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    cancel_seen.set()
                    raise updater.UpdateCancelled()
                time.sleep(0.01)
            raise AssertionError('download was not cancelled')

        with windows_platform():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(_update_result(), settings, _portable_build(self.tmp))
                with patch('core.updater.download_update', side_effect=fake_download), \
                        patch.object(app, 'exit') as quit_mock, \
                        patch('core.updater.file_sha256') as sha_mock:
                    app.push_screen(modal)
                    await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                    self.assertTrue(await wait_until(pilot, started.is_set))
                    await pilot.press('escape')
                    await wait_until(pilot, lambda: not isinstance(app.screen, UpdateModal))
                    self.assertTrue(await wait_until(pilot, cancel_seen.is_set))
                    self.assertTrue(await wait_until(pilot, lambda: not modal._downloading))
                self.assertFalse(quit_mock.called, '关闭弹窗不应退出 App')
                self.assertFalse(sha_mock.called, '已取消的下载不应计算哈希')
                self.assertEqual(settings.downloaded_version, '')

    async def test_check_exception_error_text_not_empty(self):
        """检查更新异常不能显示光秃秃的「检查失败：」（P2 TUI #14）"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            await _open_about(pilot, app)
            modal = app.screen
            with patch('core.updater.check_for_update', side_effect=RuntimeError('boom')):
                clicked = await _click_check(pilot, modal)
                ready = await wait_until(pilot, lambda: '检查失败' in _about_status(modal))
            self.assertTrue(clicked)
            self.assertTrue(ready)
            status = _about_status(modal)
            self.assertNotEqual(status.strip(), '检查失败：')
            self.assertIn('异常', status)
            self.assertTrue(modal._result is not None and modal._result.error)

    async def test_check_failure_with_empty_error_uses_fallback(self):
        """历史/异常结果 error 为空时回退到「未知错误」而不是空白"""
        settings = _settings(self.tmp, auto_check=False)
        async with _app(settings) as (app, pilot):
            await _open_about(pilot, app)
            modal = app.screen
            modal._result = updater.UpdateCheckResult(False, APP_VERSION, error='')
            modal._refresh_update_status()
            await settle(pilot)
            status = _about_status(modal)
            self.assertIn('检查失败', status)
            self.assertIn('未知错误', status)

    async def test_release_notes_with_markup_brackets_render_literally(self):
        """Release notes 里的 [FIX]/[#123]/[bold] 不能当 Textual markup 解析（P1 TUI #1）"""
        settings = _settings(self.tmp, auto_check=False)
        notes = '## v9.9.9\n- [FIX] 修复问题\n- [#123] 合并请求\n- [bold]不是粗体[/bold]'
        release = updater.parse_release({
            'tag_name': 'v9.9.9',
            'name': 'MediaConverter v9.9.9',
            'body': notes,
            'html_url': 'https://github.com/Yuyuano/MediaConverter/releases/tag/v9.9.9',
            'published_at': '2026-12-06T10:00:00Z',
            'assets': [],
        })
        result = updater.UpdateCheckResult(True, APP_VERSION, latest=release)
        async with _app(settings) as (app, pilot):
            modal = UpdateModal(result, settings, _source_build(self.tmp))
            app.push_screen(modal)
            await _wait_modal(pilot, app, UpdateModal, '#update-apply')
            content = str(modal.query_one('#update-notes', Static).content)
            self.assertIn('[FIX]', content)
            self.assertIn('[#123]', content)
            self.assertIn('[bold]', content)
            await pilot.press('escape')
            await wait_until(pilot, lambda: not isinstance(app.screen, UpdateModal))


class TestManualChecksumHint(_UpdateCase):
    """手动下载路径展示成对 SHA256 锚点（P2 更新器 #23 TUI 侧）"""

    @staticmethod
    def _asset(name: str, digest: str = '') -> dict:
        payload = {
            'name': name,
            'browser_download_url': (
                f'https://github.com/Yuyuano/MediaConverter/releases/download/'
                f'v9.9.9/{name}'),
            'size': 2048,
        }
        if digest:
            payload['digest'] = digest
        return payload

    @staticmethod
    def _result_with_assets(assets) -> updater.UpdateCheckResult:
        release = updater.parse_release({
            'tag_name': 'v9.9.9',
            'name': 'MediaConverter v9.9.9',
            'body': 'notes',
            'html_url': 'https://github.com/Yuyuano/MediaConverter/releases/tag/v9.9.9',
            'published_at': '2026-12-06T10:00:00Z',
            'assets': list(assets),
        })
        return updater.UpdateCheckResult(True, APP_VERSION, latest=release)

    def test_checksum_hint_lists_asset_digests(self):
        digest = 'a' * 64
        result = self._result_with_assets([
            self._asset('MediaConverterTUI-v9.9.9-full.zip', f'sha256:{digest}'),
            self._asset('MediaConverterTUI-v9.9.9-slim.zip'),
        ])
        text = modals_update._manual_download_checksum_text(result)
        self.assertIn('手动下载后请核对 SHA256', text)
        self.assertIn('MediaConverterTUI-v9.9.9-full.zip', text)
        self.assertIn(digest, text)
        self.assertNotIn('sha256:', text, '摘要应规范化为 64 位小写 hex')
        self.assertNotIn('slim.zip', text, '没有 digest 的资产不列出伪造摘要')

    def test_checksum_hint_falls_back_to_sums_asset(self):
        result = self._result_with_assets([
            self._asset('MediaConverterTUI-v9.9.9-full.zip'),
            self._asset('SHA256SUMS.txt'),
        ])
        text = modals_update._manual_download_checksum_text(result)
        self.assertIn('SHA256SUMS.txt', text)
        self.assertIn(
            'https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/'
            'SHA256SUMS.txt', text)
        self.assertIn('核对 SHA256', text)

    def test_checksum_hint_when_no_digest_or_sums(self):
        result = self._result_with_assets([
            self._asset('MediaConverterTUI-v9.9.9-full.zip'),
        ])
        text = modals_update._manual_download_checksum_text(result)
        self.assertIn('未提供 SHA256 校验文件', text)
        self.assertIn('官方 Release 页面', text)

    def test_checksum_hint_localized_in_english(self):
        """英文界面使用成对英文文案，不出现中文；三套分支都覆盖"""
        configure_language('en')
        digest = 'b' * 64
        cases = [
            self._result_with_assets([
                self._asset('MediaConverterTUI-v9.9.9-full.zip', f'sha256:{digest}'),
            ]),
            self._result_with_assets([
                self._asset('MediaConverterTUI-v9.9.9-full.zip'),
                self._asset('SHA256SUMS.txt'),
            ]),
            self._result_with_assets([self._asset('MediaConverterTUI-v9.9.9-full.zip')]),
        ]
        texts = [modals_update._manual_download_checksum_text(item) for item in cases]
        self.assertIn('Verify the SHA256 after downloading', texts[0])
        self.assertIn(digest, texts[0])
        self.assertIn('SHA256SUMS.txt', texts[1])
        self.assertIn('no SHA256 file', texts[2])
        for text in texts:
            self.assertFalse(
                any('\u4e00' <= ch <= '\u9fff' for ch in text),
                f'英文界面出现中文: {text!r}',
            )

    def test_checksum_hint_only_shown_on_manual_paths(self):
        """自动更新路径不展示手动核对提示；手动路径（非 Windows / 源码 / 浏览器）展示"""
        settings = _settings(self.tmp, auto_check=False)
        # 资产匹配在 __init__ 里按平台能力决定（非 Windows 时 _asset=None，恒为手动路径）；
        # 因此“自动更新路径”的窗口必须在 Windows 平台夹具内构造，才能在 POSIX CI 上覆盖该分支。
        with windows_platform():
            auto_modal = UpdateModal(
                _update_result(), settings, _portable_build(self.tmp))
            self.assertEqual(auto_modal._manual_checksum_text(), '')
        with _posix():
            self.assertNotEqual(auto_modal._manual_checksum_text(), '')
        browser_modal = UpdateModal(
            _update_result(),
            _settings(self.tmp, auto_check=False, browser_on_update=True),
            _portable_build(self.tmp),
        )
        with windows_platform():
            self.assertNotEqual(browser_modal._manual_checksum_text(), '')
        source_modal = UpdateModal(
            _update_result(), settings, _source_build(self.tmp))
        with windows_platform():
            self.assertNotEqual(source_modal._manual_checksum_text(), '')

    async def test_posix_modal_renders_checksum_hint_literally(self):
        """非 Windows 更新窗渲染 SHA256 提示；带 [ ] 的资产名按纯文本显示"""
        digest = 'c' * 64
        result = self._result_with_assets([
            self._asset('MediaConverterTUI-v9.9.9-full[1].zip', f'sha256:{digest}'),
        ])
        settings = _settings(self.tmp, auto_check=False)
        with _posix():
            async with _app(settings) as (app, pilot):
                modal = UpdateModal(result, settings, _portable_build(self.tmp))
                app.push_screen(modal)
                await _wait_modal(pilot, app, UpdateModal, '#update-apply')
                ready = await wait_until(
                    pilot,
                    lambda: 'SHA256' in str(
                        modal.query_one('#update-checksum', Static).content),
                )
                self.assertTrue(ready, '手动下载路径应展示 SHA256 提示')
                text = str(modal.query_one('#update-checksum', Static).content)
                self.assertIn('手动下载后请核对 SHA256', text)
                self.assertIn('MediaConverterTUI-v9.9.9-full[1].zip', text)
                self.assertIn(digest, text)
                # 状态行仍是纯文本（markup=False）：更新包文案不被 [ ] 破坏
                self.assertIn(
                    '下载页', str(modal.query_one('#update-package', Static).content))
                await pilot.press('escape')
                await wait_until(pilot, lambda: not isinstance(app.screen, UpdateModal))


if __name__ == '__main__':
    unittest.main()
