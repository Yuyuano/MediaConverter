#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 界面辅助：ASCII 符号兜底、日志前缀、Select 选项表、构建类型文案

从 :mod:`tui.app` 拆出的模块级函数（Tier 1 纯搬运，逻辑与文案原样保留）：
只依赖 :mod:`tui.i18n` 与 :mod:`core`，不依赖 ``textual``，也不 import
``tui.app``（避免循环导入）；:mod:`tui.app` 仍 re-export 这些名字，既有
引用路径保持不变。
"""

import os
from typing import List, Sequence, Tuple

from core import platform_compat as pc
from core import updater

from .i18n import t
from .worker import AUDIO_BITRATE_CHOICES


# 缺字终端（未配置 UTF-8 字体的控制台、LANG=C 的 SSH 会话等）会把 ✖ / ⚠
# 画成豆腐块；设置该环境变量后日志前缀切换为 ASCII 的 x / !。
ASCII_SYMBOLS_ENV = 'MEDIACONVERTER_ASCII'

# 视为「开启」的布尔文本
_TRUE_VALUES = ('1', 'true', 'yes', 'on')

# 界面符号统一表：日志前缀、结果表状态、文件信息错误标记共用同一套兜底，
# 避免只改了日志前缀、结果表仍硬编码 ✖ / ✔ 导致 ASCII 终端出现豆腐块。
_UNICODE_SYMBOLS = {
    'ok': '✔ ',
    'fail': '✖ ',
    'cancel': '✖ ',
    'warn': '⚠ ',
    'error': '✖ ',
}
_ASCII_SYMBOLS = {
    'ok': '+ ',
    'fail': 'x ',
    'cancel': 'x ',
    'warn': '! ',
    'error': 'x ',
}


def _use_ascii_symbols() -> bool:
    """
    是否使用 ASCII 符号代替 ✖ / ⚠（缺字终端兜底）

    Returns:
        bool: True 表示 ``MEDIACONVERTER_ASCII`` 已开启
    """
    return os.environ.get(ASCII_SYMBOLS_ENV, '').strip().lower() in _TRUE_VALUES


def _symbol(kind: str) -> str:
    """
    返回界面符号（默认 ✔ / ✖ / ⚠；``MEDIACONVERTER_ASCII`` 开启时为 + / x / !）

    Args:
        kind: ``ok`` / ``fail`` / ``cancel`` / ``warn`` / ``error``

    Returns:
        str: 带尾随空格的符号；未知类型返回空串
    """
    table = _ASCII_SYMBOLS if _use_ascii_symbols() else _UNICODE_SYMBOLS
    return table.get(str(kind), '')


def _level_prefix(level: str) -> str:
    """
    日志级别前缀（默认 ✖ / ⚠；ASCII 模式下为 x / !）

    Args:
        level: info / warning / error

    Returns:
        str: 前缀文本（info 为空串）
    """
    kind = {'error': 'error', 'warning': 'warn'}.get(str(level), '')
    return _symbol(kind) if kind else ''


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
