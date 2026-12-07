#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI FFmpeg 安装询问弹窗（未检测到 FFmpeg 时只询问一次）

从 :mod:`tui.app` 拆出（Tier 1 纯搬运）；平台差异一律走
:mod:`core.platform_compat`，不 import ``tui.app``（避免循环导入），
由 :mod:`tui.app` re-export 该类。
"""

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from core import platform_compat as pc

from .i18n import t
from .worker import auto_install_supported, install_modal_command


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
