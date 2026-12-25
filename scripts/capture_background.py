#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓自定义背景（壁纸 + 玻璃表面）的截图，生成 README 用的
``docs/screenshots/gui-background.png`` 与其变体。

README 里「自定义背景」那张图由本脚本生成。需要真实桌面会话（真实 Windows
字体渲染中文；offscreen 会出 tofu 方块），窗口设 ``WA_DontShowOnScreen`` 后
直接 ``grab()``，不会闪现也不会抢焦点。

用法::

    python scripts/capture_background.py                       # 用 --wallpaper 或自动生成
    python scripts/capture_background.py --wallpaper 壁纸.jpg
    python scripts/capture_background.py --out tmp/inspect

``--wallpaper`` 缺省时用 ffmpeg lavfi 生成一张渐变图（``tmp/inspect/wallpaper.png``），
保证脚本在任何机器上都能跑出效果图。产物默认写到 ``tmp/inspect/background/``，
``--out docs/screenshots`` 时直接覆盖 README 用的 ``gui-background.png``。

运行期数据（history/、tmp/）钉在 ``tmp/inspect/data``：脚本会构造真实
``MainWindow``，否则会把本机历史 / 日志写进仓库根。
"""
import argparse
import os
import sys
import time
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'windows')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core.platform_compat as pc                      # noqa: E402
from core import paths                                 # noqa: E402
from core.app_settings import AppSettings              # noqa: E402
from core import updater                               # noqa: E402
from PyQt6.QtCore import Qt                            # noqa: E402
from PyQt6.QtWidgets import QApplication               # noqa: E402
from gui.main_window import MainWindow                 # noqa: E402
from gui.theme import ThemeManager, set_theme          # noqa: E402

#: 截图用的壁纸参数（与 README 展示的效果一致）
BACKGROUND = dict(opacity=55, blur=0, dim=24, fit='cover')


def pump(app, seconds: float = 0.25) -> None:
    """处理事件若干秒（让布局 / 背景解码 / 动画落地）。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def make_fallback_wallpaper(target: Path) -> bool:
    """用 ffmpeg lavfi 生成一张渐变壁纸（无壁纸参数时的兜底）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = pc.FFMPEG_EXE
    result = __import__('subprocess').run(
        [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
         '-f', 'lavfi', '-i', 'gradients=size=1920x1080:c0=0x2b5876:c1=0x4e4376:'
                               'd=1:r=1',
         '-frames:v', '1', str(target)],
        capture_output=True, text=True, **pc.no_window_kwargs())
    if result.returncode != 0:
        print('生成兜底壁纸失败:', (result.stderr or '').strip()[-400:])
    return result.returncode == 0 and target.exists()


def save(window, app, target: Path, label: str) -> None:
    pump(app, 0.25)
    target.parent.mkdir(parents=True, exist_ok=True)
    window.grab().save(str(target), 'PNG')
    print(f'saved {label}: {target}')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='抓自定义背景截图')
    parser.add_argument('--wallpaper', default='',
                        help='壁纸图片路径（缺省时用 lavfi 生成渐变图）')
    parser.add_argument('--out', default='',
                        help='输出目录（默认 tmp/inspect/background；'
                             '传 docs/screenshots 直接覆盖 README 截图）')
    args = parser.parse_args(argv)

    paths.override_data_root(ROOT / 'tmp' / 'inspect' / 'data')
    out_dir = Path(args.out) if args.out else ROOT / 'tmp' / 'inspect' / 'background'
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.wallpaper:
        wallpaper = Path(args.wallpaper).expanduser().resolve()
        if not wallpaper.is_file():
            print(f'壁纸不存在: {wallpaper}')
            return 2
    else:
        wallpaper = ROOT / 'tmp' / 'inspect' / 'wallpaper.png'
        if not wallpaper.exists() and not make_fallback_wallpaper(wallpaper):
            print('没有可用壁纸，且无法生成兜底图（需要 ffmpeg）。')
            return 2
        print(f'使用兜底壁纸: {wallpaper}')

    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app, ROOT)
    set_theme(theme)
    theme.load_theme('light')

    data_dir = ROOT / 'tmp' / 'inspect' / 'data'
    settings = AppSettings.load(data_dir / 'settings.json')
    settings.set_background(enabled=True, image=str(wallpaper), **BACKGROUND)
    window = MainWindow(
        theme_mgr=theme,
        update_settings=updater.UpdateSettings.load(data_dir / 'update.json'),
        app_settings=settings)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.resize(1360, 900)
    window.show()
    pump(app, 0.6)

    host = window._background_host
    print('background enabled =', host.enabled, '| load error =', host.load_error,
          '| glass =', getattr(theme, '_glass_background', None))

    # README 主图：亮色首页 + 壁纸
    save(window, app, out_dir / ('gui-background.png'
                                 if out_dir.name == 'screenshots'
                                 else 'home_bg_light.png'), '亮色首页')

    # 变体：模糊 / 压缩页 / 高级抽屉 / 设置页（亮 / 暗）
    settings.set_background(enabled=True, image=str(wallpaper),
                            opacity=60, blur=10, dim=26, fit='cover')
    window._apply_background_settings()
    save(window, app, out_dir / 'home_bg_blur.png', '亮色首页（模糊 10px）')

    window._app_settings.set_background(enabled=True, image=str(wallpaper),
                                        **BACKGROUND)
    window._apply_background_settings()
    pump(app, 0.2)

    window.sidebar._activate_route('video.compress')
    pump(app, 0.25)
    save(window, app, out_dir / 'compress_bg_light.png', '压缩体积页')

    window.sidebar._activate_route('video.convert')
    window.pages['video'].open_advanced_drawer()
    pump(app, 0.25)
    save(window, app, out_dir / 'drawer_bg_light.png', '高级设置抽屉')
    window.pages['video'].close_advanced_drawer()
    pump(app, 0.1)

    window._open_settings()
    pump(app, 0.3)
    save(window, app, out_dir / 'settings_bg_light.png', '设置页（亮）')

    window._apply_theme_name('dark')
    pump(app, 0.3)
    save(window, app, out_dir / 'settings_bg_dark.png', '设置页（暗）')

    # 显式关闭，避免退出时触发「关闭到托盘」询问（无头抓图不该弹窗）
    window._force_quit = True
    window.close()
    app.processEvents()
    print('done:', out_dir)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
