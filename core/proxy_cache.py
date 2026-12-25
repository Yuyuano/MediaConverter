"""720p 预览代理的文件缓存（纯文件系统逻辑，无 Qt / 无子进程）。

代理只用于「剪辑页预览」这种可再生的中间产物，因此：

* **只落** ``core.paths.tmp_dir() / 'proxy'``：与更新缓存 ``tmp/updates`` 同根，
  程序目录不可写时由 ``core.paths`` 自动回落到用户数据目录，**绝不**直接把
  代理写进系统临时目录（``%TEMP%`` / ``/tmp``）；
* 文件名由「源文件绝对路径 + mtime_ns + size + 720p」的 SHA-256 前 20 位决定：
  源文件一改，旧代理自然失效，不会拿过期代理预览；
* 以文件 mtime 当 LRU 访问时间（:func:`touch`），总量超过
  :data:`MAX_CACHE_BYTES` 时从最旧的开始删（:func:`prune_lru`）。

所有函数都容忍 ``OSError``：缓存属于「可以有、坏了也不能影响主流程」的增强项，
磁盘满 / 权限不足 / 文件被占用时返回安全值（``False`` / ``0`` / 空列表），
由调用方决定是否提示，但绝不让异常冒到界面线程。
"""

import contextlib
import hashlib
import logging
import os
import uuid
from pathlib import Path
from typing import Iterator, List, Tuple

from . import platform_compat as pc
from .atomic import FILE_LOCK_TIMEOUT, file_lock
from .paths import tmp_dir

logger = logging.getLogger('MediaConverter')

#: 代理目录名（位于 ``tmp_dir()`` 之下）
PROXY_SUBDIR = 'proxy'

#: 缓存上限：2 GiB（超出后按 LRU 淘汰）
MAX_CACHE_BYTES = 2 * 1024 ** 3

#: 参与 cache_key 的代理规格版本；以后改代理参数（分辨率 / 编码）时改这里即可
#: 让全体旧代理一次性失效
_PROXY_VERSION = '720p'

#: 缓存 key 长度（sha256 前 20 位十六进制，碰撞概率可忽略且文件名够短）
_KEY_LENGTH = 20


# ---------------------------------------------------------------- 目录与 key

def proxy_dir() -> Path:
    """
    代理缓存目录（``tmp_dir()/proxy``，不存在时创建）

    只依赖 :func:`core.paths.tmp_dir`，因此程序目录不可写时会随数据根目录一起
    回落到用户数据目录。创建失败不抛异常——返回路径交给调用方处理（例如
    生成失败时由 worker 报错）。

    Returns:
        Path: 代理目录路径（即使创建失败也会返回预期路径）
    """
    directory = Path(tmp_dir()) / PROXY_SUBDIR
    try:
        existed = directory.exists()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not existed and not pc.IS_WINDOWS:
            # mkdir(mode=0o700) 仍受 umask 影响（只会更严不会更松）；再显式收紧一次
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
    except OSError as exc:
        logger.warning("创建预览代理目录失败: %s (%s)", directory, exc)
    return directory


def cache_key(source: str) -> str:
    """
    计算源文件对应的代理缓存 key

    key = ``sha256(绝对路径 | st_mtime_ns | st_size | '720p')[:20]``。源文件被
    修改（mtime / 大小变化）后 key 随之变化，旧代理自然失效。文件不可 stat
    （不存在、权限不足等）时退化为「仅绝对路径」的稳定 key，不抛异常——这样
    调用方随时可以计算路径，是否命中由 :func:`is_cached` 判断。

    Args:
        source: 源视频路径（str 或 PathLike）

    Returns:
        str: 20 位十六进制缓存 key
    """
    absolute = _absolute_source(source)
    try:
        stat = os.stat(absolute)
        fingerprint = f'{absolute}|{stat.st_mtime_ns}|{stat.st_size}|{_PROXY_VERSION}'
    except (OSError, ValueError):
        # 不可 stat：仍用路径生成稳定 key（同一路径总是同一个 key）
        fingerprint = f'{absolute}|missing|{_PROXY_VERSION}'
    return hashlib.sha256(fingerprint.encode('utf-8', 'replace')).hexdigest()[:_KEY_LENGTH]


def proxy_path(source: str) -> Path:
    """
    源文件对应的代理文件路径（``proxy_dir()/<cache_key>.mp4``）

    只计算路径，不创建文件；目录本身由 :func:`proxy_dir` 确保存在。

    Args:
        source: 源视频路径

    Returns:
        Path: 代理文件路径
    """
    return proxy_dir() / f'{cache_key(source)}.mp4'


def new_partial_path(output) -> Path:
    """为代理输出生成不可预测的同目录临时文件名（FFmpeg 先写这里）。

    正式文件只通过 :func:`publish_output` 原子发布，因此 ``is_cached`` 永远不会
    把写了一半的文件当成可用代理；随机名也避免预置符号链接被跟随写。

    Args:
        output: 正式代理文件路径（``proxy_dir()/<key>.mp4``）

    Returns:
        Path: 形如 ``.<key>.mp4.<随机>.part`` 的临时路径
    """
    target = Path(output)
    return target.with_name(f'.{target.name}.{uuid.uuid4().hex}.part')


def publish_output(part, output) -> Path:
    """把写完的临时文件原子发布为正式代理；正式路径是符号链接时拒绝。

    Raises:
        OSError: 正式路径是符号链接 / 目录，或 ``os.replace`` 失败
    """
    target = Path(output)
    if target.is_symlink():
        raise OSError(f'代理输出路径是符号链接，拒绝发布: {target}')
    if target.is_dir():
        raise OSError(f'代理输出路径是目录，拒绝发布: {target}')
    os.replace(Path(part), target)
    return target


def discard_partial(path) -> None:
    """删除未发布的临时代理（失败忽略；只删普通文件 / 符号链接本身）"""
    target = Path(path)
    try:
        if target.is_symlink() or target.is_file():
            target.unlink()
    except OSError as exc:
        logger.debug("清理预览代理临时文件失败: %s (%s)", target, exc)


@contextlib.contextmanager
def cache_lock(source: str, timeout: float = FILE_LOCK_TIMEOUT) -> Iterator[Path]:
    """按缓存 key 的跨线程 + 跨进程排他锁（同一代理同时只允许一个生成者）。

    GUI / TUI 双开或两个页面同时请求同一 key 时，后来者等待前一个生成完成，
    避免互相覆盖半成品。获取超时抛 ``TimeoutError``（``OSError`` 子类）。
    """
    target = proxy_path(source)
    with file_lock(target, timeout=timeout) as lock_file:
        yield lock_file


def _absolute_source(source) -> str:
    """把源路径规范成绝对路径字符串（失败时尽力返回原样文本，不抛异常）"""
    try:
        text = os.fspath(source)
    except TypeError:
        text = str(source)
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    try:
        return os.path.abspath(str(text))
    except (OSError, ValueError, TypeError):
        return str(text)


# ---------------------------------------------------------------- 查询

def is_cached(source: str) -> bool:
    """
    代理是否已生成且可用（文件存在且大小 > 0）

    Args:
        source: 源视频路径

    Returns:
        bool: True 表示可以直接用该代理预览
    """
    try:
        path = proxy_path(source)
        return _is_regular_file(path) and path.stat().st_size > 0
    except (OSError, ValueError):
        return False


def total_bytes() -> int:
    """
    当前代理缓存占用总字节数（统计失败时按已读到的部分累加）

    Returns:
        int: 总字节数
    """
    return sum(size for _path, size, _mtime in list_entries())


def list_entries() -> List[Tuple[Path, int, float]]:
    """
    列出代理目录内的缓存条目（按目录读取顺序）

    只返回代理目录内的普通文件（跳过子目录与符号链接，避免清理时误删目录外
    数据）；单个文件 stat 失败时跳过。

    Returns:
        List[Tuple[Path, int, float]]: ``[(路径, 字节数, mtime), ...]``
    """
    entries: List[Tuple[Path, int, float]] = []
    directory = proxy_dir()
    try:
        if not directory.is_dir():
            return entries
        children = list(directory.iterdir())
    except (OSError, ValueError):
        return entries
    for path in children:
        try:
            if path.is_symlink() or not path.is_file():
                continue
            # 只统计正式代理（<key>.mp4）：锁文件、未发布的 .part 临时文件不参与 LRU
            if path.name.startswith('.') or path.suffix.lower() != '.mp4':
                continue
            stat = path.stat()
        except (OSError, ValueError):
            continue
        if not _is_inside(path, directory):
            continue
        entries.append((path, int(stat.st_size), float(stat.st_mtime)))
    return entries


# ---------------------------------------------------------------- LRU 维护

def touch(path) -> None:
    """
    把缓存文件的 mtime 更新为当前时间（LRU「最近使用」标记）

    Args:
        path: 代理文件路径

    Note:
        失败（文件已被删除 / 只读）直接忽略，调用方无需关心。
    """
    target = Path(path)
    try:
        os.utime(target, None)
    except (OSError, ValueError, TypeError):
        pass


def remove(source: str) -> bool:
    """
    删除源文件对应的代理文件

    Args:
        source: 源视频路径

    Returns:
        bool: True 表示确实删掉了一个文件；本来不存在 / 删除失败返回 False
    """
    try:
        path = proxy_path(source)
        if not _is_regular_file(path):
            return False
        path.unlink()
        return True
    except (OSError, ValueError):
        return False


def clear() -> int:
    """
    清空代理目录（只删该目录内的普通文件，返回释放的字节数）

    删除前会校验 ``resolve()`` 后的路径仍在代理目录内，避免符号链接 / 目录
    穿越把目录外的文件删掉。

    Returns:
        int: 释放的字节数（统计或删除失败的文件不计入）
    """
    directory = proxy_dir()
    freed = 0
    for path, size, _mtime in list_entries():
        if _unlink_entry(path, directory):
            freed += size
    return freed


def prune_lru(limit_bytes: int = MAX_CACHE_BYTES) -> int:
    """
    按 mtime 从旧到新删除代理，直到总量不超过 ``limit_bytes``

    mtime 即 :func:`touch` 写入的最近访问时间，因此这里等价于 LRU 淘汰。
    ``limit_bytes <= 0`` 视为「清空全部代理」。

    Args:
        limit_bytes: 允许保留的总字节数（默认 :data:`MAX_CACHE_BYTES`）

    Returns:
        int: 释放的字节数
    """
    try:
        limit = int(limit_bytes)
    except (TypeError, ValueError):
        limit = MAX_CACHE_BYTES
    if limit <= 0:
        return clear()

    entries = list_entries()
    total = sum(size for _path, size, _mtime in entries)
    if total <= limit:
        return 0

    directory = proxy_dir()
    freed = 0
    # 最旧（mtime 最小）的先删
    for path, size, mtime in sorted(entries, key=lambda entry: entry[2]):
        if total <= limit:
            break
        # 与并发的 publish_output / touch 竞争：删除前复核 mtime 未变，
        # 变了说明该代理刚被使用（或刚被原子发布），跳过不删。
        try:
            if path.stat().st_mtime != mtime:
                continue
        except OSError:
            continue
        if not _unlink_entry(path, directory):
            continue
        total -= size
        freed += size
    return freed


# ---------------------------------------------------------------- 内部工具

def _is_regular_file(path: Path) -> bool:
    """是否为代理目录内可直接删的普通文件（符号链接不算）"""
    try:
        return not path.is_symlink() and path.is_file()
    except (OSError, ValueError):
        return False


def _is_inside(path: Path, directory: Path) -> bool:
    """``path`` 解析后是否仍在 ``directory`` 内（防止符号链接穿越）"""
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except (OSError, ValueError, RuntimeError):
        # Windows 路径异常 / 符号链接成环时按「不在目录内」处理，绝不误删
        return False


def _unlink_entry(path: Path, directory: Path) -> bool:
    """删除代理目录内的一个文件（校验归属，失败返回 False）"""
    if not _is_inside(path, directory):
        logger.warning("拒绝删除预览代理目录之外的文件: %s", path)
        return False
    try:
        path.unlink()
        return True
    except (OSError, ValueError):
        return False
