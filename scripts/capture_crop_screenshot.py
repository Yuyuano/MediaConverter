"""抓取框选裁剪示例图：docs/screenshots/gui-crop-overlay.png。

用法：
    .venv\\Scripts\\python.exe scripts\\capture_crop_screenshot.py

需要桌面会话（真实 Windows 字体渲染中文；offscreen 平台会出 tofu 方块）。
不显示窗口、不抢焦点：隐藏控件直接 grab()。素材用 tmp/demo/MIKU_EXPO_10th.mp4
的 85s 帧（眼球特写），截帧只落 tmp/。
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtGui import QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from core import platform_compat as pc  # noqa: E402
from core.paths import tmp_dir  # noqa: E402

VIDEO = ROOT / 'tmp' / 'demo' / 'MIKU_EXPO_10th.mp4'
OUT = ROOT / 'docs' / 'screenshots' / 'gui-crop-overlay.png'
FRAME_SECONDS = 85.0
CROP_BOX = (400, 200, 1200, 700)


def _ffmpeg() -> str:
    bundled = ROOT / 'ffmpeg' / pc.FFMPEG_EXE
    if bundled.is_file():
        return str(bundled)
    found = shutil.which('ffmpeg')
    return found or ''


def main() -> int:
    from gui.theme import ThemeManager, set_theme
    from gui.widgets.card import Card
    from gui.widgets.crop_overlay import CropOverlay

    app = QApplication.instance() or QApplication([])
    if 'offscreen' in app.platformName().lower():
        print('[warn] offscreen 平台缺中文字体，示例图会出现方块；请在桌面会话运行')
    theme = ThemeManager(app, ROOT)
    set_theme(theme)
    theme.load_theme(theme.current)

    ffmpeg = _ffmpeg()
    if not ffmpeg or not VIDEO.is_file():
        print('[error] 需要 ffmpeg 与 tmp/demo/MIKU_EXPO_10th.mp4 素材')
        return 1
    frame = tmp_dir() / 'crop_demo_frame.png'
    frame.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
           '-ss', f'{FRAME_SECONDS:.3f}', '-i', str(VIDEO),
           '-frames:v', '1', str(frame)]
    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=30,
                                **pc.no_window_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        print('[error] 截帧失败:', exc)
        return 1
    if result.returncode != 0 or not frame.is_file():
        print('[error] 截帧失败:', (result.stderr or b'')[-300:])
        return 1

    card = Card('预览', '框选裁剪 · 回车应用 / Esc 取消')
    overlay = CropOverlay()
    card.add(overlay)
    card.resize(1000, 640)
    card.layout().activate()
    overlay.set_frame(QPixmap(str(frame)), CROP_BOX)
    overlay.check_lock.setChecked(True)
    card.layout().activate()
    app.processEvents()

    image = card.grab().toImage()
    if image.isNull():
        print('[error] grab 返回空图')
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(OUT), 'PNG')
    print(f'saved {OUT} {image.width()}x{image.height()}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
