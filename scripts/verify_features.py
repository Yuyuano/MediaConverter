"""临时冒烟：黑边 / 设置页 / 智能代理（真实窗口 + libmpv）。

运行：.venv\\Scripts\\python.exe scripts\\verify_features.py
产物：tmp\\inspect\\wide_preview.png / settings_page.png
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import QPoint  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from capture_screenshot import grab_window_image  # noqa: E402
from core.app_settings import AppSettings  # noqa: E402
from core import paths, proxy_cache  # noqa: E402
from core import updater  # noqa: E402
from gui.main_window import MainWindow  # noqa: E402
from gui.theme import ThemeManager, set_theme  # noqa: E402

DEMO = ROOT / 'tmp' / 'demo'
OUT = ROOT / 'tmp' / 'inspect'


def pump(app, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)


def wait_for(app, predicate, timeout, label):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    print(f'[warn] 等待超时: {label}')
    return False


def main():
    # 运行时数据（history/、converter.log、tmp/updates、tmp/proxy）钉在
    # tmp/inspect/data：脚本会构造真实 MainWindow，否则会污染仓库根。
    paths.override_data_root(ROOT / 'tmp' / 'inspect' / 'data')
    app = QApplication.instance() or QApplication([])
    app.setApplicationName('MediaConverter')
    theme = ThemeManager(app, ROOT)
    set_theme(theme)
    theme.load_theme(theme.current)
    settings_path = OUT / 'verify_settings.json'
    settings_path.unlink(missing_ok=True)
    app_settings = AppSettings.load(settings_path)
    update_settings = updater.UpdateSettings.load(OUT / 'verify_update.json')
    window = MainWindow(theme_mgr=theme, update_settings=update_settings,
                        app_settings=app_settings)
    window.resize(1360, 900)
    window.show()
    window.raise_()
    window.activateWindow()
    window.sidebar.set_active(3)
    page = window.edit_page
    pump(app, 0.5)

    # 1) 2.39:1 素材：预览层应严格按 2.39 摆放，不应有黑边
    page.open_file(str(DEMO / 'wide_239_test.mp4'))
    ok = wait_for(app, lambda: page._pipeline is not None, 20, 'pipeline')
    wait_for(app, lambda: page._duration > 0, 10, 'info')
    pump(app, 0.8)
    stage_aspect = page.preview_stage.frame_aspect()
    geometry = page.preview_surface.geometry()
    surface_aspect = geometry.width() / geometry.height()
    print(f'[wide] pipeline={ok} stage_aspect={stage_aspect:.3f} '
          f'surface={geometry.width()}x{geometry.height()} '
          f'ratio={surface_aspect:.3f} expected={1920 / 804:.3f}')
    image = grab_window_image(window)
    image.save(str(OUT / 'wide_preview.png'), 'PNG')

    # 2) 设置页截图（临时加高 + 移到屏幕左上角，避免抓到任务栏）
    window.move(0, 0)
    window.resize(1360, 1020)
    window.sidebar.btn_settings.click()
    pump(app, 0.5)
    window.move(0, 0)
    window.raise_()
    window.activateWindow()
    pump(app, 0.3)
    client_top = window.mapToGlobal(QPoint(0, 0)).y()
    available = window.screen().availableGeometry()
    max_height = available.bottom() + 1 - client_top
    if window.height() > max_height:
        window.resize(window.width(), max_height)
        pump(app, 0.4)
    image = grab_window_image(window)
    image.save(str(OUT / 'settings_page.png'), 'PNG')
    print('[settings] capture', image.width(), image.height(),
          'client_top=', client_top, 'available_bottom=', available.bottom())
    window.resize(1360, 900)
    print('[settings] combos:', page.parent() is not None,
          window.settings_page.combo_quality.currentData(),
          window.settings_page.combo_cache.currentData())

    # 3) 1440p 素材 + 智能档：先 vf 降质播放，代理生成中；就绪后播放中直接切源
    window.sidebar.set_active(3)
    pump(app, 0.2)
    uhd_source = str(DEMO / 'uhd_test.mp4')
    proxy_cache.remove(uhd_source)
    page.open_file(uhd_source)
    wait_for(app, lambda: page._pipeline is not None, 20, 'pipeline2')
    wait_for(app, lambda: page._duration > 0, 10, 'info2')
    started = wait_for(
        app, lambda: bool(page._proxy_paths) or bool(page._proxy_workers),
        30, 'proxy start')
    page._toggle_play()
    pump(app, 1.0)
    playing_before = bool(page._pipeline and not page._pipeline.paused)
    ready = wait_for(app, lambda: bool(page._proxy_paths), 120, 'proxy ready')
    pump(app, 1.0)
    clip = page._current_clip()
    source = clip.source if clip is not None else ''
    proxy = page._proxy_paths.get(source, '')
    print(f'[proxy] started={started} ready={ready} '
          f'playing_before_switch={playing_before}')
    print('[proxy] proxy_path=', proxy)
    print('[proxy] pipeline_source=', page._pipeline_source)
    print('[proxy] using_proxy=', bool(proxy)
          and Path(page._pipeline_source) == Path(proxy))
    print('[proxy] still_playing=', bool(page._pipeline
                                       and not page._pipeline.paused),
          'timer=', page._play_timer.isActive())
    print('[proxy] proxy_size=',
          Path(proxy).stat().st_size if proxy and Path(proxy).is_file() else 0)
    image = grab_window_image(window)
    image.save(str(OUT / 'proxy_preview.png'), 'PNG')

    page.cleanup()
    window._force_quit = True
    window.close()
    pump(app, 0.3)
    app.quit()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
