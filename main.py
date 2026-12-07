import sys
import logging
from pathlib import Path
from logging.handlers import RotatingFileHandler

from core.constants import APP_VERSION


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


def main():
    from PyQt6.QtWidgets import QApplication
    from core.paths import history_dir
    from gui.theme import ThemeManager, set_theme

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
    main()
