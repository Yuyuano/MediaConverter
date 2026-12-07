#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨平台测试夹具：把 ``core.platform_compat`` 的平台标志钉到指定平台。

产品代码全部在**运行期**读取 :mod:`core.platform_compat` 的常量与函数
（``pc.IS_WINDOWS`` / ``pc.FFMPEG_EXE`` / ``pc.path_sep()`` …），所以在测试里
patch 该模块的属性，就能在本机复现 Windows / macOS / Linux 三条分支，而不必
依赖 CI 实际跑在哪个系统上。

用法：

* 断言 **Windows 行为**（winget、``.exe``、``;`` 分隔符、PowerShell 更新器等）
  的用例用 :func:`windows_platform` 或继承 :class:`WindowsBehaviorMixin`；
* 验证 **POSIX 分支** 的用例用 :func:`posix_platform`。

注意：``path_sep()`` 的实现读的是 ``os.pathsep``（本机真实值），因此在
Windows 主机上模拟 POSIX、或在 POSIX 主机上模拟 Windows 时，都必须显式把它
patch 成对应平台的分隔符 —— 只改 ``IS_WINDOWS`` 是不够的。
"""

import contextlib
from unittest.mock import patch

from core import platform_compat as pc


def _windows_patches(path_sep):
    """构造「假装是 Windows」的 patch 列表（供 ExitStack 使用）"""
    return [
        patch.object(pc, 'IS_WINDOWS', True),
        patch.object(pc, 'IS_MACOS', False),
        patch.object(pc, 'IS_LINUX', False),
        patch.object(pc, 'AUTO_UPDATE_SUPPORTED', True),
        patch.object(pc, 'EXE_SUFFIX', '.exe'),
        patch.object(pc, 'FFMPEG_EXE', 'ffmpeg.exe'),
        patch.object(pc, 'FFPROBE_EXE', 'ffprobe.exe'),
        patch.object(pc, 'current_platform', lambda: pc.PLATFORM_WINDOWS),
        patch.object(pc, 'auto_update_supported', lambda: True),
        patch.object(pc, 'path_sep', return_value=path_sep),
    ]


def _posix_patches(macos, path_sep):
    """构造「假装是 POSIX（Linux / macOS）」的 patch 列表"""
    return [
        patch.object(pc, 'IS_WINDOWS', False),
        patch.object(pc, 'IS_MACOS', macos),
        patch.object(pc, 'IS_LINUX', not macos),
        patch.object(pc, 'AUTO_UPDATE_SUPPORTED', False),
        patch.object(pc, 'EXE_SUFFIX', ''),
        patch.object(pc, 'FFMPEG_EXE', 'ffmpeg'),
        patch.object(pc, 'FFPROBE_EXE', 'ffprobe'),
        patch.object(pc, 'current_platform',
                     lambda: pc.PLATFORM_MACOS if macos else pc.PLATFORM_LINUX),
        patch.object(pc, 'auto_update_supported', lambda: False),
        patch.object(pc, 'path_sep', return_value=path_sep),
    ]


@contextlib.contextmanager
def windows_platform(path_sep=';'):
    """把平台标志临时钉成 Windows（退出时自动还原）

    Args:
        path_sep: ``path_sep()`` 的返回值（PyInstaller ``--add-data`` 分隔符）
    """
    with contextlib.ExitStack() as stack:
        for ctx in _windows_patches(path_sep):
            stack.enter_context(ctx)
        yield


@contextlib.contextmanager
def posix_platform(macos=False, path_sep=':'):
    """把平台标志临时钉成 Linux（``macos=True`` 时为 macOS），退出时还原

    Args:
        macos: True 模拟 macOS，False 模拟 Linux
        path_sep: ``path_sep()`` 的返回值（POSIX 为 ``:``）
    """
    with contextlib.ExitStack() as stack:
        for ctx in _posix_patches(macos, path_sep):
            stack.enter_context(ctx)
        yield


class WindowsBehaviorMixin:
    """断言 Windows 行为的测试类：setUp 钉到 Windows，cleanup 自动还原

    ``setUp`` 会先调用 ``super().setUp()``，因此可以直接混入已有
    ``setUp`` / ``tearDown`` 的测试类（测试类自己的 ``setUp`` 记得调用
    ``super().setUp()`` 即可，本混入类本身不定义 ``tearDown``）。
    """

    def setUp(self):
        super().setUp()
        ctx = windows_platform()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
