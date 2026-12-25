"""临时：记录主窗口构造期间被显示的无父控件（启动闪窗排查）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

from core import paths, updater  # noqa: E402
from core.app_settings import AppSettings  # noqa: E402
from gui.main_window import MainWindow  # noqa: E402
from gui.theme import ThemeManager, set_theme  # noqa: E402

# 构造真实 MainWindow 会写 history/ 与 tmp/：隔离到 tmp/inspect/data，
# 避免污染仓库根目录（与 check_convert.py / capture_screenshot.py 一致）。
paths.override_data_root(ROOT / 'tmp' / 'inspect' / 'data')


def main():
    app = QApplication.instance() or QApplication([])
    shown = []
    orig_set_visible = QWidget.setVisible
    orig_show = QWidget.show

    def describe(widget):
        return (f'{type(widget).__module__}.{type(widget).__name__} '
                f'name={widget.objectName()!r} title={widget.windowTitle()!r} '
                f'parent={type(widget.parent()).__name__ if widget.parent() else None}')

    def set_visible(widget, visible):
        if visible and widget.parent() is None:
            shown.append(('setVisible', describe(widget)))
            import traceback
            print('[flash] STACK for', describe(widget))
            traceback.print_stack(limit=12)
        return orig_set_visible(widget, visible)

    def show(widget):
        if widget.parent() is None:
            shown.append(('show', describe(widget)))
            import traceback
            print('[flash] STACK for show', describe(widget))
            traceback.print_stack(limit=12)
        return orig_show(widget)

    QWidget.setVisible = set_visible
    QWidget.show = show
    try:
        theme = ThemeManager(app, ROOT)
        set_theme(theme)
        theme.load_theme(theme.current)
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        out = Path(tmp.name)
        window = MainWindow(
            theme_mgr=theme,
            update_settings=updater.UpdateSettings.load(out / 'update.json'),
            app_settings=AppSettings.load(out / 'settings.json'))
        print(f'[flash] parentless shown during construction: {len(shown)}')
        for source, info in shown:
            print(f'  {source}: {info}')
        window.show()
        app.processEvents()
        print('[flash] top-level widgets after show:')
        for widget in app.topLevelWidgets():
            if widget.isVisible():
                print('  ', type(widget).__name__, widget.objectName(),
                      widget.windowTitle(), widget.geometry().getRect())
        window._force_quit = True
        window.close()
        app.processEvents()
        tmp.cleanup()
    finally:
        QWidget.setVisible = orig_set_visible
        QWidget.show = orig_show
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
