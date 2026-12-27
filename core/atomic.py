"""原子写文件、安全 JSON 读取与跨进程文件锁的小工具。

* :func:`atomic_write_text`：同目录临时文件 + fsync + ``os.replace``。任何异常
  （包括 ``UnicodeEncodeError`` 等非 ``OSError``）都会清理临时文件；替换前尽量
  恢复目标文件原有权限位（POSIX），新文件默认 0644，不再固定 0600。
* :func:`read_json_limited`：先按字节数上限读取（默认 4 MiB），解析时拒绝
  ``NaN`` / ``Infinity``，并限制嵌套深度、把 ``RecursionError`` 转成
  ``ValueError``。
* :func:`file_lock`：进程内线程锁 + OS 级跨进程排他锁（Windows ``msvcrt`` /
  POSIX ``fcntl.flock``），带超时；用于历史 / 设置 / 预设的读-改-写。

历史记录 / 设置 / 预设 / 更新记录都走这里统一处理。
"""
import contextlib
import errno
import json
import logging
import math
import os
import stat as stat_module
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, Iterator, Optional

from . import platform_compat as pc
from .paths import extended_path

logger = logging.getLogger('MediaConverter')

#: JSON 存储读取上限（4 MiB）；历史 / 设置 / 预设文件正常都远小于此值
MAX_JSON_FILE_BYTES = 4 * 1024 * 1024
#: JSON 最大嵌套深度（正常记录 ≤ 5 层：根对象 → recent → 记录 → options → list）
MAX_JSON_DEPTH = 32
#: 跨线程 + 跨进程文件锁默认超时（秒）
FILE_LOCK_TIMEOUT = 5.0
#: 新建数据文件在 POSIX 下的默认权限位；替换已有文件时沿用原权限位
_DEFAULT_FILE_MODE = 0o644
_LOCK_POLL_INTERVAL = 0.02

#: 进程内按锁文件路径复用的线程锁（不同线程 / 不同实例共享同一把锁）
_inproc_locks_guard = threading.Lock()
_inproc_locks: Dict[str, threading.Lock] = {}


# ---------------------------------------------------------------- 原子写

def _target_mode(target: Path) -> Optional[int]:
    """替换前应赋给临时文件的权限位；``None`` 表示保持 mkstemp 默认（Windows）。"""
    if pc.IS_WINDOWS:
        return None
    try:
        info = os.lstat(target)
    except OSError:
        return _DEFAULT_FILE_MODE
    if not stat_module.S_ISREG(info.st_mode):
        # 目标不存在、是符号链接或特殊文件：替换后是普通文件，按默认权限处理
        return _DEFAULT_FILE_MODE
    return stat_module.S_IMODE(info.st_mode)


def _apply_mode(temp_name: str, mode: Optional[int]) -> None:
    if mode is None:
        return
    try:
        os.chmod(temp_name, mode)
    except OSError as exc:
        logger.warning('调整临时文件权限失败: %s (%s)', temp_name, exc)


def atomic_write_text(path: Path, text: str, encoding: str = 'utf-8') -> None:
    """原子写入文本文件。

    失败（包括编码错误等非 ``OSError`` 异常）时清理临时文件并原样抛出；替换前
    恢复目标原有权限位（POSIX；新文件默认 0644）。Windows 上目标路径过长时
    自动改用 ``\\\\?\\`` 扩展路径完成 I/O，返回值 / 调用方路径不受影响。
    """
    target = Path(path)
    io_target = extended_path(target)
    io_target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f'.{io_target.name}.', suffix='.tmp', dir=str(io_target.parent))
    try:
        try:
            handle = os.fdopen(fd, 'w', encoding=encoding)
        except BaseException:
            # os.fdopen 失败时 fd 仍归我们所有，先关闭再交给外层清理临时文件
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _apply_mode(temp_name, _target_mode(io_target))
        os.replace(temp_name, io_target)
        _fsync_directory(io_target.parent)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _fsync_directory(directory: Path) -> None:
    """POSIX：fsync 目录项；Windows 不支持打开目录，忽略即可"""
    if pc.IS_WINDOWS:
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


# ---------------------------------------------------------------- 安全 JSON 读取

def _reject_json_constant(value: str):
    raise ValueError(f'不允许的 JSON 常量: {value}')


def _parse_finite_float(value: str) -> float:
    """解析 JSON 浮点数并拒绝溢出成 ``inf`` 的字面量（如 ``1e9999``）。"""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f'不允许的非有限数值: {value}')
    return number


def _check_json_depth(value: object, max_depth: int) -> None:
    """迭代检查 JSON 容器嵌套深度（避免递归栈溢出）。"""
    stack = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            if depth >= max_depth:
                raise ValueError(f'JSON 嵌套深度超过上限 {max_depth}')
            stack.extend(
                (child, depth + 1) for child in node.values()
                if isinstance(child, (dict, list)))
        elif isinstance(node, list):
            if depth >= max_depth:
                raise ValueError(f'JSON 嵌套深度超过上限 {max_depth}')
            stack.extend(
                (child, depth + 1) for child in node
                if isinstance(child, (dict, list)))


def read_json_limited(path: Path, *, max_bytes: int = MAX_JSON_FILE_BYTES,
                      max_depth: int = MAX_JSON_DEPTH) -> object:
    """读取并解析 JSON 文件，限制文件大小与嵌套深度，拒绝 ``NaN`` / ``Infinity``。

    先看 ``fstat`` 大小再读取（最多读 ``max_bytes + 1`` 字节，避免文件在 stat 后
    继续增长），UTF-8 解码失败、非法 JSON、非法常量、嵌套过深统一抛
    ``ValueError``，调用方按既有「损坏回退默认」逻辑处理即可。

    Raises:
        OSError: 文件不存在 / 不可读
        ValueError: 不是普通文件、超过大小上限、编码 / JSON 非法或嵌套过深
    """
    target = extended_path(Path(path))
    with open(target, 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat_module.S_ISREG(info.st_mode):
            raise ValueError(f'不是普通文件: {path}')
        if info.st_size > max_bytes:
            raise ValueError(f'JSON 文件过大（{info.st_size} 字节 > {max_bytes}）: {path}')
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f'JSON 文件过大（超过 {max_bytes} 字节）: {path}')
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError(f'JSON 文件不是合法 UTF-8: {exc}') from exc
    try:
        payload = json.loads(
            text,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_float,
        )
    except RecursionError as exc:
        raise ValueError('JSON 嵌套过深') from exc
    _check_json_depth(payload, max_depth)
    return payload


# ---------------------------------------------------------------- 跨进程文件锁

def _lock_key(lock_path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(lock_path)))


def _inproc_lock_for(lock_path: Path) -> threading.Lock:
    """同一锁文件路径在本进程内共享一把线程锁（不同实例 / 线程互斥）。"""
    key = _lock_key(lock_path)
    with _inproc_locks_guard:
        lock = _inproc_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _inproc_locks[key] = lock
        return lock


def _default_lock_path(target: Path) -> Path:
    return target.with_name(f'.{target.name}.lock')


def _is_lock_contention(exc: OSError) -> bool:
    if isinstance(exc, BlockingIOError):
        return True
    if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
        return True
    if pc.IS_WINDOWS:
        return getattr(exc, 'winerror', None) in (32, 33, 36)
    return False


def _prepare_lock_fd(fd: int) -> None:
    """Windows ``msvcrt.locking`` 对 0 字节文件的锁定行为依赖实现，先补 1 字节。"""
    if not pc.IS_WINDOWS:
        return
    if os.fstat(fd).st_size == 0:
        os.write(fd, b'\0')


def _try_acquire_os_lock(fd: int) -> None:
    if pc.IS_WINDOWS:
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        getattr(msvcrt, 'locking')(fd, int(getattr(msvcrt, 'LK_NBLCK')), 1)
    else:
        import fcntl
        flock = getattr(fcntl, 'flock')
        lock_ex = int(getattr(fcntl, 'LOCK_EX'))
        lock_nb = int(getattr(fcntl, 'LOCK_NB'))
        flock(fd, lock_ex | lock_nb)


def _release_os_lock(fd: int) -> None:
    try:
        if pc.IS_WINDOWS:
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            getattr(msvcrt, 'locking')(fd, int(getattr(msvcrt, 'LK_UNLCK')), 1)
        else:
            import fcntl
            getattr(fcntl, 'flock')(fd, int(getattr(fcntl, 'LOCK_UN')))
    except OSError as exc:
        logger.debug('释放文件锁失败（忽略）: %s', exc)


@contextlib.contextmanager
def file_lock(path: Path, *, timeout: Optional[float] = None,
              lock_path: Optional[Path] = None) -> Iterator[Path]:
    """进程内线程锁 + 跨进程排他文件锁（不可重入）。

    锁文件默认与被保护文件同目录：``.<文件名>.lock``（如
    ``history/.presets.json.lock``），长期保留不删除（删除会引入竞态）。
    获取失败 / 超时抛 ``TimeoutError``（``OSError`` 子类），锁文件无法创建 /
    打开抛 ``OSError``；调用方按自己的错误处理策略决定是否吞掉。

    Args:
        path: 被保护的数据文件路径（用于推导锁文件位置）
        timeout: 等待超时秒数；默认 :data:`FILE_LOCK_TIMEOUT`
        lock_path: 显式指定锁文件路径（测试用）

    Yields:
        Path: 实际使用的锁文件路径
    """
    target = Path(path)
    lock_file = Path(lock_path) if lock_path is not None else _default_lock_path(target)
    io_lock = extended_path(lock_file)
    wait = FILE_LOCK_TIMEOUT if timeout is None else max(0.0, float(timeout))
    thread_lock = _inproc_lock_for(io_lock)
    # deadline 在等待线程锁之前计算：timeout 是总等待预算，线程锁与 OS 锁共用；
    # 拿到线程锁后仍先尝试一次 OS 锁，不会因为线程锁等满预算就误判。
    deadline = time.monotonic() + wait
    if not thread_lock.acquire(timeout=wait):
        raise TimeoutError(f'等待文件锁超时: {lock_file}')
    fd: Optional[int] = None
    try:
        io_lock.parent.mkdir(parents=True, exist_ok=True)
        if io_lock.is_symlink():
            raise OSError(errno.ELOOP, '锁文件不能是符号链接', str(io_lock))
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(str(io_lock), flags, 0o600)
        _prepare_lock_fd(fd)
        while True:
            try:
                _try_acquire_os_lock(fd)
                break
            except OSError as exc:
                if not _is_lock_contention(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f'等待文件锁超时: {lock_file}') from exc
                time.sleep(min(_LOCK_POLL_INTERVAL, remaining))
        try:
            yield lock_file
        finally:
            _release_os_lock(fd)
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        thread_lock.release()
