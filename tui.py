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

日志级别：默认 ``INFO``；排查问题时可设 ``MEDIACONVERTER_DEBUG=1`` 临时降到
``DEBUG``（与 GUI 入口 ``main.py`` 一致，文件 ``history/converter.log`` 跟随
root 级别；控制台日志仍受 TUI 闸门静音）。

自检开关（打包 / CI 用，不是后门）：
    ``MC_TUI_SMOKE=1`` 启动无头自检：在内存里创建一次 App、挂载界面并运行约
    2 秒，验证冻结环境下 Textual 默认资源可加载、CSS 可解析、界面能组合，然后
    直接退出，不进入交互界面、不读取键盘输入、不安装日志、不执行启动清理、
    不读写用户数据（``history/`` 与 ``tmp/`` 保持原样）。

    * 退出码：``0`` 表示自检通过；非 ``0`` 表示自检失败（异常原样抛出，便于
      CI 判定）；``Ctrl+C`` 仍按入口约定返回 ``130``。
    * 自检模式默认关闭更新自动检查（``MEDIACONVERTER_NO_UPDATE_CHECK=1``），
      避免 CI / 打包验证时联网。
    * 只认精确值 ``'1'``；正式运行时不要设置该变量。
"""

import logging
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


def _cleanup_stale_runtime() -> None:
    """启动清理：删除上次异常退出遗留的超龄临时文件（失败只记日志）

    清理范围由 core 决定：``tmp/subs``（视频编辑导出临时字幕）与
    ``tmp/sprites``（剪辑时间轴缩略图）。在 App 启动之前同步执行，不占用
    Textual 事件循环；清理失败不能阻止 TUI 启动。
    """
    from core import export_plan, sprites

    log = logging.getLogger('MediaConverter')
    for label, cleanup in (
        ('subs', export_plan.cleanup_stale),
        ('sprites', sprites.cleanup_stale),
    ):
        try:
            removed = cleanup()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            log.debug('启动清理 %s 临时残留失败: %s', label, exc)
        else:
            if removed:
                log.info('启动清理 %s 临时残留: %d 项', label, removed)


def _run_smoke_test() -> int:
    """打包冒烟：不安装日志、不执行启动清理、不读写用户数据。"""
    import asyncio

    from tui.log_bridge import set_console_enabled

    previous = set_console_enabled(False)
    # 自检不联网：关闭启动自动检查更新（不影响用户手动检查）
    os.environ.setdefault('MEDIACONVERTER_NO_UPDATE_CHECK', '1')
    try:
        # 语言先于 import App（BINDINGS 文案在类定义时生成）
        from tui.i18n import configure_language

        configure_language(os.environ.get('MEDIACONVERTER_LANG'))

        from tui.app import MediaConverterTUI

        async def _smoke() -> None:
            """headless 启动一次并立即退出（会加载 Textual 默认 tcss 资源并完成初始化）"""
            app = MediaConverterTUI(smoke=True)
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause(2.0)

        asyncio.run(_smoke())
    finally:
        set_console_enabled(previous)
    return 0


def main() -> int:
    """
    启动 TUI 主程序

    Returns:
        int: 进程退出码
    """
    _prepare_stdio()

    # 打包冒烟检查（自检开关语义见模块 docstring）：
    #   MC_TUI_SMOKE=1 MediaConverterTUI.exe
    # 通过 → 退出码 0；失败 → 异常抛出、进程以非 0 退出；不进入交互界面。
    # 必须在安装日志 / 启动清理（会创建或删除 history/、tmp/ 文件）之前分流。
    if os.environ.get('MC_TUI_SMOKE') == '1':
        return _run_smoke_test()

    # ① 关闭控制台日志闸门（先于 import App）
    from tui.log_bridge import install_tui_logging, set_console_enabled

    previous = set_console_enabled(False)
    install_tui_logging()

    # ② 解析语言（同样先于 import App：BINDINGS 文案在类定义时生成）
    from tui.i18n import configure_language

    configure_language(os.environ.get('MEDIACONVERTER_LANG'))

    # 启动清理（超龄临时字幕 / 缩略图残留），失败不影响启动
    _cleanup_stale_runtime()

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
