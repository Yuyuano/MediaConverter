#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MediaConverter — TUI 入口（PyInstaller 打包目标）

Windows 双击 ``MediaConverterTUI\\MediaConverterTUI.exe``；Linux / macOS
运行打包产物 ``./MediaConverterTUI``（无 ``.exe`` 后缀）；源码下三平台都是
``python tui.py``。GUI 版本仍由 ``main.py`` 启动。

启动顺序（重要）：

1. 先关控制台日志闸门（:func:`tui.log_bridge.set_console_enabled`）——
   必须在 ``import tui.app`` **之前**，否则配置加载 / 模块导入 / Textual
   启动空窗期产生的日志会直接写终端、覆盖界面；
2. 安装 TUI 日志（文件 handler + 共享闸门控制台 handler）；
3. 解析界面语言（``MEDIACONVERTER_LANG`` 或系统语言）——也必须早于
   导入 App，因为 Textual 的 ``BINDINGS`` 文案在类定义时生成；
4. 导入并启动 ``MediaConverterTUI``。

界面语言：``MEDIACONVERTER_LANG=zh|en``，未设置时跟随系统语言。
"""

import os
import sys
from pathlib import Path

# 源码运行时把项目根目录加入 sys.path；PyInstaller 冻结环境由自身处理
_PROJECT_ROOT = Path(__file__).resolve().parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def _prepare_stdio() -> None:
    """把标准输出 / 标准错误切到 UTF-8，避免中文与框线字符乱码

    Windows 控制台默认使用本地代码页（cp936 / cp1252）；Linux / macOS 在
    ``LANG=C``、``LC_ALL=POSIX`` 或未配置 UTF-8 locale 的终端里，``sys.stdout``
    的编码也可能是 ASCII —— 两种情况都会让 Textual 画界面时抛
    ``UnicodeEncodeError``。因此三个平台统一尝试 ``reconfigure``：

    * 编码固定为 UTF-8；
    * ``errors='replace'`` 兜底（字体缺字时显示替换符，而不是整个界面崩掉）；
    * 不支持 ``reconfigure`` 的流（被替换成 ``StringIO`` / 管道 / BytesIO）或
      已关闭的流静默跳过。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')  # type: ignore[union-attr]
        except (AttributeError, OSError, ValueError):
            pass


def main() -> int:
    """
    启动 TUI 主程序

    Returns:
        int: 进程退出码
    """
    _prepare_stdio()

    # ① 关闭控制台日志闸门（先于 import App）
    from tui.log_bridge import install_tui_logging, set_console_enabled

    previous = set_console_enabled(False)
    install_tui_logging()

    # ② 解析语言（同样先于 import App：BINDINGS 文案在类定义时生成）
    from tui.i18n import configure_language

    configure_language(os.environ.get('MEDIACONVERTER_LANG'))

    # 打包冒烟检查：验证「冻结环境下 textual 资源可加载 + App 能组合」，不进入交互界面。
    # 用于 CI / 打包后自检：MC_TUI_SMOKE=1 MediaConverterTUI.exe
    if os.environ.get('MC_TUI_SMOKE') == '1':
        import asyncio

        from tui.app import MediaConverterTUI

        async def _smoke() -> None:
            """headless 启动一次并立即退出（会加载 Textual 默认 tcss 资源并完成初始化）"""
            app = MediaConverterTUI()
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause(2.0)

        asyncio.run(_smoke())
        set_console_enabled(previous)
        return 0

    # ③ 导入并运行 App
    from tui.app import MediaConverterTUI

    try:
        MediaConverterTUI().run()
    finally:
        # 恢复入口前的控制台闸门状态（正常退出时界面已还原，终端可继续使用）
        set_console_enabled(previous)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        # TUI 运行期间不应有控制台输出，Ctrl+C 直接静默退出
        sys.exit(130)
