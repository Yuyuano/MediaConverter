#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFmpeg 来源探测与安装指引（本机优先，内置兜底）

获取优先级（从高到低）：

1. 显式配置的 ``FFMPEG_PATH`` 环境变量（便于自定义路径与测试）；
2. **本机已安装**的 FFmpeg：``PATH`` 与各平台常见位置
   （Windows：WinGet Links / WinGet 包目录 / Scoop / Chocolatey / ``C:\\ffmpeg\\bin``；
   macOS：``/opt/homebrew/bin``、``/usr/local/bin``、MacPorts；
   Linux：``/usr/bin``、``/usr/local/bin``、``/snap/bin`` 等，
   具体目录见 :func:`core.platform_compat.system_ffmpeg_dirs`）；
3. **打包内置**的 FFmpeg：程序目录、``ffmpeg/`` 子目录、PyInstaller
   ``_MEIPASS``（GUI 与 TUI 打包产物都适用）；
4. 以上都没有 → **Windows** 询问是否用 ``winget`` 自动安装；macOS / Linux
   只给出包管理器安装命令提示（``brew install ffmpeg`` / ``sudo apt install ffmpeg`` 等）。
   询问**只弹一次**，状态持久化在 ``history/ffmpeg_setup.json``。

本模块只做业务，无 UI 依赖：TUI 弹窗与 GUI 对话框都只是调用这里的函数，
安装过程中的输出通过 ``on_log`` 回调交给各自的日志面板。
"""

import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import platform_compat as pc
from .atomic import atomic_write_text
from .paths import history_dir, program_dir

logger = logging.getLogger('MediaConverter')

# 可执行名（Windows 带 .exe；其它平台不带），由跨平台兼容层统一提供
FFMPEG_EXE = pc.FFMPEG_EXE
FFPROBE_EXE = pc.FFPROBE_EXE

# 本机安装源（优先）与打包内置源（兜底）
SOURCE_ENV = 'env'
SOURCE_SYSTEM = 'system'
SOURCE_BUNDLED = 'bundled'

# 询问状态文件名（持久化在 history/ 下）
STATE_FILE_NAME = 'ffmpeg_setup.json'

# winget 安装目标：Gyan.FFmpeg 是官方常用构建（含 ffmpeg.exe + ffprobe.exe）
WINGET_PACKAGE_ID = 'Gyan.FFmpeg'
WINGET_INSTALL_TIMEOUT = 1800

# winget 安装完成前本进程的 PATH 不会更新；需直接探测这些目录
# （仅 Windows 有意义；环境变量缺失时返回空，绝不把空字符串拼成相对路径）
def _localappdata_dir() -> Optional[Path]:
    """``%LOCALAPPDATA%`` 对应的绝对目录；缺失 / 为空时返回 None（不拼相对路径）。"""
    raw = os.environ.get('LOCALAPPDATA', '').strip()
    return Path(raw) if raw else None


def winget_link_dirs() -> List[Path]:
    """winget 的 Links 目录候选（仅 Windows 有意义；缺失环境变量时跳过）。"""
    if not pc.IS_WINDOWS:
        return []
    dirs: List[Path] = []
    local = _localappdata_dir()
    if local is not None:
        dirs.append(local / 'Microsoft' / 'WinGet' / 'Links')
    program_files = os.environ.get('ProgramFiles', '').strip()
    if program_files:
        dirs.append(Path(program_files) / 'WinGet' / 'Links')
    return dirs


def winget_package_dir() -> Optional[Path]:
    """winget 包目录（``%LOCALAPPDATA%\\Microsoft\\WinGet\\Packages``）；缺失返回 None。"""
    if not pc.IS_WINDOWS:
        return None
    local = _localappdata_dir()
    if local is None:
        return None
    return local / 'Microsoft' / 'WinGet' / 'Packages'


def _is_ffmpeg_file(path: Path) -> bool:
    """
    判断路径是否为真实存在的 FFmpeg 可执行文件

    Args:
        path: 候选路径

    Returns:
        bool: 是否存在且为文件
    """
    try:
        return path.is_file()
    except OSError:
        return False


def _first_existing(paths) -> Optional[str]:
    """
    返回第一个存在的候选路径

    Args:
        paths: 候选路径序列

    Returns:
        Optional[str]: 存在的路径；都不存在返回 None
    """
    for path in paths:
        if path is None:
            continue
        if _is_ffmpeg_file(Path(path)):
            return str(path)
    return None


def bundled_candidates() -> List[str]:
    """
    打包内置 FFmpeg 的候选路径（程序目录 / ffmpeg 子目录 / PyInstaller 临时目录）

    Returns:
        List[str]: 候选路径
    """
    roots: List[Path] = []
    try:
        roots.append(program_dir())
    except OSError:
        pass
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        roots.append(Path(meipass))
    candidates: List[str] = []
    for root in roots:
        candidates.append(str(root / FFMPEG_EXE))
        candidates.append(str(root / 'ffmpeg' / FFMPEG_EXE))
    return candidates


def system_candidates() -> List[str]:
    """
    本机已安装 FFmpeg 的候选路径（PATH + 各平台包管理器常见位置）

    Returns:
        List[str]: 候选路径（按可信度排序）
    """
    candidates: List[str] = []

    # PATH（最标准，三个平台通用）
    which = shutil.which('ffmpeg')
    if which:
        candidates.append(which)
    if pc.IS_WINDOWS:
        which_exe = shutil.which(FFMPEG_EXE)
        if which_exe:
            candidates.append(which_exe)

    # 各平台常见安装目录（Windows: WinGet / Scoop / Chocolatey / C:\ffmpeg；
    # macOS: Homebrew / MacPorts；Linux: /usr/bin /usr/local/bin /snap/bin …）
    for directory in pc.system_ffmpeg_dirs():
        candidates.append(str(directory / FFMPEG_EXE))

    # WinGet：各版本包目录（只建包目录、没有 Links 时也能立刻找到）
    try:
        package_dir = winget_package_dir()
        if package_dir is not None and package_dir.is_dir():
            for pattern in ('*/ffmpeg*/bin/' + FFMPEG_EXE, '*/*/bin/' + FFMPEG_EXE):
                candidates.extend(str(p) for p in package_dir.glob(pattern))
    except OSError:
        pass

    # 去重并保持顺序（Windows 大小写不敏感，POSIX 保持原样比较）
    # 先过滤相对路径：LOCALAPPDATA 等环境变量为空时，Path('') 拼接或相对 PATH
    # 项会相对进程 CWD 解析（从下载目录启动时可能命中任意同名文件）。
    candidates = [candidate for candidate in candidates if os.path.isabs(candidate)]
    seen = set()
    unique: List[str] = []
    for candidate in candidates:
        key = os.path.normcase(candidate)
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    return unique


def env_candidate() -> Optional[str]:
    """
    读取 FFMPEG_PATH 环境变量指向的 ffmpeg

    既支持指向目录（``.../ffmpeg/bin``），也支持直接指向可执行文件。

    Returns:
        Optional[str]: 存在的路径；未配置/不存在返回 None
    """
    raw = os.environ.get('FFMPEG_PATH', '').strip()
    if not raw:
        return None
    path = Path(raw)
    if path.is_dir():
        path = path / FFMPEG_EXE
    return str(path) if _is_ffmpeg_file(path) else None


def candidate_paths() -> List[str]:
    """
    按优先级返回全部 FFmpeg 候选路径（env → 本机 → 内置）

    Returns:
        List[str]: 候选路径
    """
    ordered: List[str] = []
    env_path = env_candidate()
    if env_path:
        ordered.append(env_path)
    ordered.extend(system_candidates())
    ordered.extend(bundled_candidates())
    seen = set()
    unique: List[str] = []
    for candidate in ordered:
        key = os.path.normcase(candidate)
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    return unique


def find_ffprobe_near(ffmpeg_path: Optional[str]) -> Optional[str]:
    """
    查找与 FFmpeg 配套的 ffprobe（先同目录，再 PATH）

    Args:
        ffmpeg_path: ffmpeg 可执行文件路径

    Returns:
        Optional[str]: ffprobe 路径；找不到返回 None
    """
    if ffmpeg_path:
        sibling = Path(ffmpeg_path).parent / FFPROBE_EXE
        if _is_ffmpeg_file(sibling):
            return str(sibling)
    return shutil.which('ffprobe')


def detect_ffmpeg() -> Dict:
    """
    探测当前可用的 FFmpeg 及其来源（不执行 ffmpeg，仅检查文件存在）

    Returns:
        Dict: ``path`` / ``source``（env/system/bundled/None）/ ``ffprobe`` /
        ``winget``（Windows 包管理器可用）/ ``install_hint``（是否有安装指引）
    """
    env_path = env_candidate()
    if env_path:
        return _describe(env_path, SOURCE_ENV)

    system = _first_existing(system_candidates())
    if system:
        return _describe(system, SOURCE_SYSTEM)

    bundled = _first_existing(bundled_candidates())
    if bundled:
        return _describe(bundled, SOURCE_BUNDLED)

    return {
        'path': None,
        'source': None,
        'ffprobe': shutil.which('ffprobe'),
        'winget': winget_available(),
        'install_hint': install_hint_available(),
    }


def _describe(path: str, source: str) -> Dict:
    """
    组装探测结果

    Args:
        path: ffmpeg 路径
        source: 来源标识

    Returns:
        Dict: 探测结果
    """
    return {
        'path': path,
        'source': source,
        'ffprobe': find_ffprobe_near(path),
        'winget': winget_available(),
        'install_hint': install_hint_available(),
    }


def winget_available() -> bool:
    """
    本机是否可用 winget（Windows 包管理器）

    Returns:
        bool: True 表示可执行 ``winget``
    """
    if not pc.IS_WINDOWS:
        return False
    return winget_executable() is not None


def _winget_absolute_candidates() -> List[Path]:
    """系统管理的 winget 可执行文件候选（优先于 PATH 解析）。"""
    candidates: List[Path] = []
    local = _localappdata_dir()
    if local is not None:
        candidates.append(local / 'Microsoft' / 'WindowsApps' / 'winget.exe')
    program_files = os.environ.get('ProgramFiles', '').strip()
    if program_files:
        candidates.append(Path(program_files) / 'WindowsApps' / 'winget.exe')
    return candidates


def _is_managed_winget_path(path: str) -> bool:
    """PATH 回退得到的 winget 是否位于系统管理的 WindowsApps / WinGet 目录。

    只接受 ``...\\WindowsApps\\...`` 或 ``...\\WinGet\\Links\\...``，防止被污染的
    PATH 把任意目录里的同名 ``winget.exe`` 当成包管理器执行（PATH 劫持）。
    """
    try:
        parts = [part.lower() for part in Path(path).resolve().parts]
    except OSError:
        parts = [part.lower() for part in Path(path).parts]
    if 'windowsapps' in parts:
        return True
    return any(
        part == 'winget' and index + 1 < len(parts) and parts[index + 1] == 'links'
        for index, part in enumerate(parts))


def winget_executable() -> Optional[str]:
    """解析 winget 可执行文件：优先 ``WindowsApps\\winget.exe`` 绝对路径，再 PATH。

    PATH 回退只接受系统管理的 ``WindowsApps`` / ``WinGet\\Links`` 路径；
    其它位置的同名可执行文件一律忽略并记警告（防 PATH 劫持）。

    Returns:
        Optional[str]: winget 路径；不可用 / 不受信任时返回 None
    """
    if not pc.IS_WINDOWS:
        return None
    for candidate in _winget_absolute_candidates():
        if _is_ffmpeg_file(candidate):
            return str(candidate)
    found = shutil.which('winget') or shutil.which('winget.exe')
    if not found:
        return None
    if _is_managed_winget_path(found):
        return found
    logger.warning("忽略不受信任的 winget 路径（不在 WindowsApps / WinGet 目录）: %s", found)
    return None


def install_supported() -> bool:
    """
    是否支持「应用内自动安装」FFmpeg

    仅 Windows + winget 支持（Linux/macOS 的 apt/brew 需要用户自己的
    终端环境与 sudo 交互，程序内不代跑）。

    Returns:
        bool: True 表示可以一键自动安装
    """
    return pc.IS_WINDOWS and winget_available()


def install_hint_available() -> bool:
    """
    是否有可展示给用户的安装指引（决定缺失 FFmpeg 时是否弹一次提示）

    Windows 依赖 winget；macOS / Linux 总有包管理器命令或手动下载指引。

    Returns:
        bool: True 表示有指引可展示
    """
    if pc.IS_WINDOWS:
        return winget_available()
    return True


def install_command_text() -> str:
    """
    可复制的 FFmpeg 安装命令（无包管理器时为空串）

    Returns:
        str: 形如 ``brew install ffmpeg`` / ``sudo apt-get install -y ffmpeg``
    """
    command = pc.ffmpeg_install_command()
    return ' '.join(command)


def install_hint(language: Optional[str] = None) -> str:
    """
    面向用户的 FFmpeg 安装提示（纯文本，供 GUI/TUI 展示）

    Args:
        language: ``zh`` / ``en``；默认取系统界面语言

    Returns:
        str: 提示文本
    """
    return pc.ffmpeg_install_hint(language or pc.user_language())


def winget_install_command(executable: Optional[str] = None) -> List[str]:
    """
    生成 winget 安装 FFmpeg 的命令行

    ``--accept-package-agreements/--accept-source-agreements`` 用于非交互
    安装；``--silent`` 减少进度输出对日志面板的干扰；``--source winget`` 固定
    只用官方 winget 源（避免已添加的第三方源提供同名包）。

    Args:
        executable: winget 可执行文件路径；缺省用裸名 ``winget``（展示 / 测试用；
            实际安装走 :func:`winget_executable` 解析出的绝对路径）

    Returns:
        List[str]: 命令参数
    """
    return [
        str(executable or 'winget'), 'install',
        '--id', WINGET_PACKAGE_ID,
        '--exact',
        '--source', 'winget',
        '--accept-package-agreements',
        '--accept-source-agreements',
        '--silent',
        '--disable-interactivity',
    ]


def _taskkill_executable() -> Optional[str]:
    """定位系统 taskkill（绝对路径优先；找不到返回 None）。"""
    for env_name in ('SystemRoot', 'WINDIR'):
        root = os.environ.get(env_name, '').strip()
        if root:
            candidate = Path(root) / 'System32' / 'taskkill.exe'
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
    try:
        found = shutil.which('taskkill.exe') or shutil.which('taskkill')
    except OSError:
        return None
    if found and Path(found).is_absolute():
        return found
    return None


def _terminate_process_tree(process) -> None:
    """终止 winget 及其拉起的子进程（如 msiexec）；失败回退到 kill 直接子进程。"""
    if process is None:
        return
    pid = getattr(process, 'pid', None)
    if pc.IS_WINDOWS and isinstance(pid, int) and pid > 0:
        taskkill = _taskkill_executable()
        if taskkill:
            try:
                subprocess.run(
                    [taskkill, '/PID', str(pid), '/T', '/F'],
                    capture_output=True, text=True, timeout=15,
                    **pc.no_window_kwargs())
                return
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("taskkill 终止 winget 进程树失败: %s", exc)
    try:
        process.kill()
    except (OSError, ValueError):
        pass


def _winget_launch_kwargs() -> Dict[str, object]:
    """启动 winget 的 Popen 关键字：无窗口 + 新进程组（便于整棵树收尸）。"""
    kwargs: Dict[str, object] = dict(pc.no_window_kwargs())
    if pc.IS_WINDOWS:
        flags = int(kwargs.get('creationflags', 0) or 0)
        kwargs['creationflags'] = flags | int(
            getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    return kwargs


def install_ffmpeg_via_winget(
    on_log: Optional[Callable[[str], None]] = None,
    timeout: int = WINGET_INSTALL_TIMEOUT,
    cancel: Optional[threading.Event] = None,
) -> bool:
    """
    通过 winget 安装 FFmpeg（阻塞，必须在后台线程调用）

    Args:
        on_log: 日志行回调（可选），用于把 winget 输出送到 UI 日志面板
        timeout: 超时秒数（覆盖整个安装过程，含输出读取；超时后收割进程树）
        cancel: 取消事件；置位后终止 winget 并返回 False

    Returns:
        bool: winget 返回码为 0 **且** 能重新探测到 FFmpeg 才视为成功
    """
    def log(message: str) -> None:
        """转发一行日志"""
        logger.info('winget: %s', message)
        if on_log is not None:
            try:
                on_log(message)
            except Exception:  # noqa: BLE001 - 日志回调失败不影响安装
                pass

    if not winget_available():
        log('未找到 winget，无法自动安装 FFmpeg')
        return False

    executable = winget_executable()
    if not executable:
        log('未找到可用的 winget 可执行文件，无法自动安装 FFmpeg')
        return False
    command = winget_install_command(executable)
    log('执行: ' + ' '.join(command))
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            errors='replace',
            **_winget_launch_kwargs(),
        )
    except (OSError, ValueError) as exc:
        log(f'启动 winget 失败: {exc}')
        return False

    # 输出由独立线程读入队列：主线程用带超时的 queue.get 轮询，这样「读管道阻塞」
    # 不会再让 timeout 失效；队列里收到 None 表示输出结束。
    lines: "queue.Queue[Optional[str]]" = queue.Queue()

    def _pump() -> None:
        try:
            stream = process.stdout
            if stream is not None:
                for line in stream:
                    lines.put(line)
        except (OSError, ValueError) as exc:
            logger.debug("读取 winget 输出失败: %s", exc)
        finally:
            lines.put(None)

    reader = threading.Thread(target=_pump, name='winget-output', daemon=True)
    reader.start()

    deadline = time.monotonic() + max(0.0, float(timeout))
    returncode: Optional[int] = None
    cancelled = False
    timed_out = False
    try:
        while True:
            if cancel is not None and cancel.is_set():
                cancelled = True
                log('已请求取消 winget 安装，正在终止进程树')
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            try:
                line = lines.get(timeout=min(0.2, remaining))
            except queue.Empty:
                continue
            if line is None:
                break
            text = line.strip()
            if text:
                log(text)
        if cancelled or timed_out:
            _terminate_process_tree(process)
            try:
                returncode = process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                returncode = None
        else:
            try:
                returncode = process.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate_process_tree(process)
                try:
                    returncode = process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    returncode = None
            except OSError as exc:
                log(f'等待 winget 结束失败: {exc}')
                _terminate_process_tree(process)
                returncode = None
    finally:
        # 失败 / 异常路径也收割进程树，绝不留孤儿 msiexec
        try:
            if process.poll() is None:
                _terminate_process_tree(process)
                try:
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        except (OSError, ValueError):
            pass
        # 关闭管道，唤醒可能仍在阻塞读取的输出线程
        stream = getattr(process, 'stdout', None)
        if stream is not None and hasattr(stream, 'close'):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        reader.join(timeout=1.0)

    if cancelled:
        log('已取消 winget 安装')
        return False
    if timed_out:
        log(f'winget 安装超时（{timeout}s），已终止并清理进程树')
        return False
    if returncode != 0:
        log(f'winget 返回码 {returncode}，安装失败')
        return False
    log('winget 安装完成，正在复核 FFmpeg 是否可用')
    try:
        detected = detect_ffmpeg()
    except OSError as exc:
        log(f'复核 FFmpeg 探测失败: {exc}')
        return False
    path = detected.get('path') if isinstance(detected, dict) else None
    if not path:
        log('winget 返回成功但未探测到 FFmpeg，请重启程序或手动设置 FFMPEG_PATH')
        return False
    log(f'FFmpeg 已就绪: {path}')
    return True


def state_file() -> Path:
    """
    询问状态文件路径（``history/ffmpeg_setup.json``）

    Returns:
        Path: 状态文件路径
    """
    return history_dir() / STATE_FILE_NAME


def load_prompt_state() -> Dict:
    """
    读取「是否已询问过安装」的状态

    Returns:
        Dict: 至少包含 ``asked``（bool）与 ``choice``（str）
    """
    path = state_file()
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {'asked': False, 'choice': ''}


def save_prompt_state(state: Dict) -> None:
    """
    保存询问状态（原子写入，失败只记日志）

    Args:
        state: 状态字典
    """
    path = state_file()
    try:
        atomic_write_text(
            path, json.dumps(state, ensure_ascii=False, indent=2))
    except OSError:
        logger.warning('保存 ffmpeg 安装询问状态失败', exc_info=True)


def mark_prompted(choice: str) -> Dict:
    """
    记录「已询问过」，避免重复提醒（安装询问只提醒一次）

    Args:
        choice: ``asked`` / ``installed`` / ``skipped`` / ``failed``

    Returns:
        Dict: 更新后的状态
    """
    state = load_prompt_state()
    state['asked'] = True
    state['choice'] = str(choice)
    state['at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    save_prompt_state(state)
    return state


def reset_prompt_state() -> None:
    """删除询问状态（测试与「重新询问」场景使用）"""
    try:
        state_file().unlink(missing_ok=True)
    except OSError:
        pass


def should_prompt_install() -> bool:
    """
    是否需要弹一次「FFmpeg 缺失」提示

    条件：本机与内置都没有 FFmpeg、有可展示的安装指引（Windows: winget；
    macOS/Linux: 包管理器命令）、且从未询问过。

    Returns:
        bool: True 表示应该弹一次安装询问
    """
    detected = detect_ffmpeg()
    if detected.get('path'):
        return False
    if not (detected.get('winget') or detected.get('install_hint')):
        return False
    return not bool(load_prompt_state().get('asked'))


def describe_unavailable() -> str:
    """
    没有 FFmpeg 时的排查提示（给 UI 显示，中文）

    Returns:
        str: 提示文本
    """
    if pc.IS_WINDOWS:
        if winget_available():
            return ('未找到 FFmpeg，可执行：'
                    f'winget install --id {WINGET_PACKAGE_ID} -e')
        return ('未找到 FFmpeg。请把 '
                f'{pc.FFMPEG_EXE} 放到程序目录，或用包管理器安装后设置 FFMPEG_PATH。')
    hint = pc.ffmpeg_install_hint('zh')
    return (f'{hint}\n也可把 ffmpeg 放到程序目录（或 ffmpeg/ 子目录），'
            '或设置 FFMPEG_PATH 指向可执行文件。')
