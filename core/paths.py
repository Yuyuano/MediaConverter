"""运行时路径工具

硬约束：所有产物（历史记录、日志、临时文件）默认留在程序目录内。
唯一的例外是**程序目录不可写**时（例如 Linux 发行版装到 ``/usr``、
macOS 装到 ``/Applications``、AppImage 挂载为只读），此时回落到用户数据目录，
否则程序启动即因 ``mkdir`` 失败而崩溃。
"""

import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

from . import platform_compat as pc

logger = logging.getLogger('MediaConverter')

#: 用户数据目录下的子目录名（回落时使用）
APP_DIR_NAME = 'MediaConverter'

_data_root_cache: Optional[Path] = None


def program_dir() -> Path:
    """程序所在目录（frozen 打包时为可执行文件所在目录）。"""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def user_data_dir() -> Path:
    """
    当前平台的用户数据目录（程序目录不可写时的回落位置）

    Returns:
        Path: Windows ``%LOCALAPPDATA%\\MediaConverter``；
        macOS ``~/Library/Application Support/MediaConverter``；
        其它 ``$XDG_DATA_HOME/MediaConverter``（默认 ``~/.local/share``）
    """
    if pc.IS_WINDOWS:
        base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
    elif pc.IS_MACOS:
        base = str(Path.home() / 'Library' / 'Application Support')
    else:
        base = os.environ.get('XDG_DATA_HOME') or str(Path.home() / '.local' / 'share')
    return Path(base) / APP_DIR_NAME


def _ensure_writable(directory: Path) -> bool:
    """
    判断目录是否可创建且可写（真正写一个探针文件，避免只读挂载误判）

    Args:
        directory: 目标目录

    Returns:
        bool: True 表示可用于写入运行时数据
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / '.write_probe'
        probe.write_text('', encoding='utf-8')
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def data_root() -> Path:
    """
    运行时数据根目录（程序目录优先，不可写时回落用户数据目录）

    结果会缓存，避免每次调用都做写探针。

    Returns:
        Path: 数据根目录（``history/`` 与 ``tmp/`` 都建在它下面）
    """
    global _data_root_cache
    if _data_root_cache is not None:
        return _data_root_cache

    root = program_dir()
    if _ensure_writable(root):
        _data_root_cache = root
        return root

    fallback = user_data_dir()
    if _ensure_writable(fallback):
        logger.warning('程序目录不可写，运行时数据改存用户目录: %s', fallback)
        _data_root_cache = fallback
        return fallback

    tmp_fallback = Path(tempfile.gettempdir()) / APP_DIR_NAME
    if _ensure_writable(tmp_fallback):
        logger.warning('程序目录与用户目录均不可写，运行时数据改存临时目录: %s', tmp_fallback)
        _data_root_cache = tmp_fallback
        return tmp_fallback

    # 最后兜底：仍返回程序目录，让上层报出真实错误
    _data_root_cache = root
    return root


def reset_cache() -> None:
    """清空路径缓存（测试用）"""
    global _data_root_cache
    _data_root_cache = None


def override_data_root(directory) -> Path:
    """把运行时数据根目录钉到指定位置（测试 / 冒烟脚本用）。

    与 ``reset_cache`` 配对使用；业务代码不应调用。
    """
    global _data_root_cache
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    _data_root_cache = target
    return target


def history_dir() -> Path:
    """
    历史记录目录（``<数据根>/history``，不存在时创建）

    Returns:
        Path: 目录路径
    """
    d = data_root() / 'history'
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.warning('创建历史目录失败: %s', d)
    return d


def tmp_dir() -> Path:
    """
    项目内临时目录（创建于首次调用），替代系统 ``%TEMP%``

    程序目录不可写时跟随 :func:`data_root` 回落，最后才用系统临时目录。

    Returns:
        Path: 目录路径
    """
    d = data_root() / 'tmp'
    try:
        d.mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        pass
    fallback = history_dir()
    if _ensure_writable(fallback):
        return fallback
    return Path(tempfile.gettempdir())
