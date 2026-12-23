"""检查剪辑页导出设置新增的码率控制 / lookahead UI（开发机截图冒烟）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtWidgets import QApplication  # noqa: E402

from capture_screenshot import grab_window_image  # noqa: E402
from core.app_settings import AppSettings  # noqa: E402
from core import paths, updater  # noqa: E402
from gui.main_window import MainWindow  # noqa: E402
from gui.theme import ThemeManager, set_theme  # noqa: E402


def main():
    # 运行时数据（history/、converter.log、tmp/）钉在 tmp/inspect/data：
    # 脚本会构造真实 MainWindow，否则会把本机历史/日志写进仓库根。
    paths.override_data_root(ROOT / 'tmp' / 'inspect' / 'data')
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app, ROOT)
    set_theme(theme)
    theme.load_theme(theme.current)
    out = ROOT / 'tmp' / 'inspect'
    window = MainWindow(
        theme_mgr=theme,
        update_settings=updater.UpdateSettings.load(out / 'verify_update.json'),
        app_settings=AppSettings.load(out / 'verify_settings.json'))
    window.resize(1360, 900)
    window.show()
    window.raise_()
    window.sidebar.set_active(3)
    page = window.edit_page
    page.open_file(str(ROOT / 'tmp' / 'demo' / 'MIKU_EXPO_10th_excerpt.mp4'))
    for _ in range(120):
        app.processEvents()
    bar = page.params_scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    for _ in range(30):
        app.processEvents()
    print('[edit] rate visible =', page.combo_rate_control.isVisible(),
          'lookahead =', page.check_lookahead.isVisible(),
          'scroll max =', bar.maximum(), 'value =', bar.value())
    image = grab_window_image(window)
    image.save(str(out / 'edit_export_card.png'), 'PNG')
    window._force_quit = True
    window.close()
    app.processEvents()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
