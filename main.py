import sys
import logging
import threading
from pathlib import Path
from logging.handlers import RotatingFileHandler

from core.constants import APP_VERSION


def install_exception_hooks(logger_name: str = 'MediaConverter') -> None:
    """安装全局异常钩子：未捕获异常必须至少写进日志，而不是静默 abort。

    PyQt6 对槽函数 / QThread.run 里逃出的异常默认会调用 ``sys.excepthook``；
    默认钩子打印 traceback 后以 ``qFatal`` 终止进程。GUI 是 ``--windowed`` 打包，
    安装版根本没有 stderr，用户只会看到"窗口突然消失"。因此这里接管钩子：
    - 始终写 ``converter.log``；
    - 主线程异常再弹一次中文错误框（通过 QTimer 回主线程，避免跨线程弹窗）。
    """
    logger = logging.getLogger(logger_name)

    def _show_message(message: str) -> None:
        try:
            from PyQt6.QtCore import QTimer
            from PyQt6.QtWidgets import QMessageBox

            def _popup():
                QMessageBox.critical(
                    None, "程序遇到错误",
                    f"{message}\n\n详细信息已写入 history/converter.log。")

            QTimer.singleShot(0, _popup)
        except (ImportError, RuntimeError, AttributeError):
            pass

    def _hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "未捕获异常", exc_info=(exc_type, exc_value, exc_tb))
        if threading.current_thread() is threading.main_thread():
            _show_message(f'{exc_type.__name__}: {exc_value}')

    sys.excepthook = _hook
    threading.excepthook = lambda args: _hook(
        args.exc_type, args.exc_value, args.exc_traceback)

    try:
        from PyQt6.QtCore import QtMsgType, qInstallMessageHandler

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

    只创建 QApplication + ThemeManager，不启动主窗口、不进入事件循环；
    CI 里用 ``MC_GUI_SMOKE=1`` 运行打包后的 exe，能抓住 onedir 漏 data 文件、
    QSS 模板缺失、图标渲染失败这类"能打包但装完打不开"的问题。
    """
    from PyQt6.QtWidgets import QApplication

    from gui.theme import ThemeManager

    app = QApplication.instance() or QApplication([])
    manager = ThemeManager(app, Path(__file__).parent)
    manager.load_theme(manager.current)
    app.processEvents()
    return 0 if manager.qss_text() else 1


def main():
    import os
    from PyQt6.QtWidgets import QApplication
    from core.paths import history_dir
    from gui.theme import ThemeManager, set_theme

    if os.environ.get('MC_GUI_SMOKE') == '1' or '--self-test' in sys.argv[1:]:
        return gui_smoke_test()

    ROOT = Path(__file__).parent
    sys.path.insert(0, str(ROOT))

    # 日志目录走运行时路径：程序目录不可写时（Linux /usr、macOS /Applications）
    # 自动回落到用户数据目录，避免启动时 mkdir 直接失败。
    log_dir = history_dir()
    _handler = RotatingFileHandler(
        str(log_dir / 'converter.log'),
        maxBytes=1024 * 1024, backupCount=2, encoding='utf-8'
    )
    _handler.setFormatter(logging.Formatter(
        '%(asctime)s [%(levelname)s] %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(_handler)
    app = QApplication(sys.argv)
    install_exception_hooks('MediaConverter')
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
