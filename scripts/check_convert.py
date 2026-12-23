"""检查转换页「编码细节」不再显示 GPU 复选框（开发机截图冒烟）。"""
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
    window.sidebar.set_active(0)
    for _ in range(30):
        app.processEvents()
    pump = getattr(window.pages['video'], 'param_panel', None)
    print('[convert] gpu check visible =', pump.check_gpu.isVisible(),
          '| hidden =', pump.check_gpu.isHidden(),
          '| enabled =', pump.check_gpu.isEnabled())
    print('[convert] group hint =', pump._gpu_hint.text())
    image = grab_window_image(window)
    image.save(str(out / 'convert_page.png'), 'PNG')
    window._force_quit = True
    window.close()
    app.processEvents()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
