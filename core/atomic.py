"""原子写文件的小工具（同目录临时文件 + fsync + os.replace）。

``os.replace`` 只保证"旧文件或新文件"，不保证新内容已经落盘；掉电后可能
得到 0 字节文件。历史记录 / 设置 / 预设 / 更新记录都走这里统一处理。
"""
import os
import tempfile
from pathlib import Path

from . import platform_compat as pc


def atomic_write_text(path: Path, text: str, encoding: str = 'utf-8') -> None:
    """原子写入文本文件（失败时清理临时文件并抛出 OSError）"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f'.{target.name}.', suffix='.tmp', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'w', encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
        _fsync_directory(target.parent)
    except OSError:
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
