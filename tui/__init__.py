#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MediaConverter TUI 包

分层（与 D:\\局域网扫描\\src\\tui 对齐）：

- ``app.py``：只做 UI —— Textual App / ModalScreen / CSS / BINDINGS / 控件事件；
- ``worker.py``：只做业务 —— ffmpeg 初始化、探测、转换、批量、输出路径；
  不 import textual，也不碰任何 widget；
- ``log_bridge.py``：桥接 —— 控制台日志闸门 + logging → 日志面板；
- ``i18n.py``：``t('中文', 'English')`` 成对文案。

依赖方向：``tui.py`` → ``tui`` → ``core``。GUI（``main.py`` → ``gui``）与
TUI 互不 import，只共享 ``core``，因此两者可分别打包。
"""
