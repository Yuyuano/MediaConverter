"""参数面板：按媒体类型切换的三套参数表单。

视觉组织
--------
* 视频参数拆成三个可折叠分区：基础参数 / 编码设置 / 音频·画面·压缩，
  常用项默认展开，高级项默认收起，减少首屏认知负担。
* 每个分区内部用「两列栅格」排布，每组一个 QGroupBox，标题统一用中性色。
* 所有间距 / 高度取自 `gui.design`，不再散落魔法数字。

注意：`apply_options` / `get_options` 依赖的控件属性名属于对外契约
（历史回放与 tests/test_param_panel.py 直接访问），重构只调整布局，不得改名。
"""
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QSlider,
    QSpinBox, QLineEdit, QPushButton, QFileDialog, QGroupBox, QCheckBox,
    QGridLayout, QSizePolicy, QScrollArea,
)
from PyQt6.QtCore import pyqtSignal, Qt, QPropertyAnimation, QEasingCurve
from PyQt6.QtGui import QIcon
from pathlib import Path

from core.options import ConvertOptions
from core.validators import parse_size
from gui import design as D
from gui.theme import get_theme
from gui.widgets.responsive import ResponsiveRow


# GPUStatus.reason → GPU 控件 tooltip 用的中文说明
_GPU_REASON_LABELS = {
    'driver_too_old': '驱动版本过旧',
    'driver_missing': '显卡驱动未安装',
    'runtime_missing': '编码运行库缺失',
    'encoder_missing': 'FFmpeg 缺少该编码器',
    'verify_failed': '硬件编码实测失败',
}

# 识别不到具体型号时的厂商展示名（Windows 三厂商文案保持不变）
_GPU_VENDOR_LABELS = {
    'nvidia': 'NVIDIA',
    'amd': 'AMD',
    'intel': 'Intel',
    'apple': 'Apple (VideoToolbox)',
    'vaapi': 'Intel/AMD (VAAPI)',
}

# 厂商 → GPU 编码器下拉项 [(codec_id, 显示文案)]；第一项为默认选中项。
# Windows 三厂商保持原有单条文案（零回归）；macOS 用 VideoToolbox、
# Linux 用 VAAPI，core.ffmpeg.GPUStatus.encoder 会覆盖默认选中项。
_GPU_CODEC_ITEMS = {
    'nvidia': [('h264_nvenc', 'H.264 NVENC (GPU)')],
    'amd': [('h264_amf', 'H.264 AMF (GPU)')],
    'intel': [('h264_qsv', 'H.264 QSV (GPU)')],
    'apple': [('h264_videotoolbox', 'H.264 VideoToolbox (GPU)'),
              ('hevc_videotoolbox', 'H.265 VideoToolbox (GPU)')],
    'vaapi': [('h264_vaapi', 'H.264 VAAPI (GPU)'),
              ('hevc_vaapi', 'H.265 VAAPI (GPU)')],
}

#: 需要从编码器下拉里清理的全部硬件编码器 id
_GPU_CODEC_IDS = frozenset(
    codec_id for items in _GPU_CODEC_ITEMS.values() for codec_id, _label in items)


def _as_text(value) -> str:
    """只接受 str，其余（None / MagicMock 等）一律视为空串。"""
    return value if isinstance(value, str) else ''


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ''


def _make_btn_grid(buttons: list, columns: int = 3) -> QGridLayout:
    grid = QGridLayout()
    grid.setSpacing(D.SPACE_SM)
    for i, (_label, btn) in enumerate(buttons):
        row, col = divmod(i, columns)
        grid.addWidget(btn, row, col)
    return grid


def _preset_btn(text: str, tooltip: str = "") -> QPushButton:
    btn = QPushButton(text)
    btn.setCheckable(True)
    D.apply_control_height(btn, D.H_CHIP)
    btn.setMinimumWidth(48)
    btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    btn.setObjectName("presetBtn")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def _hint(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("dialogHint")
    lbl.setWordWrap(True)
    return lbl


def _field_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("fieldLabel")
    return lbl


class CollapsibleSection(QWidget):
    """可折叠分区：标题按钮 + 内容区（带高度动画）。"""

    def __init__(self, title: str, expanded: bool = True):
        super().__init__()
        self._title = title
        self._expanded = expanded
        self._animating = False
        self._current_anim = None
        self._pending = None
        self._init_ui(title)

    def _init_ui(self, title: str):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.toggle_btn = QPushButton(title)
        self.toggle_btn.setObjectName("sectionToggle")
        D.apply_control_height(self.toggle_btn, D.H_NAV_ITEM)
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(lambda: self._toggle())
        layout.addWidget(self.toggle_btn)

        self.content = QWidget()
        self._content_layout = QVBoxLayout(self.content)
        self._content_layout.setContentsMargins(0, D.SPACE_SM, 0, D.SPACE_SM)
        self._content_layout.setSpacing(D.SECTION_SPACING)

        self._target_height = 0
        # 先挂进布局（获得父控件）再 show/hide：无父控件的 QWidget 是顶层窗口，
        # 提前 show() 会闪出一个独立小窗口（启动时多个展开分区会连续闪窗）。
        layout.addWidget(self.content)
        if self._expanded:
            self.content.show()
        else:
            self.content.hide()
        self._update_arrow()

    @property
    def content_layout(self) -> QVBoxLayout:
        return self._content_layout

    def _icon(self) -> QIcon:
        tm = get_theme()
        if tm is None:
            return QIcon()
        name = 'chevron-down' if self._expanded else 'chevron-right'
        path = tm.icon_path(name, 'muted')
        return QIcon(path) if path else QIcon()

    def _update_arrow(self):
        self.toggle_btn.setIcon(self._icon())

    def refresh_icons(self):
        self._update_arrow()

    def _toggle(self, target=None):
        desired = (not self._expanded) if target is None else bool(target)
        if desired == self._expanded and not self._animating:
            return
        if self._animating:
            # 动画进行中再次触发：记下目标状态，等本轮结束再接着做，
            # 而不是把这次操作直接丢掉（否则快速连点会「卡住」不响应）
            self._pending = desired
            return
        self._pending = None
        self._animating = True
        if self._current_anim:
            try:
                self._current_anim.stop()
                self._current_anim.deleteLater()
            except RuntimeError:
                pass
            self._current_anim = None
        anim = QPropertyAnimation(self.content, b"maximumHeight")
        anim.setDuration(160)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        if self._expanded:
            self._target_height = self.content.height()
            anim.setStartValue(self._target_height)
            anim.setEndValue(0)
            anim.finished.connect(self._on_collapse_end)
        else:
            self.content.show()
            self.content.setMaximumHeight(0)
            self.content.adjustSize()
            full = self.content.sizeHint().height()
            anim.setStartValue(0)
            anim.setEndValue(full)
            anim.finished.connect(self._on_expand_end)

        self._current_anim = anim
        anim.start()

    def _on_collapse_end(self):
        self._expanded = False
        self.content.hide()
        self.content.setMaximumHeight(self._target_height)
        self._update_arrow()
        self._animating = False
        if self._current_anim:
            try:
                self._current_anim.deleteLater()
            except RuntimeError:
                pass
            self._current_anim = None
        self._flush_pending()

    def _on_expand_end(self):
        self._expanded = True
        self.content.setMaximumHeight(16777215)
        self._update_arrow()
        self._animating = False
        if self._current_anim:
            try:
                self._current_anim.deleteLater()
            except RuntimeError:
                pass
            self._current_anim = None
        self._flush_pending()

    def _flush_pending(self):
        """动画期间排队的状态变更：结束后立即补做。"""
        pending, self._pending = self._pending, None
        if pending is not None and pending != self._expanded:
            self._toggle(pending)

    def set_expanded(self, expanded: bool):
        self._toggle(expanded)


class ParamPanel(QWidget):

    crop_detect_requested = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._gpu_available = False
        self._gpu_type = ''
        self._quality_user_set = False
        self._media_type = None
        self._selected_res_btn = None
        self._selected_fps_btn = None
        self._selected_bitrate_btn = None
        self._replace_audio_path = ''
        self._init_ui()

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setViewportMargins(0, 0, 4, 0)
        self._scroll = scroll

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(D.SPACE_SM)

        # ═══════════ 视频参数 ═══════════
        self._video_panel = QWidget()
        video_layout = QVBoxLayout(self._video_panel)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.setSpacing(D.SPACE_SM)

        # ── Section 1: 基础参数 ──
        self._sec_basic = CollapsibleSection("基础参数", expanded=True)
        bl = self._sec_basic.content_layout

        res_group = QGroupBox("分辨率")
        res_vl = QVBoxLayout(res_group)
        res_vl.setSpacing(D.SPACE_SM)
        res_labels = [
            ("原图", "原图"), ("4K", "4K"), ("1080p", "1080p"),
            ("720p", "720p"), ("480p", "480p")
        ]
        res_btns = []
        for key, display in res_labels:
            btn = _preset_btn(display, {
                "原图": "保持原始分辨率", "4K": "3840×2160",
                "1080p": "1920×1080", "720p": "1280×720",
                "480p": "854×480"}.get(key, ""))
            res_btns.append(btn)
        self._res_btns = dict(zip([k for k, _ in res_labels], res_btns))
        for btn in self._res_btns.values():
            btn.clicked.connect(lambda checked, b=btn: self._on_res_btn(b))
        res_grid = _make_btn_grid(list(zip(self._res_btns.keys(), res_btns)), columns=3)
        res_custom = QHBoxLayout()
        res_custom.setSpacing(D.SPACE_SM)
        res_custom.addWidget(_field_label("自定义"))
        self.input_resolution = QLineEdit()
        self.input_resolution.setPlaceholderText("如 1600x900")
        D.apply_control_height(self.input_resolution, D.H_INPUT)
        self.input_resolution.textChanged.connect(lambda _: self._clear_res_btns())
        res_custom.addWidget(self.input_resolution, 1)
        res_vl.addLayout(res_grid)
        res_vl.addLayout(res_custom)

        fps_group = QGroupBox("帧率")
        fps_vl = QVBoxLayout(fps_group)
        fps_vl.setSpacing(D.SPACE_SM)
        fps_labels = [
            ("原帧", "原帧"), ("24", "24"), ("30", "30"), ("60", "60"), ("120", "120")
        ]
        fps_btns = []
        for key, display in fps_labels:
            fps_btns.append(_preset_btn(display))
        self._fps_btns = dict(zip([k for k, _ in fps_labels], fps_btns))
        for btn in self._fps_btns.values():
            btn.clicked.connect(lambda checked, b=btn: self._on_fps_btn(b))
        fps_grid = _make_btn_grid(list(zip(self._fps_btns.keys(), fps_btns)), columns=3)
        fps_custom = QHBoxLayout()
        fps_custom.setSpacing(D.SPACE_SM)
        fps_custom.addWidget(_field_label("自定义"))
        self.input_fps = QLineEdit()
        self.input_fps.setPlaceholderText("如 48")
        D.apply_control_height(self.input_fps, D.H_INPUT)
        self.input_fps.textChanged.connect(lambda _: self._clear_fps_btns())
        fps_custom.addWidget(self.input_fps, 1)
        fps_vl.addLayout(fps_grid)
        fps_vl.addLayout(fps_custom)

        bl.addWidget(ResponsiveRow([res_group, fps_group], stretches=[3, 2],
                                   spacing=D.SPACE_MD))

        self._quality_group = QGroupBox("质量（CRF：0 无损 · 23 默认 · 51 最差）")
        quality_vl = QVBoxLayout(self._quality_group)
        quality_vl.setSpacing(D.SPACE_SM)
        self._quality_presets = {"无损": 0, "高质量": 15, "默认": 23, "低质量": 35, "极小": 51}
        self._quality_btns = {}
        q_btn_list = []
        for label, crf in self._quality_presets.items():
            btn = _preset_btn(f"{label} ({crf})")
            btn.clicked.connect(lambda checked, b=btn, c=crf: self._on_quality_btn(b, c))
            self._quality_btns[label] = btn
            q_btn_list.append((label, btn))
        quality_grid = _make_btn_grid(q_btn_list, columns=3)
        quality_slider_row = QHBoxLayout()
        quality_slider_row.setSpacing(D.SPACE_SM)
        quality_slider_row.addWidget(_field_label("精确"))
        self.slider_quality = QSlider(Qt.Orientation.Horizontal)
        self.slider_quality.setRange(0, 51)
        self.slider_quality.setValue(23)
        self.spin_quality = QSpinBox()
        self.spin_quality.setRange(0, 51)
        self.spin_quality.setValue(23)
        D.apply_control_height(self.spin_quality, D.H_INPUT)
        self.spin_quality.setMinimumWidth(64)
        self.slider_quality.valueChanged.connect(self._on_quality_slider)
        self.spin_quality.valueChanged.connect(self._on_quality_spin)
        quality_slider_row.addWidget(self.slider_quality, 1)
        quality_slider_row.addWidget(self.spin_quality)
        quality_vl.addLayout(quality_grid)
        quality_vl.addLayout(quality_slider_row)

        bitrate_group = QGroupBox("码率（留空 = 自动）")
        bitrate_vl = QVBoxLayout(bitrate_group)
        bitrate_vl.setSpacing(D.SPACE_SM)
        self._bitrate_btns = {}
        br_btn_list = []
        for label in ["1M", "2M", "5M", "10M", "20M"]:
            btn = _preset_btn(label)
            btn.clicked.connect(lambda checked, b=btn: self._on_bitrate_btn(b))
            self._bitrate_btns[label] = btn
            br_btn_list.append((label, btn))
        bitrate_grid = _make_btn_grid(br_btn_list, columns=3)
        br_custom = QHBoxLayout()
        br_custom.setSpacing(D.SPACE_SM)
        br_custom.addWidget(_field_label("自定义"))
        self.input_bitrate = QLineEdit()
        self.input_bitrate.setPlaceholderText("如 5000k、2M")
        D.apply_control_height(self.input_bitrate, D.H_INPUT)
        self.input_bitrate.textChanged.connect(lambda _: self._clear_bitrate_btns())
        br_custom.addWidget(self.input_bitrate, 1)
        bitrate_vl.addLayout(bitrate_grid)
        bitrate_vl.addLayout(br_custom)

        bl.addWidget(ResponsiveRow([self._quality_group, bitrate_group],
                                   stretches=[3, 2], spacing=D.SPACE_MD))
        video_layout.addWidget(self._sec_basic)

        # ── Section 2: 编码设置 ──
        self._sec_encode = CollapsibleSection("编码设置", expanded=False)
        el = self._sec_encode.content_layout

        codec_group = QGroupBox("视频编码器")
        codec_layout = QHBoxLayout(codec_group)
        codec_layout.setSpacing(D.SPACE_SM)
        codec_layout.addWidget(_field_label("编码器"))
        self.combo_codec = QComboBox()
        D.apply_control_height(self.combo_codec, D.H_INPUT)
        self.combo_codec.addItem("自动（推荐）", "")
        self.combo_codec.addItem("H.264 (libx264)", "libx264")
        self.combo_codec.addItem("H.265 (libx265)", "libx265")
        self.combo_codec.addItem("VP9 (libvpx-vp9)", "libvpx-vp9")
        self.combo_codec.addItem("Xvid (libxvid)", "libxvid")
        self.combo_codec.addItem("WMV2 (wmv2)", "wmv2")
        codec_layout.addWidget(self.combo_codec, 1)
        el.addWidget(codec_group)

        preset_group = QGroupBox("编码速度预设（越慢压缩率越高）")
        preset_vl = QVBoxLayout(preset_group)
        preset_vl.setSpacing(D.SPACE_SM)
        preset_map = [
            ("最快", "ultrafast"), ("较快", "faster"), ("中等", "medium"),
            ("较慢", "slower"), ("最慢", "veryslow")
        ]
        self._preset_btns = {}
        pr_btn_list = []
        for display, value in preset_map:
            btn = _preset_btn(display)
            btn.setProperty("preset_value", value)
            btn.clicked.connect(lambda checked, b=btn: self._on_preset_btn(b))
            self._preset_btns[value] = btn
            pr_btn_list.append((value, btn))
        preset_grid = _make_btn_grid(pr_btn_list, columns=3)
        pr_custom = QHBoxLayout()
        pr_custom.setSpacing(D.SPACE_SM)
        pr_custom.addWidget(_field_label("精确选择"))
        self.combo_preset = QComboBox()
        self.combo_preset.addItems([
            "默认", "ultrafast", "superfast", "veryfast", "faster",
            "fast", "medium", "slow", "slower", "veryslow"
        ])
        D.apply_control_height(self.combo_preset, D.H_INPUT)
        self.combo_preset.currentTextChanged.connect(self._on_preset_combo)
        pr_custom.addWidget(self.combo_preset, 1)
        preset_vl.addLayout(preset_grid)
        preset_vl.addLayout(pr_custom)

        gpu_group = QGroupBox("硬件加速")
        gpu_vl = QVBoxLayout(gpu_group)
        gpu_vl.setSpacing(D.SPACE_XS)
        self.check_gpu = QCheckBox("启用 GPU 硬件加速")
        self.check_gpu.setEnabled(False)
        gpu_vl.addWidget(self.check_gpu)
        self._gpu_hint = _hint("检测中…")
        gpu_vl.addWidget(self._gpu_hint)
        gpu_vl.addStretch()

        el.addWidget(ResponsiveRow([preset_group, gpu_group], stretches=[3, 2],
                                   spacing=D.SPACE_MD))

        copy_group = QGroupBox("快速封装")
        copy_vl = QVBoxLayout(copy_group)
        copy_vl.setSpacing(D.SPACE_XS)
        self.check_stream_copy = QCheckBox("流复制（不重编码，只换容器）")
        self.check_stream_copy.toggled.connect(self._toggle_stream_copy)
        copy_vl.addWidget(self.check_stream_copy)
        copy_vl.addWidget(_hint("速度最快、无画质损失，但分辨率 / 帧率 / 码率等参数将全部失效。"))
        el.addWidget(copy_group)
        video_layout.addWidget(self._sec_encode)

        # ── Section 3: 音频 / 画面 / 压缩 ──
        self._sec_audio = CollapsibleSection("音频 · 画面 · 压缩", expanded=False)
        al = self._sec_audio.content_layout

        video_inner_audio = QGroupBox("视频内音频编码")
        via_layout = QHBoxLayout(video_inner_audio)
        via_layout.setSpacing(D.SPACE_SM)
        via_layout.addWidget(_field_label("音频编码器"))
        self.combo_audio_codec = QComboBox()
        D.apply_control_height(self.combo_audio_codec, D.H_INPUT)
        self.combo_audio_codec.addItem("自动（根据容器选择）", "")
        self.combo_audio_codec.addItem("AAC", "aac")
        self.combo_audio_codec.addItem("MP3 (libmp3lame)", "libmp3lame")
        self.combo_audio_codec.addItem("FLAC", "flac")
        self.combo_audio_codec.addItem("Opus (libopus)", "libopus")
        self.combo_audio_codec.addItem("PCM (pcm_s16le)", "pcm_s16le")
        via_layout.addWidget(self.combo_audio_codec, 1)
        via_layout.addWidget(_field_label("码率"))
        self.combo_audio_bitrate = QComboBox()
        D.apply_control_height(self.combo_audio_bitrate, D.H_INPUT)
        self.combo_audio_bitrate.addItems(["自动", "128k", "192k", "256k", "320k", "64k", "96k"])
        self.combo_audio_bitrate.setCurrentText("192k")
        self.combo_audio_bitrate.setMinimumWidth(96)
        via_layout.addWidget(self.combo_audio_bitrate)
        al.addWidget(video_inner_audio)

        audio_action_group = QGroupBox("音频处理")
        audio_action_layout = QHBoxLayout(audio_action_group)
        audio_action_layout.setSpacing(D.SPACE_SM)
        self.check_remove_audio = QCheckBox("移除音频")
        self.btn_replace_audio = QPushButton("替换音频…")
        D.apply_control_height(self.btn_replace_audio, D.H_BUTTON)
        self.btn_replace_audio.clicked.connect(self._select_replace_audio)
        self.label_replace_audio = QLabel("")
        self.label_replace_audio.setObjectName("dialogHint")
        audio_action_layout.addWidget(self.check_remove_audio)
        audio_action_layout.addWidget(self.btn_replace_audio)
        audio_action_layout.addWidget(self.label_replace_audio, 1)
        al.addWidget(audio_action_group)

        crop_group = QGroupBox("画面裁剪")
        crop_layout = QHBoxLayout(crop_group)
        crop_layout.setSpacing(D.SPACE_SM)
        crop_layout.addWidget(_field_label("宽"))
        self.spin_crop_w = QSpinBox()
        self.spin_crop_w.setRange(0, 10000)
        self.spin_crop_w.setValue(0)
        self.spin_crop_w.setSuffix(" px")
        D.apply_control_height(self.spin_crop_w, D.H_INPUT)
        self.spin_crop_w.setMinimumWidth(96)
        self.spin_crop_w.setToolTip("0 = 不裁剪")
        crop_layout.addWidget(self.spin_crop_w)
        crop_layout.addWidget(_field_label("高"))
        self.spin_crop_h = QSpinBox()
        self.spin_crop_h.setRange(0, 10000)
        self.spin_crop_h.setValue(0)
        self.spin_crop_h.setSuffix(" px")
        D.apply_control_height(self.spin_crop_h, D.H_INPUT)
        self.spin_crop_h.setMinimumWidth(96)
        crop_layout.addWidget(self.spin_crop_h)
        crop_layout.addWidget(_field_label("X"))
        self.spin_crop_x = QSpinBox()
        self.spin_crop_x.setRange(0, 10000)
        self.spin_crop_x.setValue(0)
        D.apply_control_height(self.spin_crop_x, D.H_INPUT)
        self.spin_crop_x.setMinimumWidth(72)
        crop_layout.addWidget(self.spin_crop_x)
        crop_layout.addWidget(_field_label("Y"))
        self.spin_crop_y = QSpinBox()
        self.spin_crop_y.setRange(0, 10000)
        self.spin_crop_y.setValue(0)
        D.apply_control_height(self.spin_crop_y, D.H_INPUT)
        self.spin_crop_y.setMinimumWidth(72)
        crop_layout.addWidget(self.spin_crop_y)
        crop_layout.addStretch()
        self.btn_auto_crop = QPushButton("自动检测黑边")
        D.apply_control_height(self.btn_auto_crop, D.H_BUTTON)
        self.btn_auto_crop.clicked.connect(self._on_auto_crop)
        crop_layout.addWidget(self.btn_auto_crop)
        al.addWidget(crop_group)

        rotate_group = QGroupBox("旋转 / 翻转")
        rotate_layout = QHBoxLayout(rotate_group)
        rotate_layout.setSpacing(D.SPACE_SM)
        self.btn_rot90 = QPushButton("↻ 旋转 90°")
        self.btn_rot90.setCheckable(True)
        D.apply_control_height(self.btn_rot90, D.H_CHIP)
        self.btn_rot270 = QPushButton("↺ 旋转 270°")
        self.btn_rot270.setCheckable(True)
        D.apply_control_height(self.btn_rot270, D.H_CHIP)
        self.btn_flip_h = QPushButton("⇄ 水平翻转")
        self.btn_flip_h.setCheckable(True)
        D.apply_control_height(self.btn_flip_h, D.H_CHIP)
        self.btn_flip_v = QPushButton("⇅ 垂直翻转")
        self.btn_flip_v.setCheckable(True)
        D.apply_control_height(self.btn_flip_v, D.H_CHIP)
        rotate_layout.addWidget(self.btn_rot90)
        rotate_layout.addWidget(self.btn_rot270)
        rotate_layout.addWidget(self.btn_flip_h)
        rotate_layout.addWidget(self.btn_flip_v)
        rotate_layout.addStretch()
        self.btn_rot90.toggled.connect(lambda c: c and self.btn_rot270.setChecked(False))
        self.btn_rot270.toggled.connect(lambda c: c and self.btn_rot90.setChecked(False))
        al.addWidget(rotate_group)

        trim_group = QGroupBox("片段截取")
        trim_vl = QVBoxLayout(trim_group)
        trim_vl.setSpacing(D.SPACE_SM)
        self.check_trim = QCheckBox("只转换指定片段")
        self.check_trim.stateChanged.connect(self._toggle_trim)
        trim_vl.addWidget(self.check_trim)
        trim_layout = QHBoxLayout()
        trim_layout.setSpacing(D.SPACE_SM)
        trim_layout.addWidget(_field_label("起始"))
        self.input_start = QLineEdit()
        self.input_start.setPlaceholderText("00:01:30 或 90 秒")
        self.input_start.setEnabled(False)
        D.apply_control_height(self.input_start, D.H_INPUT)
        trim_layout.addWidget(self.input_start, 1)
        trim_layout.addWidget(_field_label("时长"))
        self.input_duration = QLineEdit()
        self.input_duration.setPlaceholderText("00:00:30 或 30 秒")
        self.input_duration.setEnabled(False)
        D.apply_control_height(self.input_duration, D.H_INPUT)
        trim_layout.addWidget(self.input_duration, 1)
        trim_vl.addLayout(trim_layout)
        al.addWidget(trim_group)

        compress_group = QGroupBox("智能压缩")
        compress_vl = QVBoxLayout(compress_group)
        compress_vl.setSpacing(D.SPACE_SM)
        self.check_compress = QCheckBox("按目标大小压缩（自动反推码率）")
        self.check_compress.stateChanged.connect(self._toggle_compress)
        compress_vl.addWidget(self.check_compress)
        compress_layout = QHBoxLayout()
        compress_layout.setSpacing(D.SPACE_SM)
        compress_layout.addWidget(_field_label("目标大小"))
        self.spin_compress = QSpinBox()
        self.spin_compress.setRange(1, 10000)
        self.spin_compress.setValue(50)
        self.spin_compress.setSuffix(" MB")
        self.spin_compress.setEnabled(False)
        D.apply_control_height(self.spin_compress, D.H_INPUT)
        self.spin_compress.setMinimumWidth(110)
        compress_layout.addWidget(self.spin_compress)
        self.label_estimate = QLabel("")
        self.label_estimate.setObjectName("dialogHint")
        compress_layout.addWidget(self.label_estimate, 1)
        compress_vl.addLayout(compress_layout)
        al.addWidget(compress_group)

        video_layout.addWidget(self._sec_audio)
        video_layout.addStretch()

        # ═══════════ 图片参数 ═══════════
        self._image_panel = QWidget()
        image_layout = QVBoxLayout(self._image_panel)
        image_layout.setContentsMargins(0, 0, 0, 0)
        image_layout.setSpacing(D.SECTION_SPACING)

        img_quality_group = QGroupBox("图片质量")
        img_quality_layout = QVBoxLayout(img_quality_group)
        img_quality_layout.setSpacing(D.SPACE_SM)
        img_quality_label_row = QHBoxLayout()
        img_quality_label_row.setSpacing(D.SPACE_SM)
        img_quality_label_row.addWidget(_field_label("质量（数值越大质量越高）"))
        self.spin_img_quality = QSpinBox()
        self.spin_img_quality.setRange(1, 100)
        self.spin_img_quality.setValue(85)
        D.apply_control_height(self.spin_img_quality, D.H_INPUT)
        self.spin_img_quality.setMinimumWidth(80)
        img_quality_label_row.addWidget(self.spin_img_quality)
        img_quality_label_row.addStretch()
        img_quality_layout.addLayout(img_quality_label_row)
        img_quality_layout.addWidget(_hint("JPG / WebP：1–100；PNG：自动映射为压缩级别"))
        image_layout.addWidget(img_quality_group)

        img_resize_group = QGroupBox("缩放")
        img_resize_layout = QHBoxLayout(img_resize_group)
        img_resize_layout.setSpacing(D.SPACE_SM)
        img_resize_layout.addWidget(_field_label("宽度"))
        self.spin_img_width = QSpinBox()
        self.spin_img_width.setRange(0, 10000)
        self.spin_img_width.setValue(0)
        self.spin_img_width.setSuffix(" px")
        D.apply_control_height(self.spin_img_width, D.H_INPUT)
        self.spin_img_width.setMinimumWidth(110)
        self.spin_img_width.setToolTip("0 = 保持原宽")
        img_resize_layout.addWidget(self.spin_img_width)
        img_resize_layout.addWidget(_field_label("高度"))
        self.spin_img_height = QSpinBox()
        self.spin_img_height.setRange(0, 10000)
        self.spin_img_height.setValue(0)
        self.spin_img_height.setSuffix(" px")
        D.apply_control_height(self.spin_img_height, D.H_INPUT)
        self.spin_img_height.setMinimumWidth(110)
        self.spin_img_height.setToolTip("0 = 保持原高")
        img_resize_layout.addWidget(self.spin_img_height)
        img_resize_layout.addStretch()
        image_layout.addWidget(img_resize_group)
        image_layout.addStretch()

        # ═══════════ 音频参数 ═══════════
        self._audio_panel = QWidget()
        audio_layout = QVBoxLayout(self._audio_panel)
        audio_layout.setContentsMargins(0, 0, 0, 0)
        audio_layout.setSpacing(D.SECTION_SPACING)

        audio_codec_group = QGroupBox("音频编码器")
        audio_codec_layout = QHBoxLayout(audio_codec_group)
        audio_codec_layout.setSpacing(D.SPACE_SM)
        audio_codec_layout.addWidget(_field_label("编码器"))
        self.combo_audio_only_codec = QComboBox()
        D.apply_control_height(self.combo_audio_only_codec, D.H_INPUT)
        self.combo_audio_only_codec.addItem("自动（推荐）", "")
        self.combo_audio_only_codec.addItem("AAC", "aac")
        self.combo_audio_only_codec.addItem("MP3 (libmp3lame)", "libmp3lame")
        self.combo_audio_only_codec.addItem("FLAC", "flac")
        self.combo_audio_only_codec.addItem("WAV (pcm_s16le)", "pcm_s16le")
        self.combo_audio_only_codec.addItem("Opus (libopus)", "libopus")
        self.combo_audio_only_codec.addItem("Vorbis (libvorbis)", "libvorbis")
        self.combo_audio_only_codec.addItem("WMA (wmav2)", "wmav2")
        audio_codec_layout.addWidget(self.combo_audio_only_codec, 1)
        audio_layout.addWidget(audio_codec_group)

        audio_bitrate_group = QGroupBox("音频码率")
        audio_bitrate_vl = QVBoxLayout(audio_bitrate_group)
        audio_bitrate_vl.setSpacing(D.SPACE_SM)
        audio_bitrate_layout = QHBoxLayout()
        audio_bitrate_layout.setSpacing(D.SPACE_SM)
        audio_bitrate_layout.addWidget(_field_label("码率"))
        self.combo_audio_only_bitrate = QComboBox()
        D.apply_control_height(self.combo_audio_only_bitrate, D.H_INPUT)
        self.combo_audio_only_bitrate.addItems(["自动", "64k", "96k", "128k", "192k", "256k", "320k"])
        self.combo_audio_only_bitrate.setCurrentText("192k")
        self.combo_audio_only_bitrate.setMinimumWidth(120)
        audio_bitrate_layout.addWidget(self.combo_audio_only_bitrate)
        audio_bitrate_layout.addStretch()
        audio_bitrate_vl.addLayout(audio_bitrate_layout)
        audio_bitrate_vl.addWidget(_hint("数值越大音质越好，体积也越大"))
        audio_layout.addWidget(audio_bitrate_group)
        audio_layout.addStretch()

        # 组装
        layout.addWidget(self._video_panel)
        layout.addWidget(self._image_panel)
        layout.addWidget(self._audio_panel)
        layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll)

        self._video_panel.hide()
        self._image_panel.hide()
        self._audio_panel.hide()

    # ═══════ 模式切换 ═══════
    def set_media_type(self, media_type: str):
        self._media_type = media_type
        self._video_panel.setVisible(media_type == 'video')
        self._image_panel.setVisible(media_type == 'image')
        self._audio_panel.setVisible(media_type == 'audio')

    # ═══════ 分辨率 ═══════
    def _on_res_btn(self, clicked):
        if self._selected_res_btn is clicked:
            self._selected_res_btn = None
            clicked.setChecked(False)
            return
        for btn in self._res_btns.values():
            btn.setChecked(btn is clicked)
        self._selected_res_btn = clicked
        self.input_resolution.blockSignals(True)
        self.input_resolution.clear()
        self.input_resolution.blockSignals(False)

    def _clear_res_btns(self):
        if self.input_resolution.text().strip():
            self._selected_res_btn = None
            for btn in self._res_btns.values():
                btn.setChecked(False)

    def _get_resolution(self) -> str:
        for label, btn in self._res_btns.items():
            if btn.isChecked():
                return label
        return self.input_resolution.text().strip()

    # ═══════ 帧率 ═══════
    def _on_fps_btn(self, clicked):
        if self._selected_fps_btn is clicked:
            self._selected_fps_btn = None
            clicked.setChecked(False)
            return
        for btn in self._fps_btns.values():
            btn.setChecked(btn is clicked)
        self._selected_fps_btn = clicked
        self.input_fps.blockSignals(True)
        self.input_fps.clear()
        self.input_fps.blockSignals(False)

    def _clear_fps_btns(self):
        if self.input_fps.text().strip():
            self._selected_fps_btn = None
            for btn in self._fps_btns.values():
                btn.setChecked(False)

    def _get_fps(self) -> str:
        for label, btn in self._fps_btns.items():
            if btn.isChecked():
                return label
        return self.input_fps.text().strip()

    # ═══════ 质量 ═══════
    def _on_quality_btn(self, clicked, crf):
        self._quality_user_set = True
        if clicked.isChecked():
            for btn in self._quality_btns.values():
                btn.setChecked(btn is clicked)
            self.slider_quality.blockSignals(True)
            self.spin_quality.blockSignals(True)
            self.slider_quality.setValue(crf)
            self.spin_quality.setValue(crf)
            self.slider_quality.blockSignals(False)
            self.spin_quality.blockSignals(False)
        else:
            for btn in self._quality_btns.values():
                btn.setChecked(False)
            self._quality_user_set = False

    def _on_quality_slider(self, value):
        self._quality_user_set = True
        self.spin_quality.blockSignals(True)
        self.spin_quality.setValue(value)
        self.spin_quality.blockSignals(False)
        self._sync_quality_btns(value)

    def _on_quality_spin(self, value):
        self._quality_user_set = True
        self.slider_quality.blockSignals(True)
        self.slider_quality.setValue(value)
        self.slider_quality.blockSignals(False)
        self._sync_quality_btns(value)

    def _sync_quality_btns(self, value):
        for label, btn in self._quality_btns.items():
            btn.setChecked(self._quality_presets[label] == value)

    # ═══════ 码率 ═══════
    def _on_bitrate_btn(self, clicked):
        if self._selected_bitrate_btn is clicked:
            self._selected_bitrate_btn = None
            clicked.setChecked(False)
            return
        for btn in self._bitrate_btns.values():
            btn.setChecked(btn is clicked)
        self._selected_bitrate_btn = clicked
        self.input_bitrate.blockSignals(True)
        self.input_bitrate.clear()
        self.input_bitrate.blockSignals(False)

    def _clear_bitrate_btns(self):
        if self.input_bitrate.text().strip():
            self._selected_bitrate_btn = None
            for btn in self._bitrate_btns.values():
                btn.setChecked(False)

    def _get_bitrate(self) -> str:
        for label, btn in self._bitrate_btns.items():
            if btn.isChecked():
                return label
        return self.input_bitrate.text().strip()

    # ═══════ 预设 ═══════
    def _on_preset_btn(self, clicked):
        preset_value = clicked.property("preset_value")
        if preset_value is None:
            return
        if clicked.isChecked():
            for btn in self._preset_btns.values():
                btn.setChecked(btn is clicked)
            self.combo_preset.blockSignals(True)
            self.combo_preset.setCurrentText(preset_value)
            self.combo_preset.blockSignals(False)
        else:
            for btn in self._preset_btns.values():
                btn.setChecked(False)
            self.combo_preset.blockSignals(True)
            self.combo_preset.setCurrentText("默认")
            self.combo_preset.blockSignals(False)

    def _on_preset_combo(self, text):
        if text != "默认":
            for btn in self._preset_btns.values():
                btn.setChecked(False)

    def _get_preset(self) -> str:
        for btn in self._preset_btns.values():
            if btn.isChecked():
                return btn.property("preset_value")
        pr = self.combo_preset.currentText()
        return "" if pr == "默认" else pr

    # ═══════ 开关 ═══════
    def _toggle_trim(self, state):
        enabled = state == Qt.CheckState.Checked.value
        self.input_start.setEnabled(enabled)
        self.input_duration.setEnabled(enabled)
        if not enabled:
            self.input_start.clear()
            self.input_duration.clear()

    def _toggle_compress(self, state):
        enabled = state == Qt.CheckState.Checked.value
        self.spin_compress.setEnabled(enabled)

    # ═══════ 流复制 ═══════
    def _toggle_stream_copy(self, checked):
        enabled = not checked
        for btn in self._res_btns.values():
            btn.setEnabled(enabled)
        self.input_resolution.setEnabled(enabled)
        for btn in self._fps_btns.values():
            btn.setEnabled(enabled)
        self.input_fps.setEnabled(enabled)
        self._quality_group.setEnabled(enabled)
        for btn in self._bitrate_btns.values():
            btn.setEnabled(enabled)
        self.input_bitrate.setEnabled(enabled)
        self.combo_codec.setEnabled(enabled)
        for btn in self._preset_btns.values():
            btn.setEnabled(enabled)
        self.combo_preset.setEnabled(enabled)
        self.check_gpu.setEnabled(enabled and self._gpu_available)
        self.check_compress.setEnabled(enabled)
        self.combo_audio_codec.setEnabled(enabled)
        self.combo_audio_bitrate.setEnabled(enabled)
        self.check_remove_audio.setEnabled(enabled)
        self.btn_replace_audio.setEnabled(enabled)

    # ═══════ 音频替换/移除 ═══════
    def _select_replace_audio(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择替换音频文件",
            filter="音频文件 (*.mp3 *.wav *.aac *.flac *.ogg *.m4a *.wma);;所有文件 (*)")
        if path:
            self._replace_audio_path = path
            self.label_replace_audio.setText(Path(path).name)
        else:
            self._replace_audio_path = ''
            self.label_replace_audio.setText('')

    # ═══════ 自动裁剪 ═══════
    def _on_auto_crop(self):
        if self._media_type == 'video':
            self.btn_auto_crop.setEnabled(False)
            self.btn_auto_crop.setText("检测中...")
            self.crop_detect_requested.emit('video')

    def set_crop_result(self, w: int, h: int, x: int, y: int):
        self.spin_crop_w.setValue(w)
        self.spin_crop_h.setValue(h)
        self.spin_crop_x.setValue(x)
        self.spin_crop_y.setValue(y)
        self.btn_auto_crop.setEnabled(True)
        self.btn_auto_crop.setText("自动检测黑边")

    def set_crop_error(self):
        self.btn_auto_crop.setEnabled(True)
        self.btn_auto_crop.setText("自动检测黑边")

    def refresh_icons(self):
        """主题切换后刷新折叠箭头等图标。"""
        for sec in (self._sec_basic, self._sec_encode, self._sec_audio):
            sec.refresh_icons()

    # ═══════ 公开接口 ═══════
    def set_gpu_available(self, available: bool, gpu_name: str = '', gpu_type: str = '',
                          hardware_name: str = '', reason: str = '',
                          required_version: str = '', advice: str = '',
                          encoder: str = ''):
        """刷新 GPU 复选框与 GPU 编码器条目。

        `available=False` 时控件保持禁用，并可通过 hardware_name/reason/advice
        说明「有显卡但硬件编码不可用」的确切原因（驱动过旧等）。

        Args:
            available: 硬件编码是否可用
            gpu_name: 兼容旧调用的通用显示名
            gpu_type: 厂商类型（nvidia / amd / intel / apple / vaapi）
            hardware_name: 显卡真实型号
            reason: 不可用原因（GPUStatus.reason）
            required_version: 所需驱动版本
            advice: 多行可执行建议
            encoder: ``core.ffmpeg.GPUStatus.encoder``，真实编码器名；用于把
                下拉项默认选中到系统实际支持的编码器（如 hevc_videotoolbox）
        """
        self._gpu_available = available
        self._gpu_type = gpu_type
        self.check_gpu.setEnabled(available)
        if available:
            display = hardware_name or gpu_name
            self.check_gpu.setText(f"启用 GPU 加速 ({display})" if display else "启用 GPU 硬件加速")
            self.check_gpu.setToolTip(f"GPU 加速: {display}" if display else '')
            # 硬件编码可用时默认开启（用户仍可手动取消）
            self.check_gpu.setChecked(True)
            self._gpu_hint.setText("已检测到可用硬件编码，可显著提升转换速度。")
        else:
            self.check_gpu.setText("GPU 加速 (不可用)")
            tip = self._gpu_unavailable_tooltip(hardware_name, reason, required_version, advice)
            self.check_gpu.setToolTip(tip)
            self.check_gpu.setChecked(False)
            self._gpu_hint.setText(tip.splitlines()[0] if tip else "当前只能使用 CPU 编码。")

        for i in range(self.combo_codec.count() - 1, -1, -1):
            if self.combo_codec.itemData(i) in _GPU_CODEC_IDS:
                self.combo_codec.removeItem(i)
        items = _GPU_CODEC_ITEMS.get(gpu_type, [])
        if available and items:
            for codec_id, label in items:
                self.combo_codec.addItem(label, codec_id)
            # GPUStatus.encoder 优先：选中系统实测可用的那个硬件编码器；
            # macOS / Linux 没有 encoder 提示时默认选第一项（h264_videotoolbox
            # / h264_vaapi）。Windows 三厂商保持原有行为（不强制切换下拉项）。
            target = encoder
            if not target and gpu_type in ('apple', 'vaapi'):
                target = items[0][0]
            if target:
                index = self.combo_codec.findData(target)
                if index >= 0:
                    self.combo_codec.setCurrentIndex(index)

    def _gpu_unavailable_tooltip(self, hardware_name: str, reason: str,
                                 required_version: str, advice: str) -> str:
        """GPU 不可用时的 tooltip：型号 + 中文原因 + 建议首行。"""
        if not hardware_name and reason in ('', 'no_hardware'):
            return '未检测到可用的显卡硬件编码'
        head = (f"检测到 {hardware_name}，但硬件编码不可用"
                if hardware_name else "硬件编码不可用")
        label = _GPU_REASON_LABELS.get(reason, '')
        text = f"{head}：{label}" if label else head
        if required_version:
            text += f"（需要 {required_version} 或更新）"
        text += '。'
        first = _first_line(advice)
        if first:
            text += f"\n{first}"
        return text

    def set_gpu_status(self, status):
        """接收 core.ffmpeg.GPUStatus 并刷新 GPU 控件（None 时忽略）。"""
        if status is None:
            return
        usable = getattr(status, 'usable', False)
        if not isinstance(usable, bool):
            return  # 非 GPUStatus 对象，忽略（避免测试替身/MagicMock 误改控件）
        hardware_name = _as_text(getattr(status, 'hardware_name', ''))
        hardware_type = _as_text(getattr(status, 'hardware_type', '')).lower()
        reason = _as_text(getattr(status, 'reason', ''))
        required_version = _as_text(getattr(status, 'required_version', ''))
        advice = _as_text(getattr(status, 'advice', ''))
        encoder = _as_text(getattr(status, 'encoder', ''))
        # 硬件名优先真实型号，识别不到时退回厂商名（NVIDIA / AMD / Intel /
        # Apple (VideoToolbox) / Intel/AMD (VAAPI)）
        display_name = hardware_name or _GPU_VENDOR_LABELS.get(
            hardware_type, hardware_type.upper())
        self.set_gpu_available(
            usable, display_name, hardware_type,
            hardware_name=display_name, reason=reason,
            required_version=required_version, advice=advice, encoder=encoder,
        )

    def is_trim_enabled(self) -> bool:
        return self.check_trim.isChecked()

    def is_compress_enabled(self) -> bool:
        return self.check_compress.isChecked()

    def get_compress_target_mb(self) -> int:
        return self.spin_compress.value()

    def apply_options(self, options: dict):
        if self._media_type == 'video':
            w = options.get('width')
            h = options.get('height')
            if w and h:
                self.input_resolution.setText(f"{w}x{h}")
            fps = options.get('fps')
            if fps:
                self.input_fps.setText(str(fps))
            q = options.get('quality')
            if q is not None:
                self.spin_quality.setValue(q)
            br = options.get('bitrate')
            if br:
                self.input_bitrate.setText(str(br))
            codec = options.get('codec')
            if codec:
                idx = self.combo_codec.findData(codec)
                if idx >= 0:
                    self.combo_codec.setCurrentIndex(idx)
            preset = options.get('preset')
            if preset:
                target = self._preset_btns.get(preset)
                for btn in self._preset_btns.values():
                    btn.setChecked(btn is target)
                self.combo_preset.blockSignals(True)
                if target:
                    self.combo_preset.setCurrentText(preset)
                else:
                    self.combo_preset.setCurrentText("默认")
                self.combo_preset.blockSignals(False)
            gpu = options.get('use_gpu')
            # 按历史记录还原：GPU 不可用时保持未勾选（避免"已勾选但实际不可用"）
            self.check_gpu.setChecked(bool(gpu) and self._gpu_available)
            cw = options.get('crop_w')
            if cw:
                self.spin_crop_w.setValue(cw)
                ch = options.get('crop_h', 0)
                if ch:
                    self.spin_crop_h.setValue(ch)
                cx = options.get('crop_x', 0)
                if cx:
                    self.spin_crop_x.setValue(cx)
                cy = options.get('crop_y', 0)
                if cy:
                    self.spin_crop_y.setValue(cy)
            start_time = options.get('start_time')
            if start_time:
                self.input_start.setText(str(start_time))
            duration = options.get('trim_duration')
            if duration:
                self.input_duration.setText(str(duration))
            if start_time or duration:
                self.check_trim.setChecked(True)

            sc = options.get('stream_copy')
            if sc is not None:
                self.check_stream_copy.setChecked(bool(sc))
            ra = options.get('remove_audio')
            if ra is not None:
                self.check_remove_audio.setChecked(bool(ra))
            repl = options.get('replace_audio_file')
            if repl:
                self._replace_audio_path = repl
                self.label_replace_audio.setText(Path(repl).name)
            rot = options.get('rotate')
            self.btn_rot90.setChecked(rot == 90)
            self.btn_rot270.setChecked(rot == 270)
            self.btn_flip_h.setChecked(bool(options.get('flip_h')))
            self.btn_flip_v.setChecked(bool(options.get('flip_v')))
        elif self._media_type == 'image':
            q = options.get('quality')
            if q is not None:
                self.spin_img_quality.setValue(q)
            w = options.get('width')
            if w:
                self.spin_img_width.setValue(w)
            h = options.get('height')
            if h:
                self.spin_img_height.setValue(h)
        elif self._media_type == 'audio':
            codec = options.get('audio_codec') or options.get('codec')
            if codec and hasattr(self, 'combo_audio_only_codec'):
                idx = self.combo_audio_only_codec.findData(codec)
                if idx >= 0:
                    self.combo_audio_only_codec.setCurrentIndex(idx)
            br = options.get('audio_bitrate')
            if br and hasattr(self, 'combo_audio_only_bitrate'):
                idx = self.combo_audio_only_bitrate.findText(br)
                if idx >= 0:
                    self.combo_audio_only_bitrate.setCurrentIndex(idx)

    def get_options(self) -> ConvertOptions:
        opts = ConvertOptions()

        if self._media_type == 'video':
            res_text = self._get_resolution()
            if res_text and res_text != "原图":
                alias = {"4K": "3840x2160", "1080p": "1920x1080",
                         "720p": "1280x720", "480p": "854x480"}
                res_text = alias.get(res_text, res_text)
                w, h = parse_size(res_text)
                if w is not None:
                    opts.width = w
                if h is not None:
                    opts.height = h

            fps_text = self._get_fps()
            if fps_text and fps_text != "原帧":
                try:
                    fps_val = float(fps_text)
                    if fps_val > 0:
                        opts.fps = int(fps_val) if fps_val == int(fps_val) else fps_val
                except ValueError:
                    pass

            if self._quality_user_set:
                opts.quality = self.spin_quality.value()

            br = self._get_bitrate()
            if br:
                opts.bitrate = br

            pr = self._get_preset()
            if pr:
                opts.preset = pr

            opts.use_gpu = self.check_gpu.isChecked() and self._gpu_available

            codec = self.combo_codec.currentData()
            if codec:
                opts.codec = codec

            if self.check_trim.isChecked():
                start = self.input_start.text().strip()
                if start:
                    opts.start_time = start
                dur = self.input_duration.text().strip()
                if dur:
                    opts.trim_duration = dur

            ac = self.combo_audio_codec.currentData()
            if ac:
                opts.audio_codec = ac
            ab = self.combo_audio_bitrate.currentText()
            if ab and ab != '自动':
                opts.audio_bitrate = ab

            opts.stream_copy = self.check_stream_copy.isChecked()
            opts.remove_audio = self.check_remove_audio.isChecked()
            if self._replace_audio_path:
                opts.replace_audio_file = self._replace_audio_path
            cw = self.spin_crop_w.value()
            ch = self.spin_crop_h.value()
            if cw > 0 and ch > 0:
                opts.crop_w = cw
                opts.crop_h = ch
                opts.crop_x = self.spin_crop_x.value()
                opts.crop_y = self.spin_crop_y.value()

            if self.btn_rot90.isChecked():
                opts.rotate = 90
            elif self.btn_rot270.isChecked():
                opts.rotate = 270
            if self.btn_flip_h.isChecked():
                opts.flip_h = True
            if self.btn_flip_v.isChecked():
                opts.flip_v = True

        elif self._media_type == 'image':
            q = self.spin_img_quality.value()
            opts.quality = q
            w = self.spin_img_width.value()
            h = self.spin_img_height.value()
            if w > 0:
                opts.width = w
            if h > 0:
                opts.height = h

        elif self._media_type == 'audio':
            ac = self.combo_audio_only_codec.currentData()
            if ac:
                opts.audio_codec = ac
            ab = self.combo_audio_only_bitrate.currentText()
            if ab and ab != '自动':
                opts.audio_bitrate = ab

        return opts
