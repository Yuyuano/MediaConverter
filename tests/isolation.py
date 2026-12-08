#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行时数据隔离夹具：让用例写临时目录，而不是项目的 ``history/`` 与 ``tmp/``。

**为什么要这个**：``MediaConverter()`` 内部持有真实的 ``HistoryManager``，落盘位置
由 :func:`core.paths.history_dir` 决定（源码运行时 = 程序目录下的 ``history/``）。
用例只要让 ``_run_ffmpeg`` 走成功路径（哪怕 Popen 是 mock 的），``add_record`` 就会
把 "in.mp4 → out.mp4" 之类的记录写进开发者本机真实的历史文件——实测每跑一次
``tests.test_converter_core`` 都会改写 ``history/history.json`` 的时间戳。

修法：把 :func:`core.paths.data_root` 临时指到临时目录。``history_dir()`` /
``tmp_dir()`` / ``HistoryManager`` 都经由它取根目录，所以一处替换即可覆盖全部
运行时产物（历史、``converter.log``、``presets.json``、FFmpeg 指纹缓存等）。

两种用法：

.. code-block:: python

    # 1) 整个模块隔离（最省事，推荐给会实例化 MediaConverter 的测试模块）
    from isolation import DataRootIsolation

    _ISOLATION = DataRootIsolation()

    def setUpModule():
        _ISOLATION.start()

    def tearDownModule():
        _ISOLATION.stop()

    # 2) 单个用例隔离
    with temp_data_root() as root:
        ...

注意：``DataRootIsolation`` patch 的是 ``core.paths.data_root`` 本身，所以
**不要**给 ``tests/test_paths.py`` 这类专门验证 data_root 回落逻辑的用例套用。
"""

import contextlib
import tempfile
from pathlib import Path
from unittest.mock import patch

from core import paths

#: 临时目录前缀（便于出问题时在系统 %TEMP% 里认出来）
TMP_PREFIX = 'mediaconverter-tests-'


class DataRootIsolation:
    """把 :func:`core.paths.data_root` 钉到临时目录，可开关、可重复 start/stop"""

    def __init__(self, prefix: str = TMP_PREFIX):
        self._prefix = prefix
        self._tmp = None
        self._patch = None
        self.root = None

    def start(self) -> Path:
        """开始隔离，返回本次的数据根目录（``history/`` 与 ``tmp/`` 都在它下面）"""
        if self._patch is not None:
            raise RuntimeError('DataRootIsolation 已经启动，不能重复 start()')
        self._tmp = tempfile.TemporaryDirectory(prefix=self._prefix)
        self.root = Path(self._tmp.name) / 'data'
        self.root.mkdir(parents=True, exist_ok=True)
        self._patch = patch.object(paths, 'data_root', lambda: self.root)
        self._patch.start()
        return self.root

    def stop(self) -> None:
        """停止隔离并删除临时目录（未启动时是空操作）"""
        if self._patch is not None:
            self._patch.stop()
            self._patch = None
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None
        self.root = None


@contextlib.contextmanager
def temp_data_root():
    """上下文管理器版本：``with temp_data_root() as root:``（退出时自动还原）"""
    isolation = DataRootIsolation()
    root = isolation.start()
    try:
        yield root
    finally:
        isolation.stop()
