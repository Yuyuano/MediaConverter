"""运行时路径工具

硬约束：所有产物（历史记录、日志、临时文件）默认留在程序目录内。
唯一的例外是**程序目录不可写**时（例如 Linux 发行版装到 ``/usr``、
macOS 装到 ``/Applications``、AppImage 挂载为只读），此时回落到用户数据目录；
用户数据目录也不可写时才使用系统临时目录下**本进程独占（0700）**的私有目录，
绝不直接返回共享的 ``/tmp`` 根目录。
"""

import logging
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional, Union

from . import platform_compat as pc

logger = logging.getLogger('MediaConverter')

#: 用户数据目录下的子目录名（回落时使用）
APP_DIR_NAME = 'MediaConverter'

#: 启动清理：``tmp/`` 下允许自动清理的残留目录（白名单，只碰这两处）
STALE_TMP_SUBDIRS = ('subs', 'sprites')
#: 残留保留时长（秒）：默认 24 小时
STALE_TMP_MAX_AGE_SECONDS = 24 * 60 * 60

#: Windows 下绝对路径达到该长度时改用 ``\\?\`` 扩展前缀（仅用于直接文件 I/O）
WINDOWS_EXTENDED_PATH_THRESHOLD = 230

_data_root_cache: Optional[Path] = None
_temp_fallback_cache: Optional[Path] = None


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

    探针用 ``mkstemp`` 独占创建，不覆盖 / 跟随目录里已有的同名文件或符号链接。

    Args:
        directory: 目标目录

    Returns:
        bool: True 表示可用于写入运行时数据
    """
    try:
        io_dir = extended_path(directory)
        io_dir.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix='.write_probe.', dir=str(io_dir))
        os.close(fd)
        os.unlink(probe)
        return True
    except OSError:
        return False


def _is_safe_existing_private_dir(directory: Path) -> bool:
    """已有的临时回落目录是否可信：普通目录（非符号链接 / 联接点）、属主正确、非组/他人可写。"""
    try:
        info = os.lstat(directory)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return False
    checker = getattr(directory, 'is_junction', None)
    if callable(checker):
        try:
            if checker():
                return False
        except OSError:
            return False
    if not pc.IS_WINDOWS:
        geteuid = getattr(os, 'geteuid', None)
        if geteuid is not None and info.st_uid != geteuid():
            return False
        if info.st_mode & 0o022:
            return False
    return True


def _private_temp_root() -> Optional[Path]:
    """系统临时目录下的应用私有回落目录（进程内缓存；绝不返回共享临时根目录）。

    优先复用旧版固定的 ``<temp>/MediaConverter``（仅当属主 / 权限 / 非符号链接
    校验通过）；不存在或不安全时用 ``tempfile.mkdtemp`` 创建独占（0700）目录。
    已存在但不安全的目录只告警忽略，不删除。
    """
    global _temp_fallback_cache
    cached = _temp_fallback_cache
    if cached is not None and cached.is_dir():
        return cached

    temp_root = Path(tempfile.gettempdir())
    legacy = temp_root / APP_DIR_NAME
    try:
        legacy_exists = os.path.lexists(legacy)
    except OSError:
        legacy_exists = False
    if legacy_exists:
        if _is_safe_existing_private_dir(legacy) and _ensure_writable(legacy):
            _temp_fallback_cache = legacy
            return legacy
        logger.warning('系统临时目录下的既有应用目录不可信或不可写，已忽略（不删除）: %s', legacy)

    try:
        created = Path(tempfile.mkdtemp(prefix=f'{APP_DIR_NAME}-', dir=str(temp_root)))
    except OSError as exc:
        logger.error('创建应用私有临时目录失败: %s', exc)
        return None
    _temp_fallback_cache = created
    return created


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

    private = _private_temp_root()
    if private is not None and _ensure_writable(private):
        logger.warning('程序目录与用户目录均不可写，运行时数据改存应用私有临时目录: %s', private)
        _data_root_cache = private
        return private

    # 最后兜底：仍返回程序目录，让上层报出真实错误
    _data_root_cache = root
    return root


def reset_cache() -> None:
    """清空路径缓存（测试用）"""
    global _data_root_cache, _temp_fallback_cache
    _data_root_cache = None
    _temp_fallback_cache = None


def override_data_root(directory) -> Path:
    """把运行时数据根目录钉到指定位置（测试 / 冒烟脚本用）。

    与 ``reset_cache`` 配对使用；业务代码不应调用。``tmp_dir()`` 会跟随该根目录
    并在其下创建 ``tmp/``。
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
        extended_path(d).mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.warning('创建历史目录失败: %s', d)
    return d


def tmp_dir() -> Path:
    """
    项目内临时目录（创建于首次调用），替代系统 ``%TEMP%``

    程序目录不可写时跟随 :func:`data_root` 回落；``<数据根>/tmp`` 建不出来时退到
    ``history/``；仍不可写时使用应用私有临时目录（``mkdtemp`` / 校验过的旧目录），
    不会直接返回共享的系统临时目录根。

    Returns:
        Path: 目录路径
    """
    d = data_root() / 'tmp'
    try:
        extended_path(d).mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        pass
    fallback = history_dir()
    if _ensure_writable(fallback):
        return fallback
    private = _private_temp_root()
    if private is not None:
        candidate = private / 'tmp'
        if _ensure_writable(candidate):
            return candidate
        if _ensure_writable(private):
            return private
    logger.error('无法创建临时目录，退回历史目录: %s', fallback)
    return fallback


# ---------------------------------------------------------------- 安全辅助

def extended_path(path: Union[str, os.PathLike]) -> Path:
    """返回适合底层文件 I/O 的路径；Windows 长路径加 ``\\\\?\\`` 扩展前缀。

    仅用于直接文件 I/O（:mod:`core.atomic` 的读写 / 文件锁）。**不要**传给
    FFmpeg 参数、Qt / Textual 控件或展示给用户：``\\\\?\\`` 前缀会被命令行 /
    URL 解析器误读；其它平台原样返回 ``Path``。
    """
    target = Path(path)
    if not pc.IS_WINDOWS:
        return target
    try:
        text = os.path.abspath(str(target))
    except OSError:
        return target
    if text.startswith('\\\\?\\'):
        return Path(text)
    if len(text) < WINDOWS_EXTENDED_PATH_THRESHOLD:
        return target
    if text.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + text[2:])
    return Path('\\\\?\\' + text)


def _within(path: Path, root: Path) -> bool:
    """路径解析后是否在 root 内（大小写不敏感平台做 normcase 兜底）。"""
    try:
        path.relative_to(root)
        return True
    except ValueError:
        pass
    root_norm = os.path.normcase(str(root)).rstrip('\\/')
    path_norm = os.path.normcase(str(path))
    return path_norm == root_norm or path_norm.startswith(root_norm + os.sep)


def is_within_directory(path: Union[str, os.PathLike],
                        root: Union[str, os.PathLike]) -> bool:
    """``path`` 解析（展开符号链接 / 联接点）后是否位于 ``root`` 之内。"""
    try:
        resolved_root = Path(root).resolve()
        resolved_path = Path(path).resolve()
    except (OSError, ValueError):
        return False
    return _within(resolved_path, resolved_root)


def _path_is_junction(path: Path) -> bool:
    checker = getattr(path, 'is_junction', None)
    if not callable(checker):
        return False
    try:
        return bool(checker())
    except OSError:
        return False


def _entry_is_link(entry) -> bool:
    """``os.DirEntry`` 是否为符号链接 / NTFS 联接点（不跟随）。"""
    if entry.is_symlink():
        return True
    checker = getattr(entry, 'is_junction', None)
    if callable(checker):
        try:
            return bool(checker())
        except OSError:
            return False
    return False


def _remove_tree_within(current: Path, root: Path) -> None:
    """删除 ``root`` 内的目录树；不跟随符号链接 / 联接点，越界只告警不删。"""
    try:
        entries = list(os.scandir(current))
    except OSError as exc:
        logger.warning('扫描待清理目录失败: %s (%s)', current, exc)
        return
    for entry in entries:
        entry_path = Path(entry.path)
        try:
            if _entry_is_link(entry):
                _unlink_link(entry, entry_path)
                continue
            if entry.is_dir(follow_symlinks=False):
                resolved = entry_path.resolve()
                if not _within(resolved, root):
                    logger.warning('拒绝清理 tmp 之外的目录: %s', resolved)
                    continue
                _remove_tree_within(entry_path, root)
            else:
                os.unlink(entry.path)
        except (OSError, ValueError) as exc:
            logger.warning('删除临时残留失败: %s (%s)', entry_path, exc)
    try:
        os.rmdir(current)
    except OSError as exc:
        logger.warning('删除临时残留目录失败: %s (%s)', current, exc)


def _unlink_link(entry, entry_path: Path) -> None:
    """只删除链接本身（不跟随目标）；NTFS 联接点用 ``rmdir`` 移除。"""
    checker = getattr(entry, 'is_junction', None)
    if callable(checker):
        try:
            if checker():
                os.rmdir(entry_path)
                return
        except OSError:
            pass
    try:
        os.unlink(entry_path)
    except OSError:
        os.rmdir(entry_path)


def _is_safe_tmp_subdir(directory: Path, resolved_root: Path) -> bool:
    """``tmp/subs`` / ``tmp/sprites`` 必须是 tmp 根内的真实目录（非链接）。"""
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning('无法检查临时残留目录: %s (%s)', directory, exc)
        return False
    if stat.S_ISLNK(info.st_mode) or _path_is_junction(directory):
        logger.warning('跳过符号链接 / 联接点临时目录: %s', directory)
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    try:
        resolved = directory.resolve()
    except (OSError, ValueError) as exc:
        logger.warning('临时残留目录无法解析: %s (%s)', directory, exc)
        return False
    if not _within(resolved, resolved_root):
        logger.warning('拒绝清理 tmp 之外的目录: %s', resolved)
        return False
    return True


def cleanup_stale_tmp(tmp_root: Optional[Union[str, os.PathLike]] = None, *,
                      max_age_seconds: float = STALE_TMP_MAX_AGE_SECONDS,
                      now: Optional[float] = None) -> List[Path]:
    """清理 ``tmp/subs`` 与 ``tmp/sprites`` 下超过保留时长的残留。

    安全约束：

    * 只处理 :data:`STALE_TMP_SUBDIRS` 白名单内的子目录，其它 ``tmp/`` 内容不碰；
    * 跳过符号链接 / NTFS 联接点；条目 ``resolve()`` 后必须仍在 tmp 根内，
      越界只告警不删除；目录树递归删除时同样不跟随链接；
    * 只删除修改时间早于 ``now - max_age_seconds`` 的条目（目录按自身 mtime，
      保守处理：近期有改动的目录不会被删）；
    * 任何失败只告警，不向调用方抛异常。

    启动时由入口（GUI / TUI）调用一次；不自动挂到 :func:`tmp_dir`，避免库调用方
    与测试在任意时刻触发删除。

    Args:
        tmp_root: 临时目录根；默认 :func:`tmp_dir`（测试可注入）
        max_age_seconds: 保留时长（秒），默认 24 小时
        now: 当前时间（epoch 秒），默认 ``time.time()``（测试可注入）

    Returns:
        List[Path]: 实际删除的条目路径
    """
    root = Path(tmp_root) if tmp_root is not None else tmp_dir()
    removed: List[Path] = []
    try:
        resolved_root = root.resolve()
    except (OSError, ValueError) as exc:
        logger.warning('临时目录无法解析，跳过残留清理: %s (%s)', root, exc)
        return removed
    current = time.time() if now is None else float(now)
    try:
        cutoff = current - float(max_age_seconds)
    except (TypeError, ValueError):
        logger.warning('临时残留清理阈值非法，跳过: %r', max_age_seconds)
        return removed

    for subdir_name in STALE_TMP_SUBDIRS:
        directory = resolved_root / subdir_name
        if not _is_safe_tmp_subdir(directory, resolved_root):
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            logger.warning('扫描临时残留目录失败: %s (%s)', directory, exc)
            continue
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                if _entry_is_link(entry):
                    logger.warning('跳过符号链接 / 联接点临时残留: %s', entry_path)
                    continue
                info = entry.stat(follow_symlinks=False)
                if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                    continue
                if info.st_mtime > cutoff:
                    continue
                resolved = entry_path.resolve()
                if not _within(resolved, resolved_root):
                    logger.warning('拒绝清理 tmp 之外的临时残留: %s', resolved)
                    continue
                if stat.S_ISDIR(info.st_mode):
                    _remove_tree_within(entry_path, resolved_root)
                    if entry_path.exists():
                        continue
                else:
                    resolved.unlink()
                removed.append(entry_path)
            except (OSError, ValueError) as exc:
                logger.warning('清理临时残留失败: %s (%s)', entry_path, exc)
    if removed:
        logger.info('已清理 %d 项超时临时残留（tmp/%s）',
                    len(removed), '/'.join(STALE_TMP_SUBDIRS))
    return removed
