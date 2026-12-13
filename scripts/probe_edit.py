"""EditPage 布局探针：测量右侧参数栏最小宽度 / 水平滚动条，并截图。

用法（offscreen）：
    .venv\\Scripts\\python.exe scripts\\probe_edit.py [--sprites]

--sprites: 用 ffmpeg/ffmpeg.exe 对真实 694s 样片抽雪碧图（缓存在 tmp/inspect/sprites.json），
           用于复现时间轴缩略图观感。
"""
import json
import os
import sys
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QFont, QFontDatabase  # noqa: E402
from PyQt6.QtWidgets import QApplication, QScrollArea  # noqa: E402

APP = QApplication([])
for _font in ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/msyhbd.ttc',
              'C:/Windows/Fonts/segoeui.ttf'):
    if Path(_font).exists():
        QFontDatabase.addApplicationFont(_font)
APP.setFont(QFont('Microsoft YaHei UI', 10))
from gui.theme import ThemeManager, set_theme  # noqa: E402

THEME = ThemeManager(APP, ROOT)
set_theme(THEME)
THEME.load_theme(THEME.current)

from core.options import ConvertOptions  # noqa: E402
from core.sprites import SpriteIndex  # noqa: E402
from gui.pages.edit_page import EditPage  # noqa: E402

VIDEO = Path.home() / 'Videos' / '打印服务_converted.MKV'
DURATION = 694.142
CACHE = ROOT / 'tmp' / 'inspect' / 'sprites.json'


class StubConverter:
    ffmpeg_path = str(ROOT / 'ffmpeg' / 'ffmpeg.exe')
    ffprobe_path = str(ROOT / 'ffmpeg' / 'ffprobe.exe')

    def get_default_opts(self, fmt, media_type='video'):
        return ConvertOptions(quality=23, preset='medium')

    def cleanup(self):
        pass


def load_sprites() -> SpriteIndex | None:
    if not CACHE.exists():
        if not VIDEO.exists():
            return None
        from core.sprites import SpriteGenerator

        gen = SpriteGenerator(StubConverter.ffmpeg_path,
                              StubConverter.ffprobe_path)
        index = gen.generate(str(VIDEO), DURATION)
        if index is None:
            return None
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
        thumb_h=data['thumb_h'], source=str(VIDEO), root=str(root))


def build(width: int, height: int, with_sprites: bool) -> EditPage:
    page = EditPage(StubConverter())
    page._start_timeline_workers = lambda: None
    page.resize(width, height)
    page.show()
    APP.processEvents()
    page._media_path = str(VIDEO)
    page._on_info_ready('' if False else str(VIDEO),
                        {'valid': True, 'duration': DURATION})
    page._preview_timer.stop()
    APP.processEvents()
    if with_sprites:
        index = load_sprites()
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
    out = ROOT / 'tmp' / 'inspect' / name
    page.grab().save(str(out))
    print('saved', out)
    scroll = getattr(page, 'params_scroll', None)
    if scroll is not None:
        content = scroll.widget()
        content.grab().save(str(out.with_name(
            out.stem + '_params.png')))
        print('saved params', out.stem + '_params.png')


if __name__ == '__main__':
    with_sprites = '--sprites' in sys.argv
    layout_width = 1069
    page = build(layout_width, 760, with_sprites)
    report(page, 'default window ~1277')
    shot(page, 'edit_before_1277.png')

    params = page._build_params_column  # noqa: F841  (仅静态检查 hush)
    big = build(1500, 900, with_sprites)
    report(big, 'wide 1500')
    shot(big, 'edit_before_1500.png')

    narrow = build(900, 760, with_sprites)
    report(narrow, 'narrow 900')
    shot(narrow, 'edit_before_900.png')

    for page in (locals().get('page'), big, narrow):
        try:
            page.cleanup()
            page.deleteLater()
        except (RuntimeError, AttributeError):
            pass
    APP.processEvents()
