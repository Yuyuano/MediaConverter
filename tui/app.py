#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MediaConverter TUI 主程序（Textual 全屏界面）—— 只做 UI

布局：``Header`` + 左栏配置（媒体类型 / 文件 / 输出格式 / 参数 / 输出目录）
+ 右栏（状态 + 进度 + 日志·结果 ``TabbedContent``）+ ``Footer``。

线程模型：所有耗时动作（初始化、探测、转换、批量、黑边检测、取消清理）
都经 ``@work(thread=True)`` 在后台线程执行，业务实现在 :mod:`tui.worker`；
工作线程的进度回调统一走 :meth:`MediaConverterTUI._post` →
``call_from_thread`` 投递到 UI 线程，绝不直接改控件。

快捷键：c 转换、x 取消、b 批量、p 预览命令、i 读取信息、d 检测黑边、
f 过滤、r 刷新历史、q 退出。

跨平台：平台差异（FFmpeg 安装命令、自动更新、命令回显引用、可执行文件名）
一律经 :mod:`core.platform_compat`；缺字终端可设 ``MEDIACONVERTER_ASCII=1``
把日志前缀 ``✖/⚠`` 换成 ASCII 的 ``x/!``。
"""

import logging
import os
import threading
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from textual import work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ProgressBar,
    RichLog,
    Select,
    Static,
    Switch,
    TabPane,
    TabbedContent,
    TextArea,
)

from core import platform_compat as pc
from core import updater
from core.constants import (
    APP_AUTHOR,
    APP_LICENSE,
    APP_RELEASES_URL,
    APP_REPO_URL,
    APP_VERSION,
)
from core.converter import MediaConverter

from .i18n import t
from .log_bridge import (
    attach_tui_log_handler,
    detach_tui_log_handler,
    ensure_tui_log_handler,
    mute_console_logging,
    restore_console_logging,
)
from .worker import (
    AUDIO_BITRATE_CHOICES,
    AUDIO_CODEC_CHOICES,
    CODEC_CHOICES,
    FORMATS,
    MEDIA_TYPES,
    PRESET_CHOICES,
    RESOLUTION_CHOICES,
    ROTATE_CHOICES,
    ConvertRequest,
    Events,
    auto_install_supported,
    batch_requests_from_text,
    bootstrap,
    command_preview,
    detect_crop,
    ffmpeg_source_label,
    gpu_advice_pairs,
    gpu_display_label,
    gpu_status_message,
    history_rows,
    install_ffmpeg,
    install_modal_command,
    is_core_gpu_log,
    is_core_gpu_noise,
    is_output_dir_valid,
    localize_core_gpu_log,
    manual_install_hint,
    mark_install_prompted,
    media_type_of,
    output_path,
    phase_label,
    probe_file,
    run_batch,
    run_conversion,
    should_prompt_install,
    summary_lines,
    unique_path,
)

logger = logging.getLogger('MediaConverter')

# 结果表列数（时间 / 文件 / 格式 / 输出或状态）
_RESULT_COLUMNS = 4

# 缺字终端（未配置 UTF-8 字体的控制台、LANG=C 的 SSH 会话等）会把 ✖ / ⚠
# 画成豆腐块；设置该环境变量后日志前缀切换为 ASCII 的 x / !。
ASCII_SYMBOLS_ENV = 'MEDIACONVERTER_ASCII'

# 视为「开启」的布尔文本
_TRUE_VALUES = ('1', 'true', 'yes', 'on')


def _use_ascii_symbols() -> bool:
    """
    是否使用 ASCII 符号代替 ✖ / ⚠（缺字终端兜底）

    Returns:
        bool: True 表示 ``MEDIACONVERTER_ASCII`` 已开启
    """
    return os.environ.get(ASCII_SYMBOLS_ENV, '').strip().lower() in _TRUE_VALUES


def _level_prefix(level: str) -> str:
    """
    日志级别前缀（默认 ✖ / ⚠；ASCII 模式下为 x / !）

    Args:
        level: info / warning / error

    Returns:
        str: 前缀文本（info 为空串）
    """
    if _use_ascii_symbols():
        return {'error': 'x ', 'warning': '! ', 'info': ''}.get(str(level), '')
    return {'error': '✖ ', 'warning': '⚠ ', 'info': ''}.get(str(level), '')


def _auto_update_supported() -> bool:
    """
    当前平台是否支持应用内自动更新

    更新器是 PowerShell 脚本，仅 Windows 可用；Linux / macOS 只提示用户
    打开 Release 页面手动下载。这里同时校验 ``platform_compat`` 的 Windows
    标志，便于测试通过 patch ``core.platform_compat.IS_WINDOWS`` 模拟非 Windows。

    Returns:
        bool: True 表示可下载更新包并交给应用内更新器
    """
    return bool(updater.auto_update_supported() and pc.IS_WINDOWS)


def _select_options(choices: Sequence[Tuple[str, str, str]]) -> List[Tuple[str, str]]:
    """
    把 (取值, 中文, English) 三元组转成 Select 使用的 (显示文案, 取值)

    Args:
        choices: 取值与中英文案三元组

    Returns:
        List[Tuple[str, str]]: Textual Select 选项列表
    """
    return [(t(zh, en), value) for value, zh, en in choices]


def _audio_bitrate_options() -> List[Tuple[str, str]]:
    """
    音频码率选项：首项「自动」对应空串

    Returns:
        List[Tuple[str, str]]: Textual Select 选项列表
    """
    labels = {
        '': t('自动', 'Auto'),
        '64k': '64k',
        '96k': '96k',
        '128k': '128k',
        '192k': '192k',
        '256k': '256k',
        '320k': '320k',
    }
    return [(labels[value], value) for value in AUDIO_BITRATE_CHOICES]


def _build_kind_text(build_info: updater.BuildInfo) -> str:
    """
    当前构建类型文案（源码运行 / 便携版 Full|Slim / 安装版 Full|Slim）

    Args:
        build_info: :func:`core.updater.detect_build_info` 的结果

    Returns:
        str: 当前语言下的构建类型描述
    """
    if build_info.is_source:
        return t('源码运行', 'Source run')
    # 安装版判定依赖 Inno Setup 的 unins*.exe（Windows 专有）；其它平台一律按便携版展示
    installed = bool(build_info.installed and pc.is_windows())
    kind = t('安装版', 'Installed') if installed else t('便携版', 'Portable')
    if build_info.variant == 'full':
        return t('{kind} · Full（内置 FFmpeg）', '{kind} · Full (bundled FFmpeg)', kind=kind)
    return t('{kind} · Slim（使用本机 FFmpeg）', '{kind} · Slim (system FFmpeg)', kind=kind)


# ==================== 弹窗 ====================


class OverwriteModal(ModalScreen[str]):
    """输出文件已存在：覆盖 / 自动改名 / 取消"""

    CSS = """
    OverwriteModal { align: center middle; }
    #overwrite-box { width: 68; height: auto; padding: 1 2;
                     border: round $warning; background: $surface; }
    #overwrite-box .title { text-style: bold; }
    #overwrite-path { color: $text-muted; margin: 1 0; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'cancel', t('取消', 'Cancel'))]

    def __init__(self, target: str):
        super().__init__()
        self._target = target

    def compose(self) -> ComposeResult:
        with Vertical(id='overwrite-box'):
            yield Static(t('输出文件已存在', 'Output file already exists'), classes='title')
            yield Static(self._target, id='overwrite-path')
            with Horizontal(classes='button-row'):
                yield Button(t('覆盖', 'Overwrite'), variant='warning', id='overwrite')
                yield Button(t('自动改名', 'Auto rename'), variant='primary', id='rename')
                yield Button(t('取消', 'Cancel'), id='cancel')

    def action_cancel(self) -> None:
        """Esc 视为取消"""
        self.dismiss('cancel')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """按钮 → 返回选择"""
        self.dismiss(event.button.id or 'cancel')


class BatchModal(ModalScreen[Optional[str]]):
    """批量转换：多行粘贴文件路径（每行一个）"""

    CSS = """
    BatchModal { align: center middle; }
    #batch-box { width: 90%; height: 80%; padding: 1 2;
                 border: round $primary; background: $surface; }
    #batch-box .title { text-style: bold; }
    #batch-hint { color: $text-muted; margin-bottom: 1; }
    #batch-input { height: 1fr; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'cancel', t('取消', 'Cancel'))]

    def compose(self) -> ComposeResult:
        with Vertical(id='batch-box'):
            yield Static(t('批量转换', 'Batch conversion'), classes='title')
            yield Static(
                t('每行一个文件路径；使用左栏当前的格式与参数。',
                  'One file path per line; current format and options are used.'),
                id='batch-hint',
            )
            yield TextArea(
                id='batch-input',
                placeholder=t('粘贴文件路径，每行一个', 'Paste file paths, one per line'),
            )
            with Horizontal(classes='button-row'):
                yield Button(t('开始转换', 'Start'), variant='primary', id='go')
                yield Button(t('取消', 'Cancel'), id='cancel')

    def action_cancel(self) -> None:
        """Esc 视为取消"""
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """开始 → 返回文本；取消 → None"""
        if event.button.id == 'go':
            self.dismiss(self.query_one('#batch-input', TextArea).text)
        else:
            self.dismiss(None)


class CommandModal(ModalScreen[None]):
    """FFmpeg 命令预览（只读）"""

    CSS = """
    CommandModal { align: center middle; }
    #cmd-box { width: 90%; height: 80%; padding: 1 2;
               border: round $accent; background: $surface; }
    #cmd-box .title { text-style: bold; }
    #cmd-scroll { height: 1fr; margin: 1 0; border: round $panel; padding: 0 1; }
    .button-row { height: auto; align-horizontal: center; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'close', t('关闭', 'Close'))]

    def __init__(self, command_text: str):
        super().__init__()
        self._command_text = command_text

    def compose(self) -> ComposeResult:
        with Vertical(id='cmd-box'):
            yield Static(t('FFmpeg 命令预览', 'FFmpeg command preview'), classes='title')
            with VerticalScroll(id='cmd-scroll'):
                yield Static(self._command_text, id='cmd-text')
            with Horizontal(classes='button-row'):
                yield Button(t('关闭', 'Close'), id='close')

    def action_close(self) -> None:
        """Esc 关闭"""
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """任意按钮关闭"""
        self.dismiss(None)


class InstallFFmpegModal(ModalScreen[str]):
    """未检测到 FFmpeg：询问是否自动安装（只询问一次）

    - **Windows**：提供「自动安装 (winget)」按钮（行为与旧版一致）；
    - **Linux / macOS**：不提供应用内自动安装（包管理器需要用户自己的终端与
      sudo 交互），只展示可复制的 ``brew`` / ``sudo apt-get`` / ``dnf`` /
      ``pacman`` 命令，并说明可用 ``FFMPEG_PATH`` 指定已有 FFmpeg。

    返回 ``'install'`` 或 ``'skip'``；Esc 等同跳过。
    """

    CSS = """
    InstallFFmpegModal { align: center middle; }
    #install-box { width: 78; height: auto; padding: 1 2;
                   border: round $warning; background: $surface; }
    #install-box .title { text-style: bold; }
    #install-hint { color: $text-muted; margin-top: 1; }
    #install-cmd { color: $accent; margin-top: 1; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'skip', t('跳过', 'Skip'))]

    def compose(self) -> ComposeResult:
        """按平台渲染安装询问内容（Windows 可自动安装，其它平台只给命令）"""
        can_install = auto_install_supported()
        if can_install:
            body = t(
                '本机与程序内置都没有找到 FFmpeg。\n'
                '是否使用 winget 自动安装？（只询问一次）',
                'No FFmpeg was found on this PC or bundled with the app.\n'
                'Install it automatically via winget? (asked only once)',
            )
            hint = t(
                '也可以手动安装，或把 {exe} 放到程序目录：',
                'You can also install it manually, or place {exe} next to the app:',
                exe=pc.FFMPEG_EXE,
            )
        else:
            body = t(
                '本机与程序内置都没有找到 FFmpeg。\n'
                '请在终端执行下面的命令安装，然后重新启动程序。',
                'No FFmpeg was found on this PC or bundled with the app.\n'
                'Run the command below in a terminal, then restart the app.',
            )
            hint = t(
                '也可以把 {exe} 放到程序目录，或设置 FFMPEG_PATH 指向它：',
                'You can also place {exe} next to the app, or point FFMPEG_PATH at it:',
                exe=pc.FFMPEG_EXE,
            )
        command = install_modal_command()
        with Vertical(id='install-box'):
            yield Static(t('未检测到 FFmpeg', 'FFmpeg not found'), classes='title')
            yield Static(body)
            yield Static(hint, id='install-hint')
            if command:
                yield Static(command, id='install-cmd')
            with Horizontal(classes='button-row'):
                if can_install:
                    yield Button(t('自动安装 (winget)', 'Auto-install (winget)'),
                                 variant='primary', id='install')
                yield Button(t('跳过', 'Skip'), id='skip')

    def action_skip(self) -> None:
        """Esc 视为跳过"""
        self.dismiss('skip')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """返回用户选择"""
        self.dismiss('install' if event.button.id == 'install' else 'skip')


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
            )
            yield Static('\n'.join(info_lines), id='about-info')
            with Horizontal(id='about-update-row'):
                yield Static('', id='about-update')
                yield Button(t('查看更新', 'View update'), variant='primary', id='about-view')
            yield Static('', id='about-last-check')
            with Horizontal(id='about-ignored-row'):
                yield Static('', id='about-ignored')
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
            status = t('检查失败：{error}', 'Check failed: {error}', error=result.error)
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
            result = updater.UpdateCheckResult(False, APP_VERSION, error='')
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
        except (RuntimeError, AttributeError):
            logger.debug('更新检查结果投递失败（应用可能已退出）')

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
        self._version = result.latest_version
        self._package_path: Optional[Path] = None
        self._downloading = False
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
        with Vertical(id='update-box'):
            yield Static(
                t('发现新版本 v{version}', 'New version v{version} available', version=version),
                classes='title',
            )
            yield Static(subtitle, id='update-subtitle')
            with VerticalScroll(id='update-notes-scroll'):
                yield Static(notes, id='update-notes')
            yield Static(self._package_hint(), id='update-package')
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
        existing = self._settings.existing_download(self._version)
        if existing is not None:
            self._use_package(existing, already_saved=True)
            return
        if self._settings.auto_download:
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
            path = updater.download_update(
                asset,
                progress=lambda done, total: self._deliver(
                    self._on_download_progress, done, total),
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
            self._deliver(self._on_downloaded, path)

    def _deliver(self, callback, *args) -> None:
        """
        把后台线程结果安全投递到 UI 线程

        Args:
            callback: 在 UI 线程执行的回调
            *args: 回调参数
        """
        try:
            self.app.call_from_thread(callback, *args)
        except (RuntimeError, AttributeError):
            logger.debug('更新下载结果投递失败（应用可能已退出）')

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

    def _on_downloaded(self, path: Path) -> None:
        """下载完成（UI 线程）：记录路径并启用「立即更新」"""
        self._downloading = False
        try:
            self._settings.remember_download(self._version, path)
        except OSError:
            logger.warning('记录更新包路径失败', exc_info=True)
        if not self.is_mounted:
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
        if not self.is_mounted:
            return
        try:
            self.query_one('#update-progress', ProgressBar).display = False
        except NoMatches:
            pass
        self._set_status(str(message))
        self._refresh_actions()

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
        self._applying = True
        self._decided = True
        for button_id in ('#update-apply', '#update-later', '#update-never', '#update-page'):
            try:
                self.query_one(button_id, Button).disabled = True
            except NoMatches:
                continue
        self._set_status(t(
            '正在启动更新程序，程序即将退出并完成更新…',
            'Starting the updater; the app will exit to finish updating…',
        ))
        try:
            updater.apply_update(self._package_path, self._build_info, os.getpid())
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

    def action_later(self) -> None:
        """「下次再说」/ Esc：本次会话不再提醒，不退出 App"""
        if self._decided:
            return
        self._decided = True
        self._mark_session_skipped()
        self.dismiss(None)

    def action_never(self) -> None:
        """「不再提醒」：永久忽略该版本"""
        if self._decided:
            return
        self._decided = True
        self._settings.ignore_version(self._version)
        self._mark_session_skipped()
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """按钮 → 对应动作"""
        mapping = {
            'update-apply': self._on_apply,
            'update-later': self.action_later,
            'update-never': self.action_never,
            'update-page': self._open_page,
        }
        action = mapping.get(event.button.id or '')
        if action is not None:
            action()


# ==================== 主应用 ====================


class MediaConverterTUI(App):
    """MediaConverter 的 Textual 主界面"""

    TITLE = f'MediaConverter v{APP_VERSION}'
    CSS = """
    #body { height: 1fr; }
    #sidebar { width: 50; border-right: heavy $panel; padding: 0 1; }
    /* Textual 容器默认 height: 1fr；左栏内必须全部改成 auto，否则
       参数组会撑满视口、子控件溢出压盖下方控件且侧栏无法滚动 */
    #sidebar > Vertical, #sidebar > Horizontal { height: auto; }
    #video-params, #image-params, #audio-params { height: auto; }
    #sidebar .section { margin-top: 1; text-style: bold; color: $accent; }
    #sidebar .info { color: $text-muted; }
    #sidebar Input { margin-bottom: 0; }
    #sidebar Select { margin-bottom: 0; }
    #size-row { height: auto; }
    #size-row Input { width: 1fr; }
    #img-size-row { height: auto; }
    #img-size-row Input { width: 1fr; }
    .switch-row { height: auto; align-vertical: middle; }
    .switch-row Label { margin-left: 1; padding-top: 1; }
    #crop-row { height: auto; }
    #crop-row Input { width: 1fr; }
    #sidebar .param-label { margin-top: 0; margin-bottom: 0; }
    #btn-row { height: auto; margin-top: 1; }
    .button-row { height: auto; align-horizontal: center; }
    .button-row Button { margin: 0 1; }
    #main { width: 1fr; padding: 0 1; }
    #phase { text-style: bold; color: $accent; }
    #progress { margin: 1 0 0 0; }
    #eta { color: $text-muted; }
    #ffmpeg-line { color: $text-muted; height: 1; }
    #tabs { height: 1fr; }
    #log { height: 1fr; }
    #filter { margin-bottom: 1; }
    #results { height: 1fr; }
    """
    BINDINGS = [
        ('c', 'convert', t('开始转换', 'Convert')),
        ('x', 'cancel', t('取消任务', 'Cancel task')),
        ('b', 'batch', t('批量转换', 'Batch')),
        ('p', 'preview', t('预览命令', 'Preview command')),
        ('i', 'probe', t('读取文件信息', 'Read file info')),
        ('d', 'detect_crop', t('检测黑边', 'Detect crop')),
        ('f', 'focus_filter', t('过滤结果', 'Filter results')),
        ('r', 'refresh_history', t('刷新历史', 'Refresh history')),
        ('f1', 'about', t('关于', 'About')),
        ('q', 'quit', t('退出', 'Quit')),
    ]

    def __init__(self, converter: Optional[MediaConverter] = None,
                 update_settings: Optional[updater.UpdateSettings] = None):
        """
        初始化应用

        Args:
            converter: 可注入的转换器（测试用）；None 时新建一个
            update_settings: 可注入的更新设置（测试用）；None 时读取
                ``history/update.json``（与 GUI 共用同一份偏好）
        """
        super().__init__()
        # 先静音控制台日志，再创建 converter：Textual 启动空窗期产生的日志
        # 同样不能写终端（入口 tui.py 已经关过一次闸门，此处兜底）
        self._muted_console = mute_console_logging()

        self.converter = converter if converter is not None else MediaConverter()
        self.sub_title = t('媒体格式转换工具', 'Media conversion tool')

        self._media_type = 'video'
        self._file_info: Dict = {}
        self._log_handler = None
        self._busy = False
        self._cancel_requested = False
        self._mode: Optional[str] = None            # 'single' / 'batch'
        self._pending_request: Optional[ConvertRequest] = None
        self._batch_total = 0
        self._batch_done = 0
        self._rows: List[Tuple[str, str, str, str]] = []
        self._ui_thread_id = threading.get_ident()
        # 界面挂载前收到的后台事件先缓存，挂载完成后再回放（初始化日志不丢）
        self._mounted = False
        self._pending_events: List[Tuple[str, tuple]] = []
        # FFmpeg/GPU 初始化是否完成（未完成时探测会缺 ffprobe，需要提示而不是静默失败）
        self._runtime_ready = False
        # 是否正在通过 winget 安装 FFmpeg（安装期间禁止起转换任务）
        self._installing_ffmpeg = False
        # 更新设置（history/update.json，与 GUI 共用）与构建形态（决定更新包类型）
        self._update_settings = (
            update_settings if update_settings is not None
            else updater.UpdateSettings.load()
        )
        self._build_info = updater.detect_build_info('tui')
        # 同一版本在一次会话内只自动提醒一次（「下次再说」也记在这里）
        self._notified_versions: set[str] = set()
        # 自动检查每会话最多触发一次（避免安装 FFmpeg 后重新初始化时重复请求）
        self._auto_check_started = False

    # ---------------- 布局 ----------------

    def compose(self) -> ComposeResult:
        """组装界面：Header + 左栏配置 + 右栏进度/日志/结果 + Footer"""
        yield Header(show_clock=True)
        with Horizontal(id='body'):
            with VerticalScroll(id='sidebar'):
                yield Static(t('媒体类型', 'Media type'), classes='section')
                yield Select(
                    [(t(zh, en), value) for value, zh, en in (
                        ('video', '视频', 'Video'),
                        ('image', '图片', 'Image'),
                        ('audio', '音频', 'Audio'),
                    )],
                    value='video',
                    allow_blank=False,
                    id='media-type',
                )

                yield Static(t('输入文件', 'Input file'), classes='section')
                yield Input(
                    placeholder=t('输入或粘贴媒体文件路径，回车读取信息',
                                  'Type or paste a media path, Enter to read info'),
                    id='input-file',
                )
                yield Static('', id='file-info', classes='info')

                yield Static(t('输出格式', 'Output format'), classes='section')
                yield Select(
                    [(fmt.upper(), fmt) for fmt in FORMATS['video']],
                    value='mp4',
                    allow_blank=False,
                    id='format',
                )

                with Vertical(id='video-params'):
                    yield Static(t('视频参数', 'Video options'), classes='section')
                    yield Label(t('分辨率', 'Resolution'), classes='info')
                    yield Select(
                        _select_options(RESOLUTION_CHOICES),
                        value='',
                        allow_blank=False,
                        id='resolution',
                    )
                    with Horizontal(id='size-row'):
                        yield Input(placeholder=t('宽（自定义）', 'Width (custom)'), id='width')
                        yield Input(placeholder=t('高（自定义）', 'Height (custom)'), id='height')
                    yield Input(placeholder=t('帧率，如 30；留空=原帧率', 'FPS e.g. 30; empty = source'),
                                id='fps')
                    yield Input(placeholder=t('质量 CRF 0-51；留空=默认', 'Quality CRF 0-51; empty = default'),
                                id='quality')
                    yield Input(placeholder=t('码率，如 2M；留空=自动', 'Bitrate e.g. 2M; empty = auto'),
                                id='bitrate')
                    yield Label(t('视频编码器', 'Video codec'), classes='info param-label',
                                id='lbl-codec')
                    yield Select(_select_options(CODEC_CHOICES), value='', allow_blank=False,
                                 id='codec')
                    yield Label(t('编码预设', 'Preset'), classes='info param-label',
                                id='lbl-preset')
                    yield Select(_select_options(PRESET_CHOICES), value='', allow_blank=False,
                                 id='preset')
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='use-gpu')
                        yield Label(t('GPU 加速', 'GPU acceleration'))
                    yield Input(placeholder=t('开始时间，如 00:00:10', 'Start time e.g. 00:00:10'),
                                id='start-time')
                    yield Input(placeholder=t('裁剪时长，如 30 或 00:00:30', 'Duration e.g. 30'),
                                id='trim-duration')
                    yield Label(t('音频格式', 'Audio format'), classes='info param-label',
                                id='lbl-v-audio-codec')
                    yield Select(_select_options(AUDIO_CODEC_CHOICES), value='', allow_blank=False,
                                 id='v-audio-codec')
                    yield Label(t('音频码率', 'Audio bitrate'), classes='info param-label',
                                id='lbl-v-audio-bitrate')
                    yield Select(_audio_bitrate_options(), value='', allow_blank=False,
                                 id='v-audio-bitrate')
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='stream-copy')
                        yield Label(t('流复制（不重编码）', 'Stream copy (no re-encode)'))
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='remove-audio')
                        yield Label(t('移除音频', 'Remove audio'))
                    yield Label(t('旋转', 'Rotate'), classes='info param-label',
                                id='lbl-rotate')
                    yield Select(_select_options(ROTATE_CHOICES), value='', allow_blank=False,
                                 id='rotate')
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='flip-h')
                        yield Label(t('水平翻转', 'Flip horizontally'))
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='flip-v')
                        yield Label(t('垂直翻转', 'Flip vertically'))
                    yield Label(t('裁剪（宽 / 高 / x / y）', 'Crop (w / h / x / y)'), classes='info')
                    with Horizontal(id='crop-row'):
                        yield Input(placeholder='w', id='crop-w')
                        yield Input(placeholder='h', id='crop-h')
                        yield Input(placeholder='x', id='crop-x')
                        yield Input(placeholder='y', id='crop-y')
                    yield Button(t('检测黑边 (d)', 'Detect crop (d)'), id='btn-crop')

                with Vertical(id='image-params'):
                    yield Static(t('图片参数', 'Image options'), classes='section')
                    yield Input(placeholder=t('质量 1-100；留空=默认 85', 'Quality 1-100; empty = 85'),
                                id='img-quality')
                    with Horizontal(id='img-size-row'):
                        yield Input(placeholder=t('宽（可选）', 'Width (optional)'), id='img-width')
                        yield Input(placeholder=t('高（可选）', 'Height (optional)'), id='img-height')

                with Vertical(id='audio-params'):
                    yield Static(t('音频参数', 'Audio options'), classes='section')
                    yield Label(t('音频格式', 'Audio format'), classes='info param-label',
                                id='lbl-a-audio-codec')
                    yield Select(_select_options(AUDIO_CODEC_CHOICES), value='', allow_blank=False,
                                 id='a-audio-codec')
                    yield Label(t('音频码率', 'Audio bitrate'), classes='info param-label',
                                id='lbl-a-audio-bitrate')
                    yield Select(_audio_bitrate_options(), value='', allow_blank=False,
                                 id='a-audio-bitrate')

                yield Static(t('输出目录', 'Output directory'), classes='section')
                yield Input(
                    placeholder=t('留空 = 与源文件同目录', 'Empty = same folder as source'),
                    id='output-dir',
                )

                with Vertical(id='btn-row'):
                    with Horizontal(classes='button-row'):
                        yield Button(t('开始转换 (c)', 'Convert (c)'), variant='primary',
                                     id='btn-convert')
                        yield Button(t('取消 (x)', 'Cancel (x)'), id='btn-cancel', disabled=True)
                    with Horizontal(classes='button-row'):
                        yield Button(t('批量 (b)', 'Batch (b)'), id='btn-batch')
                        yield Button(t('预览 (p)', 'Preview (p)'), id='btn-preview')

            with Vertical(id='main'):
                yield Static(t('就绪 — 选择文件后按 c 开始转换', 'Ready — pick a file, then press c'),
                             id='phase')
                yield ProgressBar(total=100, show_eta=False, id='progress')
                yield Static('', id='eta')
                yield Static('', id='ffmpeg-line')
                with TabbedContent(id='tabs'):
                    with TabPane(t('📋 日志', '📋 Log'), id='pane-log'):
                        yield RichLog(wrap=True, markup=False, max_lines=2000, id='log')
                    with TabPane(t('📊 结果', '📊 Results'), id='pane-result'):
                        yield Input(
                            placeholder=t('过滤结果（f 聚焦）…', 'Filter results (press f)…'),
                            id='filter',
                        )
                        yield DataTable(cursor_type='row', id='results')
        yield Footer()

    def on_mount(self) -> None:
        """挂载后：建结果表、接日志桥接、启动后台初始化"""
        table = self.query_one('#results', DataTable)
        table.add_columns(
            t('时间', 'Time'),
            t('文件', 'File'),
            t('格式', 'Format'),
            t('输出 / 状态', 'Output / status'),
        )
        self._apply_media_type('video')
        self._set_display('#size-row', False)   # 自定义分辨率输入默认隐藏
        self._load_history_rows()
        self._log_handler = attach_tui_log_handler(
            self._on_log_record, record_filter=self._keep_log_record)
        if self._muted_console is None:
            self._muted_console = mute_console_logging()
        # 回放挂载前缓存的后台事件（初始化日志等）
        self._mounted = True
        pending, self._pending_events = self._pending_events, []
        for kind, args in pending:
            self._apply_event(kind, *args)
        self._init_runtime()

    def on_unmount(self) -> None:
        """退出前：清理子进程、摘下日志 handler、恢复控制台闸门"""
        self._mounted = False
        try:
            self.converter.cleanup()
        except (OSError, RuntimeError):
            logger.warning('退出时清理转换器失败', exc_info=True)
        detach_tui_log_handler(self._log_handler)
        self._log_handler = None
        restore_console_logging(self._muted_console)
        self._muted_console = None

    # ---------------- 线程桥接（UI 更新的唯一入口） ----------------

    def _events(self) -> Events:
        """
        构造工作线程使用的事件回调集合

        所有回调都指向 :meth:`_post`，由它决定直调（已在 UI 线程）还是
        ``call_from_thread``（后台线程）。业务层因此不需要知道 Textual 的存在。

        Returns:
            Events: 事件集合
        """
        return Events(
            log=lambda level, message: self._post('log', level, message),
            progress=lambda line: self._post('progress', line),
            progress_pct=lambda percent: self._post('pct', percent),
            eta=lambda text: self._post('eta', text),
            phase=lambda phase: self._post('phase', phase),
            task_done=lambda task_id, path, ok: self._post('task_done', task_id, path, ok),
            all_done=lambda done, total: self._post('all_done', done, total),
        )

    def _post(self, kind: str, *args) -> None:
        """
        工作线程 → UI 线程的投递入口

        Args:
            kind: 事件类型（log / progress / pct / eta / phase / task_done / all_done / log_line）
            *args: 事件参数
        """
        if threading.get_ident() == self._ui_thread_id:
            self._apply_event(kind, *args)
            return
        self._deliver(self._apply_event, kind, *args)

    def _deliver(self, callback, *args) -> None:
        """
        把后台线程的结果安全地投递到 UI 线程

        应用正在退出时 Textual 的事件循环可能已关闭，此时投递失败属于正常
        情况，记 debug 日志即可，绝不能让工作线程崩溃。

        Args:
            callback: 在 UI 线程执行的回调
            *args: 回调参数
        """
        try:
            self.call_from_thread(callback, *args)
        except (RuntimeError, AttributeError):
            logger.debug('后台结果投递失败（应用可能已退出）')

    def _on_log_record(self, line: str) -> None:
        """
        logging 桥接回调（可能来自任意线程）

        Args:
            line: 已格式化的日志文本
        """
        self._post('log_line', line)

    @staticmethod
    def _keep_log_record(record: logging.LogRecord) -> bool:
        """
        logging 桥接过滤器：core 的中文 GPU 状态日志不进面板

        core 的 GPU 结论/建议是中文单语（GUI 直接展示，是正确的）。TUI 用
        :meth:`_write_gpu_report` 输出中英成对版本，因此这里把同一批日志从
        logging 通道也滤掉：界面只出现一段结论，英文界面不出现成段中文。
        日志文件（``history/converter.log``）不受影响，排障信息不丢。

        Args:
            record: logging 记录

        Returns:
            bool: True 表示保留，False 表示丢弃
        """
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return True
        text = str(message)
        if is_core_gpu_log(text):
            return False
        # 失败诊断块（返回码 + 完整命令 + FFmpeg 输出尾部）是写给
        # history/converter.log 排障用的；面板已有简洁的「转换失败: 原因」
        # 与错误行，不必把整块重复刷进界面。
        if text.startswith('转换失败\n') or text.startswith('FFmpeg 执行超时，强制终止'):
            return False
        return True

    def _apply_event(self, kind: str, *args) -> None:
        """
        在 UI 线程应用一条工作线程事件

        Args:
            kind: 事件类型
            *args: 事件参数
        """
        if not self._mounted:
            # 挂载前的初始化事件（FFmpeg 版本 / GPU 检测）不能丢，先缓存后回放
            self._pending_events.append((kind, args))
            return
        if kind == 'log':
            level, message = args
            self._apply_log_message(str(level), str(message))
        elif kind == 'log_line':
            self._write_log(str(args[0]))
        elif kind == 'progress':
            self._set_text('#ffmpeg-line', str(args[0])[:160])
        elif kind == 'pct':
            if self._mode == 'single':
                self._progress_bar().update(progress=max(0, min(100, int(args[0]))))
        elif kind == 'eta':
            text = str(args[0])
            self._set_text('#eta', t(f'预计剩余: {text}', f'ETA: {text}') if text else '')
        elif kind == 'phase':
            self._set_text('#phase', phase_label(str(args[0])))
        elif kind == 'task_done':
            self._on_task_done(int(args[0]), str(args[1]), bool(args[2]))
        elif kind == 'all_done':
            self._on_batch_all_done(int(args[0]), int(args[1]))

    # ---------------- 后台动作（@work(thread=True)） ----------------

    @work(thread=True, exit_on_error=False)
    def _init_runtime(self) -> None:
        """后台：定位 FFmpeg、检测 GPU（不阻塞界面启动）"""
        result: Dict = {'ok': False, 'ffmpeg': None, 'gpu_type': None, 'gpu_name': ''}
        try:
            result = bootstrap(self.converter, self._events())
        except Exception:  # noqa: BLE001 - 初始化失败不能拖垮 TUI
            logger.error('TUI 初始化异常', exc_info=True)
        self._deliver(self._on_runtime_ready, result)

    @work(thread=True, exit_on_error=False)
    def _probe_job(self, path: str) -> None:
        """后台：读取媒体文件信息"""
        if not self.converter.ffmpeg_path:
            try:
                self.converter.init()
            except (OSError, RuntimeError, ValueError):
                logger.error('探测前初始化 FFmpeg 失败', exc_info=True)
        info = probe_file(self.converter, path)
        self._deliver(self._on_probe_done, path, info)

    @work(thread=True, exit_on_error=False)
    def _convert_job(self, request: ConvertRequest) -> None:
        """后台：执行单文件转换"""
        try:
            success = run_conversion(self.converter, request, self._events())
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果
            logger.error('转换工作线程异常', exc_info=True)
            success = False
        self._deliver(self._on_convert_done, success, request)

    @work(thread=True, exit_on_error=False)
    def _batch_job(self, requests: Sequence[ConvertRequest]) -> None:
        """后台：执行批量转换"""
        try:
            success_count, total = run_batch(self.converter, requests, self._events())
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果
            logger.error('批量工作线程异常', exc_info=True)
            success_count, total = 0, len(requests)
        self._deliver(self._on_batch_done, success_count, total)

    @work(thread=True, exit_on_error=False)
    def _cancel_job(self) -> None:
        """后台：终止 FFmpeg 子进程（cleanup 会 wait，不能放 UI 线程）"""
        try:
            self.converter.cleanup()
        except (OSError, RuntimeError):
            logger.error('取消任务时清理失败', exc_info=True)

    @work(thread=True, exit_on_error=False)
    def _detect_crop_job(self, path: str) -> None:
        """后台：黑边检测"""
        result = detect_crop(self.converter, path)
        self._deliver(self._on_crop_detected, result)

    # ---------------- 初始化结果 ----------------

    def _on_runtime_ready(self, result: Dict) -> None:
        """初始化完成：更新状态与日志；缺 FFmpeg 时按需弹一次安装询问（UI 线程）"""
        self._runtime_ready = bool(result.get('ok'))
        if result.get('ok'):
            source = result.get('source')
            source_text = ffmpeg_source_label(source) if source else ''
            gpu_name, gpu_usable = self._gpu_summary(result)
            # 硬件编码可用时默认开启 GPU 加速（用户仍可在界面手动关闭）
            self._set_switch('#use-gpu', gpu_usable)
            if gpu_usable:
                self._set_text('#phase', t(
                    '就绪 · {src} · GPU: {name}', 'Ready · {src} · GPU: {name}',
                    src=source_text, name=gpu_name))
            elif gpu_name:
                # 有显卡但硬件编码不可用：明确写出型号，避免用户以为没识别到显卡
                self._set_text('#phase', t(
                    '就绪 · {src} · CPU 模式（检测到 {name}，硬件编码不可用）',
                    'Ready · {src} · CPU mode (detected {name}; hardware encoding unavailable)',
                    src=source_text, name=gpu_name))
            else:
                self._set_text('#phase', t(
                    '就绪 · {src} · CPU 模式', 'Ready · {src} · CPU mode', src=source_text))
            self._write_log(t(
                'FFmpeg 初始化完成（来源: {src}）: {path}',
                'FFmpeg initialized (source: {src}): {path}',
                src=source_text, path=result.get('ffmpeg') or '?',
            ))
            self._write_gpu_report(result)
            self._maybe_auto_check_update()
            return

        self._set_text('#phase', self._ffmpeg_missing_text())
        self.notify(
            t('未找到 FFmpeg，转换不可用', 'FFmpeg not found; conversion unavailable'),
            severity='error',
            title=t('初始化失败', 'Initialization failed'),
        )
        self._maybe_prompt_install()
        self._maybe_auto_check_update()

    def _ffmpeg_missing_text(self) -> str:
        """
        「未找到 FFmpeg」的阶段文案（Windows 提示可自动安装，其它平台提示先安装）

        Returns:
            str: 当前语言的阶段文案
        """
        if auto_install_supported():
            return t(
                '未找到 FFmpeg — 可自动安装或手动放置 {exe}',
                'FFmpeg not found — auto-install or place {exe} next to the app',
                exe=pc.FFMPEG_EXE,
            )
        return t(
            '未找到 FFmpeg — 请先安装（见日志中的命令）',
            'FFmpeg not found — install it first (see the command in the log)',
        )

    # ---------------- 自动检查更新 ----------------

    def _maybe_auto_check_update(self) -> None:
        """初始化完成后按「设置开关 + 24h 节流」静默检查更新（每会话一次）"""
        if self._auto_check_started:
            return
        if not updater.should_auto_check(self._update_settings):
            return
        self._auto_check_started = True
        self._auto_update_job()

    @work(thread=True, exit_on_error=False)
    def _auto_update_job(self) -> None:
        """后台：检查更新（失败静默，只写 debug 日志）"""
        try:
            result = updater.check_for_update(current_version=APP_VERSION)
        except Exception:  # noqa: BLE001 - 自动检查失败不能拖垮 TUI
            logger.debug('自动检查更新异常', exc_info=True)
            return
        self._deliver(self._on_auto_update_result, result)

    def _on_auto_update_result(self, result: object) -> None:
        """自动检查结果（UI 线程）：空闲时弹更新窗，否则降级为通知"""
        if not isinstance(result, updater.UpdateCheckResult):
            return
        if not result.ok:
            logger.debug('自动检查更新失败: %s', result.error)
            return
        self._update_settings.mark_checked()
        if not result.update_available or result.latest is None:
            return
        version = result.latest_version
        if self._update_settings.is_ignored(version):
            return
        if version in self._notified_versions:
            return
        self._notified_versions.add(version)
        if self._can_prompt_update():
            self.push_screen(UpdateModal(result, self._update_settings, self._build_info))
            return
        self.notify(
            t('发现新版本 {v}，按 F1 查看', 'New version {v} found; press F1', v=version),
            severity='information',
            title=t('更新', 'Updates'),
            timeout=10,
        )

    def _can_prompt_update(self) -> bool:
        """
        当前是否适合直接弹更新窗

        其它模态窗开着 / 正在转换 / 正在安装 FFmpeg 时只能降级为通知，
        避免打断已有流程。

        Returns:
            bool: True 表示可以推 UpdateModal
        """
        return bool(
            len(self.screen_stack) <= 1
            and not self._busy
            and not self._installing_ffmpeg
        )

    def _mark_update_skipped(self, version: object) -> None:
        """
        会话级去重：同一版本本次会话不再自动提醒（「下次再说」/ Esc）

        Args:
            version: 版本号
        """
        text = str(version or '').strip()
        if text:
            self._notified_versions.add(text)

    @staticmethod
    def _gpu_summary(result: Dict) -> Tuple[str, bool]:
        """
        从 bootstrap 结果提取显卡展示名与「硬件编码是否可用」

        优先用 core 新增的 ``gpu_status``（``hardware_name`` / ``usable``），
        旧字段 ``gpu_type`` / ``gpu_name`` 作为回退（core 尚未落地时同样可用）。

        Args:
            result: :func:`tui.worker.bootstrap` 的返回值

        Returns:
            Tuple[str, bool]: (显卡展示名, 硬件编码是否可用)；无显卡时名称为空串
        """
        status = result.get('gpu_status')
        data = status if isinstance(status, dict) else {}
        name = str(data.get('hardware_name') or '').strip()
        if not name:
            name = str(result.get('gpu_name') or '').strip()
        usable = bool(data.get('usable')) or bool(result.get('gpu_type'))
        if not name and usable:
            hardware_type = str(
                data.get('hardware_type') or result.get('gpu_type') or '').strip()
            if hardware_type.lower() in ('apple', 'videotoolbox', 'vaapi'):
                # 新平台（macOS VideoToolbox / Linux VAAPI）：按厂商 + 编码器家族
                # 给出可读标签（如 Apple (VideoToolbox)），encoder 未知时兜底 GPU
                name = gpu_display_label(data)
            else:
                name = hardware_type.upper()
        return name, usable

    def _write_gpu_report(self, result: Dict) -> None:
        """
        把 GPU 硬件编码状态写进日志面板

        - 硬件编码可用 → INFO 一行结论；
        - 检测到显卡但不可用 → WARNING 结论 + 逐行可执行建议；
        - 没有可用显卡 → INFO 一行「使用 CPU 编码」。

        core 自己输出的中文 GPU 结论/建议已被过滤（见 :func:`is_core_gpu_log`），
        因此面板里同一结论只会出现这一段；文案一律取 :mod:`tui.worker` 里的
        中英成对结果按当前语言选择，不把中文 message 塞进英文界面。

        Args:
            result: :func:`tui.worker.bootstrap` 的返回值
        """
        status = result.get('gpu_status')
        if not isinstance(status, dict) or not status:
            return
        message_zh, message_en = gpu_status_message(status)
        hardware_type = str(status.get('hardware_type') or '').strip().lower()
        encoder = str(status.get('encoder') or '').strip()
        if bool(status.get('usable')) or not hardware_type:
            # 可用 / 无硬件：一行 INFO 即可（无硬件属正常回退 CPU，不吓用户）
            self._write_log_level('info', t(message_zh, message_en))
            # 新平台（macOS VideoToolbox / Linux VAAPI）额外显示实际编码器，
            # 便于对照 FFmpeg 选择；Windows 不追加，保持既有日志逐字不变。
            if encoder and hardware_type in ('apple', 'videotoolbox', 'vaapi'):
                self._write_log(t(
                    '硬件编码器: {encoder}', 'Hardware encoder: {encoder}',
                    encoder=encoder,
                ))
            return
        self._write_log_level('warning', t(message_zh, message_en))
        for advice_zh, advice_en in gpu_advice_pairs(status):
            self._write_log(f'  · {t(advice_zh, advice_en)}')

    def _maybe_prompt_install(self) -> None:
        """缺 FFmpeg 时询问是否安装（本机 + 内置都没有、且从未问过）

        询问窗按平台渲染：Windows 提供 winget 自动安装；Linux / macOS 只展示
        包管理器命令。已经问过时只把可复制命令写进日志面板，不再打扰用户。
        """
        if not should_prompt_install():
            hint = manual_install_hint()
            if hint:
                self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))
            return
        # 打开询问前先落盘「已询问」，保证只提醒一次（即使用户直接关窗）
        mark_install_prompted('asked')
        self.push_screen(InstallFFmpegModal(), self._on_install_decided)

    def _on_install_decided(self, choice: Optional[str]) -> None:
        """安装询问结果（UI 线程）"""
        if choice == 'install':
            mark_install_prompted('install')
            self._start_ffmpeg_install()
            return
        mark_install_prompted('skipped')
        # Windows 保持原有提示文案；Linux / macOS 额外给出可复制的安装命令
        self._write_log(t(
            '已跳过自动安装；可稍后手动安装或把 {exe} 放到程序目录',
            'Auto-install skipped; install FFmpeg manually or put {exe} next to the app',
            exe=pc.FFMPEG_EXE,
        ))
        if not pc.IS_WINDOWS:
            hint = manual_install_hint()
            if hint:
                self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))

    def _start_ffmpeg_install(self) -> None:
        """启动应用内安装（UI 线程只置状态并派发后台任务）

        Windows 通过 winget 后台安装；其它平台不支持应用内自动安装，这里
        拒绝启动并给出可复制的包管理器命令（绝不代跑 sudo）。
        """
        if not auto_install_supported():
            hint = manual_install_hint()
            self._write_log(t(
                '当前平台不支持应用内自动安装 FFmpeg，请用系统包管理器安装',
                'In-app FFmpeg installation is not supported on this platform; '
                'use your system package manager',
            ))
            if hint:
                self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))
            self.notify(
                t('当前平台不支持应用内自动安装，请手动安装 FFmpeg',
                  'In-app installation is not supported on this platform; '
                  'install FFmpeg manually'),
                severity='warning',
                title=t('提示', 'Notice'),
            )
            return
        if self._installing_ffmpeg:
            self._warn(t('FFmpeg 正在安装中，请稍候', 'FFmpeg installation is already running'))
            return
        self._installing_ffmpeg = True
        self._set_text('#phase', phase_label('install'))
        self._write_log(t('开始通过 winget 安装 FFmpeg…', 'Installing FFmpeg via winget…'))
        self.query_one('#tabs', TabbedContent).active = 'pane-log'
        self._install_ffmpeg_job()

    @work(thread=True, exit_on_error=False)
    def _install_ffmpeg_job(self) -> None:
        """后台：winget 安装 FFmpeg 并重新初始化"""
        try:
            result = install_ffmpeg(self.converter, self._events())
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果
            logger.error('安装 FFmpeg 工作线程异常', exc_info=True)
            result = {'ok': False, 'installed': False, 'ffmpeg': None,
                      'source': None, 'gpu_type': None, 'gpu_name': ''}
        self._deliver(self._on_install_finished, result)

    def _on_install_finished(self, result: Dict) -> None:
        """安装结束：成功则直接进入就绪状态，失败给出可操作提示"""
        self._installing_ffmpeg = False
        if result.get('installed') and result.get('ok'):
            self.notify(t('FFmpeg 安装完成', 'FFmpeg installed'),
                        title=t('完成', 'Done'))
            self._on_runtime_ready(result)
            return

        if result.get('installed'):
            message = t('FFmpeg 已安装但仍无法初始化，详见日志',
                        'FFmpeg was installed but failed to initialize; see the log')
        else:
            message = t('自动安装失败，请手动安装或把 {exe} 放到程序目录',
                        'Auto-install failed; install manually or put {exe} next to the app',
                        exe=pc.FFMPEG_EXE)
        self._set_text('#phase', self._ffmpeg_missing_text())
        self.notify(message, severity='error', title=t('安装失败', 'Install failed'))
        hint = manual_install_hint()
        if hint:
            self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))

    # ---------------- 用户动作 ----------------

    def action_probe(self) -> None:
        """读取输入文件信息（i / 回车）"""
        if not self._runtime_ready:
            if self._installing_ffmpeg:
                self._warn(t('FFmpeg 正在安装，请稍候再读取文件信息',
                             'FFmpeg is being installed, please retry in a moment'))
            else:
                self._warn(t('FFmpeg 不可用，请先安装或把 {exe} 放到程序目录',
                             'FFmpeg is unavailable; install it or put {exe} next to the app',
                             exe=pc.FFMPEG_EXE))
            return
        path = self._input_path()
        if not path:
            self._warn(t('请先填写输入文件路径', 'Please enter an input file path first'))
            return
        if not Path(path).is_file():
            self._warn(t('文件不存在: {path}', 'File not found: {path}', path=path))
            return
        self._set_text('#phase', phase_label('probe'))
        self._probe_job(path)

    def action_convert(self) -> None:
        """开始单文件转换（c）"""
        if not self._ensure_idle():
            return
        request = self._build_request()
        if request is None:
            return

        self._pending_request = request
        target = output_path(request)
        if Path(target).exists():
            self.push_screen(OverwriteModal(target), self._on_overwrite_decided)
            return
        self._start_convert(request, target)

    def _on_overwrite_decided(self, choice: Optional[str]) -> None:
        """覆盖确认结果（UI 线程）"""
        request = self._pending_request
        self._pending_request = None
        if request is None or not choice or choice == 'cancel':
            return
        target = output_path(request)
        if choice == 'rename':
            target = unique_path(target)
        self._start_convert(request, target)

    def _start_convert(self, request: ConvertRequest, target: str) -> None:
        """真正启动转换（UI 线程，仅置状态并派发后台任务）"""
        self._pending_request = None
        request.output_file = target
        self._mode = 'single'
        self._cancel_requested = False
        self._busy = True
        self._set_running(True)
        self.query_one('#tabs', TabbedContent).active = 'pane-log'
        self._progress_bar().update(total=100, progress=0)
        self._set_text('#phase', phase_label('convert'))
        self._set_text('#eta', '')
        # 运行期可能仍有模块被延迟导入并新建 logger，这里补齐面板桥接
        ensure_tui_log_handler(self._log_handler)
        self._convert_job(request)

    def action_cancel(self) -> None:
        """取消当前任务（x）"""
        if not self._busy:
            self._warn(t('当前没有正在进行的任务', 'No task is running'))
            return
        self._cancel_requested = True
        self._write_log(t('已请求取消，正在终止 FFmpeg…',
                          'Cancellation requested, stopping FFmpeg…'))
        self._cancel_job()

    def action_batch(self) -> None:
        """批量转换（b）"""
        if not self._ensure_idle():
            return
        form = self._collect_form()
        if not form['format']:
            self._warn(t('请先选择输出格式', 'Please choose an output format first'))
            return
        self.push_screen(BatchModal(), self._on_batch_text)

    def _on_batch_text(self, text: Optional[str]) -> None:
        """批量文本 → 请求列表（UI 线程）"""
        if not text or not text.strip():
            return
        form = self._collect_form()
        requests, invalid = batch_requests_from_text(
            text, form['media_type'], form['format'], form['options'], form['output_dir']
        )
        for path in invalid:
            self._write_log(t(f'跳过无效路径: {path}', f'Skipped invalid path: {path}'))
        if not requests:
            self.notify(t('没有可转换的文件', 'No convertible files found'),
                        severity='error', title=t('批量转换', 'Batch'))
            return
        self._mode = 'batch'
        self._busy = True
        self._cancel_requested = False
        self._batch_total = len(requests)
        self._batch_done = 0
        self._set_running(True)
        self.query_one('#tabs', TabbedContent).active = 'pane-log'
        self._progress_bar().update(total=self._batch_total, progress=0)
        self._set_text('#phase', phase_label('batch'))
        ensure_tui_log_handler(self._log_handler)
        self._batch_job(requests)

    def action_preview(self) -> None:
        """预览 FFmpeg 命令（p）"""
        request = self._build_request()
        if request is None:
            return
        command = command_preview(self.converter, request)
        if not command:
            self.notify(t('无法构建命令，请检查参数', 'Cannot build the command; check the options'),
                        severity='error', title=t('预览失败', 'Preview failed'))
            return
        text = pc.shell_join(command)
        self.push_screen(CommandModal(text))

    def action_detect_crop(self) -> None:
        """检测黑边并填充裁剪参数（d）"""
        path = self._input_path()
        if not path or not Path(path).is_file():
            self._warn(t('请先选择一个视频文件', 'Please choose a video file first'))
            return
        if media_type_of(path) != 'video':
            self._warn(t('黑边检测仅支持视频文件', 'Crop detection only supports video files'))
            return
        if not self.converter.ffmpeg_path:
            self._warn(t('FFmpeg 尚未就绪，无法检测', 'FFmpeg is not ready yet'))
            return
        self._set_text('#phase', phase_label('crop'))
        self._detect_crop_job(path)

    def action_focus_filter(self) -> None:
        """聚焦结果过滤框（f）"""
        self.query_one('#tabs', TabbedContent).active = 'pane-result'
        self.query_one('#filter', Input).focus()

    def action_refresh_history(self) -> None:
        """刷新历史记录（r）"""
        self._load_history_rows()
        self.notify(t('历史记录已刷新', 'History refreshed'),
                    title=t('结果', 'Results'))

    def action_about(self) -> None:
        """打开关于窗（F1）；已有模态窗时不叠加"""
        if len(self.screen_stack) > 1:
            return
        self.push_screen(AboutModal(self._update_settings, self._build_info))

    def action_quit(self) -> None:
        """退出（任务进行中先要求取消，避免遗留 ffmpeg 进程）"""
        if self._busy:
            self._warn(t('转换进行中，请先按 x 取消再退出',
                         'Conversion in progress; press x to cancel before quitting'))
            return
        if self._installing_ffmpeg:
            self._warn(t('FFmpeg 正在安装，请等待安装结束后再退出',
                         'FFmpeg is being installed; please wait before quitting'))
            return
        self.exit()

    # ---------------- 完成回调（UI 线程） ----------------

    def _on_convert_done(self, success: bool, request: ConvertRequest) -> None:
        """单文件转换结束"""
        self._busy = False
        self._mode = None
        self._set_running(False)
        if success:
            self._progress_bar().update(progress=100)
            self._set_text('#phase', phase_label('done'))
            self._append_result(
                self._now(), Path(request.input_file).name,
                str(request.output_format).upper(),
                Path(request.output_file).name,
            )
            self.query_one('#tabs', TabbedContent).active = 'pane-result'
            self.notify(t('转换完成: {name}', 'Converted: {name}',
                          name=Path(request.output_file).name),
                        title=t('完成', 'Done'))
        elif self._cancel_requested:
            self._set_text('#phase', phase_label('cancelled'))
            self._append_result(self._now(), Path(request.input_file).name,
                                str(request.output_format).upper(),
                                t('✖ 已取消', '✖ Cancelled'))
        else:
            self._set_text('#phase', phase_label('failed'))
            self._append_result(self._now(), Path(request.input_file).name,
                                str(request.output_format).upper(),
                                t('✖ 失败', '✖ Failed'))
            self.notify(t('转换失败，详见日志', 'Conversion failed, see the log'),
                        severity='error', title=t('失败', 'Failed'))
        self._cancel_requested = False

    def _on_task_done(self, task_id: int, input_file: str, success: bool) -> None:
        """批量任务单项完成"""
        self._batch_done += 1
        if self._batch_total:
            self._progress_bar().update(total=self._batch_total, progress=self._batch_done)
            self._set_text('#phase', t(
                '批量转换中… {done}/{total}', 'Batch converting… {done}/{total}',
                done=self._batch_done, total=self._batch_total))
        self._append_result(
            self._now(), Path(input_file).name, '',
            t('✔ 完成', '✔ Done') if success else t('✖ 失败', '✖ Failed'),
        )

    def _on_batch_all_done(self, success_count: int, total: int) -> None:
        """批量任务全部结束"""
        self._busy = False
        self._mode = None
        self._set_running(False)
        self._set_text('#phase', phase_label('done') if success_count == total
                       else phase_label('failed'))
        self._write_log(t(f'批量转换结束: {success_count}/{total} 成功',
                          f'Batch finished: {success_count}/{total} succeeded'))
        self.notify(t('批量转换完成: {done}/{total}', 'Batch complete: {done}/{total}',
                      done=success_count, total=total),
                    title=t('完成', 'Done'),
                    severity='information' if success_count == total else 'warning')

    def _on_batch_done(self, success_count: int, total: int) -> None:
        """批量后台线程返回（兜底：未收到 all_done 事件时也复位界面）"""
        if self._busy:
            self._on_batch_all_done(success_count, total)

    def _on_probe_done(self, path: str, info: Dict) -> None:
        """文件信息读取完成"""
        if str(path) != self._input_path():
            return
        if not info.get('valid'):
            reason = info.get('reason')
            message = {
                'missing': t('文件不存在', 'File not found'),
                'unsupported': t('不支持的媒体类型', 'Unsupported media type'),
                'not-ready': t('FFmpeg 尚未就绪，请稍候再试', 'FFmpeg is not ready yet, please retry'),
                'probe-failed': t('无法读取媒体信息', 'Cannot read media info'),
            }.get(str(reason), t('无法读取媒体信息', 'Cannot read media info'))
            self._set_text('#file-info', f'✖ {message}')
            self._set_text('#phase', message)
            self.notify(message, severity='error', title=t('读取失败', 'Read failed'))
            return
        self._file_info = info
        self._set_text('#file-info', self._format_file_info(info))
        detected = media_type_of(path)
        if detected and detected != self._media_type:
            self._apply_media_type(detected)
        self._set_text('#phase', t('已读取: {name}', 'Loaded: {name}', name=Path(path).name))

    def _on_crop_detected(self, result: Optional[Dict]) -> None:
        """黑边检测完成：填充裁剪输入框"""
        if not result:
            self.notify(t('未检测到黑边或检测失败', 'No crop area detected (or detection failed)'),
                        severity='warning', title=t('检测', 'Detect'))
            return
        self._set_input('#crop-w', str(result.get('w', '')))
        self._set_input('#crop-h', str(result.get('h', '')))
        self._set_input('#crop-x', str(result.get('x', '')))
        self._set_input('#crop-y', str(result.get('y', '')))
        self._set_text('#phase', t('检测到裁剪区域: {w}×{h}+{x}+{y}',
                                   'Detected crop: {w}×{h}+{x}+{y}',
                                   w=result.get('w'), h=result.get('h'),
                                   x=result.get('x'), y=result.get('y')))

    # ---------------- 控件事件 ----------------

    def on_select_changed(self, event: Select.Changed) -> None:
        """下拉框变化：媒体类型切换 / 自定义分辨率显隐"""
        select_id = event.select.id
        if select_id == 'media-type':
            self._apply_media_type(str(event.value))
        elif select_id == 'resolution':
            custom = str(event.value) == 'custom'
            self._set_display('#size-row', custom)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """输入框回车：文件路径 → 读取信息；过滤框 → 重新渲染"""
        if event.input.id == 'input-file':
            self.action_probe()
        elif event.input.id == 'filter':
            self._render_results()

    def on_input_changed(self, event: Input.Changed) -> None:
        """过滤框实时过滤结果表"""
        if event.input.id == 'filter':
            self._render_results()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """按钮 → 对应动作"""
        mapping = {
            'btn-convert': self.action_convert,
            'btn-cancel': self.action_cancel,
            'btn-batch': self.action_batch,
            'btn-preview': self.action_preview,
            'btn-crop': self.action_detect_crop,
        }
        action = mapping.get(event.button.id or '')
        if action is not None:
            action()

    # ---------------- 界面状态辅助 ----------------

    def _apply_media_type(self, media_type: str) -> None:
        """
        切换媒体类型：显隐参数组并重建输出格式选项

        Args:
            media_type: video / image / audio
        """
        media_type = media_type if media_type in MEDIA_TYPES else 'video'
        self._media_type = media_type
        self._set_display('#video-params', media_type == 'video')
        self._set_display('#image-params', media_type == 'image')
        self._set_display('#audio-params', media_type == 'audio')

        formats = FORMATS[media_type]
        try:
            fmt_select = self.query_one('#format', Select)
        except NoMatches:
            return
        previous = fmt_select.value if isinstance(fmt_select.value, str) else ''
        fmt_select.set_options([(fmt.upper(), fmt) for fmt in formats])
        preferred = previous if previous in formats else formats[0]
        try:
            fmt_select.value = preferred
        except (ValueError, LookupError):
            fmt_select.value = formats[0]

    def _set_running(self, running: bool) -> None:
        """
        切换运行态：转换相关按钮禁用/启用，取消按钮相反

        Args:
            running: 是否有任务在跑
        """
        for button_id in ('#btn-convert', '#btn-batch', '#btn-crop', '#btn-preview'):
            try:
                self.query_one(button_id, Button).disabled = running
            except NoMatches:
                continue
        try:
            self.query_one('#btn-cancel', Button).disabled = not running
        except NoMatches:
            pass

    def _ensure_idle(self) -> bool:
        """
        任务互斥检查

        Returns:
            bool: True 表示当前空闲，可以开始新任务
        """
        if self._installing_ffmpeg:
            self._warn(t('FFmpeg 正在安装中，请等待安装完成',
                         'FFmpeg is being installed; please wait'))
            return False
        if self._busy:
            self._warn(t('任务进行中，请等待完成或按 x 取消',
                         'A task is running; wait for it or press x to cancel'))
            return False
        return True

    def _build_request(self) -> Optional[ConvertRequest]:
        """
        从当前控件值构造转换请求（UI → 纯数据）

        Returns:
            Optional[ConvertRequest]: 校验失败时返回 None 并已提示用户
        """
        form = self._collect_form()
        path = str(form['input_file'])
        if not path:
            self._warn(t('请先填写输入文件路径', 'Please enter an input file path first'))
            return None
        if not Path(path).is_file():
            self._warn(t('文件不存在: {path}', 'File not found: {path}', path=path))
            return None
        if not form['format']:
            self._warn(t('请先选择输出格式', 'Please choose an output format first'))
            return None
        if not is_output_dir_valid(ConvertRequest(
            input_file=path, media_type=str(form['media_type']),
            output_format=str(form['format']), output_dir=str(form['output_dir']),
        )):
            self._warn(t('输出目录无效，将使用源文件目录',
                         'Invalid output directory; the source folder will be used'))
        return ConvertRequest(
            input_file=path,
            media_type=str(form['media_type']),
            output_format=str(form['format']),
            options=dict(form['options']),
            output_dir=str(form['output_dir']),
            suffix='converted',
        )

    def _collect_form(self) -> Dict:
        """
        收集界面当前值（只在 UI 线程调用）

        Returns:
            Dict: media_type / format / input_file / output_dir / options
        """
        return {
            'media_type': self._media_type,
            'format': self._select_value('#format'),
            'input_file': self._input_path(),
            'output_dir': self._text_value('#output-dir'),
            'options': self._collect_options(),
        }

    def _collect_options(self) -> Dict[str, object]:
        """
        收集参数区原始值（键名见 :func:`tui.worker.build_options`）

        Returns:
            Dict[str, object]: UI 原始值字典
        """
        if self._media_type == 'video':
            return {
                'resolution': self._select_value('#resolution'),
                'width': self._text_value('#width'),
                'height': self._text_value('#height'),
                'fps': self._text_value('#fps'),
                'quality': self._text_value('#quality'),
                'bitrate': self._text_value('#bitrate'),
                'codec': self._select_value('#codec'),
                'preset': self._select_value('#preset'),
                'use_gpu': self._switch_value('#use-gpu'),
                'start_time': self._text_value('#start-time'),
                'trim_duration': self._text_value('#trim-duration'),
                'audio_codec': self._select_value('#v-audio-codec'),
                'audio_bitrate': self._select_value('#v-audio-bitrate'),
                'stream_copy': self._switch_value('#stream-copy'),
                'remove_audio': self._switch_value('#remove-audio'),
                'rotate': self._select_value('#rotate'),
                'flip_h': self._switch_value('#flip-h'),
                'flip_v': self._switch_value('#flip-v'),
                'crop_w': self._text_value('#crop-w'),
                'crop_h': self._text_value('#crop-h'),
                'crop_x': self._text_value('#crop-x'),
                'crop_y': self._text_value('#crop-y'),
            }
        if self._media_type == 'image':
            return {
                'img_quality': self._text_value('#img-quality'),
                'img_width': self._text_value('#img-width'),
                'img_height': self._text_value('#img-height'),
            }
        return {
            'audio_codec': self._select_value('#a-audio-codec'),
            'audio_bitrate': self._select_value('#a-audio-bitrate'),
        }

    # ---------------- 结果表 ----------------

    def _load_history_rows(self) -> None:
        """把转换历史读入结果表（启动与 r 时调用）"""
        rows: List[Tuple[str, str, str, str]] = []
        for record in history_rows(self.converter):
            file_path = str(record.get('file') or '')
            output = str(record.get('output') or '')
            rows.append((
                str(record.get('time') or ''),
                Path(file_path).name if file_path else '',
                str(record.get('format') or '').upper(),
                Path(output).name if output else '',
            ))
        self._rows = rows
        self._render_results()

    def _append_result(self, *cells: str) -> None:
        """插入一条实时结果（置顶），并重绘结果表"""
        row = tuple(str(cell) for cell in cells)
        if len(row) != _RESULT_COLUMNS:
            return
        self._rows.insert(0, row)  # type: ignore[arg-type]
        self._render_results()

    def _render_results(self) -> None:
        """按过滤词重绘结果表"""
        try:
            table = self.query_one('#results', DataTable)
            filter_text = self.query_one('#filter', Input).value.strip().lower()
        except NoMatches:
            return
        table.clear()
        for row in self._rows:
            if filter_text and not any(filter_text in str(cell).lower() for cell in row):
                continue
            table.add_row(*row)

    # ---------------- 小工具 ----------------

    def _input_path(self) -> str:
        """当前输入文件路径"""
        return self._text_value('#input-file')

    def _text_value(self, selector: str) -> str:
        """
        读取 Input 的值（不存在时返回空串）

        Args:
            selector: CSS 选择器

        Returns:
            str: 去空白后的值
        """
        try:
            return self.query_one(selector, Input).value.strip()
        except NoMatches:
            return ''

    def _select_value(self, selector: str) -> str:
        """
        读取 Select 的取值（空/未选择时返回空串）

        Args:
            selector: CSS 选择器

        Returns:
            str: 当前值
        """
        try:
            value = self.query_one(selector, Select).value
        except NoMatches:
            return ''
        return value if isinstance(value, str) else ''

    def _switch_value(self, selector: str) -> bool:
        """
        读取 Switch 状态

        Args:
            selector: CSS 选择器

        Returns:
            bool: 是否打开
        """
        try:
            return bool(self.query_one(selector, Switch).value)
        except NoMatches:
            return False

    def _set_switch(self, selector: str, value: bool) -> None:
        """
        设置 Switch 状态（UI 线程；控件不存在时静默忽略）

        Args:
            selector: CSS 选择器
            value: 目标状态
        """
        try:
            self.query_one(selector, Switch).value = bool(value)
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _set_text(self, selector: str, text: str) -> None:
        """
        更新 Static 文案（UI 线程）

        Args:
            selector: CSS 选择器
            text: 新文案
        """
        try:
            self.query_one(selector, Static).update(text)
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _set_input(self, selector: str, value: str) -> None:
        """
        填充 Input 的值

        Args:
            selector: CSS 选择器
            value: 新值
        """
        try:
            self.query_one(selector, Input).value = value
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _set_display(self, selector: str, visible: bool) -> None:
        """
        显隐控件

        Args:
            selector: CSS 选择器
            visible: 是否显示
        """
        try:
            self.query_one(selector).display = visible
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _progress_bar(self) -> ProgressBar:
        """结果进度条"""
        return self.query_one('#progress', ProgressBar)

    def _write_log(self, line: str) -> None:
        """
        写入日志面板（必须在 UI 线程）

        Args:
            line: 日志文本
        """
        if not line:
            return
        try:
            self.query_one('#log', RichLog).write(line)
        except NoMatches:
            logger.debug('日志面板尚未挂载: %s', line)

    def _write_log_level(self, level: str, message: str) -> None:
        """
        按日志级别写入日志面板（带级别前缀，必须在 UI 线程）

        Args:
            level: info / warning / error
            message: 日志文本（已按当前语言本地化）
        """
        prefix = _level_prefix(level)
        self._write_log(f'{prefix}{message}')

    def _apply_log_message(self, level: str, message: str) -> None:
        """
        把一条来自业务层（含 core）的日志落到面板，并处理 GPU 中文文案

        - core 转换期的 GPU 回退警告（中文）→ 换成本地化成对文案；
        - core 的中文 GPU 结论 / 建议（初始化阶段已由 TUI 用成对文案说明过）
          → 丢弃，避免同一件事出现两段、英文界面出现成段中文；
        - 其余日志原样按级别写入。

        Args:
            level: info / warning / error
            message: 日志文本（可能由 core 直接给出中文）
        """
        pair = localize_core_gpu_log(message)
        if pair is not None:
            zh, en = pair
            self._write_log_level(level, t(zh, en))
            return
        if is_core_gpu_noise(message):
            return
        self._write_log_level(level, message)

    def _warn(self, message: str) -> None:
        """
        警告提示 + 日志

        Args:
            message: 文案
        """
        self._write_log(f'{_level_prefix("warning")}{message}')
        self.notify(message, severity='warning', title=t('提示', 'Notice'))

    def _format_file_info(self, info: Dict) -> str:
        """
        文件信息摘要（多行，供左栏显示）

        Args:
            info: probe_file 结果

        Returns:
            str: 摘要文本；无有效信息时返回空串
        """
        labels = {
            'codec': t('编码', 'Codec'),
            'resolution': t('分辨率', 'Resolution'),
            'fps': 'FPS',
            'duration': t('时长(s)', 'Duration(s)'),
            'size_mb': t('大小(MB)', 'Size(MB)'),
            'bitrate': t('码率(kbps)', 'Bitrate(kbps)'),
        }
        lines = [
            f'{labels.get(key, key)}: {value}'
            for key, value in summary_lines(info)
        ]
        return '\n'.join(lines)

    @staticmethod
    def _now() -> str:
        """当前时间字符串（结果表用）"""
        from datetime import datetime
        return datetime.now().strftime('%H:%M:%S')

