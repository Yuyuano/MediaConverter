"""EditPage 布局探针：测量右侧参数栏最小宽度 / 水平滚动条，并截图。

用法（offscreen）：
    .venv\\Scripts\\python.exe scripts\\probe_edit.py [--video 样片路径] [--sprites]

--video: 样片路径（不再写死个人目录；不提供也能跑布局检查，只是时间轴没有真实素材）。
--sprites: 用 ffmpeg 对 --video 指定的样片抽雪碧图（缓存在 tmp/inspect/sprites.json），
           用于复现时间轴缩略图观感；必须同时提供 --video。
"""
import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtGui import QFont, QFontDatabase  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import core.platform_compat as pc  # noqa: E402

APP = QApplication([])

#: 中文字体优先级（按系统实际安装的字体族探测，不再硬编码 Windows 字体文件路径）
PREFERRED_FONTS = (
    'Microsoft YaHei UI',
    'Microsoft YaHei',
    'PingFang SC',
    'Hiragino Sans GB',
    'Noto Sans CJK SC',
    'Source Han Sans SC',
    'WenQuanYi Micro Hei',
)


def pick_ui_font() -> str:
    """从系统已安装字体中挑一个中文 UI 字体族；都没有时沿用 Qt 默认字体。"""
    families = set(QFontDatabase.families())
    for candidate in PREFERRED_FONTS:
        if candidate in families:
            return candidate
    return QApplication.font().family()


APP.setFont(QFont(pick_ui_font(), 10))
from gui.theme import ThemeManager, set_theme  # noqa: E402

THEME = ThemeManager(APP, ROOT)
set_theme(THEME)
THEME.load_theme(THEME.current)

from core.options import ConvertOptions  # noqa: E402
from core.sprites import SpriteIndex  # noqa: E402
from gui.pages.edit_page import EditPage  # noqa: E402

INSPECT_DIR = ROOT / 'tmp' / 'inspect'
CACHE = INSPECT_DIR / 'sprites.json'
DEFAULT_DURATION = 60.0


class StubConverter:
    ffmpeg_path = str(ROOT / 'ffmpeg' / pc.FFMPEG_EXE)
    ffprobe_path = str(ROOT / 'ffmpeg' / pc.FFPROBE_EXE)

    def get_default_opts(self, fmt, media_type='video'):
        return ConvertOptions(quality=23, preset='medium')

    def cleanup(self):
        pass


def parse_args(argv=None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description='EditPage 布局探针（offscreen）')
    parser.add_argument('--video', default='', help='样片路径（用于时间轴 / 雪碧图）')
    parser.add_argument('--sprites', action='store_true', help='对 --video 抽雪碧图')
    return parser.parse_args(argv)


def probe_duration(video: Path) -> float:
    """用 ffprobe 探测样片时长；失败时退回默认值（探针不因探测失败而中断）。"""
    try:
        from core.probe import MediaProbe

        duration = float(MediaProbe(StubConverter()).get_duration(str(video)))
    except (OSError, RuntimeError, ValueError, TypeError):
        return DEFAULT_DURATION
    return duration if duration > 0 else DEFAULT_DURATION


def load_sprites(video: Path, duration: float) -> SpriteIndex | None:
    """读取/生成雪碧图缓存（缓存目录 / 截图目录按需创建）。"""
    if not CACHE.exists():
        if not video.is_file():
            return None
        from core.sprites import SpriteGenerator

        gen = SpriteGenerator(StubConverter.ffmpeg_path,
                              StubConverter.ffprobe_path)
        index = gen.generate(str(video), duration)
        if index is None:
            return None
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps({
            'files': [Path(p).name for p in index.files],
            'root': index.root,
            'duration': index.duration,
            'interval': index.interval,
            'grid': index.grid,
            'thumb_w': index.thumb_w,
            'thumb_h': index.thumb_h,
        }, ensure_ascii=False), encoding='utf-8')
    data = json.loads(CACHE.read_text(encoding='utf-8'))
    root = Path(data['root'])
    files = tuple(str(root / name) for name in data['files'])
    if not files or not Path(files[0]).exists():
        return None
    return SpriteIndex(
        files=files, duration=data['duration'], interval=data['interval'],
        grid=tuple(data['grid']), thumb_w=data['thumb_w'],
        thumb_h=data['thumb_h'], source=str(video), root=str(root))


def build(width: int, height: int, with_sprites: bool,
          video: Path | None = None, duration: float = DEFAULT_DURATION) -> EditPage:
    """构造 EditPage 并按指定尺寸布局。"""
    page = EditPage(StubConverter())
    page._start_timeline_workers = lambda: None
    page.resize(width, height)
    page.show()
    APP.processEvents()
    source = str(video) if video is not None else ''
    page._media_path = source
    page._on_info_ready(source, {'valid': True, 'duration': duration})
    page._preview_timer.stop()
    APP.processEvents()
    if with_sprites and video is not None:
        index = load_sprites(video, duration)
        if index is not None:
            page.timeline.set_sprites(index)
    page.timeline.fit_to_width()
    APP.processEvents()
    return page


def _label(widget) -> str:
    text = ''
    getter = getattr(widget, 'text', None)
    if callable(getter):
        try:
            text = str(getter())
        except TypeError:
            text = ''
    name = widget.objectName()
    prefix = widget.__class__.__name__ + (f'#{name}' if name else '')
    return f'{prefix}({text[:18]!r})' if text else prefix


def _path(widget, content) -> str:
    names = []
    node = widget
    while node is not None and node is not content:
        names.append(node.__class__.__name__)
        node = node.parentWidget()
    return ' < '.join(reversed(names))


def report(page: EditPage, tag: str):
    scroll = getattr(page, 'params_scroll', None)
    print(f'\n===== {tag}  page={page.width()}x{page.height()} '
          f'page.min={page.minimumSizeHint().width()} =====')
    print('top splitter sizes:', page.top_splitter.sizes())
    if scroll is None:
        print('no params_scroll!')
        return
    viewport = scroll.viewport()
    content = scroll.widget()
    bar = scroll.horizontalScrollBar()
    print(f'scroll: viewport={viewport.width()}x{viewport.height()} '
          f'content={content.width()}x{content.height()} '
          f'content.min={content.minimumSizeHint().width()} '
          f'hbar_visible={bar.isVisible()} hbar_max={bar.maximum()}')
    print('content children min widths (top 16):')
    rows = []
    for child in content.findChildren(object):
        try:
            if not child.isWidgetType() or not child.isVisible():
                continue
            minimum = child.minimumSizeHint().width()
        except (RuntimeError, AttributeError):
            continue
        if minimum > 0:
            rows.append((minimum, child))
    rows.sort(key=lambda item: -item[0])
    for minimum, child in rows[:16]:
        print(f'  {minimum:5d}  {_path(child, content)}  :: {_label(child)}')

    from gui.widgets.card import Card
    print('cards:')
    for card in content.findChildren(Card):
        title = card.title_label.text() if hasattr(card, 'title_label') else ''
        print(f'  Card({title!r}) min={card.minimumSizeHint().width()} '
              f'body={card.body.count()} items:')
        for index in range(card.body.count()):
            item = card.body.itemAt(index)
            widget = item.widget()
            layout = item.layout()
            if widget is not None:
                print(f'    widget {_label(widget)} min='
                      f'{widget.minimumSizeHint().width()} '
                      f'hint={widget.sizeHint().width()}')
            elif layout is not None:
                print(f'    layout {type(layout).__name__} min='
                      f'{layout.minimumSize().width()} '
                      f'hint={layout.sizeHint().width()}')
                for sub in range(layout.count()):
                    sw = layout.itemAt(sub).widget()
                    if sw is not None:
                        print(f'      {_label(sw)} min='
                              f'{sw.minimumSizeHint().width()} '
                              f'hint={sw.sizeHint().width()}')


def shot(page: EditPage, name: str):
    INSPECT_DIR.mkdir(parents=True, exist_ok=True)
    out = INSPECT_DIR / name
    page.grab().save(str(out))
    print('saved', out)
    scroll = getattr(page, 'params_scroll', None)
    if scroll is not None:
        content = scroll.widget()
        content.grab().save(str(out.with_name(
            out.stem + '_params.png')))
        print('saved params', out.stem + '_params.png')


def main(argv=None) -> int:
    args = parse_args(argv)
    video = Path(args.video).expanduser().resolve() if args.video else None
    if args.sprites and video is None:
        print('[!] --sprites 需要同时提供 --video <样片路径>', file=sys.stderr)
        return 2
    if video is not None and not video.is_file():
        print(f'[!] 样片不存在: {video}', file=sys.stderr)
        return 2
    duration = probe_duration(video) if video is not None else DEFAULT_DURATION
    with_sprites = args.sprites

    layout_width = 1069
    page = build(layout_width, 760, with_sprites, video, duration)
    report(page, 'default window ~1277')
    shot(page, 'edit_before_1277.png')

    big = build(1500, 900, with_sprites, video, duration)
    report(big, 'wide 1500')
    shot(big, 'edit_before_1500.png')

    narrow = build(900, 760, with_sprites, video, duration)
    report(narrow, 'narrow 900')
    shot(narrow, 'edit_before_900.png')

    for item in (page, big, narrow):
        try:
            item.cleanup()
            item.deleteLater()
        except (RuntimeError, AttributeError):
            pass
    APP.processEvents()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
