"""抓取真实窗口截图：docs/screenshots/gui-edit.png（需要桌面会话 + libmpv）。

用法：
    .venv\\Scripts\\python.exe scripts\\capture_screenshot.py

窗口会短暂显示（约 5~20 秒，取决于雪碧图生成），抓完自动关闭。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QPoint  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from core import paths  # noqa: E402

# 构造真实 MainWindow 会写 history/ 与 tmp/：隔离到 tmp/inspect/data，
# 避免污染仓库根目录的运行时数据（与 check_convert.py / e2e_smoke.py 一致）。
paths.override_data_root(ROOT / 'tmp' / 'inspect' / 'data')

VIDEO = ROOT / 'tmp' / 'demo' / 'MIKU_EXPO_10th.mp4'
VIDEO2 = ROOT / 'tmp' / 'demo' / 'MIKU_EXPO_10th_excerpt.mp4'
OUT = ROOT / 'docs' / 'screenshots' / 'gui-edit.png'
EDIT_INDEX = 3


def pump(app, seconds: float):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)


def wait_for(app, predicate, timeout: float, label: str) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    print(f'[warn] 等待 {label} 超时')
    return False


def grab_window_image(window):
    """抓窗口客户区：优先屏幕抓取（不含标题栏 / 边框 / 阴影），回退 PrintWindow。

    ``PrintWindow`` 会把 Win11 圆角窗口的非客户区也画进位图，实测左侧多出
    8px 黑边；截图只想要客户区，所以在窗口置顶时直接用客户区屏幕坐标抓取。
    """
    from PyQt6.QtCore import QPoint
    screen = window.screen()
    window.raise_()
    window.activateWindow()
    QApplication.processEvents()
    origin = window.mapToGlobal(QPoint(0, 0))
    pixmap = screen.grabWindow(0, origin.x(), origin.y(),
                               window.width(), window.height())
    image = pixmap.toImage()
    if not image.isNull():
        return image
    return _grab_with_printwindow(window)


def _grab_with_printwindow(window):
    """回退：PrintWindow（不受遮挡影响，含 mpv 原生子窗口）"""
    import ctypes
    from ctypes import wintypes
    from PyQt6.QtGui import QImage

    width, height = int(window.width()), int(window.height())
    hwnd = int(window.winId())
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
            ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
            ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
            ('biSizeImage', wintypes.DWORD),
            ('biXPelsPerMeter', wintypes.LONG),
            ('biYPelsPerMeter', wintypes.LONG),
            ('biClrUsed', wintypes.DWORD),
            ('biClrImportant', wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [('bmiHeader', BITMAPINFOHEADER),
                    ('bmiColors', wintypes.DWORD * 3)]

    try:
        screen_dc = user32.GetWindowDC(hwnd)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
        old = gdi32.SelectObject(mem_dc, bitmap)
        try:
            painted = user32.PrintWindow(hwnd, mem_dc, 2)
            info = BITMAPINFO()
            info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            info.bmiHeader.biWidth = width
            info.bmiHeader.biHeight = -height
            info.bmiHeader.biPlanes = 1
            info.bmiHeader.biBitCount = 32
            info.bmiHeader.biCompression = 0
            buffer = ctypes.create_string_buffer(width * height * 4)
            gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer,
                            ctypes.byref(info), 0)
            image = QImage(buffer, width, height, width * 4,
                           QImage.Format.Format_ARGB32).copy()
            print('PrintWindow:', bool(painted))
            if not image.isNull():
                return image
        finally:
            gdi32.SelectObject(mem_dc, old)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(hwnd, screen_dc)
    except (AttributeError, OSError, ValueError) as exc:
        print('PrintWindow 失败:', exc)
    origin = window.mapToGlobal(QPoint(0, 0))
    pixmap = window.screen().grabWindow(0, origin.x(), origin.y(),
                                        window.width(), window.height())
    return pixmap.toImage()


def main() -> int:
    from gui.theme import ThemeManager, set_theme
    from gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    app.setApplicationName('MediaConverter')
    theme = ThemeManager(app, ROOT)
    set_theme(theme)
    theme.load_theme(theme.current)

    window = MainWindow(theme)
    screen = app.primaryScreen()
    geometry = screen.availableGeometry()
    width = min(1360, geometry.width() - 80)
    height = min(900, geometry.height() - 80)
    x = geometry.x() + max(20, (geometry.width() - width) // 2)
    y = geometry.y() + max(20, (geometry.height() - height) // 2)
    # 置顶一小会儿，保证屏幕抓取抓到的是本窗口（而不是被别的窗口挡住）
    from PyQt6.QtCore import Qt

    window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    window.resize(width, height)
    window.move(x, y)
    window.show()
    window.raise_()
    window.activateWindow()
    window.sidebar.set_active(EDIT_INDEX)
    pump(app, 0.5)

    page = window.edit_page
    page.open_file(str(VIDEO))
    ok = wait_for(app, lambda: page._pipeline is not None, 20, 'libmpv 预览')
    print('preview pipeline:', ok)
    wait_for(app, lambda: page.timeline._sprites is not None, 120,
             '时间轴缩略图')
    wait_for(app, lambda: page._duration > 0, 10, '媒体信息')
    if VIDEO2.exists():
        page._import_files([str(VIDEO2)])
        wait_for(app, lambda: str(VIDEO2) in page._pool_info, 30,
                 '视频池探测')
        wait_for(app, lambda: page.media_pool.count() >= 2, 10, '视频池条目')
        page._on_clip_dropped(str(VIDEO2), 1)
        wait_for(app, lambda: len(page._sequence.clips) >= 2, 10, '第二段')
        wait_for(app, lambda: (len(page.timeline.clips) >= 2
                               and page.timeline.clips[1].sprites is not None),
                 90, '第二段缩略图')
    page._on_clip_selected(0)
    # 入点从 0 开始，时间轴全局时间 = 源内时间；再把预览 / 游标定位到 3:29
    page._set_cut_value('start', 0.0)
    page._set_cut_value('end', 210.0)
    pump(app, 0.5)
    # 让整条序列（含第二段）完整落在时间轴可视区内，截图更完整
    page.timeline.fit_to_width()
    pump(app, 0.4)
    view_w = page.timeline.viewport().width()
    print('timeline viewport:', view_w, '| duration:', page.timeline.duration,
          '| px/s:', round(page.timeline.px_per_sec, 3),
          '| needed:', round(page.timeline.duration * page.timeline.px_per_sec, 1))
    page.timeline.set_px_per_sec(page.timeline.px_per_sec * 0.9)
    pump(app, 0.4)
    page._on_seek_requested(209.0)
    pump(app, 1.5)
    if ok:
        print('preview time_pos:', round(page._pipeline.time_pos, 2),
              '| label:', page.label_time.text())
        page.timeline.set_playhead(209.0)
        page.timeline.repaint()
    pump(app, 0.8)
    print('sequence clips:', [(clip.source.rsplit('\\', 1)[-1],
                               round(clip.start, 2), round(clip.end, 2))
                              for clip in page._sequence.clips])
    print('timeline clips:', [(clip.name, round(clip.start, 2),
                               round(clip.end, 2))
                              for clip in page.timeline.clips])

    window.raise_()
    window.activateWindow()
    pump(app, 0.5)
    image = grab_window_image(window)
    if image.isNull():
        print('[error] 抓图返回空图')
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(OUT), 'PNG')
    print(f'saved {OUT} {image.width()}x{image.height()}')
    print('preview visible:', ok, '| sprites:',
          page.timeline._sprites is not None)

    page.cleanup()
    window._force_quit = True
    window.close()
    pump(app, 0.3)
    app.quit()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
