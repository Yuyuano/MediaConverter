"""剪辑页「高级处理」面板：变速 / 降噪 / 补帧 / 响度 / 静音 / 分析 / 字幕 /
水印画中画 / 元数据封面 / 分段导出。

面板只负责收集界面值并发信号；写 ``EditModel`` 与构建 FFmpeg 命令由
``gui/pages/edit_page.py`` + ``core/export_plan.py`` 完成，便于单测。
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QGridLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from core.edit import SPEED_RANGE, WATERMARK_POSITIONS
from gui import design as D
from gui.widgets.card import field_label
from gui.widgets.form_helpers import CollapsibleSection
from gui.widgets.responsive import FieldRow, ResponsiveGrid, ResponsiveRow

#: 分析按钮（类型, 文案, 提示）
_ANALYSIS_BUTTONS = (
    ('black', '黑场', '检测黑场片段（blackdetect）'),
    ('silence', '静音', '检测静音片段（silencedetect）'),
    ('scene', '场景', '检测场景切换点（scdet）'),
    ('volume', '音量', '统计平均 / 最大音量（volumedetect）'),
    ('loudness', '响度', '分析响度（loudnorm，I=-16 / TP=-1.5）'),
    ('auto_trim', '自动修剪', '去除片头/片尾的黑场与静音'),
)

_VIDEO_FILTER = '视频文件 (*.mp4 *.mkv *.mov *.avi *.webm *.flv);;所有文件 (*)'
_AUDIO_FILTER = '音频文件 (*.mp3 *.m4a *.aac *.flac *.wav *.ogg);;所有文件 (*)'
_IMAGE_FILTER = '图片文件 (*.png *.jpg *.jpeg *.webp *.bmp);;所有文件 (*)'
_SUBTITLE_FILTER = '字幕文件 (*.ass *.srt *.vtt);;所有文件 (*)'


class AdvancedPanel(QWidget):
    """高级处理参数面板（所有值通过 :meth:`get_values` 一次性取回）"""

    changed = pyqtSignal()
    analysis_requested = pyqtSignal(str)
    keyframe_jump_requested = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("advancedPanel")
        self._keyframe_times = []
        self._analysis_buttons = []
        self._init_ui()

    # ── 构建 ────────────────────────────────────────────
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(D.SECTION_SPACING)
        hint = QLabel("按需展开分组；未展开/留空的项不会写入导出命令。")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._build_speed_section(layout)
        self._build_analysis_section(layout)
        self._build_track_section(layout)
        self._build_watermark_section(layout)
        self._build_metadata_section(layout)
        layout.addStretch(1)
        self.set_busy(False)

    def _section(self, title: str, expanded: bool = False) -> CollapsibleSection:
        section = CollapsibleSection(title, expanded=expanded)
        return section

    def _pair_grid(self, pairs, columns: int = 2) -> QGridLayout:
        """自适应表单栅格：每个单元格是「标签 + 控件」的 :class:`FieldRow`"""
        grid = QGridLayout()
        grid.setHorizontalSpacing(D.SPACE_MD)
        grid.setVerticalSpacing(D.SPACE_SM)
        for index, (label, field) in enumerate(pairs):
            row, col = divmod(index, columns)
            grid.addWidget(FieldRow(label, field), row, col)
        for col in range(columns):
            grid.setColumnStretch(col, 1)
        return grid

    @staticmethod
    def _compact_combo(combo: QComboBox) -> QComboBox:
        """下拉框按内容收缩，避免长选项把参数栏撑宽"""
        combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(4)
        combo.setMinimumWidth(D.INPUT_MIN_W)
        D.apply_control_height(combo, D.H_INPUT)
        return combo

    def _build_speed_section(self, layout):
        section = self._section("速度 / 画质")
        grid = QVBoxLayout()
        grid.setSpacing(D.FORM_SPACING)

        self.spin_speed = QDoubleSpinBox()
        self.spin_speed.setRange(*SPEED_RANGE)
        self.spin_speed.setSingleStep(0.05)
        self.spin_speed.setDecimals(2)
        self.spin_speed.setValue(1.0)
        self.spin_speed.setSuffix(" ×")
        self.spin_speed.setToolTip("变速不变调：视频 setpts + 音频 atempo")
        D.apply_control_height(self.spin_speed, D.H_INPUT)
        self.spin_speed.setMinimumWidth(D.INPUT_MIN_W)
        self.spin_speed.valueChanged.connect(self._emit_changed)
        self.combo_denoise = self._compact_combo(QComboBox())
        self.combo_denoise.addItem("关闭", '')
        self.combo_denoise.addItem("hqdn3d（快）", 'hqdn3d')
        self.combo_denoise.addItem("nlmeans（质量好、慢）", 'nlmeans')
        self.combo_denoise.currentIndexChanged.connect(self._emit_changed)
        grid.addLayout(self._pair_grid((
            (field_label("速度"), self.spin_speed),
            (field_label("降噪"), self.combo_denoise),
        )))

        self.combo_interpolate = self._compact_combo(QComboBox())
        self.combo_interpolate.addItem("关闭", '')
        self.combo_interpolate.addItem(
            "minterpolate（CPU 运动补偿，默认）", 'minterpolate')
        self.combo_interpolate.addItem(
            "libplacebo（GPU 帧混合，快）", 'libplacebo')
        self.combo_interpolate.setToolTip(
            "补帧到 60fps：minterpolate 为 CPU 运动补偿插帧（慢、质量好，"
            "默认）；libplacebo 用 GPU 做时间帧混合（快，运动画面可能有重影，"
            "需要 FFmpeg 含 libplacebo 滤镜且 Vulkan 可用）")
        self.combo_interpolate.currentIndexChanged.connect(self._emit_changed)
        grid.addWidget(
            FieldRow(field_label("补帧 60fps"), self.combo_interpolate))

        self.check_loudnorm = QCheckBox("响度归一化")
        self.check_loudnorm.setToolTip("loudnorm=I=-16:TP=-1.5:LRA=11")
        self.check_loudnorm.toggled.connect(self._emit_changed)
        self.check_silence_remove = QCheckBox("静音切除")
        self.check_silence_remove.setToolTip(
            "silenceremove：自动剪掉音频中的静音段")
        self.check_silence_remove.toggled.connect(self._emit_changed)
        grid.addWidget(ResponsiveRow(
            [self.check_loudnorm, self.check_silence_remove],
            stretches=[0, 0], spacing=D.SPACE_MD))
        section.content_layout.addLayout(grid)
        layout.addWidget(section)

    def _build_analysis_section(self, layout):
        section = self._section("分析 / 自动修剪", expanded=True)
        for kind, text, tooltip in _ANALYSIS_BUTTONS:
            button = QPushButton(text)
            button.setObjectName("ghostBtn")
            button.setToolTip(tooltip)
            D.apply_control_height(button, D.H_BUTTON)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(
                lambda _checked=False, k=kind:
                self.analysis_requested.emit(k))
            self._analysis_buttons.append(button)
        # 6 个分析按钮在窄参数栏里必须能折行（最多 3 列 → 两行），
        # 不能靠 QHBoxLayout 硬挤出面板宽度。
        section.content_layout.addWidget(
            ResponsiveGrid(self._analysis_buttons, spacing=D.SPACE_SM,
                           max_columns=3))

        self.list_keyframes = QListWidget()
        self.list_keyframes.setObjectName("keyframeList")
        self.list_keyframes.setMaximumHeight(120)
        self.list_keyframes.setMinimumHeight(64)
        self.list_keyframes.setToolTip("双击关键帧跳转（流复制切割应落在关键帧上）")
        self.list_keyframes.itemDoubleClicked.connect(self._on_keyframe_clicked)
        section.content_layout.addWidget(self.list_keyframes)
        layout.addWidget(section)

    def _build_track_section(self, layout):
        section = self._section("字幕 / 音轨 / 多轨选择")
        self.combo_audio_track = self._compact_combo(QComboBox())
        self.combo_audio_track.addItem("自动（第一条）", None)
        self.combo_audio_track.currentIndexChanged.connect(self._emit_changed)
        self.combo_subtitle_track = self._compact_combo(QComboBox())
        self.combo_subtitle_track.addItem("不使用", None)
        self.combo_subtitle_track.currentIndexChanged.connect(self._emit_changed)
        section.content_layout.addLayout(self._pair_grid((
            (field_label("音轨"), self.combo_audio_track),
            (field_label("字幕轨"), self.combo_subtitle_track),
        )))

        self.edit_subtitle_file = self._file_row(
            section, "烧录字幕", _SUBTITLE_FILTER, "选择要烧录进画面的字幕文件")
        self.edit_subtitle_file.textChanged.connect(self._emit_changed)
        note = QLabel("烧录内嵌字幕轨时，导出前会先抽取字幕再烧录；字幕文件优先于字幕轨。")
        note.setObjectName("dialogHint")
        note.setWordWrap(True)
        section.content_layout.addWidget(note)
        layout.addWidget(section)

    def _build_watermark_section(self, layout):
        section = self._section("水印 / 画中画")
        self.edit_watermark_text = QLineEdit()
        self.edit_watermark_text.setPlaceholderText("留空不添加（drawtext）")
        self.edit_watermark_text.setMinimumWidth(D.INPUT_MIN_W)
        D.apply_control_height(self.edit_watermark_text, D.H_INPUT)
        self.edit_watermark_text.textChanged.connect(self._emit_changed)
        section.content_layout.addWidget(
            FieldRow(field_label("文字水印"), self.edit_watermark_text))

        self.edit_watermark_image = self._file_row(
            section, "图片水印", _IMAGE_FILTER, "叠加图片水印 / 画中画（overlay）")
        self.edit_watermark_image.textChanged.connect(self._emit_changed)
        self.edit_watermark_video = self._file_row(
            section, "视频水印", _VIDEO_FILTER, "叠加视频水印 / 画中画（循环播放并 overlay）")
        self.edit_watermark_video.textChanged.connect(self._emit_changed)

        self.combo_watermark_position = self._compact_combo(QComboBox())
        for position in WATERMARK_POSITIONS:
            self.combo_watermark_position.addItem(position, position)
        self.combo_watermark_position.setCurrentIndex(
            max(0, self.combo_watermark_position.findData('右下')))
        self.combo_watermark_position.currentIndexChanged.connect(self._emit_changed)
        self.spin_watermark_size = self._spin(32, 1920, 200, suffix=" px")
        self.spin_watermark_size.valueChanged.connect(self._emit_changed)
        section.content_layout.addLayout(self._pair_grid((
            (field_label("位置"), self.combo_watermark_position),
            (field_label("宽度"), self.spin_watermark_size),
        )))
        layout.addWidget(section)

    def _build_metadata_section(self, layout):
        section = self._section("元数据 / 封面 / 分段导出")
        self.edit_title = QLineEdit()
        self.edit_title.setPlaceholderText("写入 title 元数据（留空不改）")
        self.edit_title.setMinimumWidth(D.INPUT_MIN_W)
        D.apply_control_height(self.edit_title, D.H_INPUT)
        self.edit_title.textChanged.connect(self._emit_changed)
        self.edit_artist = QLineEdit()
        self.edit_artist.setPlaceholderText("写入 artist 元数据")
        self.edit_artist.setMinimumWidth(D.INPUT_MIN_W)
        D.apply_control_height(self.edit_artist, D.H_INPUT)
        self.edit_artist.textChanged.connect(self._emit_changed)
        section.content_layout.addLayout(self._pair_grid((
            (field_label("标题"), self.edit_title),
            (field_label("作者"), self.edit_artist),
        )))

        self.edit_cover_image = self._file_row(
            section, "专辑封面", _IMAGE_FILTER, "音频输出（mp3/m4a）嵌入封面")
        self.edit_cover_image.textChanged.connect(self._emit_changed)

        self.spin_segment = self._spin(0, 7200, 0, suffix=" 秒/段")
        self.spin_segment.setToolTip("0 = 不分段；>0 时单次编码直接切成多个文件")
        self.spin_segment.valueChanged.connect(self._emit_changed)
        section.content_layout.addWidget(
            FieldRow(field_label("分段导出"), self.spin_segment))
        layout.addWidget(section)

    def _spin(self, minimum: int, maximum: int, value: int,
              suffix: str = "") -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        if suffix:
            spin.setSuffix(suffix)
        D.apply_control_height(spin, D.H_INPUT)
        spin.setMinimumWidth(D.INPUT_MIN_W)
        return spin

    def _file_row(self, section, label: str, file_filter: str,
                  tooltip: str) -> QLineEdit:
        edit = QLineEdit()
        edit.setPlaceholderText("未选择")
        edit.setToolTip(tooltip)
        D.apply_control_height(edit, D.H_INPUT)
        edit.setMinimumWidth(D.INPUT_MIN_W)
        edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button = QPushButton("浏览")
        D.apply_control_height(button, D.H_BUTTON)
        button.clicked.connect(
            lambda _checked=False, e=edit, f=file_filter:
            self._browse(e, f))
        clear = QPushButton("清除")
        clear.setObjectName("ghostBtn")
        D.apply_control_height(clear, D.H_BUTTON)
        clear.clicked.connect(lambda _checked=False, e=edit: e.setText(''))
        section.content_layout.addWidget(
            FieldRow(field_label(label), edit, button, clear,
                     stretches=[1, 0, 0]))
        return edit

    def _browse(self, edit: QLineEdit, file_filter: str):
        path, _selected = QFileDialog.getOpenFileName(
            self, "选择文件", '', file_filter)
        if path:
            edit.setText(path)

    # ── 交互 / 数据 ─────────────────────────────────────
    def _emit_changed(self, *_args):
        self.changed.emit()

    def _on_keyframe_clicked(self, item: QListWidgetItem):
        try:
            seconds = float(item.data(Qt.ItemDataRole.UserRole))
        except (TypeError, ValueError):
            return
        self.keyframe_jump_requested.emit(seconds)

    def get_values(self) -> dict:
        """读取界面值（键名与 ``EditModel`` 高级字段一致）"""
        interpolate_mode = str(self.combo_interpolate.currentData() or '')
        return {
            'speed': float(self.spin_speed.value()),
            'denoise': str(self.combo_denoise.currentData() or ''),
            'interpolate': bool(interpolate_mode),
            'interpolate_mode': interpolate_mode or 'minterpolate',
            'loudnorm': self.check_loudnorm.isChecked(),
            'silence_remove': self.check_silence_remove.isChecked(),
            'subtitle_file': self.edit_subtitle_file.text().strip(),
            'subtitle_track': self.combo_subtitle_track.currentData(),
            'audio_track': self.combo_audio_track.currentData(),
            'watermark_text': self.edit_watermark_text.text().strip(),
            'watermark_image': self.edit_watermark_image.text().strip(),
            'watermark_video': self.edit_watermark_video.text().strip(),
            'watermark_position': str(
                self.combo_watermark_position.currentData() or '右下'),
            'watermark_size': int(self.spin_watermark_size.value()),
            'metadata_title': self.edit_title.text().strip(),
            'metadata_artist': self.edit_artist.text().strip(),
            'cover_image': self.edit_cover_image.text().strip(),
            'segment_seconds': int(self.spin_segment.value()) or None,
        }

    def set_streams(self, streams):
        """用轨道列表填充音轨 / 字幕轨下拉框（数据为类型内 0 起序号）"""
        self.combo_audio_track.blockSignals(True)
        self.combo_subtitle_track.blockSignals(True)
        try:
            self.combo_audio_track.clear()
            self.combo_audio_track.addItem("自动（第一条）", None)
            self.combo_subtitle_track.clear()
            self.combo_subtitle_track.addItem("不使用", None)
            audio_index = 0
            subtitle_index = 0
            for stream in streams or []:
                stream_type = str(stream.get('type') or '')
                if stream_type == 'audio':
                    label = self._stream_label(stream, audio_index)
                    self.combo_audio_track.addItem(label, audio_index)
                    audio_index += 1
                elif stream_type == 'subtitle':
                    label = self._stream_label(stream, subtitle_index)
                    self.combo_subtitle_track.addItem(label, subtitle_index)
                    subtitle_index += 1
        finally:
            self.combo_audio_track.blockSignals(False)
            self.combo_subtitle_track.blockSignals(False)
        self._emit_changed()

    @staticmethod
    def _stream_label(stream, index: int) -> str:
        parts = [f"#{index + 1}"]
        codec = str(stream.get('codec') or '')
        if codec:
            parts.append(codec)
        language = str(stream.get('language') or '')
        if language:
            parts.append(language)
        title = str(stream.get('title') or '')
        if title:
            parts.append(title)
        return ' · '.join(parts)

    def set_keyframes(self, frames):
        """刷新关键帧列表（只显示前 300 个，避免超长视频卡顿）"""
        self._keyframe_times = [float(value) for value in (frames or [])]
        self.list_keyframes.clear()
        for seconds in self._keyframe_times[:300]:
            item = QListWidgetItem(self._format_time(seconds))
            item.setData(Qt.ItemDataRole.UserRole, seconds)
            self.list_keyframes.addItem(item)
        if len(self._keyframe_times) > 300:
            self.list_keyframes.addItem(
                QListWidgetItem(f"… 共 {len(self._keyframe_times)} 个关键帧"))

    @staticmethod
    def _format_time(seconds: float) -> str:
        value = max(0.0, float(seconds))
        minutes, secs = divmod(value, 60)
        hours, minutes = divmod(int(minutes), 60)
        if hours:
            return f"{hours}:{minutes:02d}:{secs:06.3f}"
        return f"{minutes:02d}:{secs:06.3f}"

    def set_busy(self, busy: bool):
        """分析进行中禁用按钮，避免并发探测"""
        for button in self._analysis_buttons:
            button.setEnabled(not busy)