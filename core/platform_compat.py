#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨平台运行时兼容层（Windows / Linux / macOS）

所有「平台专有」调用集中在本模块，其余模块只依赖这里的函数与常量，
避免在业务代码里散落 ``os.name`` 判断：

- 子进程不弹控制台窗口（Windows ``CREATE_NO_WINDOW``）与分离进程启动
  （Windows ``DETACHED_PROCESS`` / POSIX ``start_new_session``）；
- 用系统文件管理器打开目录 / 定位文件（``os.startfile`` / ``open`` / ``xdg-open``）；
- 包管理器识别与 FFmpeg 安装提示（winget / brew / apt / dnf / pacman / zypper / apk）；
- 系统 FFmpeg 常见安装目录（供 :mod:`core.ffmpeg_setup` 探测）；
- libmpv 运行库文件名（供 :mod:`core.preview_pipeline` 查找视频预览后端）；
- 系统界面语言（Windows API / macOS ``defaults`` / POSIX 环境变量）。

本模块只做业务判断，无 Qt / Textual 依赖，GUI 与 TUI 共用。
"""

import ctypes
import logging
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger('MediaConverter')

# ---------------------------------------------------------------- 平台常量

IS_WINDOWS = os.name == 'nt'
IS_MACOS = sys.platform == 'darwin'
IS_LINUX = sys.platform.startswith('linux')

PLATFORM_WINDOWS = 'windows'
PLATFORM_MACOS = 'macos'
PLATFORM_LINUX = 'linux'
PLATFORM_OTHER = 'other'

#: 可执行文件后缀（Windows 为 ``.exe``，其它平台为空）
EXE_SUFFIX = '.exe' if IS_WINDOWS else ''
FFMPEG_EXE = 'ffmpeg' + EXE_SUFFIX
FFPROBE_EXE = 'ffprobe' + EXE_SUFFIX

#: 是否支持应用内自动更新（更新脚本依赖 PowerShell，仅 Windows）
AUTO_UPDATE_SUPPORTED = IS_WINDOWS


def current_platform() -> str:
    """
    返回当前平台标识

    Returns:
        str: ``windows`` / ``macos`` / ``linux`` / ``other``
    """
    if IS_WINDOWS:
        return PLATFORM_WINDOWS
    if IS_MACOS:
        return PLATFORM_MACOS
    if IS_LINUX:
        return PLATFORM_LINUX
    return PLATFORM_OTHER


def is_windows() -> bool:
    """是否 Windows"""
    return IS_WINDOWS


def is_macos() -> bool:
    """是否 macOS"""
    return IS_MACOS


def is_linux() -> bool:
    """是否 Linux"""
    return IS_LINUX


def is_posix() -> bool:
    """是否 POSIX 平台（macOS / Linux）"""
    return not IS_WINDOWS


def auto_update_supported() -> bool:
    """
    是否支持应用内自动更新（下载 + 安装 / 覆盖 + 重启）

    更新脚本依赖 PowerShell，目前仅 Windows 实现；Linux/macOS 只提示
    手动下载 Release 包。

    Returns:
        bool: True 表示可自动更新
    """
    return AUTO_UPDATE_SUPPORTED


def is_frozen() -> bool:
    """是否 PyInstaller 打包运行"""
    return bool(getattr(sys, 'frozen', False))


#: SystemParametersInfoW 的 ``SPI_GETCLIENTAREAANIMATION``（「设置 → 辅助功能 →
#: 视觉效果 → 动画效果」开关，与 WinUI ``UISettings.AnimationsEnabled`` 同源）
_SPI_GETCLIENTAREAANIMATION = 0x1042


def animations_enabled() -> bool:
    """系统是否允许播放动画（WinUI 的 ``UISettings.AnimationsEnabled``）

    Windows 读 ``SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION)``——和 WinUI
    读的是同一个系统开关；POSIX 暂无可移植的等价接口（GNOME / macOS 的「减少
    动态效果」语义不同），按 True 处理。任何异常都回退 True：读不到设置时宁可
    正常播放，也不能因为一次查询失败就让全应用没有过渡。

    Returns:
        bool: True 表示可以播放动画
    """
    if not IS_WINDOWS:
        return True
    windll = getattr(ctypes, 'windll', None)
    if windll is None:
        return True
    try:
        value = ctypes.c_int(1)
        ok = windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(value), 0)
        if not ok:
            return True
        return bool(value.value)
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as exc:
        logger.debug(f"读取系统动画开关失败，按允许动画处理: {exc}")
        return True


def app_executable(name: str) -> str:
    """
    按平台补全可执行文件名

    Args:
        name: 不带后缀的程序名（如 ``MediaConverter``）

    Returns:
        str: Windows 为 ``MediaConverter.exe``，其它平台原样返回
    """
    if name.lower().endswith('.exe'):
        name = name[:-4]
    return name + EXE_SUFFIX


def path_sep() -> str:
    """
    PyInstaller ``--add-data`` / ``--add-binary`` 的源/目标分隔符

    Windows 为 ``;``，macOS / Linux 为 ``:``（即 ``os.pathsep``）。

    Returns:
        str: 分隔符
    """
    return os.pathsep


def shell_join(command: List[str]) -> str:
    """
    把命令列表拼成「可直接粘贴到终端执行」的字符串

    Windows 用 ``subprocess.list2cmdline``（双引号加倍规则），POSIX 用
    ``shlex.join``（单引号包裹），因此回显的命令在各平台都能直接跑。

    Args:
        command: 命令参数列表

    Returns:
        str: 命令行文本
    """
    parts = [str(part) for part in command]
    if IS_WINDOWS:
        return subprocess.list2cmdline(parts)
    return shlex.join(parts)


# ---------------------------------------------------------------- 运行库

#: 各平台 ``python-mpv`` 可查找的 libmpv 运行库文件名（顺序即查找优先级）
_LIBMPV_NAMES = {
    PLATFORM_WINDOWS: ('libmpv-2.dll', 'mpv-2.dll', 'mpv-1.dll'),
    PLATFORM_MACOS: ('libmpv.dylib',),
    PLATFORM_LINUX: ('libmpv.so', 'libmpv.so.2', 'libmpv.so.1'),
}


def libmpv_names() -> tuple:
    """
    当前平台可能的 libmpv 运行库文件名（``python-mpv`` 按这些名字查找）

    Windows 为 ``libmpv-2.dll`` / ``mpv-2.dll`` / ``mpv-1.dll``；macOS 为
    ``libmpv.dylib``；Linux 及其它平台为 ``libmpv.so`` / ``libmpv.so.2`` /
    ``libmpv.so.1``。返回值顺序即查找优先级。

    Returns:
        tuple: 运行库文件名元组
    """
    return _LIBMPV_NAMES.get(current_platform(), _LIBMPV_NAMES[PLATFORM_LINUX])


# ---------------------------------------------------------------- 子进程

def no_window_kwargs() -> Dict[str, Any]:
    """
    子进程不弹控制台窗口的关键字参数（供 ``subprocess.Popen(**kwargs)``）

    Windows 用 ``CREATE_NO_WINDOW``；POSIX 无需额外标志，返回空字典
    （调用方统一写 ``**no_window_kwargs()``，避免直接引用 Windows 专有常量）。

    Returns:
        Dict[str, Any]: Popen 关键字参数
    """
    if not IS_WINDOWS:
        return {}
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    if not flags:
        return {}
    return {'creationflags': flags}


def detached_kwargs() -> Dict[str, Any]:
    """
    分离进程（父进程退出后继续运行）的关键字参数

    Windows 用 ``DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP``；
    POSIX 用 ``start_new_session=True``。

    Note:
        仅适用于打开文件管理器一类的 GUI / 短命进程。**PowerShell 不能用它**：
        带 ``DETACHED_PROCESS`` 启动的 ``powershell.exe`` 会立刻以退出码 0
        静默退出（见 :func:`updater_launch_kwargs`）。

    Returns:
        Dict[str, Any]: Popen 关键字参数
    """
    if IS_WINDOWS:
        flags = 0
        flags |= getattr(subprocess, 'DETACHED_PROCESS', 0)
        flags |= getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        return {'creationflags': flags} if flags else {}
    return {'start_new_session': True}


def no_window_new_process_group_kwargs() -> Dict[str, Any]:
    """
    无窗口 + 独立进程组的子进程 Popen 关键字参数

    Windows 用 ``CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP``（隐藏控制台
    并便于按进程树收尸 / 独立于父进程存活）；POSIX 返回空字典。**不能带
    ``DETACHED_PROCESS``**：PowerShell 更新器带它会静默退出（见
    :func:`updater_launch_kwargs`）。

    Returns:
        Dict[str, Any]: Popen 关键字参数（非 Windows 为空字典）
    """
    if not IS_WINDOWS:
        return {}
    flags = 0
    flags |= getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    flags |= getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    return {'creationflags': flags} if flags else {}


def updater_launch_kwargs() -> Dict[str, Any]:
    """
    启动更新器（PowerShell）进程的 Popen 关键字参数

    更新器虽然要弹出 WinForms 进度窗口，但本身是 PowerShell（控制台程序）：
    必须给它一个**存在但不可见**的控制台，因此用
    ``CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP``。

    **绝不能加 ``DETACHED_PROCESS``**：实测（Windows 10/11，Windows PowerShell
    5.1 与 PowerShell 7）带 ``DETACHED_PROCESS`` 启动的 PowerShell 会在启动阶段
    直接以退出码 0 静默退出——脚本一行都不执行、不写日志、不弹窗口，最终表现为
    「主程序关闭后更新器根本没出现，也没更新」。``CREATE_NO_WINDOW`` 只隐藏控制台
    窗口，不影响脚本里 ``Form.Show()`` 弹出的 GUI 窗口，且子进程拥有独立控制台，
    父进程退出后仍会继续运行。

    Returns:
        Dict[str, Any]: Popen 关键字参数（非 Windows 为空字典）
    """
    return no_window_new_process_group_kwargs()


def decode_console_output(data: bytes) -> str:
    """
    解码子进程输出（Windows 控制台可能是 ANSI 代码页）

    Args:
        data: 原始字节

    Returns:
        str: 解码后的文本（优先 UTF-8，失败时按本地代码页，最后替换非法字符）
    """
    if not data:
        return ''
    for encoding in ('utf-8', 'gbk' if IS_WINDOWS else 'utf-8'):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode('utf-8', errors='replace')


# ---------------------------------------------------------------- 文件管理器

def _spawn_detached(command: List[str]) -> bool:
    """
    启动一个不需要等待的分离进程（打开文件管理器等）

    Args:
        command: 命令行

    Returns:
        bool: True 表示成功启动
    """
    try:
        subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            **detached_kwargs(),
        )
        return True
    except (OSError, ValueError) as exc:
        logger.warning('启动外部命令失败: %s (%s)', ' '.join(command), exc)
        return False


def open_path(path: str) -> bool:
    """
    用系统默认程序打开文件或目录

    Args:
        path: 目标路径

    Returns:
        bool: True 表示已交给系统处理
    """
    if not path:
        return False
    if IS_WINDOWS:
        startfile = getattr(os, 'startfile', None)
        if not callable(startfile):
            return False
        try:
            startfile(path)
            return True
        except OSError as exc:
            logger.warning('打开路径失败: %s (%s)', path, exc)
            return False
    if IS_MACOS:
        return _spawn_detached(['open', path])
    return _spawn_detached(['xdg-open', path])


def reveal_path(path: str) -> bool:
    """
    在系统文件管理器中定位文件（选中该文件）

    Args:
        path: 目标文件路径

    Returns:
        bool: True 表示已交给系统处理
    """
    target = Path(path)
    if not target.exists():
        return open_path(str(target.parent if target.parent.exists() else os.getcwd()))
    if IS_WINDOWS:
        return _spawn_detached(['explorer', '/select,', str(target)])
    if IS_MACOS:
        return _spawn_detached(['open', '-R', str(target)])
    # Linux 没有统一的「定位」接口，退化为打开父目录
    return open_path(str(target.parent))


# ---------------------------------------------------------------- 包管理器

#: 包管理器标识 → (探测用的可执行文件, 安装命令前缀)
_PACKAGE_MANAGERS: Dict[str, tuple] = {
    'winget': ('winget', []),
    'brew': ('brew', []),
    'apt': ('apt-get', ['sudo', 'apt-get', 'install', '-y']),
    'dnf': ('dnf', ['sudo', 'dnf', 'install', '-y']),
    'pacman': ('pacman', ['sudo', 'pacman', '-S', '--needed']),
    'zypper': ('zypper', ['sudo', 'zypper', 'install', '-y']),
    'apk': ('apk', ['sudo', 'apk', 'add']),
}

#: Linux 包管理器探测顺序（同一系统通常只有一个真正可用）
_LINUX_PM_ORDER = ('apt', 'dnf', 'pacman', 'zypper', 'apk')


def package_manager() -> Optional[str]:
    """
    识别当前系统可用的包管理器

    Returns:
        Optional[str]: ``winget`` / ``brew`` / ``apt`` / ``dnf`` / ``pacman`` /
        ``zypper`` / ``apk``；都没有返回 None
    """
    if IS_WINDOWS:
        return 'winget' if shutil.which('winget') else None
    if IS_MACOS:
        return 'brew' if shutil.which('brew') else None
    for name in _LINUX_PM_ORDER:
        binary = _PACKAGE_MANAGERS[name][0]
        if shutil.which(binary):
            return name
    return None


def ffmpeg_install_command() -> List[str]:
    """
    生成可复制的 FFmpeg 安装命令

    Returns:
        List[str]: 命令行参数（没有包管理器时返回空列表）
    """
    manager = package_manager()
    if manager is None:
        return []
    if manager == 'winget':
        return ['winget', 'install', '--id', 'Gyan.FFmpeg', '--exact', '-e']
    if manager == 'brew':
        return ['brew', 'install', 'ffmpeg']
    _, prefix = _PACKAGE_MANAGERS[manager]
    return list(prefix) + ['ffmpeg']


def ffmpeg_install_hint(language: str = 'zh') -> str:
    """
    没有 FFmpeg 时给用户看的安装提示

    Args:
        language: ``zh`` 或 ``en``

    Returns:
        str: 单行提示文本（含可复制命令）
    """
    command = ffmpeg_install_command()
    command_text = ' '.join(command)
    if language == 'en':
        if command_text:
            return f'FFmpeg not found. Install it with: {command_text}'
        if IS_MACOS:
            return ('FFmpeg not found. Install Homebrew (https://brew.sh) then run '
                    'brew install ffmpeg.')
        return ('FFmpeg not found. Install it with your package manager, or set '
                'FFMPEG_PATH to the ffmpeg binary.')
    if command_text:
        return f'未找到 FFmpeg，可执行：{command_text}'
    if IS_MACOS:
        return ('未找到 FFmpeg。可先安装 Homebrew（https://brew.sh）再执行 '
                'brew install ffmpeg，或设置 FFMPEG_PATH 指向 ffmpeg。')
    return ('未找到 FFmpeg。请用系统包管理器安装，或设置 FFMPEG_PATH 指向 ffmpeg 可执行文件。')


def system_ffmpeg_dirs() -> List[Path]:
    """
    各平台 FFmpeg 常见的安装目录（供探测候选路径使用）

    返回值只是「目录」，是否真的存在由调用方判断。

    Returns:
        List[Path]: 候选目录（按可信度排序）
    """
    dirs: List[Path] = []
    if IS_WINDOWS:
        local = os.environ.get('LOCALAPPDATA', '')
        program_files = os.environ.get('ProgramFiles', r'C:\Program Files')
        user_profile = os.environ.get('USERPROFILE', '')
        if local:
            dirs.append(Path(local) / 'Microsoft' / 'WinGet' / 'Links')
        dirs.append(Path(program_files) / 'WinGet' / 'Links')
        if user_profile:
            dirs.append(Path(user_profile) / 'scoop' / 'shims')
        dirs.append(Path('C:/ProgramData/chocolatey/bin'))
        dirs.append(Path('C:/ffmpeg/bin'))
        dirs.append(Path(program_files) / 'ffmpeg' / 'bin')
    elif IS_MACOS:
        dirs.append(Path('/opt/homebrew/bin'))   # Apple Silicon Homebrew
        dirs.append(Path('/usr/local/bin'))      # Intel Homebrew / 手工安装
        dirs.append(Path('/opt/local/bin'))      # MacPorts
        dirs.append(Path.home() / '.local' / 'bin')
    else:
        dirs.append(Path('/usr/bin'))
        dirs.append(Path('/usr/local/bin'))
        dirs.append(Path('/bin'))
        dirs.append(Path('/snap/bin'))
        dirs.append(Path.home() / '.local' / 'bin')
    return dirs


def ffmpeg_install_url() -> str:
    """
    FFmpeg 官方下载页（没有包管理器时给用户的手动安装入口）

    Returns:
        str: URL
    """
    return 'https://ffmpeg.org/download.html'


# ---------------------------------------------------------------- 语言

def _language_from_locale(locale_value: str) -> str:
    """
    从 locale 字符串推断界面语言

    Args:
        locale_value: 形如 ``zh_CN.UTF-8`` / ``en_US`` / ``zh-Hans-CN``

    Returns:
        str: ``zh`` 或 ``en``
    """
    text = (locale_value or '').strip().lower()
    if not text:
        return ''
    if text.startswith('zh') or text.startswith('chinese'):
        return 'zh'
    if text.startswith('en'):
        return 'en'
    return ''


def _windows_ui_language() -> str:
    """
    通过 Win32 API 取系统界面语言

    Returns:
        str: ``zh`` / ``en``；失败返回空串
    """
    windll = getattr(ctypes, 'windll', None)
    if windll is None:
        return ''
    try:
        langid = windll.kernel32.GetUserDefaultUILanguage()
    except (AttributeError, OSError):
        return ''
    # 主语言 ID 占低 10 位：0x04 = 中文，0x09 = 英文
    primary = int(langid) & 0x3FF
    if primary == 0x04:
        return 'zh'
    if primary == 0x09:
        return 'en'
    return ''


def _macos_ui_language() -> str:
    """
    通过 ``defaults read -g AppleLocale`` 取 macOS 界面语言

    Returns:
        str: ``zh`` / ``en``；失败返回空串
    """
    try:
        result = subprocess.run(
            ['defaults', 'read', '-g', 'AppleLocale'],
            capture_output=True, timeout=5, check=False,
            **no_window_kwargs(),
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ''
    if result.returncode != 0:
        return ''
    return _language_from_locale(decode_console_output(result.stdout))


def user_language() -> str:
    """
    探测系统界面语言（用于 TUI 默认语言与 GUI 提示）

    顺序：环境变量 ``LANG`` / ``LC_ALL`` / ``LC_MESSAGES`` / ``LANGUAGE`` →
    Windows API / macOS ``defaults`` → 兜底 ``en``。

    Returns:
        str: ``zh`` 或 ``en``
    """
    for name in ('LANGUAGE', 'LC_ALL', 'LC_MESSAGES', 'LANG'):
        language = _language_from_locale(os.environ.get(name, ''))
        if language:
            return language
    if IS_WINDOWS:
        language = _windows_ui_language()
    elif IS_MACOS:
        language = _macos_ui_language()
    else:
        language = ''
    return language or 'en'


# ---------------------------------------------------------------- 字体

#: 各平台 GUI 字体栈（QSS ``font-family`` 用，逗号分隔）
_FONT_STACKS = {
    PLATFORM_WINDOWS: 'Segoe UI Variable Text, Segoe UI, Microsoft YaHei UI, '
                      'Microsoft YaHei, sans-serif',
    PLATFORM_MACOS: '-apple-system, SF Pro Text, Helvetica Neue, PingFang SC, '
                    'Hiragino Sans GB, sans-serif',
    PLATFORM_LINUX: 'Noto Sans CJK SC, Source Han Sans SC, WenQuanYi Micro Hei, '
                    'Ubuntu, DejaVu Sans, sans-serif',
}


def gui_font_family() -> str:
    """
    当前平台的 GUI 字体栈（用于 QSS ``font-family``）

    Returns:
        str: 逗号分隔的字体族列表
    """
    return _FONT_STACKS.get(current_platform(), _FONT_STACKS[PLATFORM_LINUX])


def monospace_font_family() -> str:
    """
    等宽字体栈（日志面板、终端输出）

    Returns:
        str: 逗号分隔的字体族列表
    """
    if IS_WINDOWS:
        return 'Cascadia Mono, Consolas, Courier New, monospace'
    if IS_MACOS:
        return 'SF Mono, Menlo, Monaco, monospace'
    return 'JetBrains Mono, DejaVu Sans Mono, Noto Sans Mono, monospace'
