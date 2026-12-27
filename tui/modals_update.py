#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 关于 / 更新弹窗：版本与构建信息、手动检查更新、下载与安装进度

从 :mod:`tui.app` 拆出（Tier 1 纯搬运，文案与线程模型原样保留）：后台动作
仍走 ``@work(thread=True)``，界面投递仍走 ``self.app.call_from_thread``；
不 import ``tui.app``（避免循环导入），辅助函数取自 :mod:`tui.ui_helpers`。
"""

import asyncio
import logging
import os
import threading
from pathlib import Path
from typing import Optional

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, ProgressBar, Static

from core import updater
from core.constants import (
    APP_AUTHOR,
    APP_LICENSE,
    APP_RELEASES_URL,
    APP_REPO_URL,
    APP_VERSION,
)

from .i18n import t
from .ui_helpers import _auto_update_supported, _build_kind_text

logger = logging.getLogger('MediaConverter')


def _manual_download_checksum_text(result: object) -> str:
    """
    手动下载更新包时的成对 SHA256 核对提示（不直接使用 core 的中文单语文案）

    与 GUI ``update_dialog.py::manual_checksum_hint`` 对齐，覆盖三种情况：

    1. Release 资产带 ``digest``（GitHub API 返回）→ 逐个列出「文件名 + SHA256」；
    2. 只有 ``SHA256SUMS*`` 附件 → 提示下载该附件并给出地址；
    3. 两者都没有 → 提示只从官方 Release 页面下载。

    Args:
        result: :class:`core.updater.UpdateCheckResult`（或其等价对象）

    Returns:
        str: 当前界面语言的核对提示（文件名 / URL / 摘要是数据，不翻译）
    """
    latest = getattr(result, 'latest', None)
    assets = tuple(getattr(latest, 'assets', ()) or ())
    digest_lines: list[str] = []
    for asset in assets:
        digest = updater.normalize_sha256(getattr(asset, 'digest', ''))
        if not digest:
            continue
        name = str(getattr(asset, 'name', '') or '')
        digest_lines.append(f'{name}  SHA256 {digest}' if name else f'SHA256 {digest}')
    if digest_lines:
        header = t('手动下载后请核对 SHA256：', 'Verify the SHA256 after downloading:')
        return header + '\n' + '\n'.join(digest_lines)
    sums_asset = updater.find_sums_asset(assets)
    if sums_asset is not None:
        return t(
            '请从 Release 页面下载 {name} 核对 SHA256（{url}），确认一致后再安装。',
            'Download {name} from the release page to verify the SHA256 ({url}); '
            'install only if it matches.',
            name=sums_asset.name, url=sums_asset.url,
        )
    return t(
        '该版本未提供 SHA256 校验文件；请只从官方 Release 页面下载。',
        'This release provides no SHA256 file; download only from the official '
        'release page.',
    )


class AboutModal(ModalScreen[None]):
    """关于：版本 / 作者 / 仓库 / 许可证 / 构建类型 + 手动检查更新

    手动检查在后台线程执行，结果就地回填；发现新版本且未被忽略时出现
    「查看更新」按钮，点击打开 :class:`UpdateModal`。Esc 关闭。
    """

    CSS = """
    AboutModal { align: center middle; }
    #about-box { width: 92; height: auto; max-height: 90%; padding: 1 2;
                 border: round $accent; background: $surface; }
    #about-box .title { text-style: bold; }
    #about-info { margin: 1 0; }
    #about-update-row { height: auto; margin-top: 1; }
    #about-update { width: 1fr; color: $text-muted; }
    #about-update-row Button { margin-left: 1; }
    #about-last-check { color: $text-muted; }
    #about-ignored-row { height: auto; margin-top: 1; }
    #about-ignored { width: 1fr; color: $text-muted; }
    #about-ignored-row Button { margin-left: 1; }
    #about-actions { height: auto; align-horizontal: center; margin-top: 1; }
    #about-actions Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'close', t('关闭', 'Close'))]

    def __init__(self, settings: Optional[updater.UpdateSettings] = None,
                 build_info: Optional[updater.BuildInfo] = None):
        """
        初始化关于窗

        Args:
            settings: 更新设置（默认从 history/update.json 读取）
            build_info: 构建形态（默认探测 TUI 构建）
        """
        super().__init__()
        self._settings = settings if settings is not None else updater.UpdateSettings.load()
        self._build_info = build_info if build_info is not None else updater.detect_build_info('tui')
        self._checking = False
        self._result: Optional[updater.UpdateCheckResult] = None

    def compose(self) -> ComposeResult:
        """版本 / 作者 / 仓库 / 许可证 / 构建类型 + 更新状态与按钮"""
        info_lines = [
            t('作者：{author}', 'Author: {author}', author=APP_AUTHOR),
            t('项目仓库：{url}', 'Repository: {url}', url=APP_REPO_URL),
            t('许可证：{license}', 'License: {license}', license=APP_LICENSE),
            t('构建类型：{kind}', 'Build: {kind}', kind=_build_kind_text(self._build_info)),
        ]
        with Vertical(id='about-box'):
            yield Static(
                t('关于 MediaConverter v{version}', 'About MediaConverter v{version}',
                  version=APP_VERSION),
                classes='title',
                markup=False,
            )
            yield Static('\n'.join(info_lines), id='about-info', markup=False)
            with Horizontal(id='about-update-row'):
                yield Static('', id='about-update', markup=False)
                yield Button(t('查看更新', 'View update'), variant='primary', id='about-view')
            yield Static('', id='about-last-check', markup=False)
            with Horizontal(id='about-ignored-row'):
                yield Static('', id='about-ignored', markup=False)
                yield Button(t('恢复提醒', 'Restore reminders'), id='about-restore')
            with Horizontal(id='about-actions'):
                yield Button(t('打开仓库', 'Open repository'), id='about-repo')
                yield Button(t('检查更新', 'Check for updates'), id='about-check')
                yield Button(t('打开下载页', 'Open downloads'), id='about-releases')
                yield Button(t('关闭', 'Close'), id='about-close')

    def on_mount(self) -> None:
        """挂载后刷新更新状态（上次检查时间 / 已忽略版本）"""
        self._refresh_update_status()

    # ---------------- 状态刷新 ----------------

    def _refresh_update_status(self) -> None:
        """按当前检查结果刷新状态行、查看更新与已忽略提示（UI 线程）"""
        result = self._result
        if result is None:
            status = t('检查 GitHub 上的最新版本。', 'Check the latest release on GitHub.')
        elif not result.ok:
            # 历史/异常路径可能给出空 error：不能显示成光秃秃的「检查失败：」
            error_text = str(result.error or '').strip() or t('未知错误', 'unknown error')
            status = t('检查失败：{error}', 'Check failed: {error}', error=error_text)
        elif result.update_available:
            version = result.latest_version
            if self._settings.is_ignored(version):
                status = t('发现新版本 v{version}（已忽略该版本的更新提醒）',
                           'New version v{version} found (its reminders are ignored)',
                           version=version)
            else:
                status = t('发现新版本 v{version}，当前版本 v{current}',
                           'New version v{version} found; current version v{current}',
                           version=version, current=APP_VERSION)
        else:
            status = t('已是最新版本（v{version}）', 'You are on the latest version (v{version})',
                       version=APP_VERSION)
        self._set_static('#about-update', status)

        last = updater.format_check_time(self._settings.last_check)
        self._set_static(
            '#about-last-check',
            t('上次检查：{time}', 'Last check: {time}', time=last) if last
            else t('尚未检查过更新', 'No update check yet'),
        )

        has_update = bool(
            result is not None and result.ok and result.update_available
            and not self._settings.is_ignored(result.latest_version)
        )
        try:
            self.query_one('#about-view', Button).display = has_update
        except NoMatches:
            logger.debug('关于窗「查看更新」按钮尚未挂载')

        ignored = self._settings.ignored_version
        try:
            self.query_one('#about-ignored-row').display = bool(ignored)
        except NoMatches:
            logger.debug('关于窗忽略提示行尚未挂载')
        if ignored:
            self._set_static(
                '#about-ignored',
                t('已忽略 v{version} 的更新提醒，更高版本仍会提醒。',
                  'Reminders for v{version} are ignored; newer versions will still notify.',
                  version=ignored),
            )

    def _set_static(self, selector: str, text: str) -> None:
        """
        更新 Static 文案（控件不存在时静默忽略）

        Args:
            selector: CSS 选择器
            text: 新文案
        """
        try:
            self.query_one(selector, Static).update(text)
        except NoMatches:
            logger.debug('关于窗控件不存在: %s', selector)

    # ---------------- 手动检查更新 ----------------

    def _start_check(self) -> None:
        """开始手动检查更新（UI 线程只置状态并派发后台任务）"""
        if self._checking:
            return
        self._checking = True
        try:
            button = self.query_one('#about-check', Button)
            button.disabled = True
            button.label = t('检查中…', 'Checking…')
        except NoMatches:
            logger.debug('关于窗检查按钮尚未挂载')
        self._set_static('#about-update', t('正在检查更新…', 'Checking for updates…'))
        self._check_job()

    @work(thread=True, exit_on_error=False)
    def _check_job(self) -> None:
        """后台：查询 GitHub 最新 Release（网络错误由 core 转成结果对象）"""
        try:
            result = updater.check_for_update(current_version=APP_VERSION)
        except Exception:  # noqa: BLE001 - 后台检查失败不能拖垮 TUI
            logger.error('检查更新异常', exc_info=True)
            result = updater.UpdateCheckResult(
                False, APP_VERSION,
                error=t('检查更新时发生异常，请查看日志',
                        'Update check failed unexpectedly; see the log'),
            )
        self._deliver(self._on_checked, result)

    def _deliver(self, callback, *args) -> None:
        """
        把后台线程结果安全投递到 UI 线程

        Args:
            callback: 在 UI 线程执行的回调
            *args: 回调参数
        """
        try:
            self.app.call_from_thread(callback, *args)
        except (RuntimeError, AttributeError, asyncio.CancelledError):
            logger.debug('更新检查结果投递失败（应用可能已退出）')
        except Exception:  # noqa: BLE001 - 工作线程不能因 UI 回调异常崩溃
            logger.error('更新检查结果投递异常', exc_info=True)

    def _on_checked(self, result: object) -> None:
        """手动检查完成（UI 线程）"""
        self._checking = False
        if not self.is_mounted:
            return
        try:
            button = self.query_one('#about-check', Button)
            button.disabled = False
            button.label = t('检查更新', 'Check for updates')
        except NoMatches:
            logger.debug('关于窗检查按钮已卸载')
        if not isinstance(result, updater.UpdateCheckResult):
            return
        self._result = result
        if result.ok:
            self._settings.mark_checked()
        self._refresh_update_status()

    def _on_view_update(self) -> None:
        """打开更新提醒窗（仅在有未忽略的新版本时可用）"""
        result = self._result
        if not isinstance(result, updater.UpdateCheckResult) or not result.update_available:
            return
        self.app.push_screen(
            UpdateModal(result, self._settings, self._build_info),
            self._on_update_closed,
        )

    def _on_update_closed(self, _result: object = None) -> None:
        """更新提醒窗关闭后刷新状态（可能刚写了 / 清了忽略版本）"""
        self._refresh_update_status()

    def _restore_ignored(self) -> None:
        """恢复被忽略版本的提醒"""
        previous = self._settings.ignored_version
        self._settings.clear_ignored_version()
        self._refresh_update_status()
        if previous:
            self.notify(
                t('已恢复 v{version} 的更新提醒', 'Reminders restored for v{version}',
                  version=previous),
                title=t('更新', 'Updates'),
            )

    def _open_url(self, url: str) -> None:
        """
        用系统浏览器打开链接（失败时提示可复制的地址）

        Args:
            url: 目标地址
        """
        if not url:
            return
        if updater.open_url(url):
            self.notify(t('已用系统浏览器打开链接', 'Opened the link in your browser'))
        else:
            self.notify(
                t('无法打开浏览器，请手动访问：{url}',
                  'Cannot open a browser; visit: {url}', url=url),
                severity='warning',
                title=t('打开链接失败', 'Cannot open link'),
            )

    # ---------------- 动作 / 按钮 ----------------

    def action_close(self) -> None:
        """Esc 关闭"""
        self.dismiss(None)

    def action_check(self) -> None:
        """检查更新"""
        self._start_check()

    def action_restore_ignored(self) -> None:
        """恢复提醒"""
        self._restore_ignored()

    def action_open_repo(self) -> None:
        """打开项目仓库"""
        self._open_url(APP_REPO_URL)

    def action_open_releases(self) -> None:
        """打开下载页"""
        self._open_url(APP_RELEASES_URL)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """按钮 → 对应动作"""
        mapping = {
            'about-close': self.action_close,
            'about-check': self.action_check,
            'about-restore': self.action_restore_ignored,
            'about-repo': self.action_open_repo,
            'about-releases': self.action_open_releases,
            'about-view': self._on_view_update,
        }
        action = mapping.get(event.button.id or '')
        if action is not None:
            action()


class UpdateModal(ModalScreen[None]):
    """发现新版本：版本对比 / Release 说明 / 更新包下载进度与三个动作

    动作语义
    --------
    * **立即更新**：安装版 / 便携版下载更新包后交给 ``core.updater.apply_update``，
      随后退出 App 由更新脚本完成替换并重启；浏览器模式 / 源码运行 / 无匹配
      更新包 / **Linux、macOS**（更新器是 PowerShell 脚本）时改为打开 Release
      页面手动下载。
    * **下次再说**：本次会话不再提醒（不写盘）；Esc 等同此动作。
    * **不再提醒**：永久忽略该版本（``UpdateSettings.ignore_version``）。
    """

    CSS = """
    UpdateModal { align: center middle; }
    #update-box { width: 96; height: 80%; padding: 1 2;
                  border: round $primary; background: $surface; }
    #update-box .title { text-style: bold; }
    #update-subtitle { color: $text-muted; }
    #update-notes-scroll { height: 1fr; margin: 1 0; border: round $panel; padding: 0 1; }
    #update-notes { height: auto; }
    #update-package { color: $text-muted; margin-top: 1; }
    #update-checksum-scroll { height: auto; max-height: 6; margin-top: 1; }
    #update-checksum { color: $text-muted; }
    #update-progress { margin-top: 1; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'later', t('下次再说', 'Later'))]

    def __init__(self, result: updater.UpdateCheckResult,
                 settings: Optional[updater.UpdateSettings] = None,
                 build_info: Optional[updater.BuildInfo] = None):
        """
        初始化更新提醒窗

        Args:
            result: 检查结果（应带 ``update_available=True``）
            settings: 更新设置（默认从 history/update.json 读取）
            build_info: 构建形态（默认探测 TUI 构建）
        """
        super().__init__()
        self._result = result
        self._settings = settings if settings is not None else updater.UpdateSettings.load()
        self._build_info = build_info if build_info is not None else updater.detect_build_info('tui')
        self._asset = updater.update_asset_for(result, self._build_info)
        # 该 Release 的全部附件：下载时用它解析 SHA256SUMS 校验文件
        _latest = getattr(result, 'latest', None)
        self._assets = tuple(getattr(_latest, 'assets', ()) or ())
        self._version = result.latest_version
        self._package_path: Optional[Path] = None
        self._downloading = False
        self._checking_existing = False
        self._cancel_event: Optional[threading.Event] = None
        self._apply_after_download = False
        self._applying = False
        self._decided = False

    def compose(self) -> ComposeResult:
        """版本对比 / 发布说明 / 更新包状态 + 进度 + 动作按钮"""
        latest = self._result.latest
        version = self._version
        published = latest.published_at[:10] if latest is not None and latest.published_at else ''
        subtitle = t('当前版本 v{version}', 'Current version v{version}',
                     version=self._result.current_version)
        if published:
            subtitle = f'{subtitle} · ' + t('发布于 {date}', 'published {date}', date=published)
        notes = (latest.notes if latest is not None else '').strip()
        if not notes:
            notes = t('该版本没有提供更新说明。', 'This release has no notes.')
        checksum_text = self._manual_checksum_text()
        with Vertical(id='update-box'):
            yield Static(
                t('发现新版本 v{version}', 'New version v{version} available', version=version),
                classes='title',
                markup=False,
            )
            yield Static(subtitle, id='update-subtitle', markup=False)
            with VerticalScroll(id='update-notes-scroll'):
                # Release notes 是远程文本（常含 [FIX] / [#123]）：禁止 markup
                yield Static(notes, id='update-notes', markup=False)
            yield Static(self._package_hint(), id='update-package', markup=False)
            if checksum_text:
                # 手动下载路径（非 Windows / 浏览器 / 源码 / 无匹配包）的 SHA256 锚点：
                # 远程数据（文件名 / 摘要 / URL）只做纯文本展示，保持 markup=False
                with VerticalScroll(id='update-checksum-scroll'):
                    yield Static(checksum_text, id='update-checksum', markup=False)
            yield ProgressBar(total=100, show_eta=False, id='update-progress')
            with Horizontal(classes='button-row'):
                yield Button(t('立即更新', 'Update now'), variant='primary', id='update-apply')
                yield Button(t('下次再说', 'Later'), id='update-later')
                yield Button(t('不再提醒', 'Never remind'), id='update-never')
                yield Button(t('打开下载页', 'Open download page'), id='update-page')

    def on_mount(self) -> None:
        """挂载后隐藏进度条、按设置决定是否自动下载更新包"""
        try:
            self.query_one('#update-progress', ProgressBar).display = False
        except NoMatches:
            logger.debug('更新窗进度条尚未挂载')
        self._refresh_actions()
        self._maybe_auto_download()

    # ---------------- 更新包状态 ----------------

    def _package_hint(self) -> str:
        """更新包说明（源码运行 / 匹配包名与大小 / 无匹配包）"""
        if self._build_info.is_source:
            return t('更新包：源码运行', 'Package: source run')
        if self._asset is None:
            return t('更新包：无匹配项', 'Package: no matching asset')
        size = updater.format_bytes(self._asset.size) if self._asset.size else t('未知大小', 'unknown size')
        return t('更新包：{name}（{size}）', 'Package: {name} ({size})',
                 name=self._asset.name, size=size)

    def _set_status(self, text: str) -> None:
        """
        更新包状态行

        Args:
            text: 状态文案
        """
        try:
            self.query_one('#update-package', Static).update(text)
        except NoMatches:
            logger.debug('更新窗状态行尚未挂载')

    def _refresh_actions(self) -> None:
        """按浏览器模式 / 下载状态刷新「立即更新」按钮文案与可用性"""
        browser_mode = self._browser_mode()
        try:
            button = self.query_one('#update-apply', Button)
        except NoMatches:
            logger.debug('更新窗更新按钮尚未挂载')
            return
        try:
            later = self.query_one('#update-later', Button)
            later.label = (
                t('取消下载', 'Cancel download') if self._downloading
                else t('下次再说', 'Later')
            )
        except NoMatches:
            logger.debug('更新窗「下次再说」按钮尚未挂载')
        if browser_mode:
            button.label = t('打开下载页', 'Open download page')
            button.disabled = False
        elif self._package_path is not None:
            button.label = t('立即更新', 'Update now')
            button.disabled = False
        elif self._downloading:
            button.label = t('下载中…', 'Downloading…')
            button.disabled = True
        else:
            button.label = t('下载并更新', 'Download and update')
            button.disabled = False

    def _browser_mode(self) -> bool:
        """是否只能通过浏览器手动更新（浏览器模式 / 源码运行 / 无匹配包 / 非 Windows）"""
        return bool(
            self._settings.browser_on_update
            or self._build_info.is_source
            or self._asset is None
            or not _auto_update_supported()
        )

    def _manual_checksum_text(self) -> str:
        """手动下载路径展示的成对 SHA256 核对提示；自动更新路径返回空串（不展示）"""
        if not self._browser_mode():
            return ''
        return _manual_download_checksum_text(self._result)

    def _task_in_progress(self) -> bool:
        """App 是否正在转换 / 安装 FFmpeg

        这些任务的线程不是 daemon：直接 ``exit`` 时解释器会 join 它们，主进程
        迟迟不退出，更新器只能一直显示「等待主程序退出…」。

        Returns:
            bool: True 表示有任务在进行，应拒绝立即更新
        """
        app = self.app
        return bool(
            getattr(app, '_busy', False)
            or getattr(app, '_installing_ffmpeg', False)
        )

    def _maybe_auto_download(self) -> None:
        """默认设置下打开即后台下载；已有下载包直接复用"""
        if self._applying or self._decided:
            return
        if not _auto_update_supported():
            self._set_status(t(
                '当前平台不支持应用内自动更新：请打开下载页手动下载最新版本。',
                'In-app updates are not supported on this platform: '
                'download the latest version from the release page.',
            ))
            return
        if self._build_info.is_source:
            self._set_status(t(
                '源码运行：请打开下载页手动更新，或使用 Git 拉取最新代码。',
                'Source run: open the download page to update manually, '
                'or pull the latest code with Git.',
            ))
            return
        if self._settings.browser_on_update:
            self._set_status(t(
                '已设置为用浏览器打开下载页，不会自动下载更新包。',
                'Set to open the download page in a browser; the package will not download.',
            ))
            return
        if self._asset is None:
            self._set_status(t(
                '该版本未提供与当前程序匹配的更新包，请打开下载页手动下载。',
                'No package matches this build; download it manually from the release page.',
            ))
            return
        # 复用已下载包要重算整文件 SHA256（包常上百 MB）：放到后台线程，
        # 不能在 UI 线程的 on_mount 里直接调 existing_download()。
        self._checking_existing = True
        self._set_status(t('正在校验已下载的更新包…',
                           'Verifying the cached update package…'))
        self._check_existing_job()

    @work(thread=True, exit_on_error=False)
    def _check_existing_job(self) -> None:
        """后台：校验已缓存更新包（整文件哈希）并回报结果"""
        existing: Optional[Path] = None
        try:
            existing = self._settings.existing_download(self._version)
        except Exception:  # noqa: BLE001 - 校验失败按「无缓存」处理，后台不能崩
            logger.warning('校验已下载更新包异常', exc_info=True)
            existing = None
        self._deliver(self._on_existing_checked, existing)

    def _on_existing_checked(self, existing: Optional[Path]) -> None:
        """缓存校验结果（UI 线程）：有缓存直接复用，否则按设置自动下载"""
        self._checking_existing = False
        if self._applying or self._decided or not self.is_mounted:
            return
        # 校验期间用户已手动指定 / 已开始下载 / 已设好包：不要覆盖当前状态
        if self._downloading or self._package_path is not None:
            return
        if existing is not None:
            self._use_package(existing, already_saved=True)
            if self._apply_after_download:
                self._apply_after_download = False
                self._apply_now()
            return
        if self._apply_after_download or self._settings.auto_download:
            self._start_download()
            return
        self._set_status(t('点击「下载并更新」获取更新包。',
                           'Click "Download and update" to fetch the package.'))

    def _use_package(self, path: Path, already_saved: bool) -> None:
        """
        采用已就绪的更新包（复用已下载文件 / 下载完成）

        Args:
            path: 更新包本地路径
            already_saved: True 表示该包已在设置里记录过，无需再次落盘
        """
        self._package_path = Path(path)
        try:
            size = self._package_path.stat().st_size
        except OSError:
            size = 0
        if not already_saved:
            self._settings.remember_download(self._version, self._package_path)
        if size:
            self._set_status(t(
                '更新包已就绪：{name}（{size}）',
                'Update package ready: {name} ({size})',
                name=self._package_path.name, size=updater.format_bytes(size),
            ))
        else:
            self._set_status(t(
                '更新包已就绪：{name}', 'Update package ready: {name}',
                name=self._package_path.name,
            ))
        self._refresh_actions()

    # ---------------- 下载 ----------------

    def _start_download(self) -> None:
        """启动后台下载（UI 线程只置状态并派发任务）"""
        if self._asset is None or self._downloading:
            return
        self._downloading = True
        # 每次下载用独立的取消事件：取消 / 关闭弹窗 / 强制退出都会置位它，
        # core.updater.download_update 在分块循环里检查并抛 UpdateCancelled。
        self._cancel_event = threading.Event()
        self._set_status(t('正在下载更新包…', 'Downloading the update package…'))
        try:
            progress = self.query_one('#update-progress', ProgressBar)
            progress.update(total=100, progress=0)
            progress.display = True
        except NoMatches:
            logger.debug('更新窗进度条尚未挂载')
        self._refresh_actions()
        self._download_job()

    @work(thread=True, exit_on_error=False)
    def _download_job(self) -> None:
        """后台：下载更新包（进度经 call_from_thread 回填）"""
        asset = self._asset
        if asset is None:
            return
        try:
            try:
                path = updater.download_update(
                    asset,
                    assets=getattr(self, '_assets', ()),
                    progress=lambda done, total: self._deliver(
                        self._on_download_progress, done, total),
                    cancel=self._cancel_event,
                )
            except updater.UpdateCancelled:
                self._deliver(self._on_download_failed,
                              t('已取消下载更新包。', 'Update download cancelled.'))
            except updater.UpdateError as exc:
                self._deliver(self._on_download_failed, str(exc))
            except Exception:  # noqa: BLE001 - 后台下载失败必须回报
                logger.error('更新包下载异常', exc_info=True)
                self._deliver(self._on_download_failed,
                              t('下载更新包失败', 'Failed to download the update package'))
            else:
                # 整文件 SHA256 必须留在后台线程计算（包常上百 MB），不能在 UI 线程
                sha256 = ''
                try:
                    sha256 = updater.file_sha256(Path(path))
                except OSError:
                    logger.warning('计算更新包 SHA256 失败', exc_info=True)
                self._deliver(self._on_downloaded, path, sha256)
        finally:
            # 弹窗关闭后 self.app 已不可用，_deliver 会投递失败；兜底复位下载标志，
            # 避免后台线程状态永远停在「下载中」（正常路径 UI 回调里也会复位）
            self._downloading = False

    def _deliver(self, callback, *args) -> None:
        """
        把后台线程结果安全投递到 UI 线程

        Args:
            callback: 在 UI 线程执行的回调
            *args: 回调参数
        """
        try:
            self.app.call_from_thread(callback, *args)
        except (RuntimeError, AttributeError, asyncio.CancelledError):
            logger.debug('更新下载结果投递失败（应用可能已退出）')
        except Exception:  # noqa: BLE001 - 工作线程不能因 UI 回调异常崩溃
            logger.error('更新下载结果投递异常', exc_info=True)

    def _on_download_progress(self, done: int, total: int) -> None:
        """下载进度（UI 线程）"""
        if not self.is_mounted:
            return
        try:
            progress = self.query_one('#update-progress', ProgressBar)
        except NoMatches:
            return
        if total > 0:
            percent = max(0, min(100, int(int(done) * 100 / int(total))))
            progress.update(total=100, progress=percent)
            self._set_status(t(
                '正在下载更新包… {percent}%（{done} / {total}）',
                'Downloading the update package… {percent}% ({done} / {total})',
                percent=percent,
                done=updater.format_bytes(done),
                total=updater.format_bytes(total),
            ))
            return
        progress.update(total=100, progress=0)
        self._set_status(t(
            '正在下载更新包… {done}',
            'Downloading the update package… {done}',
            done=updater.format_bytes(done),
        ))

    def _on_downloaded(self, path: Path, sha256: str = '') -> None:
        """下载完成（UI 线程）：记录路径并启用「立即更新」"""
        self._downloading = False
        try:
            self._settings.remember_download(self._version, path, sha256)
        except OSError:
            logger.warning('记录更新包路径失败', exc_info=True)
        if not self.is_mounted or self._decided:
            return
        try:
            self.query_one('#update-progress', ProgressBar).display = False
        except NoMatches:
            pass
        self._use_package(Path(path), already_saved=True)
        if self._apply_after_download:
            self._apply_after_download = False
            self._apply_now()

    def _on_download_failed(self, message: str) -> None:
        """下载失败 / 取消（UI 线程）"""
        self._downloading = False
        self._apply_after_download = False
        if not self.is_mounted:
            return
        try:
            self.query_one('#update-progress', ProgressBar).display = False
        except NoMatches:
            pass
        self._set_status(str(message))
        self._refresh_actions()

    def _request_download_cancel(self) -> None:
        """置位当前下载的取消事件（没有下载时是空操作）"""
        event = self._cancel_event
        if event is not None:
            event.set()

    def _cancel_download(self) -> None:
        """取消正在进行的下载但保留弹窗（用户可重试或关闭）"""
        if not self._downloading or self._decided:
            return
        self._apply_after_download = False
        self._request_download_cancel()
        self._set_status(t('正在取消下载更新包…', 'Cancelling the update download…'))

    def on_unmount(self) -> None:
        """弹窗关闭（含 App 退出）时停止后台下载，避免继续写 tmp/updates"""
        self._apply_after_download = False
        self._request_download_cancel()

    # ---------------- 动作 ----------------

    def _open_page(self) -> bool:
        """
        用系统浏览器打开 Release 页面

        Returns:
            bool: True 表示已成功交给浏览器
        """
        url = self._result.page_url
        if updater.open_url(url):
            self._set_status(t('已用系统浏览器打开下载页。',
                               'Opened the download page in your browser.'))
            return True
        self._set_status(t(
            '无法打开浏览器，请手动访问：{url}',
            'Cannot open a browser; visit: {url}', url=url,
        ))
        return False

    def _on_apply(self) -> None:
        """「立即更新」：浏览器模式打开下载页，否则确保包已下载后启动更新器"""
        if self._applying or self._decided:
            return
        if self._browser_mode():
            if self._open_page():
                self.notify(
                    t('已打开下载页，请手动下载并安装更新',
                      'Download page opened; please download and update manually'),
                    title=t('更新', 'Updates'),
                )
            return
        if self._package_path is not None:
            self._apply_now()
            return
        self._apply_after_download = True
        if self._checking_existing:
            # 缓存校验还在后台跑：等结果回来后再决定复用还是下载
            return
        self._start_download()

    def _apply_now(self) -> None:
        """启动更新器并退出 App（脚本会等待本进程退出后替换并重启）

        非 Windows 平台没有可用的更新器（脚本依赖 PowerShell）：这里不调用
        ``updater.apply_update``（它也会抛 ``UpdateError``），改为打开 Release
        页面并提示手动下载。
        """
        if self._applying or self._package_path is None:
            return
        if not _auto_update_supported():
            self._set_status(t(
                '当前平台不支持应用内自动更新，请打开下载页手动下载最新版本。',
                'In-app updates are not supported on this platform; '
                'download the latest version from the release page.',
            ))
            if self._open_page():
                self.notify(
                    t('已打开下载页，请手动下载并安装更新',
                      'Download page opened; please download and update manually'),
                    title=t('更新', 'Updates'),
                )
            else:
                self.notify(
                    t('当前平台不支持应用内自动更新，请手动下载最新版本',
                      'In-app updates are not supported on this platform; '
                      'download the latest version manually'),
                    severity='warning',
                    title=t('更新', 'Updates'),
                )
            return
        if self._task_in_progress():
            # 转换 / 安装 FFmpeg 期间退出会让更新器长时间停在「等待主程序
            # 退出」，甚至等转换线程收尾；这里直接拦截，提示用户先结束任务。
            self._set_status(t(
                '任务进行中，结束后才能更新（更新器需要主程序先退出）。',
                'A task is running; finish or cancel it before updating '
                '(the updater waits for the app to exit).',
            ))
            self.notify(
                t('转换或安装任务进行中，请结束后再更新',
                  'A conversion or install task is running; update after it finishes'),
                severity='warning',
                title=t('更新', 'Updates'),
            )
            return
        self._applying = True
        self._decided = True
        for button_id in ('#update-apply', '#update-later', '#update-never', '#update-page'):
            try:
                self.query_one(button_id, Button).disabled = True
            except NoMatches:
                continue
        if self._build_info.installed:
            self._set_status(t(
                '正在启动安装程序，请按安装向导完成更新；程序将在安装后重启…',
                'Starting the installer; follow the wizard to finish, then the app restarts…',
            ))
        else:
            self._set_status(t(
                '正在启动更新器，更新窗口会显示解压与覆盖进度；完成后程序自动重启…',
                'Starting the updater; its window shows extraction progress, then the app restarts…',
            ))
        try:
            # 不在 UI 线程重复整包哈希（80-110 MB）：expected 仍强制非空且格式合法，
            # 更新器脚本在解压 / 启动安装包前用 Get-FileHash 复核。
            updater.apply_update(
                self._package_path, self._build_info, os.getpid(),
                expected_sha256=getattr(self._settings, 'downloaded_sha256', ''),
                verify_hash=False)
        except updater.UpdateError as exc:
            self._applying = False
            self._decided = False
            self._set_status(str(exc))
            self._refresh_actions()
            self.notify(
                t('更新失败：{error}', 'Update failed: {error}', error=exc),
                severity='error',
                title=t('更新失败', 'Update failed'),
            )
            return
        logger.info('已启动更新程序，退出 TUI 以完成更新')
        self.app.exit()

    def _mark_session_skipped(self) -> None:
        """会话级去重：同一版本本次会话不再自动提醒"""
        marker = getattr(self.app, '_mark_update_skipped', None)
        if callable(marker):
            marker(self._version)

    def _on_later_pressed(self) -> None:
        """「下次再说」按钮：下载中改为取消下载（保留弹窗），否则关闭弹窗"""
        if self._downloading and not self._decided:
            self._cancel_download()
            return
        self.action_later()

    def action_later(self) -> None:
        """「下次再说」/ Esc：本次会话不再提醒，不退出 App；同时停止下载"""
        if self._decided:
            return
        self._decided = True
        self._mark_session_skipped()
        self._apply_after_download = False
        self._request_download_cancel()
        self.dismiss(None)

    def action_never(self) -> None:
        """「不再提醒」：永久忽略该版本；同时停止下载"""
        if self._decided:
            return
        self._decided = True
        self._settings.ignore_version(self._version)
        self._mark_session_skipped()
        self._apply_after_download = False
        self._request_download_cancel()
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """按钮 → 对应动作"""
        mapping = {
            'update-apply': self._on_apply,
            'update-later': self._on_later_pressed,
            'update-never': self.action_never,
            'update-page': self._open_page,
        }
        action = mapping.get(event.button.id or '')
        if action is not None:
            action()
