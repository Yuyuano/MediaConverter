"""MediaConverter GUI 入口（PyInstaller 打包目标）。

启动顺序（重要）：

1. **先安装异常兜底**（:func:`install_exception_hooks`）：未捕获异常写日志、
   主线程异常弹中文错误框、Qt 自身日志转进 logging。此后日志 / QApplication /
   主题任何一步初始化失败都不会在 ``--windowed`` 下无声无息地退出；
2. 再配置日志 handler（默认 ``INFO``，仅 ``MEDIACONVERTER_DEBUG=1`` 时 ``DEBUG``）：
   日志文件打不开时回退 stderr（有终端）或 NullHandler（无 stderr），绝不因日志
   初始化失败导致 GUI 起不来；
3. 创建 QApplication、主题与主窗口。

自检开关（打包 / CI 用，不是后门）：

    自检只用于验证「冻结环境能加载 Qt 主题 QSS / SVG 图标」，不会打开主窗口、
    不进入事件循环、不读取键盘、不写用户数据（日志 handler 在自检分支之后才安装）、
    不发起网络请求；它不是可执行代码后门，也不接受外部传入的命令。

    * ``MC_GUI_SMOKE=1``（环境变量，只认精确值 ``'1'``）或命令行 ``--self-test``
      （``sys.argv[1:]`` 中任意位置）二选一即可触发；
    * 退出码：``0`` 自检通过；``1`` QSS 为空（主题未加载）；自检过程中抛出的异常
      不在此吞掉，交给入口以非 0 退出码暴露给 CI；
    * 正式运行时不要设置该变量 / 传该参数——它会让程序「秒退且退出码 0」，
      自动化启动脚本里会被误判为正常运行。CI 的打包冒烟在 ``ci.yml`` / ``release.yml``
      中显式使用；语义与 TUI 的 ``MC_TUI_SMOKE=1`` 保持一致。

日志级别：默认 ``INFO``；排查问题时可设 ``MEDIACONVERTER_DEBUG=1`` 临时降到 ``DEBUG``。
"""

import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, Optional

from core.constants import APP_VERSION

#: GUI 冒烟环境变量：只认精确值 ``'1'``（见模块文档「自检开关」）
GUI_SMOKE_ENV = 'MC_GUI_SMOKE'
#: 命令行自检开关：等价于 ``MC_GUI_SMOKE=1``（见模块文档「自检开关」）
SELF_TEST_FLAG = '--self-test'
#: 日志级别环境变量：仅精确值 ``'1'`` 时使用 DEBUG，其余一律 INFO
DEBUG_ENV = 'MEDIACONVERTER_DEBUG'
#: 同一未捕获异常在此时间窗口内只弹一次模态框（其余仅写日志）
EXCEPTION_POPUP_DEDUP_SECONDS = 60.0
#: 两次弹窗的最小间隔：不同异常也限频，避免异常风暴刷屏
EXCEPTION_POPUP_MIN_INTERVAL_SECONDS = 5.0

_LOG_FORMAT = '%(asctime)s [%(levelname)s] %(message)s'
_LOG_DATE_FORMAT = '%Y-%m-%d %H:%M:%S'


def _root_log_level() -> int:
    """root logger 级别：默认 ``INFO``，仅 ``MEDIACONVERTER_DEBUG=1`` 时 ``DEBUG``。

    Returns:
        int: ``logging.DEBUG`` 或 ``logging.INFO``
    """
    return logging.DEBUG if os.environ.get(DEBUG_ENV) == '1' else logging.INFO


def _show_error_popup(message: str) -> None:
    """在主线程弹一次中文错误框（没有 Qt / 没有 GUI 时静默跳过）。

    用 ``QTimer.singleShot(0, ...)`` 把弹窗排到事件循环，避免异常正发生在 Qt
    槽函数 / 绘制流程中时重入；``QMessageBox.critical`` 无父窗口，放在主线程调用。
    """
    try:
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QMessageBox

        def _popup() -> None:
            QMessageBox.critical(
                None, "程序遇到错误",
                f"{message}\n\n详细信息已写入 history/converter.log。")

        QTimer.singleShot(0, _popup)
    except (ImportError, RuntimeError, AttributeError):
        pass


class _PopupThrottle:
    """未捕获异常弹窗限频器：同一异常去重 + 全局最小间隔。

    只影响「弹模态框」；每一次未捕获异常仍然完整写入日志（含 traceback）。
    同一条异常在 ``dedup_seconds`` 内只弹一次；任意两次弹窗之间至少间隔
    ``min_interval_seconds``（不同异常连续爆发时也只弹第一个）。
    """

    def __init__(
        self,
        dedup_seconds: float = EXCEPTION_POPUP_DEDUP_SECONDS,
        min_interval_seconds: float = EXCEPTION_POPUP_MIN_INTERVAL_SECONDS,
    ) -> None:
        self._dedup_seconds = float(dedup_seconds)
        self._min_interval_seconds = float(min_interval_seconds)
        self._last_key: Optional[str] = None
        self._last_at: Optional[float] = None
        #: 被抑制的弹窗次数（仅用于日志说明）
        self.suppressed = 0

    def allow(self, key: str, now: float) -> bool:
        """判断本次异常是否允许弹窗。

        Args:
            key: 异常标识（通常为 ``类型名: 消息``）
            now: 当前时间（秒；单调时钟）

        Returns:
            bool: True 允许弹窗并记录本次；False 抑制（只写日志）
        """
        if self._last_at is not None:
            elapsed = now - self._last_at
            if key == self._last_key and elapsed < self._dedup_seconds:
                self.suppressed += 1
                return False
            if elapsed < self._min_interval_seconds:
                self.suppressed += 1
                return False
        self._last_key = key
        self._last_at = now
        return True


def build_exception_hook(
    logger_name: str = 'MediaConverter',
    *,
    popup: Optional[Callable[[str], None]] = None,
    clock: Optional[Callable[[], float]] = None,
):
    """构造未捕获异常钩子（暴露成独立函数便于单测注入弹窗与时钟）。

    Args:
        logger_name: 记录未捕获异常的 logger 名
        popup: 弹窗回调；None 时使用 :func:`_show_error_popup`
        clock: 时钟函数；None 时使用 :func:`time.monotonic`

    Returns:
        Callable: 与 ``sys.excepthook`` 同签名的钩子
    """
    logger = logging.getLogger(logger_name)
    show = popup or _show_error_popup
    now_fn = clock or time.monotonic
    throttle = _PopupThrottle()

    def _hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "未捕获异常", exc_info=(exc_type, exc_value, exc_tb))
        if threading.current_thread() is not threading.main_thread():
            # 工作线程异常只写日志：跨线程弹窗不安全，也没有父窗口可依托
            return
        key = f'{exc_type.__name__}: {exc_value}'
        if not throttle.allow(key, now_fn()):
            logger.warning(
                "未捕获异常弹窗已限频抑制（累计 %d 次），详细信息见日志", throttle.suppressed)
            return
        show(f'{exc_type.__name__}: {exc_value}')

    return _hook


def install_exception_hooks(logger_name: str = 'MediaConverter') -> None:
    """安装全局异常钩子：未捕获异常必须至少写进日志，而不是静默 abort。

    PyQt6 对槽函数 / QThread.run 里逃出的异常默认会调用 ``sys.excepthook``；
    默认钩子打印 traceback 后以 ``qFatal`` 终止进程。GUI 是 ``--windowed`` 打包，
    安装版根本没有 stderr，用户只会看到"窗口突然消失"。因此这里接管钩子：
    - 始终写 ``converter.log``；
    - 主线程异常再弹一次中文错误框（通过 QTimer 回主线程，避免跨线程弹窗）；
    - 同一异常 60 秒内 / 两次弹窗间隔 5 秒内只弹一次，其余只写日志；
    - Qt 自身日志（qDebug / qWarning / qFatal）也转进 logging。
    """
    hook = build_exception_hook(logger_name)
    sys.excepthook = hook
    threading.excepthook = lambda args: hook(
        args.exc_type, args.exc_value, args.exc_traceback)

    try:
        from PyQt6.QtCore import QtMsgType, qInstallMessageHandler

        logger = logging.getLogger(logger_name)

        def _qt_handler(mode, context, message):
            level = logging.WARNING
            if mode == QtMsgType.QtFatalMsg:
                level = logging.CRITICAL
            elif mode == QtMsgType.QtDebugMsg:
                level = logging.DEBUG
            logger.log(level, "Qt: %s", message)

        qInstallMessageHandler(_qt_handler)
    except (ImportError, AttributeError):
        pass


def configure_logging(log_dir: Optional[Path] = None) -> logging.Handler:
    """配置 root logger：文件轮转日志，失败时回退 stderr / NullHandler。

    Args:
        log_dir: 日志目录（通常是 ``core.paths.history_dir()``）；None 或不可写时回退

    Returns:
        logging.Handler: 实际挂到 root logger 上的 handler
    """
    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_LOG_DATE_FORMAT)
    root = logging.getLogger()
    root.setLevel(_root_log_level())

    handler: Optional[logging.Handler] = None
    failure_note = ''
    if log_dir is not None:
        try:
            handler = RotatingFileHandler(
                str(Path(log_dir) / 'converter.log'),
                maxBytes=1024 * 1024, backupCount=2, encoding='utf-8'
            )
        except OSError as exc:
            handler = None
            failure_note = f'日志文件不可写（{exc}），'
    else:
        failure_note = '日志目录不可用，'

    if handler is not None:
        handler.setFormatter(formatter)
        root.addHandler(handler)
        return handler

    # 回退：源码 / 终端运行写 stderr；--windowed 无 stderr 时用 NullHandler。
    # 异常钩子仍然生效（主线程异常会弹中文错误框），因此不会静默死亡。
    if sys.stderr is not None:
        fallback: logging.Handler = logging.StreamHandler(sys.stderr)
        fallback.setFormatter(formatter)
        root.addHandler(fallback)
        logging.getLogger('MediaConverter').warning(
            '%s回退到 stderr 输出（日志文件未创建）', failure_note)
        return fallback
    null_handler = logging.NullHandler()
    root.addHandler(null_handler)
    return null_handler


def configure_application(app, root: Path) -> None:
    """按平台配置 QApplication（样式 / 桌面入口 / 图标）

    * Linux：``setDesktopFileName('mediaconverter')``，让任务栏分组与
      ``mediaconverter.desktop`` 图标关联生效；
    * 非 Windows：强制 ``Fusion`` 样式 —— macOS / Linux 的原生样式对 QSS
      子控件（下拉、滚动条、滑块）实现不一致，Fusion 能保证与 Windows 同一套
      渲染；Windows 保持系统默认样式，零行为变化；
    * 图标：优先 ``ico/MediaConverter.png``（高 DPI / 任务栏更友好），缺失时
      回退 ``ico/Miku.ico``。

    Args:
        app: QApplication 实例
        root: 程序根目录
    """
    from PyQt6.QtGui import QIcon

    from core import platform_compat as pc
    from gui.theme import find_app_icon

    if pc.is_linux():
        app.setDesktopFileName("mediaconverter")
    if not pc.is_windows():
        app.setStyle("Fusion")
    icon_path = find_app_icon(root)
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))


def gui_smoke_test() -> int:
    """打包产物冒烟：验证 Qt / 主题 QSS / SVG 图标在冻结环境里能加载。

    只创建 QApplication + 隔离模式的 ThemeManager（图标在内存渲染校验、不读写
    ``history/`` 偏好与图标缓存），不启动主窗口、不进入事件循环、不读写用户
    数据、不联网；CI 里用 ``MC_GUI_SMOKE=1``（或 ``--self-test``）运行打包后的 exe，
    能抓住 onedir 漏 data 文件、QSS 模板缺失、图标渲染失败这类"能打包但装完打不开"
    的问题。语义与退出码见模块文档「自检开关」：``0`` 通过、``1`` QSS 为空；
    自检中抛出的异常原样向上抛出，让入口以非 0 退出码暴露给 CI。
    """
    from PyQt6.QtWidgets import QApplication

    from gui.theme import ThemeManager

    app = QApplication.instance() or QApplication([])
    manager = ThemeManager(app, Path(__file__).parent, isolated=True)
    manager.load_theme(manager.current)
    if not manager.verify_icons():
        raise RuntimeError('GUI 自检失败：SVG 图标无法渲染')
    app.processEvents()
    return 0 if manager.qss_text() else 1


def main():
    """GUI 入口：先装异常兜底与日志，再创建 QApplication / 主窗口。"""
    # 打包自检（语义 / 退出码见模块文档「自检开关」）：在任何日志 / 用户数据初始化
    # 之前直接返回，不写 history、不建窗口、不联网。
    if os.environ.get(GUI_SMOKE_ENV) == '1' or SELF_TEST_FLAG in sys.argv[1:]:
        return gui_smoke_test()

    ROOT = Path(__file__).parent
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    # ① 先装异常兜底：此后日志 / QApplication / 主题初始化任一步失败，主线程都会
    #    弹中文错误框并写日志（--windowed 没有 stderr，不能等 QApplication 之后再装）。
    install_exception_hooks('MediaConverter')

    # ② 再配置日志：默认 INFO；日志目录/文件不可写时回退 stderr / NullHandler。
    from core.paths import history_dir

    try:
        log_dir: Optional[Path] = history_dir()
    except OSError:
        log_dir = None
    configure_logging(log_dir)

    from PyQt6.QtWidgets import QApplication
    from gui.theme import ThemeManager, set_theme

    app = QApplication(sys.argv)
    app.setApplicationName("MediaConverter")
    app.setApplicationVersion(APP_VERSION)
    configure_application(app, ROOT)

    theme_mgr = ThemeManager(app, ROOT)
    set_theme(theme_mgr)
    theme_mgr.load_theme(theme_mgr.current)

    from gui.main_window import MainWindow
    window = MainWindow(theme_mgr)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    sys.exit(main())
