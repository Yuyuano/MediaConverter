"""视频池布局探针（offscreen，开发机排查宽度 / 省略号用）。"""
import os
import sys
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication  # noqa: E402

from gui.theme import ThemeManager, set_theme  # noqa: E402
from gui.widgets.media_pool import MediaPool  # noqa: E402

app = QApplication([])
theme = ThemeManager(app, ROOT)
set_theme(theme)
theme.load_theme(theme.current)
pool = MediaPool()
pool.add_paths([os.path.join(str(ROOT), 'Movie_converted.MKV')])
pool.resize(340, 400)
pool.show()
app.processEvents()
item = pool.list_widget.item(0)
w = pool.list_widget.itemWidget(item)
print('item sizeHint', item.sizeHint())
print('widget geom', w.geometry(), 'height', w.height(), 'sizeHint', w.sizeHint())
print('name geom', w.name_label.geometry(), 'hint', w.name_label.sizeHint(), 'font px', w.name_label.font().pixelSize(), 'fm h', w.name_label.fontMetrics().height())
print('info geom', w.info_label.geometry(), 'hint', w.info_label.sizeHint(), 'font px', w.info_label.font().pixelSize(), 'fm h', w.info_label.fontMetrics().height())
print('layout margins', w.layout().contentsMargins(), 'spacing', w.layout().spacing())
print('viewport', pool.list_widget.viewport().size())
