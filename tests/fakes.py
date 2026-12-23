#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 测试共用的假转换器与 headless App 会话夹具

本模块解决两件事：

1. **唯一的假转换器**：``tests/test_tui_app.py`` 与 ``tests/test_tui_update.py``
   原先各有一份接口已经不一致的 ``FakeConverter``，这里合并成唯一实现（取并集：
   初始化 / 回调 / 清理 / 默认选项 / 命令构建 / 转换 / 黑边检测 / 文件摘要）。
2. **共享 App 会话**：把 headless App 抬到模块级复用，而不是每个用例新建一个。

为什么必须复用 App
------------------
``App.run_test()`` 每次挂载都会重新解析并应用整棵界面的 CSS（本界面约 90 个
控件，单次实测 ≈0.7s）；Textual 首次挂载某个 ``Screen`` 子类（``OverwriteModal``
/ ``BatchModal`` / ``UpdateModal`` …）时还会 ``stylesheet.reparse()`` 并对整棵树
重新应用样式（单次实测 ≈0.4s）。逐个用例新建 App 会把这些成本乘以用例数——
这正是 TUI 测试原先 275s 的主因。

复用同一个 App 后，上述成本只在模块开头付一次；用例之间由各测试模块的
``_reset_shared_app()`` 把控件值、内部标志与结果表复位。

线程模型
--------
App 跑在后台线程的独立事件循环里（:class:`AppHost`），用例方法仍写成
``async def``：``_TuiCase._callTestMethod`` 把协程投递到该循环执行。界面操作、
``call_from_thread`` 投递与断言因此都在同一个循环里，语义与
``IsolatedAsyncioTestCase`` 逐用例新建 App 时一致；每个用例仍然各自执行
``setUp`` / ``tearDown``。
"""

import asyncio
import inspect
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from textual.app import ScreenStackError  # noqa: E402
from textual.css.query import NoMatches  # noqa: E402
from textual.widgets import (  # noqa: E402
    Input,
    ProgressBar,
    Select,
    Static,
    Switch,
)
from textual.widgets._select import InvalidSelectValueError  # noqa: E402

from core.options import ConvertOptions  # noqa: E402


class FakeConverter:
    """轻量假 converter：TUI（界面 + worker）用到的公开接口全集

    不接触真实 FFmpeg / ffprobe，也不写任何文件；所有耗时动作都立即返回。
    ``cleaned`` / ``convert_calls`` 是调用计数器，供「取消 / 转换」相关用例断言。
    """

    def __init__(self):
        self.ffmpeg_path = 'ffmpeg.exe'
        self.ffprobe_path = 'ffprobe.exe'
        self.gpu_type = None
        self.gpu_name = ''
        self.history = SimpleNamespace(get_recent=lambda count=20: [])
        self.callbacks = {}
        self.cleaned = 0
        self.convert_calls = 0
        self.reset_calls = 0
        self.reset_owners = []

    def init(self):
        """假装探测到 FFmpeg"""
        return True

    def set_callbacks(self, **kwargs):
        """记录界面回调（worker 会调用）"""
        self.callbacks = kwargs

    def reset_callbacks(self, owner=None):
        """清空界面回调（记录 owner 供 worker 代际防护用例断言）"""
        self.reset_owners.append(owner)
        self.callbacks = {}

    def cleanup(self):
        """假装终止子进程（计数供取消用例断言）"""
        self.cleaned += 1

    def reset_cancellation(self):
        """假装解除上次取消（由 UI 线程在派发任务前调用；计数供用例断言）"""
        self.reset_calls += 1

    def get_default_opts(self, fmt, media_type='video'):
        """默认转换参数"""
        return ConvertOptions()

    def build_command(self, *args, **kwargs):
        """假 FFmpeg 命令（预览用例断言命令回显）"""
        return ['ffmpeg', '-i', 'in.mp4', 'out.mkv']

    def convert(self, *args, **kwargs):
        """假装转换成功"""
        self.convert_calls += 1
        return True

    def detect_crop(self, path):
        """假黑边检测结果"""
        return {'w': 1280, 'h': 720, 'x': 0, 'y': 0}

    def get_file_summary(self, path):
        """假媒体文件摘要（探测用例断言字段）"""
        return {
            'valid': True, 'codec': 'h264', 'width': 1920, 'height': 1080,
            'duration': 12.5, 'size_mb': 2.5, 'bitrate': 2_000_000, 'fps': 30.0,
        }


@dataclass
class Session:
    """一个常驻的 headless App 会话

    Attributes:
        profile: 会话标识（``default`` / ``no_ffmpeg`` …），由测试模块定义
        app: Textual App 实例
        pilot: ``run_test()`` 给出的 Pilot
        converter: 会话使用的假转换器
        context: 创建该会话的异步上下文管理器（模块结束时用它卸载 App）
        snapshot: 基础屏幕控件的初值快照（用例之间复位用）
        push_screen / exit / history / theme: 用例可能替换掉的对象，复位时恢复
    """

    profile: str
    app: Any
    pilot: Any
    converter: FakeConverter
    context: Any
    snapshot: List[Tuple[Any, str, Any]] = field(default_factory=list)
    push_screen: Any = None
    exit: Any = None
    history: Any = None
    theme: str = ''

    def __post_init__(self) -> None:
        self.push_screen = self.app.push_screen
        self.exit = self.app.exit
        self.history = self.converter.history
        self.theme = self.app.theme


class _SessionKeeper:
    """在**同一个任务**里挂载 / 卸载一个 App 会话

    Textual 的 ``App._context()`` 用 ``ContextVar`` token 成对记录进入 / 退出；
    ``run_test`` 的 ``__aenter__`` 与 ``__aexit__`` 必须在同一 asyncio 任务里
    执行，否则 token 属于不同的 Context 会抛 ``ValueError``。因此会话的进入
    与退出都放在这个常驻任务里，用例只通过事件与它同步。
    """

    def __init__(self, profile: str, factory: Callable[[], Any]):
        self.profile = profile
        self._factory = factory
        self.session: Optional[Session] = None
        self.error: Optional[BaseException] = None
        self.ready = asyncio.Event()
        self.stopped = asyncio.Event()
        self.task: Optional[asyncio.Task] = None

    async def run(self) -> None:
        """挂载 App → 等待 stop 信号 → 卸载 App"""
        context = self._factory()
        entered = False
        try:
            app, pilot, converter = await context.__aenter__()
            entered = True
            self.session = Session(
                profile=self.profile, app=app, pilot=pilot,
                converter=converter, context=context,
            )
            self.session.snapshot = snapshot_screen_state(app)
            self.ready.set()
            await self.stopped.wait()
        except BaseException as exc:  # noqa: BLE001 - 挂载失败要带回用例线程
            self.error = exc
            self.ready.set()
        finally:
            if entered:
                await context.__aexit__(None, None, None)


class AppHost:
    """TUI 用例共享的 App 会话宿主（后台线程 + 常驻事件循环）

    使用方式（见测试模块的 ``_TuiCase``）::

        host = AppHost(size=(120, 40)).start()
        host.run(some_coroutine())               # 在会话循环里执行
        session = await host.acquire(...)        # 按需创建并常驻一个 App
        host.stop()                              # 模块结束时统一卸载
    """

    def __init__(self, *, name: str = 'tui-test-app-host', size=(120, 40),
                 timeout: float = 120.0):
        self.name = name
        self.size = size
        self.timeout = timeout
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._error: Optional[BaseException] = None
        self._keepers: Dict[str, _SessionKeeper] = {}

    # ---------------- 生命周期 ----------------

    def start(self) -> 'AppHost':
        """启动后台事件循环（幂等）"""
        if self._thread is not None:
            return self
        self._thread = threading.Thread(target=self._serve, name=self.name, daemon=True)
        self._thread.start()
        if not self._ready.wait(self.timeout):
            raise RuntimeError('TUI 测试会话启动超时（后台事件循环未就绪）')
        if self._error is not None:
            raise RuntimeError('TUI 测试会话启动失败') from self._error
        return self

    def stop(self) -> None:
        """卸载所有常驻 App 并停止事件循环（幂等，模块结束时调用）"""
        thread, loop = self._thread, self._loop
        if thread is None or loop is None:
            return
        try:
            if self._keepers:
                future = asyncio.run_coroutine_threadsafe(self._close_sessions(), loop)
                future.result(self.timeout)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(self.timeout)
            self._thread = None
            self._loop = None
            self._keepers.clear()
            self._ready.clear()

    def run(self, coro) -> Any:
        """在会话事件循环里执行协程并同步等待结果（异常原样抛出）"""
        if self._loop is None:
            raise RuntimeError('TUI 测试会话尚未启动')
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(self.timeout)

    # ---------------- 会话管理 ----------------

    async def acquire(self, profile: str, factory: Callable[[], Any]) -> Session:
        """取得常驻会话；首次调用时挂载 ``factory()`` 给出的 App

        Args:
            profile: 会话标识
            factory: 无参工厂，返回 ``(app, pilot, converter)`` 的异步上下文管理器

        Returns:
            Session: 常驻会话记录
        """
        keeper = self._keepers.get(profile)
        if keeper is None:
            keeper = _SessionKeeper(profile, factory)
            keeper.task = asyncio.create_task(
                keeper.run(), name=f'tui-session-{profile}')
            self._keepers[profile] = keeper
            await keeper.ready.wait()
            if keeper.error is not None:
                raise RuntimeError(f'TUI 测试会话挂载失败: {profile}') from keeper.error
        return keeper.session

    async def _close_sessions(self) -> None:
        """逆序卸载所有会话（在会话循环里执行）"""
        keepers = list(self._keepers.values())
        self._keepers.clear()
        for keeper in reversed(keepers):
            keeper.stopped.set()
        for keeper in keepers:
            task = keeper.task
            if task is None:
                continue
            try:
                await task
            except (RuntimeError, OSError, ValueError):
                # 卸载失败不应让其它模块的用例失败（App 已随线程结束回收）
                continue

    def _serve(self) -> None:
        """后台线程入口：跑事件循环直到 stop() 请求"""
        loop = None
        try:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            self._ready.set()
            loop.run_forever()
        except BaseException as exc:  # noqa: BLE001 - 线程内异常必须带回主线程
            self._error = exc
            self._ready.set()
        finally:
            if loop is not None:
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                finally:
                    asyncio.set_event_loop(None)
                    loop.close()

# ---------------- 事件驱动等待 ----------------

# 先连续让事件循环转圈（消息 / call_later 回调都靠它推进），转够圈数后再退避
# 到真实 sleep，让后台线程有机会完成；这样「条件已成立」的等待几乎零耗时，
# 而 CI runner 上偶发的线程调度延迟仍然能得到足够的等待窗口。
_FAST_TURNS = 20
_MAX_DELAY = 0.02


async def wait_until(pilot, predicate: Callable[[], bool], timeout: float = 10.0) -> bool:
    """等待条件成立（事件循环驱动，替代 attempts × delay 固定轮询）

    Args:
        pilot: Textual Pilot（保留参数以贴合调用处的可读性）
        predicate: 无参条件函数
        timeout: 最长等待秒数

    Returns:
        bool: 条件是否成立；超时返回最后一次求值结果
    """
    del pilot  # 会话循环里的 sleep 本身就会推进 App 的消息处理
    if _safe_predicate(predicate):
        return True
    deadline = time.monotonic() + timeout
    turns = 0
    while True:
        turns += 1
        delay = 0.0 if turns <= _FAST_TURNS else min(_MAX_DELAY, 0.001 * (turns - _FAST_TURNS))
        if delay:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _safe_predicate(predicate)
            await asyncio.sleep(min(delay, remaining))
        else:
            await asyncio.sleep(0)
        if _safe_predicate(predicate):
            return True
        if time.monotonic() >= deadline:
            return _safe_predicate(predicate)


def _safe_predicate(predicate: Callable[[], bool]) -> bool:
    """求值条件；控件尚未挂载（NoMatches）视为「尚未成立」"""
    try:
        return bool(predicate())
    except NoMatches:
        return False


async def settle(target, max_turns: int = 60, *, idle_turns: int = 3) -> None:
    """让事件循环转圈，直到界面消息处理完，不推进真实时间

    ``Pilot.pause()`` 会遍历整棵控件树做 ``_wait_for_screen``（本界面一次约
    60ms），只在断言布局 / 滚动位置时才需要；普通状态断言用本函数即可：
    逐个控件队列都为空并连续保持 ``idle_turns`` 圈即认为界面已静止（实测一次
    ``Select.Changed`` 约 5 圈）。

    Args:
        target: Textual Pilot 或 App（两者都接受）
        max_turns: 最多让出事件循环的圈数（防止异常情况下死等）
        idle_turns: 连续空闲圈数达到该值即返回
    """
    app = _resolve_app(target)
    idle = 0
    for _ in range(max_turns):
        await asyncio.sleep(0)
        if app is None or _pumps_idle(app):
            idle += 1
            if idle >= idle_turns:
                return
        else:
            idle = 0


def _resolve_app(target):
    """从 Pilot / App 取 App 实例（取不到返回 None）"""
    app = getattr(target, 'app', None)
    return app if app is not None else target


def _pumps_idle(app) -> bool:
    """App 与当前屏幕所有控件的消息队列是否都已清空"""
    try:
        screen = app.screen
    except ScreenStackError:
        # 屏幕栈为空（App 正在退出）视为空闲
        return True
    for node in screen.walk_children(with_self=True):
        if node._message_queue.qsize():
            return False
    return not app._message_queue.qsize()


async def close_screens(app) -> None:
    """关闭基础屏幕之上的全部模态窗（等价用户逐个按 Esc）

    Args:
        app: Textual App
    """
    while len(app.screen_stack) > 1:
        try:
            await app.pop_screen()
        except (ScreenStackError, RuntimeError):
            # 弹窗已被用例关闭 / 已被卸载
            break


# ---------------- 控件状态快照 / 复位 ----------------


def snapshot_screen_state(app) -> List[Tuple[Any, str, Any]]:
    """记录基础屏幕控件初值（Input / Select / Switch / ProgressBar / Static）

    Args:
        app: Textual App（需已挂载完成）

    Returns:
        List[Tuple[Any, str, Any]]: ``(控件, 属性, 初值)`` 列表
    """
    snapshot: List[Tuple[Any, str, Any]] = []
    for node in app.screen.walk_children(with_self=True):
        if isinstance(node, Input):
            snapshot.append((node, 'value', node.value))
        elif isinstance(node, Select):
            snapshot.append((node, 'value', node.value))
        elif isinstance(node, Switch):
            snapshot.append((node, 'value', bool(node.value)))
        elif isinstance(node, ProgressBar):
            snapshot.append((node, 'total', node.total))
            snapshot.append((node, 'progress', node.progress))
        elif isinstance(node, Static):
            snapshot.append((node, 'content', node.content))
    return snapshot


def restore_screen_state(snapshot: Iterable[Tuple[Any, str, Any]]) -> bool:
    """按快照复位控件值（只改值，不重建控件；只改与快照不同的控件）

    跳过「本来就等于快照」的控件很重要：每次赋值都会投递界面消息并触发
    reactive 回调，整屏逐个复位会让每个用例多花上百毫秒。

    Args:
        snapshot: :func:`snapshot_screen_state` 的结果

    Returns:
        bool: 是否真的有控件被改动
    """
    changed = False
    for node, attr, value in snapshot:
        try:
            current = node.content if attr == 'content' else getattr(node, attr)
            if current is value or current == value:
                continue
        except (AttributeError, TypeError, ValueError):
            pass
        try:
            if attr == 'content':
                node.update(value)
            else:
                setattr(node, attr, value)
            changed = True
        except (TypeError, ValueError, LookupError, InvalidSelectValueError):
            # 选项已被用例改过（如预设下拉框）时旧值可能不再合法，跳过即可
            continue
    return changed


# ---------------- 用例基类 ----------------


class TuiAppCase:
    """混入：把 ``async def`` 用例投递到共享会话事件循环执行

    用法::

        class TestSomething(TuiAppCase, unittest.TestCase):
            def setUp(self):
                super().setUp()
                ...
    """

    host: Optional[AppHost] = None

    def _callTestMethod(self, method):
        """执行用例方法；async 方法在共享 App 的事件循环里跑"""
        result = method()
        if inspect.iscoroutine(result):
            host = type(self).host
            if host is None:
                raise RuntimeError('TUI 测试会话宿主未初始化')
            host.start().run(result)
            return None
        return result


__all__ = [
    'AppHost',
    'FakeConverter',
    'Session',
    'TuiAppCase',
    'close_screens',
    'restore_screen_state',
    'settle',
    'snapshot_screen_state',
    'wait_until',
]
