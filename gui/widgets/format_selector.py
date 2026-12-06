"""输出格式选择器：一组 MD3 filter chip + 一行格式说明。

选中后给出该格式的用途提示（原来完全没有说明，用户只能靠猜），
帮助第一次使用的人快速做出选择。
"""
from PyQt6.QtWidgets import (
    QWidget, QPushButton, QLabel, QVBoxLayout, QGridLayout,
)
from PyQt6.QtCore import pyqtSignal, Qt

from gui import design as D

# 格式 → 一句话用途说明
FORMAT_HINTS = {
    'MP4':  '通用性最好，几乎所有设备与平台都能播放',
    'AVI':  '老牌容器，兼容老软件，体积偏大',
    'MKV':  '适合封装多音轨 / 字幕，画质无损封装',
    'MOV':  'Apple 生态常用，适合剪辑软件',
    'WEBM': '网页友好，Chrome / Firefox 原生播放',
    'GIF':  '动图，体积较大，仅适合短片段',
    'JPG':  '有损压缩，体积小，照片首选',
    'PNG':  '无损压缩，支持透明通道，体积较大',
    'WEBP': '网页图片，体积比 JPG/PNG 更小',
    'BMP':  '未压缩位图，体积最大，仅用于特殊需求',
    'MP3':  '兼容性最好的有损音频',
    'WAV':  '无损未压缩，体积大，适合后期处理',
    'AAC':  '音质优于同码率 MP3，常用于视频音轨',
    'FLAC': '无损压缩，体积约为 WAV 的一半',
    'OGG':  '开源有损编码，游戏 / 网页常用',
    'WMA':  'Windows 旧版音频格式',
    'M4A':  'AAC 封装，Apple 生态常用',
}


class FormatSelector(QWidget):
    format_changed = pyqtSignal(str, str)

    VIDEO_FORMATS = ['MP4', 'AVI', 'MKV', 'MOV', 'WEBM', 'GIF']
    IMAGE_FORMATS = ['JPG', 'PNG', 'WEBP', 'BMP']
    AUDIO_FORMATS = ['MP3', 'WAV', 'AAC', 'FLAC', 'OGG', 'WMA', 'M4A']

    def __init__(self, media_type: str = None):
        super().__init__()
        self._media_type = media_type
        self._selected = None
        self._selected_btn = None
        self._buttons = {}
        self._init_ui()

    _COLUMNS = 4   # 芯片按 4 列栅格排布，最后一列留白，避免窄窗口被撑宽

    def _build_section(self, label: str, formats: list, prefix: str):
        section_label = QLabel(label)
        section_label.setObjectName("sectionLabel")
        grid = QGridLayout()
        grid.setHorizontalSpacing(D.SPACE_SM)
        grid.setVerticalSpacing(D.SPACE_SM)
        for i, fmt in enumerate(formats):
            btn = QPushButton(fmt)
            btn.setCheckable(True)
            btn.setFixedHeight(D.H_CHIP)
            btn.setMinimumWidth(60)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setObjectName("formatChip")
            btn.setToolTip(FORMAT_HINTS.get(fmt, fmt))
            btn.clicked.connect(lambda checked, b=btn: self._on_click(b))
            self._buttons[f'{prefix}_{fmt}'] = btn
            row, col = divmod(i, self._COLUMNS)
            grid.addWidget(btn, row, col)
        grid.setColumnStretch(self._COLUMNS, 1)
        return section_label, grid

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(D.SPACE_SM)

        mt = self._media_type
        if mt is None or mt == 'video':
            label, row = self._build_section("视频格式", self.VIDEO_FORMATS, 'video')
            main_layout.addWidget(label)
            main_layout.addLayout(row)
        if mt is None or mt == 'image':
            label, row = self._build_section("图片格式", self.IMAGE_FORMATS, 'image')
            main_layout.addWidget(label)
            main_layout.addLayout(row)
        if mt is None or mt == 'audio':
            label, row = self._build_section("音频格式", self.AUDIO_FORMATS, 'audio')
            main_layout.addWidget(label)
            main_layout.addLayout(row)

        self.hint_label = QLabel("请选择输出格式")
        self.hint_label.setObjectName("cardHint")
        main_layout.addWidget(self.hint_label)

    def _on_click(self, btn):
        fmt, media_type = self._resolve_btn(btn)
        if fmt is None:
            return
        if btn is self._selected_btn:
            self._selected_btn = None
            self._selected = None
            btn.setChecked(False)
            self.hint_label.setText("请选择输出格式")
            self.format_changed.emit('', '')
            return
        self._selected_btn = btn
        self._selected = (fmt, media_type)
        for key, b in self._buttons.items():
            if b is not btn and b.isChecked():
                b.setChecked(False)
        self.hint_label.setText(f"{fmt}：{FORMAT_HINTS.get(fmt, '')}")
        self.format_changed.emit(fmt.lower(), media_type)

    def _resolve_btn(self, btn) -> tuple:
        for key, b in self._buttons.items():
            if b is btn:
                media_type, _, fmt = key.partition('_')
                return fmt, media_type
        return None, None

    @property
    def selected_format(self):
        return self._selected

    def select_format(self, fmt: str):
        fmt_upper = fmt.upper()
        prefixes = [('video', 'video'), ('image', 'image'), ('audio', 'audio')]
        if self._media_type:
            prefixes = [(self._media_type, self._media_type)]
        for key, media_type in prefixes:
            btn_key = f'{media_type}_{fmt_upper}'
            if btn_key in self._buttons:
                btn = self._buttons[btn_key]
                if btn is self._selected_btn:
                    return
                btn.click()
                return

    def clear_selection(self):
        if not self._selected_btn:
            return
        self._selected = None
        self._selected_btn = None
        for btn in self._buttons.values():
            btn.setChecked(False)
        self.hint_label.setText("请选择输出格式")
        self.format_changed.emit('', '')
