#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""logging → TUI 日志面板桥接 + 控制台日志闸门

模板参考 ``D:\\局域网扫描\\src\\tui\\log_bridge.py``，按本项目的日志结构
（``core/`` 统一使用 ``logging.getLogger('MediaConverter')``，入口挂
``RotatingFileHandler``）做了适配。

TUI 运行在 Textual 的交替屏幕缓冲区里，任何写往终端 stdout/stderr 的日志
都会把原始文本覆盖到界面上。为此本模块提供两层保护：

1. **控制台闸门**：TUI 入口在 ``import tui.app`` 之前调用
   :func:`set_console_enabled` 关闭闸门；:func:`install_tui_logging` 安装的
   控制台 handler 共用 :class:`GatedStream`，闸门关闭后（包括 TUI 运行期间
   新导入模块新建的 handler）都不会写终端。
2. **兜底静音**：:func:`mute_console_logging` 把 root / 应用 logger 上已有的
   非文件 ``StreamHandler`` 临时换成哑流，并把 ``logging.lastResort`` 换成
   ``NullHandler``，避免第三方代码绕过共享流写到 stderr 覆盖界面。

日志本身通过 :class:`TUILogHandler` 投递到界面日志面板，因此静音控制台
不会丢失日志。

日志级别与 GUI 入口 ``main.py`` 对齐：root 默认 ``INFO``，仅
``MEDIACONVERTER_DEBUG=1``（精确值）时降到 ``DEBUG``；文件 handler 跟随
root 级别（``NOTSET``），控制台 handler 级别由 :func:`install_tui_logging`
的 ``level`` 参数控制（默认 ``INFO``）。
"""

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

# 应用自身的 logger 前缀：兜底静音与面板桥接只作用于这些 logger，
# 不干扰第三方库自己的日志配置
APP_LOGGER_PREFIXES = ('MediaConverter', 'core', 'gui', 'tui')

#: 日志级别环境变量：仅精确值 ``'1'`` 时使用 DEBUG，其余一律 INFO（与 main.py 一致）
DEBUG_ENV = 'MEDIACONVERTER_DEBUG'

# 面板日志格式：TUI 里时间比日期有用
PANEL_FORMAT = '%(asctime)s [%(levelname)s] %(message)s'
PANEL_DATEFMT = '%H:%M:%S'

# 全局控制台闸门：False 时所有共享流写入都被丢弃（TUI 默认关闭）
_console_enabled = True


class GatedStream:
    """可全局开关的控制台流代理（线程安全由 logging 自身保证）

    该对象被 :func:`install_tui_logging` 创建的控制台 handler 共用，
    因此切换 :func:`set_console_enabled` 对已存在与之后新建的控制台
    handler 同时生效。
    """

    encoding = 'utf-8'
    errors = 'replace'

    def __init__(self, stream=None):
        """
        初始化控制台流代理

        Args:
            stream: 真实输出流；None 时使用当前 sys.stdout
        """
        self._stream = stream if stream is not None else sys.stdout

    def write(self, text: str) -> None:
        """仅在闸门开启时写出文本"""
        if not _console_enabled or self._stream is None:
            return
        try:
            self._stream.write(text)
        except (OSError, ValueError):
            # 终端已关闭 / 流被替换时静默忽略
            pass

    def flush(self) -> None:
        """仅在闸门开启时刷新"""
        if not _console_enabled or self._stream is None:
            return
        try:
            self._stream.flush()
        except (OSError, ValueError):
            pass

    def isatty(self) -> bool:
        """是否为终端（部分库据此决定是否着色）"""
        try:
            return bool(self._stream is not None and self._stream.isatty())
        except (OSError, ValueError):
            return False


class _NullStream:
    """不写出任何内容的哑流：把 handler 的 stream 指向它即可静音"""

    encoding = 'utf-8'

    def write(self, text: str) -> None:
        """丢弃文本"""
        return None

    def flush(self) -> None:
        """无需刷新"""
        return None

    def isatty(self) -> bool:
        """不是终端"""
        return False


_NULL_STREAM = _NullStream()

# 共享控制台流（懒加载，首次使用时捕获当前 sys.stdout）
_console_stream: Optional[GatedStream] = None

# 静音状态（引用计数，重复调用安全）
_mute_lock = threading.Lock()
_mute_depth = 0
_mute_state: Optional[Dict] = None


def get_console_stream() -> GatedStream:
    """
    获取共享控制台流（懒加载）

    Returns:
        GatedStream: 全局唯一的控制台流代理
    """
    global _console_stream
    if _console_stream is None:
        _console_stream = GatedStream(sys.stdout)
    return _console_stream


def set_console_enabled(enabled: bool) -> bool:
    """
    开启 / 关闭控制台日志输出

    TUI 入口在 ``import tui.app`` 之前调用 ``set_console_enabled(False)``：
    这样配置加载、模块导入、Textual 启动空窗期产生的日志都不会写终端。

    Args:
        enabled: True 允许输出（CLI 默认）；False 完全静音（TUI 模式）

    Returns:
        bool: 切换前的状态，便于调用方恢复
    """
    global _console_enabled
    previous = _console_enabled
    _console_enabled = bool(enabled)
    return previous


def is_console_enabled() -> bool:
    """
    查询控制台日志当前是否开启

    Returns:
        bool: True 表示会写出到终端
    """
    return _console_enabled


def iter_app_loggers() -> Iterator[logging.Logger]:
    """
    迭代应用自身的 naming logger（``MediaConverter*`` / ``core*`` / ``tui*`` 等）

    Yields:
        logging.Logger: 已注册的应用 logger（含 placeholder 转正后的对象）
    """
    for name in list(logging.root.manager.loggerDict):
        if name.startswith(APP_LOGGER_PREFIXES):
            yield logging.getLogger(name)


def root_log_level() -> int:
    """
    root logger 级别：默认 ``INFO``，仅 ``MEDIACONVERTER_DEBUG=1`` 时 ``DEBUG``

    与 GUI 入口 ``main.py::_root_log_level`` 保持同一语义（只认精确值 ``'1'``）。

    Returns:
        int: ``logging.DEBUG`` 或 ``logging.INFO``
    """
    return logging.DEBUG if os.environ.get(DEBUG_ENV) == '1' else logging.INFO


def install_tui_logging(
    log_file: Optional[Path] = None,
    level: int = logging.INFO,
) -> logging.Logger:
    """
    安装 TUI 的日志配置：文件 handler + 可闸门控制台 handler

    与 GUI 入口 ``main.py`` 保持一致的落盘位置（``history/converter.log``），
    因此 TUI 运行期间的日志同样可在文件中排查；控制台 handler 走共享
    :class:`GatedStream`，闸门关闭时不会污染界面。

    root logger 级别默认 ``INFO``，仅 ``MEDIACONVERTER_DEBUG=1`` 时 ``DEBUG``
    （与 ``main.py`` 一致）；文件 handler 用 ``NOTSET`` 跟随 root，控制台
    handler 只受 ``level`` 参数控制（默认 ``INFO``）。

    Args:
        log_file: 日志文件路径；None 时使用 ``core.paths.history_dir()/converter.log``
        level: 控制台 handler 级别

    Returns:
        logging.Logger: root logger
    """
    from core.paths import history_dir

    root = logging.getLogger()
    # 不要无条件降到 DEBUG：否则 TUI 运行期会把 DEBUG 写进 history/converter.log
    root.setLevel(root_log_level())

    # 文件 handler（仅在尚未添加时创建，重复调用安全）
    target = Path(log_file) if log_file is not None else history_dir() / 'converter.log'
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                str(target), maxBytes=1024 * 1024, backupCount=2, encoding='utf-8'
            )
            file_handler.setFormatter(logging.Formatter(
                '%(asctime)s [%(levelname)s] %(message)s',
                datefmt='%Y-%m-%d %H:%M:%S',
            ))
            # NOTSET：有效级别跟随 root（默认 INFO；MEDIACONVERTER_DEBUG=1 时 DEBUG）
            file_handler.setLevel(logging.NOTSET)
            root.addHandler(file_handler)
        except OSError:
            # 日志文件创建失败不应阻止 TUI 启动
            pass

    # 控制台 handler（共享闸门流）
    if not any(
        isinstance(h, logging.StreamHandler)
        and not isinstance(h, logging.FileHandler)
        and h.stream is get_console_stream()
        for h in root.handlers
    ):
        console_handler = logging.StreamHandler(get_console_stream())
        console_handler.setLevel(level)
        console_handler.setFormatter(logging.Formatter(
            '%(asctime)s [%(levelname)s] %(message)s', datefmt='%H:%M:%S'
        ))
        root.addHandler(console_handler)

    # 没有 handler 的第三方 logger 会经 lastResort 直接写 stderr；TUI 下必须静音
    logging.lastResort = logging.NullHandler()
    return root


class TUILogHandler(logging.Handler):
    """把日志记录转发给回调（回调负责跨线程投递到 UI）"""

    def __init__(
        self,
        callback: Callable[[str], None],
        level: int = logging.INFO,
        record_filter: Optional[Callable[[logging.LogRecord], bool]] = None,
    ):
        """
        初始化桥接 handler

        Args:
            callback: 回调函数 callback(line: str)，将收到格式化后的日志行
            level: 面板显示级别
            record_filter: 可选的记录过滤器，返回 False 的记录不会进入面板
        """
        super().__init__(level)
        self._callback = callback
        self._record_filter = record_filter
        self.setFormatter(logging.Formatter(PANEL_FORMAT, PANEL_DATEFMT))

    def emit(self, record: logging.LogRecord) -> None:
        """格式化并转发日志记录；任何异常都吞掉以免影响工作线程"""
        try:
            if self._record_filter is not None and not self._record_filter(record):
                return
            self._callback(self.format(record))
        except Exception:  # noqa: BLE001 - 日志失败绝不能影响业务线程
            pass


def ensure_tui_log_handler(handler: logging.Handler) -> int:
    """
    保证桥接 handler 挂在所有会产出日志的 logger 上

    TUI 启动后仍可能有模块被延迟导入并创建新 logger，因此在每次转换/批量
    开始前再调用一次，保证这些新 logger 的日志同样进入界面日志面板。

    规则：root 一定挂载；命名 logger 仅在其 ``propagate=False`` 时挂载，
    否则会与 root 上的 handler 重复输出。

    Args:
        handler: 需要挂载的 handler

    Returns:
        int: 本次新挂载的 logger 数量
    """
    attached = 0
    root = logging.getLogger()
    targets: List[logging.Logger] = [root]
    targets.extend(lg for lg in iter_app_loggers() if not lg.propagate)

    for target in targets:
        if handler not in target.handlers:
            target.addHandler(handler)
            attached += 1
    return attached


def attach_tui_log_handler(
    callback: Callable[[str], None],
    record_filter: Optional[Callable[[logging.LogRecord], bool]] = None,
) -> TUILogHandler:
    """
    创建并挂载面板桥接 handler

    Args:
        callback: 日志行回调（一般由 App 用 ``call_from_thread`` 包装）
        record_filter: 可选的记录过滤器（返回 False 的记录不进面板，
            用于丢弃 core 的中文 GPU 状态日志——TUI 自己会输出成对文案）

    Returns:
        TUILogHandler: 已挂载的 handler（退出时用于 detach）
    """
    handler = TUILogHandler(callback, record_filter=record_filter)
    ensure_tui_log_handler(handler)
    return handler


def detach_tui_log_handler(handler: Optional[logging.Handler]) -> None:
    """
    从所有已挂载的 logger 上移除面板桥接 handler

    Args:
        handler: attach_tui_log_handler 返回的 handler
    """
    if handler is None:
        return
    targets = [logging.getLogger()]
    targets.extend(iter_app_loggers())
    for target in targets:
        if handler in target.handlers:
            target.removeHandler(handler)


def iter_console_handlers() -> Iterator[logging.Handler]:
    """
    迭代应用范围内所有会写终端的 handler（含 root 与命名 logger）

    Yields:
        logging.Handler: 非文件、非面板桥接的 StreamHandler
    """
    targets = [logging.getLogger()]
    targets.extend(iter_app_loggers())
    for target in targets:
        for handler in list(target.handlers):
            if isinstance(handler, (TUILogHandler, logging.FileHandler)):
                continue
            if isinstance(handler, logging.StreamHandler):
                yield handler


def mute_console_logging() -> Dict:
    """
    静音应用范围内的控制台日志（重复调用安全，按引用计数恢复）

    与直接摘掉 handler 不同，这里保留 handler 只切换输出流：

    - 关闭共享控制台闸门，覆盖已存在与之后新建的共享流 handler；
    - 把绕过共享流的 ``StreamHandler`` 临时指向哑流；
    - 禁用 ``logging.lastResort``，避免无 handler 的 logger 把
      WARNING/ERROR 直接写到 stderr 覆盖 TUI 界面。

    Returns:
        Dict: 恢复令牌，需原样传给 :func:`restore_console_logging`
    """
    global _mute_depth, _mute_state

    with _mute_lock:
        _mute_depth += 1
        if _mute_depth > 1:
            return {'depth': _mute_depth, 'nested': True}

        previous_enabled = set_console_enabled(False)

        muted: List[Tuple[logging.StreamHandler, object]] = []
        for handler in iter_console_handlers():
            try:
                muted.append((handler, handler.stream))
                handler.setStream(_NULL_STREAM)
            except (AttributeError, ValueError):
                continue

        previous_last_resort = logging.lastResort
        # 用 NullHandler 而不是 None：None 会触发 logging 向 stderr 打印
        # "No handlers could be found ..." 警告，同样会污染 TUI 界面
        logging.lastResort = logging.NullHandler()

        _mute_state = {
            'depth': _mute_depth,
            'nested': False,
            'handlers': muted,
            'console_enabled': previous_enabled,
            'last_resort': previous_last_resort,
        }
        return _mute_state


def restore_console_logging(token: Optional[Dict] = None) -> None:
    """
    恢复 :func:`mute_console_logging` 静音的控制台输出

    Args:
        token: mute_console_logging 返回的令牌（可省略，按引用计数恢复）
    """
    global _mute_depth, _mute_state

    with _mute_lock:
        if _mute_depth == 0:
            return
        _mute_depth -= 1
        if _mute_depth > 0:
            return

        state = _mute_state
        _mute_state = None
        if not state or state.get('nested'):
            # 理论上不会发生；保守地恢复闸门并避免向 stderr 输出
            set_console_enabled(True)
            logging.lastResort = logging.NullHandler()
            return

        for handler, stream in state['handlers']:
            try:
                handler.setStream(stream)
            except (AttributeError, ValueError):
                pass
        logging.lastResort = state['last_resort']
        set_console_enabled(state['console_enabled'])
