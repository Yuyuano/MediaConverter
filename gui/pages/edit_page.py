"""视频剪辑页：预览（libmpv 嵌入）+ 时间轴 + 参数实时预览 + 帧精确导出。

布局（v1）
----------
::

    ┌ 页头：标题 + 流程说明 ─────────────────────── [打开视频] ┐
    ├ 上：预览卡（mpv 窗口 / 降级占位 + 播放控制） │ 右：选区 / 画面 / 导出 ┤
    ├ 下：时间轴（缩略图 + 游标 + 入出点手柄 + 缩放/吸附）              ┤
    ├ 动作条：进度 / 日志 / 取消 ······ [打开输出目录] [预览命令] [导出视频] ┤
    └──────────────────────────────────────────────────────────────┘

窗口变窄时：`set_stacked(True)` 把「预览 / 参数」从左右分栏改为上下堆叠；
分栏内所有行都能收缩到 `design.EDIT_PARAMS_MIN_W`，参数区只允许纵向滚动
（横向滚动条恒定关闭，回归测试 `tests/test_gui_edit_page.py::TestResponsiveLayout`）。

关键设计
--------
* **单一事实来源**：:class:`core.edit.EditModel` 是唯一剪辑状态，参数控件只
  负责读写它；预览（mpv vf）与导出（ConvertOptions）都从它生成。
* **预览可缺席**：缺 python-mpv / libmpv 时预览区显示中文原因，选区、画面
  参数与导出仍然可用（Slim 版语义）；导入本页不会在 import 期加载 mpv。
* **导出复用既有管线**：``ConvertWorker`` + ``ProgressPanel``，继承进度、取消、
  GPU 回退、历史记录与失败诊断；导出前对流复制模式做关键帧校验。
* **响应式表单**：参数行统一用 :class:`gui.widgets.responsive.FieldRow`
  （放得下标签在左、放不下标签移到控件上方）与 ``ResponsiveRow`` /
  ``ResponsiveGrid``，不在页面里写死行宽或另造一套布局。
* 动效只用了 ``gui.anim`` 里的页面过渡令牌（由主窗口调用 ``anim.page_enter``），
  本页不写任何动画时长字面量。
"""
import logging
import math
import os
import shutil
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSlider, QSpinBox, QSplitter, QStackedWidget,
    QVBoxLayout, QWidget,
)

from core import platform_compat as pc
from core import preview_quality
from core import proxy as proxy_core
from core import proxy_cache
from core.constants import VIDEO_EXTS
from core.edit import EditModel, format_timecode, parse_timecode
from core.export_plan import build_export_plan
from core.options import MAX_LOOKAHEAD, RATE_CONTROLS, ConvertOptions
from core.options_builder import merge_options
from core.paths import tmp_dir
from core.preview_pipeline import (
    MISSING_LIBRARY_HINT, PreviewPipeline, PreviewUnavailable,
)
from core.sequence import MIN_CLIP_SPAN, Sequence, SequenceClip
from core.sequence_export import build_sequence_plan
from core.sprites import cleanup_sprites
from gui import design as D
from gui.theme import get_theme
from gui.widgets.card import Card, PageHeader, field_label
from gui.widgets.crop_overlay import CropOverlay
from gui.widgets.edit_advanced import AdvancedPanel
from gui.widgets.media_pool import MediaPool
from gui.widgets.preview_stage import PreviewStage
from gui.widgets.progress_panel import ProgressPanel
from gui.widgets.responsive import ElidedLabel, FieldRow, ResponsiveRow
from gui.widgets.timeline import TimelineClip, TimelineView
from gui.workers.analysis_worker import AnalysisWorker, StreamsWorker
from gui.workers.convert_worker import ConvertWorker
from gui.workers.edit_export_worker import EditExportWorker
from gui.workers.edit_workers import FrameGrabWorker, KeyframeWorker, SpriteWorker
from gui.workers.info_worker import InfoWorker
from gui.workers.proxy_worker import ProxyWorker

logger = logging.getLogger('MediaConverter')

#: 导出格式（标签, 扩展名, 媒体类型）
_EXPORT_FORMATS = (
    ('MP4', 'mp4', 'video'),
    ('MKV', 'mkv', 'video'),
    ('MOV', 'mov', 'video'),
    ('WebM', 'webm', 'video'),
    ('AVI', 'avi', 'video'),
)

#: 码率控制模式 → 中文标签（仅硬件编码生效）
_RATE_CONTROL_LABELS = {
    'vbr': 'VBR（可变码率）',
    'cbr': 'CBR（固定码率）',
    'cq': 'CQ（恒定质量）',
    'cqp': 'CQP（恒定 QP）',
}

#: 关键帧对齐容差（秒）：流复制切点与关键帧的最大偏差
_KEYFRAME_TOLERANCE = 0.05

#: 播放头轮询间隔（ms）——mpv 属性读取线程安全，60ms ≈ 16fps 的游标刷新
_PLAYHEAD_POLL_MS = D.EDIT_PLAYHEAD_POLL_MS

#: 跨段续接：距段尾多少秒内就切下一段。必须大于轮询间隔（60ms），
#: 否则 ab-loop 在段尾回绕时轮询可能一次都采不到段尾位置（旧实现用 0.02s，
#: 实测第一段播完会直接循环回开头、而不是续接第二段）。
_PLAY_END_GUARD = 0.12

#: ab-loop 回绕检测的倒退阈值（秒）：轮询错过段尾时用 time_pos 倒退兜底
_PLAY_WRAP_GUARD = 0.35


def _unique_path(path: str) -> str:
    """输出文件已存在时生成不冲突的 ``_1`` / ``_2`` 后缀（与转换页同语义）"""
    target = Path(path)
    if not target.exists():
        return str(target)
    for index in range(1, 10000):
        candidate = target.with_name(f"{target.stem}_{index}{target.suffix}")
        if not candidate.exists():
            return str(candidate)
    return str(target)


def _zoom_from_slider(value: int) -> float:
    """缩放滑条 0-100 → 每秒像素数（对数刻度，手感均匀）"""
    ratio = max(0, min(100, int(value))) / 100.0
    span = D.TIMELINE_MAX_PX_PER_SEC / D.TIMELINE_MIN_PX_PER_SEC
    return D.TIMELINE_MIN_PX_PER_SEC * (span ** ratio)


def _slider_from_zoom(px_per_sec: float) -> int:
    """每秒像素数 → 缩放滑条 0-100"""
    if px_per_sec <= 0:
        return 0
    span = D.TIMELINE_MAX_PX_PER_SEC / D.TIMELINE_MIN_PX_PER_SEC
    ratio = math.log(max(D.TIMELINE_MIN_PX_PER_SEC, px_per_sec)
                     / D.TIMELINE_MIN_PX_PER_SEC) / math.log(span)
    return int(max(0, min(100, round(ratio * 100))))


class EditPage(QWidget):
    """视频剪辑页（一个页面持有独立 MediaConverter 实例）。"""

    status_message = pyqtSignal(str)
    conversion_done = pyqtSignal()

    def __init__(self, converter, parent=None):
        super().__init__(parent)
        self._converter = converter
        self._media_path = ''
        self._duration = 0.0
        self._file_info = {}
        self._model = EditModel()
        # 多段序列：视频池 → 时间轴。``_sequence`` 是唯一序列事实来源，
        # ``_model`` 只保存当前选段的入/出点与全局画面/高级参数。
        self._sequence = Sequence()
        self._selected = -1
        self._pool_info = {}
        self._sprites_by_source = {}
        self._sprite_roots = []
        self._sprite_workers = {}
        self._info_workers = []
        self._pending_append = ''
        self._pending_clip_adds = {}
        self._keyframes_by_source = {}
        self._streams_by_source = {}
        self._pipeline_source = ''
        self._multi_clip = False
        self._pipeline = None
        self._worker = None
        self._sprite_worker = None
        self._keyframe_worker = None
        self._info_worker = None
        self._analysis_worker = None
        self._streams_worker = None
        self._pending_workers = []
        self._sprites_root = ''
        self._keyframes = []
        self._streams = []
        self._analysis_results = {}
        self._last_segments = []
        self._last_output = ''
        # 设置页默认值（启动时由 MainWindow 注入；页面仍允许单次修改）
        self._default_output_dir = ''
        self._preview_quality = preview_quality.DEFAULT_QUALITY
        self._proxy_cache_mode = 'lru'
        # 720p 预览代理（智能档）：source → 代理路径 / worker / 进度 / 失败原因
        self._proxy_paths = {}
        self._proxy_workers = {}
        self._proxy_progress = {}
        self._proxy_failures = {}
        self._proxy_sizes = {}
        self._gpu_available = False
        self._gpu_status = None
        self._hardware_acceleration = True
        self._stacked = False
        self._syncing = False
        # 交互式框选裁剪：模式 / 进入时数值快照 / 应用标志 / 截帧 worker
        self._crop_mode = False
        self._crop_entry = None
        self._crop_apply = False
        self._crop_worker = None
        self.setObjectName("pageRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(D.EDIT_PREVIEW_DEBOUNCE_MS)
        self._preview_timer.timeout.connect(self._apply_preview)
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(_PLAYHEAD_POLL_MS)
        self._play_timer.timeout.connect(self._on_play_tick)
        #: 上一次轮询到的 time_pos（ab-loop 回绕检测用；None = 下一次重新定基准）
        self._last_play_pos: Optional[float] = None
        #: 切源后等新素材就绪：False 时不做段尾判定，避免拿旧源的残留时间误跳段
        self._play_armed = True
        self._init_ui()
        self._connect_signals()
        self._install_shortcuts()
        self._update_export_preview()

    # ══════════════════════════════════════════════════════
    #  UI 构建
    # ══════════════════════════════════════════════════════
    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(D.PAGE_MARGIN, D.PAGE_MARGIN,
                                       D.PAGE_MARGIN, D.SPACE_LG)
        body_layout.setSpacing(D.SPACE_LG)

        self.header = PageHeader(
            "视频剪辑",
            "导入视频到视频池 → 拖到时间轴 → 调整入点/出点与画面参数 → 导出（帧精确，所见即所得）")
        self.btn_open = QPushButton("导入视频")
        self.btn_open.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_open, D.H_BUTTON)
        self.btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open.setToolTip("导入一个或多个视频到左侧视频池（Ctrl+O）")
        self.btn_open.clicked.connect(self._on_open_clicked)
        self.header.add_action(self.btn_open)
        body_layout.addWidget(self.header)

        self.main_splitter = QSplitter(Qt.Orientation.Vertical)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setHandleWidth(D.SPACE_SM)

        self.top_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.top_splitter.setChildrenCollapsible(False)
        self.top_splitter.setHandleWidth(D.SPACE_SM)

        self.top_splitter.addWidget(self._build_preview_card())
        self.top_splitter.addWidget(self._build_params_column())
        self.top_splitter.setStretchFactor(0, 3)
        self.top_splitter.setStretchFactor(1, 2)
        self.top_splitter.setSizes([720, 420])

        # 下半区：视频池（左，可拖拽）+ 时间轴（右）
        self.bottom_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.bottom_splitter.setChildrenCollapsible(False)
        self.bottom_splitter.setHandleWidth(D.SPACE_SM)
        self.bottom_splitter.addWidget(self._build_pool_card())
        self.bottom_splitter.addWidget(self._build_timeline_card())
        self.bottom_splitter.setStretchFactor(0, 0)
        self.bottom_splitter.setStretchFactor(1, 1)
        # 视频池给 340px 初始宽度：220px 时中文文件名与 「时长 · 分辨率 · 状态」
        # 会被省略（用户报告「名称和信息被截断」）；多出的宽度从时间轴借。
        self.bottom_splitter.setSizes([D.POOL_DEFAULT_W, 660])

        self.main_splitter.addWidget(self.top_splitter)
        self.main_splitter.addWidget(self.bottom_splitter)
        self.main_splitter.setStretchFactor(0, 1)
        self.main_splitter.setStretchFactor(1, 0)
        self.main_splitter.setSizes([430, 220])
        body_layout.addWidget(self.main_splitter, 1)
        outer.addWidget(body, 1)
        outer.addWidget(self._build_action_bar())

    def _build_pool_card(self):
        # MediaPool 自身就是完整的「视频池」卡片容器，不再套一层 Card
        self.media_pool = MediaPool()
        self.media_pool.setMinimumWidth(D.POOL_MIN_W)
        self.media_pool.files_added.connect(self._import_files)
        self.media_pool.clip_activated.connect(self._on_pool_activated)
        return self.media_pool

    @staticmethod
    def _group(*widgets, spacing: int = D.SPACE_SM) -> QWidget:
        """把若干控件包成一个横向分组（供 :class:`ResponsiveRow` 整体换行）"""
        group = QWidget()
        row = QHBoxLayout(group)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(spacing)
        for widget in widgets:
            row.addWidget(widget)
        return group

    def _build_preview_card(self) -> Card:
        card = Card("预览", "mpv 实时滤镜 · 无运行库时自动降级")
        self.preview_stack = QStackedWidget()
        self.preview_surface = QWidget()
        self.preview_surface.setObjectName("previewSurface")
        self.preview_surface.setAttribute(
            Qt.WidgetAttribute.WA_StyledBackground, True)
        self.preview_surface.setAttribute(
            Qt.WidgetAttribute.WA_NativeWindow, True)
        self.preview_surface.setMinimumHeight(240)
        self.preview_surface.setSizePolicy(QSizePolicy.Policy.Expanding,
                                           QSizePolicy.Policy.Expanding)
        # mpv 渲染进 preview_surface；preview_stage 按「显示比例」给它分配几何，
        # 不再把视频塞满矩形预览框而留出黑边。
        self.preview_stage = PreviewStage(self.preview_surface)
        self.preview_stage.video_resized.connect(self._on_preview_video_resized)
        self.preview_stack.addWidget(self.preview_stage)

        self.preview_placeholder = QLabel("打开视频后可在这里预览画面")
        self.preview_placeholder.setObjectName("dialogHint")
        self.preview_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_placeholder.setWordWrap(True)
        self.preview_placeholder.setMinimumHeight(240)
        self.preview_stack.addWidget(self.preview_placeholder)
        self.preview_stack.setCurrentWidget(self.preview_placeholder)
        # 框选裁剪覆盖层（源画面定格帧 + 8 手柄裁剪框）
        self.crop_overlay = CropOverlay()
        self.preview_stack.addWidget(self.crop_overlay)
        card.add(self.preview_stack)

        # 代理生成进度（智能档、>1080p 素材时出现；就绪后异步切源）
        self.proxy_row = QWidget()
        proxy_row_layout = QHBoxLayout(self.proxy_row)
        proxy_row_layout.setContentsMargins(0, 0, 0, 0)
        proxy_row_layout.setSpacing(D.SPACE_SM)
        self.proxy_label = QLabel("")
        self.proxy_label.setObjectName("cardHint")
        self.proxy_bar = QProgressBar()
        self.proxy_bar.setRange(0, 100)
        self.proxy_bar.setTextVisible(False)
        self.proxy_bar.setFixedHeight(4)
        proxy_row_layout.addWidget(self.proxy_label)
        proxy_row_layout.addWidget(self.proxy_bar, 1)
        self.proxy_row.setVisible(False)
        card.add(self.proxy_row)

        self.btn_play = QPushButton("播放")
        self.btn_play.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_play, D.H_BUTTON)
        self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play.setToolTip("播放 / 暂停（空格）")
        self.btn_play.setEnabled(False)
        self.btn_play.clicked.connect(self._toggle_play)

        self.btn_step_back = QPushButton("◀ 帧")
        self.btn_step_back.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_step_back, D.H_BUTTON)
        self.btn_step_back.setToolTip("后退一帧（←）")
        self.btn_step_back.setEnabled(False)
        self.btn_step_back.clicked.connect(lambda: self._frame_step(-1))

        self.btn_step_forward = QPushButton("帧 ▶")
        self.btn_step_forward.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_step_forward, D.H_BUTTON)
        self.btn_step_forward.setToolTip("前进一帧（→）")
        self.btn_step_forward.setEnabled(False)
        self.btn_step_forward.clicked.connect(lambda: self._frame_step(1))

        self.label_time = QLabel("00:00:00.000")
        self.label_time.setObjectName("etaLabel")
        self.label_time.setMinimumWidth(110)

        self.label_duration = QLabel("/ 00:00:00.000")
        self.label_duration.setObjectName("etaLabel")

        self.label_media = ElidedLabel("未选择文件")
        self.label_media.setObjectName("cardHint")
        # 三段分组整体换行：窄窗口不把按钮挤扁、也不裁掉时间码/文件名
        self.preview_controls = ResponsiveRow([
            self._group(self.btn_play, self.btn_step_back,
                        self.btn_step_forward),
            self._group(self.label_time, self.label_duration),
            self.label_media,
        ], stretches=[0, 0, 0], spacing=D.SPACE_MD)
        card.add(self.preview_controls)
        return card

    def _build_params_column(self) -> QScrollArea:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, D.SPACE_XS, 0)
        layout.setSpacing(D.CARD_SPACING)

        # ── 选区 ──
        sel_card = Card("入点 / 出点", "HH:MM:SS.mmm")
        self.input_start = QLineEdit("00:00:00.000")
        self.input_start.setToolTip("入点时间码；也可拖动时间轴左侧手柄")
        self.input_start.setMinimumWidth(D.INPUT_MIN_W * 2)
        self.input_start.editingFinished.connect(self._on_start_edited)
        self.btn_set_start = QPushButton("用当前")
        D.apply_control_height(self.btn_set_start, D.H_BUTTON)
        self.btn_set_start.setEnabled(False)
        self.btn_set_start.setToolTip("把当前播放位置设为入点（Alt+I）")
        self.btn_set_start.clicked.connect(lambda: self._set_cut('start'))
        sel_card.add(FieldRow(field_label("入点"), self.input_start,
                              self.btn_set_start, stretches=[1, 0]))

        self.input_end = QLineEdit("00:00:00.000")
        self.input_end.setToolTip("出点时间码；也可拖动时间轴右侧手柄")
        self.input_end.setMinimumWidth(D.INPUT_MIN_W * 2)
        self.input_end.editingFinished.connect(self._on_end_edited)
        self.btn_set_end = QPushButton("用当前")
        D.apply_control_height(self.btn_set_end, D.H_BUTTON)
        self.btn_set_end.setEnabled(False)
        self.btn_set_end.setToolTip("把当前播放位置设为出点（Alt+O）")
        self.btn_set_end.clicked.connect(lambda: self._set_cut('end'))
        sel_card.add(FieldRow(field_label("出点"), self.input_end,
                              self.btn_set_end, stretches=[1, 0]))
        self.label_selection = QLabel("选区时长：—")
        self.label_selection.setObjectName("dialogHint")
        sel_card.add(self.label_selection)
        layout.addWidget(sel_card)

        # ── 画面 ──
        pic_card = Card("画面", "改动自动应用到预览")
        self.spin_crop_x = self._spin(0, 8192, 0)
        self.spin_crop_y = self._spin(0, 8192, 0)
        self.spin_crop_w = self._spin(0, 8192, 0)
        self.spin_crop_h = self._spin(0, 8192, 0)
        for widget in (self.spin_crop_x, self.spin_crop_y,
                       self.spin_crop_w, self.spin_crop_h):
            widget.valueChanged.connect(self._on_picture_changed)
        pic_card.add_layout(self._pair_grid((
            (field_label("裁剪 X"), self.spin_crop_x),
            (field_label("Y"), self.spin_crop_y),
            (field_label("宽"), self.spin_crop_w),
            (field_label("高"), self.spin_crop_h),
        )))
        self.label_crop_hint = QLabel("宽/高填 0 表示不裁剪；需同时填写宽高")
        self.label_crop_hint.setObjectName("dialogHint")
        self.label_crop_hint.setWordWrap(True)
        pic_card.add(self.label_crop_hint)
        self.btn_crop_box = QPushButton("框选裁剪")
        self.btn_crop_box.setObjectName("primaryBtn")
        self.btn_crop_box.setCheckable(True)
        self.btn_crop_box.setSizePolicy(QSizePolicy.Policy.Fixed,
                                        QSizePolicy.Policy.Fixed)
        D.apply_control_height(self.btn_crop_box, D.H_BUTTON)
        self.btn_crop_box.setToolTip(
            "在预览画面上拖拽框选裁剪区域（Ctrl+Shift+C）；回车应用 / Esc 取消")
        self.btn_crop_box.toggled.connect(self._on_crop_mode_toggled)
        pic_card.add(self.btn_crop_box)

        self.combo_rotate = self._compact_combo(QComboBox())
        for angle in (0, 90, 180, 270):
            self.combo_rotate.addItem(f"{angle}°", angle)
        self.combo_rotate.currentIndexChanged.connect(self._on_picture_changed)
        self.check_flip_h = QCheckBox("水平翻转")
        self.check_flip_h.toggled.connect(self._on_picture_changed)
        self.check_flip_v = QCheckBox("垂直翻转")
        self.check_flip_v.toggled.connect(self._on_picture_changed)
        pic_card.add(ResponsiveRow(
            [FieldRow(field_label("旋转"), self.combo_rotate),
             self.check_flip_h, self.check_flip_v],
            stretches=[0, 0, 0], spacing=D.SPACE_MD))

        self.spin_width = self._spin(0, 8192, 0)
        self.spin_height = self._spin(0, 8192, 0)
        self.spin_width.valueChanged.connect(self._on_picture_changed)
        self.spin_height.valueChanged.connect(self._on_picture_changed)
        pic_card.add_layout(self._pair_grid((
            (field_label("输出宽"), self.spin_width),
            (field_label("高"), self.spin_height),
        )))
        self.combo_fps = self._compact_combo(QComboBox())
        self.combo_fps.addItem("原帧率", None)
        for value in (24.0, 25.0, 30.0, 50.0, 60.0):
            label = str(int(value)) if value == int(value) else f"{value:g}"
            self.combo_fps.addItem(label, value)
        self.combo_fps.currentIndexChanged.connect(self._on_picture_changed)
        pic_card.add(FieldRow(field_label("帧率"), self.combo_fps))
        layout.addWidget(pic_card)

        # ── 导出 ──
        export_card = Card("导出设置", "复用转换引擎")
        self.combo_format = self._compact_combo(QComboBox())
        for label, ext, _media_type in _EXPORT_FORMATS:
            self.combo_format.addItem(label, ext)
        self.combo_format.currentIndexChanged.connect(self._on_format_changed)
        self.spin_quality = self._spin(0, 51, 23)
        self.spin_quality.setToolTip("CRF / QP，数值越小画质越好体积越大")
        export_card.add_layout(self._pair_grid((
            (field_label("格式"), self.combo_format),
            (field_label("质量"), self.spin_quality),
        )))

        self.check_stream_copy = QCheckBox("流复制（无损）")
        self.check_stream_copy.setToolTip(
            "不重新编码，速度极快；但剪切点必须落在关键帧上，否则导出会从关键帧开始")
        self.check_stream_copy.toggled.connect(self._on_stream_copy_toggled)
        export_card.add(self.check_stream_copy)
        self.label_stream_copy = QLabel("")
        self.label_stream_copy.setObjectName("dialogHint")
        self.label_stream_copy.setWordWrap(True)
        export_card.add(self.label_stream_copy)

        self.combo_rate_control = self._compact_combo(QComboBox())
        self.combo_rate_control.addItem("自动（跟随质量 / 码率）", "")
        for _value in RATE_CONTROLS:
            self.combo_rate_control.addItem(
                _RATE_CONTROL_LABELS.get(_value, _value.upper()), _value)
        self.combo_rate_control.setToolTip(
            "仅硬件编码生效；CBR / VBR 优先使用码率，其余使用质量值"
            "（总开关在「设置 → 性能」）")
        export_card.add(FieldRow(field_label("码率控制"),
                                 self.combo_rate_control))

        self.check_lookahead = QCheckBox("lookahead")
        self.check_lookahead.setToolTip(
            "硬件编码的前瞻帧数；软件 libx264 / libx265 同样支持")
        self.spin_lookahead = self._spin(0, MAX_LOOKAHEAD, 16)
        self.spin_lookahead.setSuffix(" 帧")
        self.spin_lookahead.setEnabled(False)
        self.check_lookahead.toggled.connect(self.spin_lookahead.setEnabled)
        export_card.add(FieldRow(field_label("前瞻帧"),
                                 self.check_lookahead, self.spin_lookahead,
                                 stretches=[0, 0]))
        lookahead_hint = QLabel(
            "码率控制仅硬件编码生效；lookahead 软件 x264/x265 也可用。")
        lookahead_hint.setObjectName("dialogHint")
        lookahead_hint.setWordWrap(True)
        export_card.add(lookahead_hint)

        # 「硬件加速」总开关在设置页（性能）；这里保留隐藏镜像供历史 / 测试，
        # 导出时读取全局设置 + 显卡检测结果。
        self.check_gpu = QCheckBox("硬件加速", self)
        self.check_gpu.setEnabled(False)
        self.check_gpu.setToolTip("等待显卡检测…")
        self.check_gpu.setVisible(False)
        gpu_hint = QLabel("硬件加速由「设置 → 性能」统一控制")
        gpu_hint.setObjectName("dialogHint")
        export_card.add(gpu_hint)

        self.combo_output = self._compact_combo(QComboBox())
        self.combo_output.addItem("与源文件同目录")
        self.combo_output.setEditable(True)
        self.combo_output.setMinimumContentsLength(8)
        self.combo_output.currentTextChanged.connect(
            lambda _text: self._update_export_preview())
        self.btn_browse = QPushButton("浏览")
        D.apply_control_height(self.btn_browse, D.H_BUTTON)
        self.btn_browse.clicked.connect(self._browse_dir)
        export_card.add(FieldRow(field_label("输出目录"), self.combo_output,
                                 self.btn_browse, stretches=[1, 0]))
        self.label_output_preview = ElidedLabel("输出文件名将在选择视频后显示")
        self.label_output_preview.setObjectName("cardHint")
        export_card.add(self.label_output_preview)
        layout.addWidget(export_card)

        advanced_card = Card("高级处理", "按需展开 · 多段序列暂不支持")
        self.advanced_card = advanced_card
        self.advanced = AdvancedPanel()
        advanced_card.add(self.advanced)
        layout.addWidget(advanced_card)
        layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setObjectName("paramsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # 参数栏只允许纵向滚动：所有行都必须能压缩到面板宽度内，横向滚动条是
        # 布局没有适配宽度的信号（回归测试 test_gui_edit_page 会盯住这一点）。
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(container)
        scroll.setMinimumWidth(D.EDIT_PARAMS_MIN_W)
        self.params_scroll = scroll
        return scroll

    def _pair_grid(self, pairs, columns: int = 2) -> QGridLayout:
        """把若干 ``(标签, 控件)`` 排成自适应表单栅格

        每个单元格是一个 :class:`FieldRow`：放得下时标签在左，单元格变窄后
        标签自动换到控件上方（Fluent 2 表单规范），整行不会溢出。
        """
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
        """让下拉框按内容收缩（长选项如「nlmeans（质量好、慢）」不撑爆参数栏）"""
        combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(4)
        combo.setMinimumWidth(D.INPUT_MIN_W)
        D.apply_control_height(combo, D.H_INPUT)
        return combo

    def _build_timeline_card(self) -> Card:
        card = Card(
            "时间轴",
            "从视频池拖入 · 拖动换位 · 中键裁断 · 滚轮缩放 · 拖动手柄 · Shift 吸附关键帧")
        self.timeline = TimelineView()
        self.timeline.setMinimumWidth(D.TIMELINE_MIN_W)
        self.timeline.setToolTip(
            "滚轮缩放；拖动入/出点手柄；Shift 吸附关键帧；"
            "从视频池拖入素材；拖动素材块换位；中键点击裁断片段")
        card.add(self.timeline)

        bottom = QHBoxLayout()
        bottom.setSpacing(D.SPACE_SM)
        self.btn_split = QPushButton("裁剪")
        self.btn_split.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_split, D.H_BUTTON)
        self.btn_split.setToolTip(
            "从游标位置把所在片段裁剪为两段（Ctrl+K）；"
            "也可在时间轴上中键点击鼠标位置裁断")
        self.btn_split.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_split.setEnabled(False)
        bottom.addWidget(self.btn_split)
        self.btn_remove_clip = QPushButton("移除片段")
        self.btn_remove_clip.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_remove_clip, D.H_BUTTON)
        self.btn_remove_clip.setToolTip("从时间轴移除当前选中的片段（Delete）")
        self.btn_remove_clip.setEnabled(False)
        bottom.addWidget(self.btn_remove_clip)
        self.label_timeline_hint = QLabel(
            "拖入视频后点选片段；拖动左右手柄设置入点/出点；点击轨道定位；"
            "中键点击轨道裁断为两段；拖动素材块与其他片段换位；"
            "时间轴聚焦时 ←/→ 逐帧、Shift+←/→ 逐关键帧；Alt+I / Alt+O 设入/出点")
        self.label_timeline_hint.setObjectName("dialogHint")
        self.label_timeline_hint.setWordWrap(True)
        bottom.addWidget(self.label_timeline_hint, 1)

        # 右下角缩放控制（滑条 + 适应按钮）
        bottom.addWidget(field_label("缩放"))
        self.slider_zoom = QSlider(Qt.Orientation.Horizontal)
        self.slider_zoom.setRange(0, 100)
        self.slider_zoom.setMinimumWidth(140)
        self.slider_zoom.setMaximumWidth(220)
        self.slider_zoom.setToolTip("时间轴缩放：向右放大、向左缩小")
        bottom.addWidget(self.slider_zoom)
        self.label_zoom = QLabel("—")
        self.label_zoom.setObjectName("etaLabel")
        self.label_zoom.setMinimumWidth(76)
        self.label_zoom.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bottom.addWidget(self.label_zoom)
        self.btn_zoom_fit = QPushButton("适应")
        self.btn_zoom_fit.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_zoom_fit, D.H_BUTTON)
        self.btn_zoom_fit.setToolTip("缩放到整段序列可见")
        self.btn_zoom_fit.setCursor(Qt.CursorShape.PointingHandCursor)
        bottom.addWidget(self.btn_zoom_fit)
        card.add_layout(bottom)
        return card

    def _build_action_bar(self) -> QWidget:
        self.action_bar = QWidget()
        self.action_bar.setObjectName("actionBar")
        self.action_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar = QVBoxLayout(self.action_bar)
        bar.setContentsMargins(D.PAGE_MARGIN, D.SPACE_MD,
                               D.PAGE_MARGIN, D.SPACE_MD)
        bar.setSpacing(D.SPACE_SM)
        self.progress_panel = ProgressPanel()
        self.btn_open_out = QPushButton("打开输出目录")
        self.btn_open_out.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_open_out, D.H_BUTTON)
        self.btn_open_out.setVisible(False)
        self.btn_open_out.clicked.connect(self._open_output_dir)

        self.btn_preview_cmd = QPushButton("预览命令")
        D.apply_control_height(self.btn_preview_cmd, D.H_BUTTON)
        self.btn_preview_cmd.setToolTip("查看将要执行的 FFmpeg 命令（Ctrl+P）")
        self.btn_preview_cmd.clicked.connect(self._on_preview_command)

        self.btn_export = QPushButton("导出视频")
        self.btn_export.setObjectName("primaryBtn")
        D.apply_control_height(self.btn_export, D.H_BUTTON_PRIMARY)
        self.btn_export.setToolTip("按当前入点/出点与画面参数导出（Ctrl+E）")
        self.btn_export.clicked.connect(self._on_export)

        buttons = self._group(self.btn_open_out, self.btn_preview_cmd,
                              self.btn_export)
        # 动作条与转换页同款响应式：窄窗口把按钮组换到进度条下方，不裁切
        self.action_row = ResponsiveRow([self.progress_panel, buttons],
                                        stretches=[1, 0],
                                        spacing=D.SPACE_MD)
        bar.addWidget(self.action_row)
        return self.action_bar

    def _spin(self, minimum: int, maximum: int, value: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        D.apply_control_height(spin, D.H_INPUT)
        spin.setMinimumWidth(D.INPUT_MIN_W)
        return spin

    # ══════════════════════════════════════════════════════
    #  信号 / 快捷键
    # ══════════════════════════════════════════════════════
    def _connect_signals(self):
        self.timeline.seek_requested.connect(self._on_seek_requested)
        self.timeline.range_changed.connect(self._on_range_changed)
        self.timeline.zoom_changed.connect(self._on_timeline_zoom_changed)
        self.timeline.clip_selected.connect(self._on_clip_selected)
        self.timeline.clip_trim_changed.connect(self._on_clip_trim_changed)
        self.timeline.clip_dropped.connect(self._on_clip_dropped)
        self.timeline.clip_delete_requested.connect(self._remove_clip_at)
        self.timeline.clip_moved.connect(self._on_clip_moved)
        self.timeline.clip_split_requested.connect(
            self._on_clip_split_requested)
        self.progress_panel.cancel_requested.connect(self._on_cancel)
        self.slider_zoom.valueChanged.connect(self._on_zoom_slider)
        self.btn_zoom_fit.clicked.connect(self.timeline.fit_to_width)
        self.btn_remove_clip.clicked.connect(self._remove_selected_clip)
        self.btn_split.clicked.connect(self._split_at_playhead)
        self.advanced.changed.connect(self._on_advanced_changed)
        self.advanced.analysis_requested.connect(self._on_analysis_requested)
        self.advanced.keyframe_jump_requested.connect(self._on_seek_requested)
        self.crop_overlay.crop_changed.connect(self._on_crop_box_changed)
        self.crop_overlay.applied.connect(self._on_crop_applied)
        self.crop_overlay.cancelled.connect(self._on_crop_cancelled)

    # ── 时间轴缩放 ──────────────────────────────────────
    def _on_zoom_slider(self, value: int):
        self.timeline.set_px_per_sec(_zoom_from_slider(value))

    def _on_timeline_zoom_changed(self, px_per_sec: float):
        value = _slider_from_zoom(px_per_sec)
        if self.slider_zoom.value() != value:
            self.slider_zoom.blockSignals(True)
            try:
                self.slider_zoom.setValue(value)
            finally:
                self.slider_zoom.blockSignals(False)
        if self.timeline.duration > 0:
            scale = px_per_sec / max(1e-6, D.TIMELINE_MIN_PX_PER_SEC)
            self.label_zoom.setText(f"{scale:.0f}×")
        else:
            self.label_zoom.setText("—")

    def _install_shortcuts(self):
        def bind(sequence: str, slot, context=Qt.ShortcutContext.WindowShortcut,
                 widget=None):
            # 方向键只绑定在时间轴上（WidgetWithChildrenShortcut）：否则焦点在
            # 时间码输入框里按 ←/→ 会被逐帧快捷键抢走，光标无法移动。
            target = widget if widget is not None else self
            for seq in D.shortcut_sequences(sequence):
                shortcut = QShortcut(QKeySequence(seq), target)
                shortcut.setContext(context)
                shortcut.activated.connect(slot)

        bind("Ctrl+O", self._on_open_clicked)
        bind("Ctrl+E", self._on_export)
        bind("Ctrl+P", self._on_preview_command)
        bind("Ctrl+L", self.progress_panel.toggle_log)
        bind("Space", self._toggle_play)
        bind("Left", lambda: self._frame_step(-1),
             Qt.ShortcutContext.WidgetWithChildrenShortcut, self.timeline)
        bind("Right", lambda: self._frame_step(1),
             Qt.ShortcutContext.WidgetWithChildrenShortcut, self.timeline)
        bind("Shift+Left", lambda: self._jump_keyframe(-1),
             Qt.ShortcutContext.WidgetWithChildrenShortcut, self.timeline)
        bind("Shift+Right", lambda: self._jump_keyframe(1),
             Qt.ShortcutContext.WidgetWithChildrenShortcut, self.timeline)
        # Alt 组合避免与时间码输入框里的普通字符输入冲突
        bind("Alt+I", lambda: self._set_cut('start'))
        bind("Alt+O", lambda: self._set_cut('end'))
        bind("Ctrl+K", self._split_at_playhead)
        bind("Ctrl+Shift+C", lambda: self.btn_crop_box.toggle())
        bind("Delete", self._remove_selected_clip,
             Qt.ShortcutContext.WidgetWithChildrenShortcut, self.timeline)

    # ══════════════════════════════════════════════════════
    #  主题 / 响应式 / 主窗口接口
    # ══════════════════════════════════════════════════════
    def refresh_theme(self):
        self.timeline.refresh_theme()
        self.progress_panel.refresh_icons()

    def set_stacked(self, stacked: bool):
        """窄窗口：预览与参数改为上下堆叠"""
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self.top_splitter.setOrientation(
            Qt.Orientation.Vertical if stacked else Qt.Orientation.Horizontal)
        self.top_splitter.setSizes([320, 420] if stacked else [720, 420])

    def set_gpu_available(self, available: bool, gpu_name: str = '',
                          gpu_type: str = ''):
        self._gpu_available = bool(available)
        self.check_gpu.setEnabled(bool(available))
        active = bool(available and self._hardware_acceleration)
        self.check_gpu.setChecked(active)
        if available:
            self.check_gpu.setToolTip(
                f"使用硬件编码：{gpu_name or gpu_type}"
                + ("" if self._hardware_acceleration
                   else "（设置页已关闭硬件加速）"))
        else:
            self.check_gpu.setToolTip("未检测到可用的显卡硬件编码，使用 CPU")

    def set_hardware_acceleration(self, enabled: bool):
        """应用设置页的全局硬件加速开关（导出与预览都不再提供页内开关）。"""
        self._hardware_acceleration = bool(enabled)
        active = bool(self._gpu_available and self._hardware_acceleration)
        self.check_gpu.setChecked(active)
        self.check_gpu.setToolTip(
            ("使用硬件编码" if active else "使用 CPU 编码")
            + "（开关位于「设置 → 性能」）")

    def set_gpu_status(self, status):
        self._gpu_status = status

    def is_converting(self) -> bool:
        worker = self._worker
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def last_output_dir(self) -> str:
        if not self._last_output:
            return ''
        return str(Path(self._last_output).parent)

    def set_default_output_dir(self, directory: str):
        """应用设置页的默认输出目录（只作默认值，不覆盖用户手动选择）。"""
        target = (directory or '').strip()
        previous = getattr(self, '_default_output_dir', '')
        current = self.combo_output.currentText().strip()
        self._default_output_dir = target
        if target and current and current not in ('与源文件同目录', previous):
            return
        self.combo_output.setCurrentText(target or "与源文件同目录")

    def set_preview_quality(self, quality: str):
        """设置页切换预览画质档位（立即应用 mpv 档位 / 代理策略）。"""
        self._preview_quality = preview_quality.normalize_quality(quality)
        if self._preview_quality == preview_quality.QUALITY_SMART:
            # 重新切到智能档时给之前失败过的素材一次重试机会
            self._proxy_failures.clear()
        self._apply_preview_quality()

    def set_proxy_cache_mode(self, mode: str):
        """设置页切换代理缓存策略（``lru`` / ``off``）。"""
        self._proxy_cache_mode = mode if mode in ('lru', 'off') else 'lru'
        self._apply_proxy_cache_mode()

    def load_file(self, path: str):
        """供主窗口 / 历史等外部入口加载文件"""
        self.open_file(path)

    # ══════════════════════════════════════════════════════
    #  导入 / 视频池 / 多段序列
    # ══════════════════════════════════════════════════════
    def _on_open_clicked(self):
        filters = '视频文件 (' + ' '.join(
            f'*{ext}' for ext in sorted(VIDEO_EXTS)) + ');;所有文件 (*)'
        paths, _selected = QFileDialog.getOpenFileNames(
            self, "导入要剪辑的视频（可多选）", '', filters)
        if paths:
            self._import_files(paths)

    def _import_files(self, paths) -> list:
        """把视频加入视频池（只探测信息，不自动上时间轴）

        注意：MediaPool 的「添加视频」会先把路径放入池再发信号，因此这里不能
        用 ``add_paths`` 的返回值判断是否需要探测（去重与探测解耦）。
        """
        added = []
        for path in paths or []:
            if not path or not os.path.isfile(path):
                continue
            normalized = os.path.abspath(path)
            self.media_pool.add_paths([normalized])
            if normalized in self._pool_info:
                continue
            added.append(normalized)
            self._pool_info.pop(normalized, None)
            self._start_info_worker(normalized)
        if added:
            self.status_message.emit(
                f"已导入 {len(added)} 个视频到视频池，拖到时间轴开始剪辑")
        return added

    def _start_info_worker(self, path: str):
        worker = InfoWorker(self._converter, path)
        worker.info_ready.connect(self._on_info_ready)
        worker.finished.connect(worker.deleteLater)
        self._info_workers.append(worker)
        worker.finished.connect(
            lambda w=worker: self._forget_info_worker(w))
        self._info_worker = worker
        worker.start()

    def _forget_info_worker(self, worker):
        try:
            self._info_workers.remove(worker)
        except ValueError:
            return
        if self._info_worker is worker:
            self._info_worker = None

    def open_file(self, path: str):
        """外部入口（历史回放 / 主窗口）：导入并作为一段直接加入时间轴"""
        if not path:
            return
        if self.is_converting():
            QMessageBox.warning(self, "提示",
                                "正在导出，请等待完成或取消后再打开新文件")
            return
        self._stop_analysis()
        self._close_player()
        normalized = os.path.abspath(path)
        self._media_path = normalized
        self._pending_append = normalized
        self._reset_sequence_state()
        self.media_pool.add_paths([normalized])
        self._pool_info.pop(normalized, None)
        self.label_media.setText(Path(normalized).name)
        self._set_preview_message("正在读取视频信息…")
        self.status_message.emit(f"正在导入: {Path(normalized).name}")
        self._start_info_worker(normalized)

    def _reset_sequence_state(self):
        """清空时间轴与当前选段（视频池保留）"""
        self._cancel_proxy_workers()
        if self._crop_mode:
            self._crop_apply = False
            self.btn_crop_box.setChecked(False)
        self._sequence = Sequence()
        self._selected = -1
        self._last_play_pos = None
        self._play_armed = True
        self._duration = 0.0
        self._file_info = {}
        self._keyframes = []
        self._streams = []
        self._analysis_results = {}
        self._last_segments = []
        self._model = EditModel()
        self.advanced.set_keyframes([])
        self.advanced.set_streams([])
        self.timeline.clear_sequence()
        self.timeline.set_keyframes([])
        self.timeline.set_playhead(0.0)
        self.label_time.setText(format_timecode(0.0))
        self.label_duration.setText("/ 00:00:00.000")
        self.label_selection.setText("选区时长：—")
        self.btn_split.setEnabled(False)
        self.btn_remove_clip.setEnabled(False)
        self._sync_controls_from_model()
        self._update_preview_aspect()
        self._update_export_preview()

    @staticmethod
    def _clip_from_info(path: str, info: dict) -> Optional[SequenceClip]:
        try:
            duration = float(info.get('duration') or 0.0)
        except (TypeError, ValueError):
            return None
        if duration <= 0:
            return None
        try:
            width = int(info.get('width') or 0)
            height = int(info.get('height') or 0)
        except (TypeError, ValueError):
            width = height = 0
        try:
            fps = float(info.get('fps') or 0.0)
        except (TypeError, ValueError):
            fps = 0.0
        streams = info.get('streams') or []
        audio_stream = next(
            (stream for stream in streams
             if isinstance(stream, dict)
             and str(stream.get('type')) == 'audio'), None)
        has_audio = audio_stream is not None
        has_audio = has_audio or bool(info.get('audio_codec'))
        return SequenceClip(source=path, duration=duration,
                            start=0.0, end=duration,
                            width=width, height=height, fps=fps,
                            has_audio=has_audio,
                            audio_codec=str(
                                info.get('audio_codec')
                                or (audio_stream or {}).get('codec') or ''))

    def _on_info_ready(self, filepath: str, info: dict):
        self._info_worker = None
        if not info or not info.get('valid'):
            self.media_pool.set_clip_info(filepath, 0.0, valid=False)
            if filepath == self._media_path:
                if not getattr(self._converter, 'ffmpeg_path', None):
                    self._set_preview_message(
                        "未找到可用的 FFmpeg，无法读取视频信息。\n"
                        f"请把 {pc.FFMPEG_EXE} 放到程序目录（或 ffmpeg/ 子目录）后重试。")
                else:
                    self._set_preview_message(
                        "无法读取视频信息（文件可能损坏或不是视频）。\n"
                        "可以重新导入其它文件。")
                self.status_message.emit("无法读取视频信息")
            self._pending_append = ''
            return
        self._pool_info[filepath] = info
        try:
            duration = float(info.get('duration') or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        try:
            width = int(info.get('width') or 0)
            height = int(info.get('height') or 0)
            fps = float(info.get('fps') or 0.0)
        except (TypeError, ValueError):
            width = height = 0
            fps = 0.0
        clip_info = self._clip_from_info(filepath, info)
        self.media_pool.set_clip_info(
            filepath, duration, valid=True, width=width, height=height,
            fps=fps, has_audio=bool(clip_info.has_audio) if clip_info else False)
        pending_index = self._pending_clip_adds.pop(filepath, None)
        should_append = (filepath == self._pending_append
                         or pending_index is not None)
        if filepath == self._media_path:
            self._file_info = info
            self._duration = duration
        if should_append:
            self._pending_append = ''
            self._append_clip(filepath, pending_index)
            return
        if filepath == self._media_path and not self._sequence.clips:
            self._pending_append = ''
            self._append_clip(filepath)
            return
        self.status_message.emit(f"已读取: {Path(filepath).name}")

    # ── 序列操作 ────────────────────────────────────────
    def _append_clip(self, path: str, index: Optional[int] = None) -> bool:
        """把视频池里的一个视频追加/插入到时间轴"""
        info = self._pool_info.get(path)
        if info is None:
            self._pending_clip_adds[path] = index
            self._start_info_worker(path)
            return False
        clip = self._clip_from_info(path, info)
        if clip is None:
            self.status_message.emit(f"无法加入时间轴：{Path(path).name}")
            return False
        if index is None or index < 0 or index > len(self._sequence.clips):
            index = len(self._sequence.clips)
        self._sequence.add(clip, index)
        self._select_sequence_clip(index)
        self._refresh_timeline()
        self._start_timeline_workers()
        self._ensure_preview()
        self._update_export_preview()
        self.status_message.emit(f"已加入时间轴: {Path(path).name}")
        return True

    def _on_pool_activated(self, path: str):
        self._append_clip(path)

    def _on_clip_dropped(self, source: str, index: int):
        self._append_clip(os.path.abspath(source), index)

    def _on_clip_selected(self, index: int):
        """时间轴选中某段（右键菜单 / 程序化选择）→ 走「切段 + 定位」

        与鼠标点击共用 `_on_seek_requested`：切源用 `loadfile(start=...)`
        定位，且播放中切换不会把播放悄悄暂停。
        """
        if not (0 <= index < len(self._sequence.clips)):
            return
        self._on_seek_requested(self._clip_offset(index))

    def _clip_offset(self, index: int) -> float:
        return sum(clip.span for clip in self._sequence.clips[:index])

    def _select_sequence_clip(self, index: int,
                              position: Optional[float] = None):
        """选中第 ``index`` 段并同步预览 / 参数。

        Args:
            index: 段序号
            position: 切到该段后预览要定位到的源内秒数（``None`` = 段入点）；
                跨段点击时间轴时把「切源 + 定位」合并成一次 loadfile(start)
        """
        clips = self._sequence.clips
        if not clips:
            self._selected = -1
            self._media_path = ''
            return
        if self._crop_mode:
            # 切段后定格帧失效：按取消语义退出框选
            self._crop_apply = False
            self.btn_crop_box.setChecked(False)
        index = max(0, min(int(index), len(clips) - 1))
        previous_source = self._media_path
        clip = clips[index]
        self._selected = index
        # 切换选段后重新建立播放基准（避免上一段的 time_pos 被当成段尾）
        self._last_play_pos = None
        self._play_armed = True
        self._media_path = clip.source
        self._duration = clip.duration or self._duration
        self._file_info = self._pool_info.get(clip.source, {})
        self._model = dataclass_replace(self._model,
                                        start=clip.start, end=clip.end)
        self._sync_controls_from_model()
        self.timeline.set_selected_clip(index)
        self.timeline.set_playhead(self._clip_offset(index) + clip.start)
        self.label_media.setText(Path(clip.source).name)
        self.label_time.setText(format_timecode(
            self._clip_offset(index) + clip.start))
        self.label_duration.setText(
            f"/ {format_timecode(self._sequence.total_duration())}")
        self.btn_remove_clip.setEnabled(True)
        self._refresh_keyframes_for_selected()
        if self._pipeline is not None and not self._pipeline.closed:
            self._open_pipeline_source(self._preview_source_for(clip),
                                       position=position)
        # 「不缓存」模式：离开上一段后删除它的临时代理，避免长期占磁盘
        if (previous_source and previous_source != clip.source
                and self._proxy_cache_mode == 'off'):
            proxy_cache.remove(previous_source)
            self._proxy_paths.pop(previous_source, None)
            self._proxy_sizes.pop(previous_source, None)
        self._ensure_proxy_for_clip(clip)
        self._update_proxy_indicator()

    def _refresh_keyframes_for_selected(self):
        offset = self._clip_offset(max(0, self._selected))
        frames = self._keyframes_by_source.get(self._media_path, [])
        self._keyframes = list(frames)
        self.timeline.set_keyframes([offset + frame for frame in frames])

    def _refresh_timeline(self):
        """把 core 序列映射成时间轴视图并同步多段相关的 UI 状态"""
        view_clips = [
            TimelineClip(source=clip.source,
                         name=Path(clip.source).name,
                         start=clip.start, end=clip.end,
                         duration=clip.duration,
                         sprites=self._sprites_by_source.get(clip.source))
            for clip in self._sequence.clips
        ]
        self.timeline.set_sequence(view_clips, selected=self._selected)
        self._refresh_keyframes_for_selected()
        multi = len(view_clips) > 1
        self.advanced_card.setEnabled(not multi)
        self.advanced_card.set_hint(
            "多段序列暂不支持高级处理" if multi else "按需展开")
        if multi and self.check_stream_copy.isChecked():
            self.check_stream_copy.setChecked(False)
        self.check_stream_copy.setEnabled(not multi)
        self._multi_clip = multi
        self.btn_split.setEnabled(bool(view_clips) and self._selected >= 0)
        self.btn_remove_clip.setEnabled(bool(view_clips) and self._selected >= 0)
        self.label_duration.setText(
            f"/ {format_timecode(self._sequence.total_duration())}")
        self._update_export_preview()

    def _remove_selected_clip(self):
        if self._selected < 0:
            return
        self._remove_clip_at(self._selected)

    def _remove_clip_at(self, index: int):
        """移除第 ``index`` 段（时间轴右键菜单 / Delete 快捷键共用）"""
        try:
            position = int(index)
        except (TypeError, ValueError):
            return
        clips = self._sequence.clips
        if not clips or not (0 <= position < len(clips)):
            return
        self._stop_playback_for_edit()
        removed = self._sequence.remove(position)
        if removed is None:
            return
        if self._sequence.clips:
            previous = self._selected
            self._selected = (previous - 1 if position < previous
                              else min(previous, len(self._sequence.clips) - 1))
            self._selected = max(0, min(self._selected,
                                        len(self._sequence.clips) - 1))
            self._select_sequence_clip(self._selected)
        else:
            self._selected = -1
            self._reset_sequence_state()
        self._refresh_timeline()
        self._update_export_preview()
        self.status_message.emit(f"已移除片段: {Path(removed.source).name}")

    def _stop_playback_for_edit(self):
        """编辑序列（加段 / 删段 / 换位）前停掉播放，并清空段尾判定基准"""
        if self._pipeline is not None and not self._pipeline.closed:
            self._pipeline.set_paused(True)
        self._play_timer.stop()
        self._last_play_pos = None
        self._play_armed = True
        self.btn_play.setText("播放")

    # ── 裁剪：在某个位置把片段裁成前后两段 ────────────────
    def _split_at_playhead(self):
        """「裁剪」按钮 / Ctrl+K：从游标位置把所在片段裁剪为两段"""
        if not self._sequence.clips:
            self.status_message.emit("请先把视频拖到时间轴")
            return False
        return self._split_sequence_at(self.timeline.playhead)

    def _on_clip_split_requested(self, seconds: float):
        """时间轴中键点击：在鼠标位置裁断所在片段"""
        self._split_sequence_at(seconds)

    def _split_sequence_at(self, seconds: float) -> bool:
        """在序列时间 ``seconds`` 处把所在片段裁成前后两段。

        鼠标中键（鼠标位置）与「裁剪」按钮（游标位置）共用。裁断后选中后一段
        并把预览定位到裁断点，两段紧邻、播放可无缝续接；总时长与导出内容不变。
        空轨道 / 片段边界 / 距片段两端不足 ``MIN_CLIP_SPAN`` 时提示并返回
        ``False``（序列保持原样）。
        """
        if not self._sequence.clips:
            self.status_message.emit("请先把视频拖到时间轴")
            return False
        index, local = self._sequence.locate(seconds)
        if index < 0:
            return False
        clip = self._sequence.clips[index]
        source_time = clip.start + local
        new_index = self._sequence.split(index, source_time)
        if new_index is None:
            self.status_message.emit(
                "无法裁剪：请把鼠标/游标移到片段内部，"
                f"距两端至少 {MIN_CLIP_SPAN:g} 秒")
            return False
        self._stop_playback_for_edit()
        self._selected = new_index
        self._refresh_timeline()
        self._select_sequence_clip(new_index, position=source_time)
        self._position_playhead_at_clip_start(new_index)
        boundary = self._clip_offset(new_index)
        self.status_message.emit(
            f"已裁剪为两段：{format_timecode(boundary)}")
        return True

    def _position_playhead_at_clip_start(self, index: int):
        """裁断后把游标 / 预览停在新段起点（同一素材不重开，直接精确 seek）。

        不经过 ``Sequence.locate`` 重定位：浮点求和在段边界上可能差 1 ulp，
        直接按新段起点定位才不会偶发落到前一段。
        """
        clip = self._sequence.clips[index]
        offset = self._clip_offset(index)
        self._play_timer.stop()
        self._last_play_pos = None
        self._play_armed = True
        self.btn_play.setText("播放")
        self.timeline.set_playhead(offset)
        self.label_time.setText(format_timecode(offset))
        if self._pipeline is None or self._pipeline.closed:
            return
        desired = self._preview_source_for(clip)
        if self._pipeline_source == desired:
            self._pipeline.seek(clip.start, exact=True)
        self._pipeline.set_ab_loop(
            clip.start,
            clip.end if clip.end is not None else clip.out_point)
        self._pipeline.set_paused(True)

    def _on_clip_moved(self, from_index: int, to_index: int):
        """时间轴拖拽换位：插入序号 → ``Sequence.move`` 的最终下标

        时间轴 ``clip_moved(from, insert)`` 的 insert 是「插到第几段之前」
        （当前列表语义）；``Sequence.move`` 的 to 是移动后的最终下标，
        向右移时 insert 需减 1。换位后选中被移动的段并保持缩放。
        """
        clips = self._sequence.clips
        try:
            source = int(from_index)
            target = int(to_index)
        except (TypeError, ValueError):
            return
        if not (0 <= source < len(clips)):
            return
        target = max(0, min(target, len(clips)))
        final = target - 1 if target > source else target
        if final == source:
            return
        self._stop_playback_for_edit()
        if not self._sequence.move(source, final):
            return
        self._selected = final
        self._refresh_timeline()
        self._select_sequence_clip(final)
        self._start_timeline_workers()
        self._update_export_preview()
        self.status_message.emit(
            f"已调整片段顺序：{Path(clips[final].source).name} → "
            f"第 {final + 1} 段")

    def _global_playhead(self) -> float:
        """当前播放游标的序列时间（选段内偏移 + 段起点）"""
        if not self._sequence.clips or self._selected < 0:
            return 0.0
        clip = self._sequence.clips[self._selected]
        local = (self._pipeline.time_pos if self._pipeline is not None
                 else max(0.0, self._model.start))
        return self._clip_offset(self._selected) + min(max(0.0, local),
                                                      clip.span)

    # ── 预览 ────────────────────────────────────────────
    def _ensure_preview(self) -> bool:
        """按需创建 mpv 播放器；不可用时显示中文原因并保持降级"""
        if self._pipeline is not None and not self._pipeline.closed:
            return True
        app = QApplication.instance()
        if app is not None and 'offscreen' in app.platformName().lower():
            # 离屏平台没有真实 HWND（winId() 返回 1），绝不能传给 mpv 的 wid
            self._set_preview_message(
                "当前为无界面（offscreen）环境，不启动视频预览。\n"
                "剪辑参数与导出仍然可用。")
            return False
        if not PreviewPipeline.available():
            self._set_preview_message(MISSING_LIBRARY_HINT)
            return False
        # 先切到预览舞台并算好显示比例，保证 mpv 拿到的原生窗口尺寸
        # 与视频比例一致（否则会在 surface 内出现黑边）。
        self._update_preview_aspect()
        self.preview_stack.setCurrentWidget(self.preview_stage)
        try:
            window_id = int(self.preview_surface.winId())
        except (TypeError, ValueError):
            window_id = 0
        if window_id <= 1:
            self._set_preview_message(
                "预览窗口尚未就绪（拿不到原生窗口句柄），请重新打开视频。")
            return False
        try:
            pipeline = PreviewPipeline.create(window_id)
        except PreviewUnavailable as exc:
            logger.warning("预览不可用: %s", exc)
            self._set_preview_message(str(exc))
            return False
        clip = self._current_clip()
        desired_source = (self._preview_source_for(clip) if clip is not None
                          else self._media_path)
        if not pipeline.open(desired_source):
            pipeline.close()
            self._set_preview_message("无法在预览窗口加载该视频。")
            return False
        pipeline.set_paused(True)
        self._pipeline = pipeline
        self._pipeline_source = desired_source
        self.preview_stack.setCurrentWidget(self.preview_stage)
        for button in (self.btn_play, self.btn_step_back, self.btn_step_forward,
                       self.btn_set_start, self.btn_set_end):
            button.setEnabled(True)
        self._apply_preview(force=True)
        return True

    def _open_pipeline_source(self, path: str,
                              position: Optional[float] = None) -> bool:
        """预览切源：序列模式跨段播放 / 点击其它段时重新打开素材

        Args:
            path: 预览源（原片或 720p 代理）
            position: 载入后立即定位到的源内秒数（``None`` = 回到当前段入点）。
                跨段点击时间轴时用 mpv ``loadfile`` 的 ``start`` 选项定位：
                异步加载期间单独发的 ``seek`` 可能被丢弃，导致点击后画面停在
                片段开头。
        """
        if self._pipeline is None or self._pipeline.closed:
            return False
        if self._pipeline_source == path:
            return True
        opened = (self._pipeline.open(path) if position is None
                  else self._pipeline.open(path, start=position))
        if not opened:
            return False
        self._pipeline_source = path
        self._pipeline.set_paused(True)
        self._apply_preview(force=True, position=position)
        return True

    # ── 720p 预览代理（智能画质档）────────────────────────
    def _proxy_bitrate(self, source: str) -> int:
        """源视频码率（bps）；探测信息里没有时返回 0（智能判定按分辨率）。"""
        info = self._pool_info.get(source) or {}
        for key in ('bitrate', 'bit_rate'):
            try:
                value = int(float(info.get(key) or 0))
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return value
        return 0

    def _clip_needs_proxy(self, clip) -> bool:
        """当前画质档 + 素材尺寸/码率是否应该生成 720p 代理。"""
        if (clip is None
                or self._preview_quality != preview_quality.QUALITY_SMART
                or self._proxy_failures.get(clip.source)):
            return False
        try:
            width = int(getattr(clip, 'width', 0) or 0)
            height = int(getattr(clip, 'height', 0) or 0)
        except (TypeError, ValueError):
            width = height = 0
        if width <= 0 or height <= 0:
            info = self._pool_info.get(clip.source) or {}
            try:
                width = int(info.get('width') or 0)
                height = int(info.get('height') or 0)
            except (TypeError, ValueError):
                width = height = 0
        if width <= 0 or height <= 0:
            return False
        return proxy_core.smart_needs_proxy(
            width, height, self._proxy_bitrate(clip.source))

    def _proxy_display_size(self, clip) -> tuple:
        try:
            return proxy_core.target_size(int(clip.width or 0),
                                          int(clip.height or 0))
        except (TypeError, ValueError):
            return (0, 0)

    def _preview_source_for(self, clip) -> str:
        """当前选段在预览层实际应加载的源（代理就绪时用代理，否则原片）。"""
        if clip is None:
            return ''
        if self._preview_quality == preview_quality.QUALITY_SMART:
            proxy = self._proxy_paths.get(clip.source)
            if proxy and Path(proxy).is_file():
                return proxy
        return clip.source

    def _effective_preview_quality(self) -> str:
        """传给 mpv 的渲染档位；智能档统一按流畅渲染（代理/实时降采样）。"""
        if self._preview_quality == preview_quality.QUALITY_SMART:
            return preview_quality.QUALITY_SMOOTH
        return self._preview_quality

    def _preview_model_for_source(self, clip, source: str):
        """把源像素裁剪框映射到 720p 代理坐标系。

        代理只用于预览，但裁剪参数仍按源分辨率保存（导出以源为准）；直接拿
        源 crop 值套到 720p 代理上会裁错位置，因此这里按比例换算。
        """
        model = self._model
        if clip is None or not source:
            return model
        proxy = self._proxy_paths.get(clip.source)
        if not proxy or os.path.normcase(os.path.abspath(source)) != \
                os.path.normcase(os.path.abspath(proxy)):
            return model
        crop = model.crop()
        if crop is None:
            return model
        src_w = int(getattr(clip, 'width', 0) or 0)
        src_h = int(getattr(clip, 'height', 0) or 0)
        proxy_w, proxy_h = self._proxy_sizes.get(clip.source) or \
            self._proxy_display_size(clip)
        if src_w <= 0 or src_h <= 0 or proxy_w <= 0 or proxy_h <= 0:
            return model
        scale_x = proxy_w / float(src_w)
        scale_y = proxy_h / float(src_h)
        crop_w, crop_h, crop_x, crop_y = crop
        return dataclass_replace(
            model,
            crop_w=max(2, int(round(crop_w * scale_x))),
            crop_h=max(2, int(round(crop_h * scale_y))),
            crop_x=max(0, int(round(crop_x * scale_x))),
            crop_y=max(0, int(round(crop_y * scale_y))),
        )

    def _ensure_proxy_for_clip(self, clip):
        """按需为当前段启动后台 720p 代理生成（去重 / 缓存命中直接登记）。"""
        if not self._clip_needs_proxy(clip):
            return
        source = clip.source
        if source in self._proxy_paths or source in self._proxy_workers:
            return
        if self._proxy_cache_mode == 'lru' and proxy_cache.is_cached(source):
            path = proxy_cache.proxy_path(source)
            self._proxy_paths[source] = str(path)
            self._proxy_sizes[source] = self._proxy_display_size(clip)
            proxy_cache.touch(path)
            self._update_proxy_indicator()
            if self._current_clip() is not None and \
                    self._current_clip().source == source:
                self._schedule_proxy_switch(source)
            return
        output = str(proxy_cache.proxy_path(source))
        try:
            worker = ProxyWorker(
                self._converter, source, output,
                duration=float(getattr(clip, 'duration', 0.0) or 0.0),
                source_width=int(getattr(clip, 'width', 0) or 0),
                source_height=int(getattr(clip, 'height', 0) or 0),
                has_audio=bool(getattr(clip, 'has_audio', True)))
        except (OSError, ValueError) as exc:
            logger.warning("创建预览代理 worker 失败: %s", exc)
            return
        self._proxy_workers[source] = worker
        self._proxy_progress[source] = -1
        worker.progress.connect(
            lambda pct, origin=source: self._on_proxy_progress(origin, pct))
        worker.ready.connect(self._on_proxy_ready)
        worker.failed.connect(self._on_proxy_failed)
        worker.finished.connect(
            lambda origin=source: self._on_proxy_worker_finished(origin))
        worker.start()
        self.status_message.emit(
            f"正在后台生成 720p 预览代理（当前已实时降到 720p 播放）："
            f"{Path(source).name}")
        self._update_proxy_indicator()

    def _on_proxy_progress(self, source: str, pct: int):
        try:
            self._proxy_progress[source] = int(pct)
        except (TypeError, ValueError):
            self._proxy_progress[source] = -1
        clip = self._current_clip()
        if clip is not None and clip.source == source:
            self._update_proxy_indicator()

    def _on_proxy_worker_finished(self, source: str):
        worker = self._proxy_workers.pop(source, None)
        if worker is not None:
            worker.deleteLater()

    def _on_proxy_ready(self, source: str, proxy: str):
        self._proxy_workers.pop(source, None)
        self._proxy_progress.pop(source, None)
        if not proxy or not Path(proxy).is_file() or Path(proxy).stat().st_size <= 0:
            self._on_proxy_failed(source, "代理文件为空")
            return
        clip = None
        for item in self._sequence.clips:
            if item.source == source:
                clip = item
                break
        if clip is None:
            return
        self._proxy_paths[source] = proxy
        self._proxy_sizes[source] = self._proxy_display_size(clip)
        proxy_cache.touch(proxy)
        if self._proxy_cache_mode == 'lru':
            proxy_cache.prune_lru()
        self.status_message.emit(
            f"720p 预览代理已就绪：{Path(source).name}")
        current = self._current_clip()
        if current is not None and current.source == source:
            self._schedule_proxy_switch(source)
        self._update_proxy_indicator()

    def _on_proxy_failed(self, source: str, reason: str):
        self._proxy_workers.pop(source, None)
        self._proxy_progress.pop(source, None)
        self._proxy_failures[source] = reason or '未知原因'
        self.status_message.emit(
            f"预览代理生成失败（已回退流畅档）：{Path(source).name} — "
            f"{self._proxy_failures[source]}")
        self._update_proxy_indicator()

    def _schedule_proxy_switch(self, source: str) -> bool:
        """代理生成完成 → 立即异步切到代理源（播放中也不等暂停）。

        预览的完整顺序与需求一致：打开素材先用 mpv 硬解 + vf 实时降到 720p
        直接播 → 后台静默生成 720p 代理 → 代理就绪后切到代理；导出仍用原片。
        """
        clip = self._current_clip()
        if clip is None or clip.source != source:
            return False
        proxy = self._proxy_paths.get(source)
        if not proxy or not Path(proxy).is_file():
            return False
        if self._pipeline is None or self._pipeline.closed:
            return False
        if self._pipeline_source == proxy:
            return True
        return self._switch_preview_to_proxy(source, proxy)

    def _switch_preview_to_proxy(self, source: str, proxy: str) -> bool:
        clip = self._current_clip()
        if (clip is None or clip.source != source
                or self._pipeline is None or self._pipeline.closed):
            return False
        was_playing = not self._pipeline.paused
        try:
            position = min(max(0.0, float(self._pipeline.time_pos or 0.0)),
                           clip.span)
        except (TypeError, ValueError):
            position = 0.0
        if not self._pipeline.open(proxy):
            self._proxy_failures[source] = "代理文件无法加载"
            self.status_message.emit("预览代理加载失败，继续使用原片")
            self._open_pipeline_source(clip.source)
            if was_playing:
                self._pipeline.set_paused(False)
                self._play_timer.start()
            return False
        self._pipeline_source = proxy
        self._pipeline.set_paused(True)
        quality = self._effective_preview_quality()
        self._pipeline.apply_quality(quality)
        preview_model = self._preview_model_for_source(clip, proxy)
        self._pipeline.apply_model(
            preview_model,
            max(320, self.preview_surface.width()),
            max(180, self.preview_surface.height()),
            quality=quality)
        self._pipeline.set_ab_loop(self._model.start,
                                   self._model.end if self._model.end is not None
                                   else clip.duration)
        self._pipeline.seek(position, exact=True)
        if was_playing:
            # 切换源不打断播放：保留原播放状态与进度，继续用代理播
            self._pipeline.set_paused(False)
            self._play_timer.start()
            self.btn_play.setText("暂停")
        else:
            self._pipeline.set_paused(True)
            self._play_timer.stop()
            self.btn_play.setText("播放")
        offset = self._clip_offset(max(0, self._selected))
        self.timeline.set_playhead(offset + position)
        self.label_time.setText(format_timecode(offset + position))
        # 切到代理 = 换了一个 mpv 源：重新建立段尾判定基准
        self._last_play_pos = None
        self._play_armed = not was_playing
        self.status_message.emit("已切换到 720p 预览代理（导出仍用原片）")
        self._update_proxy_indicator()
        return True

    def _cancel_proxy_workers(self):
        """取消所有后台代理生成（切档 / 清空序列 / 页面关闭时）。"""
        workers = list(self._proxy_workers.values())
        self._proxy_workers.clear()
        for worker in workers:
            try:
                worker.cancel()
                if worker.isRunning() and not worker.wait(2000):
                    # 超时未退出：挂 pending 由原生 finished 驱动清理；
                    # 对仍在运行的 QThread 直接 deleteLater 会 abort
                    self._pending_workers.append(worker)
                    worker.finished.connect(
                        lambda w=worker: self._release_pending_worker(w))
                    worker.finished.connect(worker.deleteLater)
                    continue
            except RuntimeError:
                pass
            try:
                worker.deleteLater()
            except RuntimeError:
                pass
        self._proxy_progress.clear()
        self._update_proxy_indicator()

    def _apply_preview_quality(self):
        """设置页切换画质档后：应用 mpv 渲染档位并调整代理生成。"""
        if self._preview_quality == preview_quality.QUALITY_SMART:
            for clip in self._sequence.clips:
                self._ensure_proxy_for_clip(clip)
        else:
            self._cancel_proxy_workers()
        if self._pipeline is not None:
            self._pipeline.apply_quality(self._effective_preview_quality())
        self._schedule_preview()
        self._update_proxy_indicator()

    def _apply_proxy_cache_mode(self):
        """应用代理缓存策略：off 清空并回退原片；lru 只做容量裁剪。"""
        clip = self._current_clip()
        if self._proxy_cache_mode == 'off':
            self._cancel_proxy_workers()
            self._proxy_paths.clear()
            self._proxy_sizes.clear()
            self._proxy_progress.clear()
            if (clip is not None and self._pipeline_source
                    and os.path.normcase(os.path.abspath(self._pipeline_source))
                    != os.path.normcase(os.path.abspath(clip.source))):
                self._open_pipeline_source(clip.source)
            proxy_cache.clear()
        else:
            proxy_cache.prune_lru()
        self._update_proxy_indicator()

    def _update_proxy_indicator(self):
        """预览卡底部代理进度条 / 状态文案（只显示当前选段）。"""
        row = getattr(self, 'proxy_row', None)
        if row is None:
            return
        clip = self._current_clip()
        source = clip.source if clip is not None else ''
        pct = self._proxy_progress.get(source) if source else None
        if pct is not None and source in self._proxy_workers:
            self.proxy_row.setVisible(True)
            if pct < 0:
                self.proxy_bar.setRange(0, 0)
                self.proxy_label.setText(
                    f"正在后台生成 720p 预览代理：{Path(source).name}")
            else:
                self.proxy_bar.setRange(0, 100)
                self.proxy_bar.setValue(min(100, max(0, int(pct))))
                self.proxy_label.setText(f"正在生成 720p 预览代理：{pct}%")
        else:
            self.proxy_row.setVisible(False)

    def _start_timeline_workers(self):
        if self._media_path:
            self._start_clip_workers(self._media_path)

    def _start_clip_workers(self, path: str):
        """为一段素材启动缩略图 / 关键帧 / 轨道探测（已缓存则跳过）"""
        if (path not in self._sprites_by_source
                and path not in self._sprite_workers):
            duration = 0.0
            info = self._pool_info.get(path) or {}
            try:
                duration = float(info.get('duration') or 0.0)
            except (TypeError, ValueError):
                duration = 0.0
            worker = SpriteWorker(self._converter, path, duration)
            self._sprite_workers[path] = worker
            worker.sprites_ready.connect(
                lambda index, source=path:
                self._on_clip_sprites_ready(source, index))
            worker.finished.connect(worker.deleteLater)
            worker.finished.connect(
                lambda source=path: self._sprite_workers.pop(source, None))
            worker.start()
        if path == self._media_path:
            self._start_selected_workers(path)

    def _start_selected_workers(self, path: str):
        if path not in self._keyframes_by_source:
            self._keyframe_worker = KeyframeWorker(self._converter, path)
            self._keyframe_worker.keyframes_ready.connect(
                self._on_keyframes_ready)
            self._keyframe_worker.finished.connect(
                self._keyframe_worker.deleteLater)
            self._keyframe_worker.start()
        if path not in self._streams_by_source:
            self._streams_worker = StreamsWorker(self._converter, path)
            self._streams_worker.streams_ready.connect(self._on_streams_ready)
            self._streams_worker.finished.connect(
                self._streams_worker.deleteLater)
            self._streams_worker.start()

    def _on_clip_sprites_ready(self, path: str, index):
        if index is None:
            return
        self._sprites_by_source[path] = index
        if index.root:
            self._sprite_roots.append(index.root)
        if path == self._media_path:
            self._sprites_root = index.root
            self.timeline.set_sprites(index)
        for position, clip in enumerate(self._sequence.clips):
            if clip.source == path:
                self.timeline.set_clip_sprites(position, index)
        self.status_message.emit("时间轴缩略图已就绪")

    def _on_sprites_ready(self, index):
        """兼容旧调用：默认回填当前选段"""
        self._on_clip_sprites_ready(self._media_path, index)

    def _on_keyframes_ready(self, filepath: str, frames):
        self._keyframe_worker = None
        values = [float(frame) for frame in (frames or [])]
        self._keyframes_by_source[filepath] = values
        if filepath != self._media_path:
            return
        self._keyframes = list(values)
        offset = self._clip_offset(max(0, self._selected))
        self.timeline.set_keyframes([offset + frame for frame in values])
        self.advanced.set_keyframes(self._keyframes)
        self._update_stream_copy_hint()

    def _on_streams_ready(self, filepath: str, streams):
        self._streams_worker = None
        values = [dict(stream) for stream in (streams or [])
                  if isinstance(stream, dict)]
        self._streams_by_source[filepath] = values
        # InfoWorker 现在会一并带回轨道信息；StreamsWorker 异步返回时仍需
        # 回填已经上轨（包括已拆分）的片段，避免它们停留在 has_audio=False
        # 而让多段导出给真实音轨补上 anullsrc。
        audio = next((stream for stream in values
                      if str(stream.get('type') or '') == 'audio'), None)
        has_audio = audio is not None
        audio_codec = str((audio or {}).get('codec') or '')
        if values:
            info = self._pool_info.get(filepath)
            if isinstance(info, dict):
                info['streams'] = values
                info['audio_codec'] = audio_codec
            for clip in self._sequence.clips:
                if clip.source == filepath:
                    clip.has_audio = has_audio
                    clip.audio_codec = audio_codec
        if filepath != self._media_path:
            return
        self._streams = values
        self.advanced.set_streams(self._streams)

    # ══════════════════════════════════════════════════════
    #  高级处理（速度 / 降噪 / 分析 / 字幕 / 水印 / 元数据）
    # ══════════════════════════════════════════════════════
    def _apply_advanced_to_model(self):
        """把面板值写入 EditModel（保留入点/出点与画面参数）"""
        values = self.advanced.get_values()
        self._model = dataclass_replace(self._model, **values)

    def _on_advanced_changed(self):
        self._apply_advanced_to_model()
        self._update_export_preview()
        self._schedule_preview()

    def _on_analysis_requested(self, kind: str):
        if not self._media_path or self._duration <= 0:
            QMessageBox.warning(self, "提示", "请先打开一个视频文件")
            return
        if self._analysis_worker is not None and \
                self._analysis_worker.isRunning():
            QMessageBox.warning(self, "提示", "分析正在进行，请稍候")
            return
        self.advanced.set_busy(True)
        self.progress_panel.append_log('info', f'开始分析：{kind}')
        self.status_message.emit("正在分析媒体…")
        worker = AnalysisWorker(self._converter, self._media_path,
                                [kind], self._duration)
        self._analysis_worker = worker
        worker.analysis_done.connect(self._on_analysis_done)
        worker.analysis_failed.connect(self._on_analysis_failed)
        worker.finished.connect(self._on_analysis_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_analysis_done(self, kind: str, result, report):
        self._analysis_results[kind] = result
        if report:
            for line in str(report).splitlines():
                self.progress_panel.append_log('info', line)
        if kind == 'auto_trim':
            try:
                head, tail = result
            except (TypeError, ValueError):
                self.status_message.emit("自动修剪结果无效")
                return
            if tail - head < 0.5:
                self.status_message.emit("未检测到可修剪的黑场/静音")
                return
            self._set_cut_value('start', float(head))
            self._set_cut_value('end', float(tail))
            self.status_message.emit(
                f"已自动修剪片头/片尾：{format_timecode(head)} → {format_timecode(tail)}")
            return
        self.status_message.emit(f"分析完成：{kind}")

    def _on_analysis_failed(self, kind: str, message: str):
        self.progress_panel.append_log('error', f'分析失败（{kind}）：{message}')
        self.status_message.emit("媒体分析失败")

    def _on_analysis_finished(self):
        self._analysis_worker = None
        self.advanced.set_busy(False)

    def _stop_analysis(self):
        worker = self._analysis_worker
        self._analysis_worker = None
        if worker is None:
            return
        try:
            worker.analysis_done.disconnect()
            worker.analysis_failed.disconnect()
        except (TypeError, RuntimeError):
            pass
        cancel = getattr(worker, 'cancel', None)
        if callable(cancel):
            try:
                cancel()
            except RuntimeError:
                pass
        self._stop_worker(worker, wait_ms=3000)
        self.advanced.set_busy(False)

    # ══════════════════════════════════════════════════════
    #  模型 ↔ 控件同步
    # ══════════════════════════════════════════════════════
    def _current_clip(self) -> Optional[SequenceClip]:
        if 0 <= self._selected < len(self._sequence.clips):
            return self._sequence.clips[self._selected]
        return None

    def _sync_clip_from_model(self):
        """把当前选段的入/出点写回 core 序列与时间轴视图"""
        clip = self._current_clip()
        if clip is None:
            return
        start = max(0.0, float(self._model.start))
        end = (clip.duration if self._model.end is None
               else float(self._model.end))
        end = max(start + 0.01, end)
        if clip.duration > 0:
            end = min(end, clip.duration)
        clip.start, clip.end = start, end
        self.timeline.update_clip(self._selected, start, end)

    def _sync_controls_from_model(self):
        self._syncing = True
        try:
            model = self._model
            self.input_start.setText(format_timecode(model.start))
            self.input_end.setText(format_timecode(
                model.end if model.end is not None else self._duration))
            self.spin_crop_x.setValue(int(model.crop_x or 0))
            self.spin_crop_y.setValue(int(model.crop_y or 0))
            self.spin_crop_w.setValue(int(model.crop_w or 0))
            self.spin_crop_h.setValue(int(model.crop_h or 0))
            index = self.combo_rotate.findData(int(model.rotate or 0))
            self.combo_rotate.setCurrentIndex(max(0, index))
            self.check_flip_h.setChecked(bool(model.flip_h))
            self.check_flip_v.setChecked(bool(model.flip_v))
            self.spin_width.setValue(int(model.width or 0))
            self.spin_height.setValue(int(model.height or 0))
            fps_index = self.combo_fps.findData(model.fps)
            self.combo_fps.setCurrentIndex(fps_index if fps_index >= 0 else 0)
            self._update_selection_label()
            if self._sequence.clips:
                self._sync_clip_from_model()
            else:
                self.timeline.set_range(
                    model.start,
                    model.end if model.end is not None else self._duration)
        finally:
            self._syncing = False
        self._push_crop_to_overlay()
        self._update_preview_aspect()

    def _on_picture_changed(self, *_args):
        if self._syncing:
            return
        self._model = dataclass_replace(
            self._model,
            crop_x=self.spin_crop_x.value(), crop_y=self.spin_crop_y.value(),
            crop_w=self.spin_crop_w.value() or None,
            crop_h=self.spin_crop_h.value() or None,
            rotate=int(self.combo_rotate.currentData() or 0),
            flip_h=self.check_flip_h.isChecked(),
            flip_v=self.check_flip_v.isChecked(),
            width=self.spin_width.value() or None,
            height=self.spin_height.value() or None,
            fps=self.combo_fps.currentData(),
        )
        self._push_crop_to_overlay()
        self._update_preview_aspect()
        self._schedule_preview()

    # ── 交互式框选裁剪 ────────────────────────────────────
    def _on_crop_mode_toggled(self, checked: bool):
        """进入：暂停播放 + 截源帧替换预览；退出：应用保留 / 取消恢复快照"""
        if checked:
            if not self._media_path or self._duration <= 0:
                QMessageBox.warning(self, "提示", "请先打开视频再使用框选裁剪")
                self.btn_crop_box.blockSignals(True)
                self.btn_crop_box.setChecked(False)
                self.btn_crop_box.blockSignals(False)
                return
            self._crop_entry = (self.spin_crop_x.value(),
                                self.spin_crop_y.value(),
                                self.spin_crop_w.value(),
                                self.spin_crop_h.value())
            self._crop_apply = False
            self._crop_mode = True
            if self._pipeline is not None and not self._pipeline.closed:
                self._pipeline.set_paused(True)
                self._play_timer.stop()
                self.btn_play.setText("播放")
            position = (self._pipeline.time_pos
                        if self._pipeline is not None
                        and not self._pipeline.closed
                        else self._model.start)
            self.crop_overlay.set_busy("正在截取当前画面…")
            self.preview_stack.setCurrentWidget(self.crop_overlay)
            worker = FrameGrabWorker(self._converter, self._media_path,
                                     position)
            worker.frame_ready.connect(self._on_crop_frame_ready)
            worker.finished.connect(worker.deleteLater)
            worker.finished.connect(
                lambda w=worker: self._forget_crop_worker(w))
            self._crop_worker = worker
            worker.start()
            return
        self._crop_mode = False
        worker = self._crop_worker
        self._crop_worker = None
        if worker is not None:
            try:
                worker.cancel()
            except RuntimeError:
                pass  # worker 已 finished 并被 deleteLater，C++ 对象已销毁
        if not self._crop_apply and self._crop_entry is not None:
            x, y, w, h = self._crop_entry
            for spin, value in ((self.spin_crop_x, x), (self.spin_crop_y, y),
                                (self.spin_crop_w, w), (self.spin_crop_h, h)):
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)
            self._on_picture_changed()
        self._crop_entry = None
        if self._pipeline is not None and not self._pipeline.closed:
            self.preview_stack.setCurrentWidget(self.preview_stage)
            self._apply_preview(force=True)
        else:
            self.preview_stack.setCurrentWidget(self.preview_placeholder)
        self._update_preview_aspect()

    def _on_crop_frame_ready(self, source: str, path: str):
        if not self._crop_mode or source != self._media_path:
            return
        pixmap = QPixmap(path) if path else QPixmap()
        if pixmap.isNull():
            self.status_message.emit("截取当前画面失败，框选裁剪不可用")
            self._exit_crop_mode(apply=False)
            return
        crop = self._model.crop()
        box = (crop[2], crop[3], crop[0], crop[1]) if crop else None
        self.crop_overlay.set_frame(pixmap, box)
        self.preview_stack.setCurrentWidget(self.crop_overlay)

    def _on_crop_box_changed(self, x: int, y: int, w: int, h: int):
        """覆盖层 → 数值框 / 模型（blockSignals 防回环，再走统一更新路径）"""
        if not self._crop_mode:
            return
        for spin, value in ((self.spin_crop_x, x), (self.spin_crop_y, y),
                            (self.spin_crop_w, w), (self.spin_crop_h, h)):
            spin.blockSignals(True)
            spin.setValue(int(value))
            spin.blockSignals(False)
        self._on_picture_changed()

    def _on_crop_applied(self):
        self._crop_apply = True
        self._exit_crop_mode(apply=True)
        self.status_message.emit("已应用框选裁剪")

    def _on_crop_cancelled(self):
        self._crop_apply = False
        self._exit_crop_mode(apply=False)

    def _forget_crop_worker(self, worker):
        """worker 自然结束后清引用，避免退出时对已销毁对象调 cancel()"""
        if self._crop_worker is worker:
            self._crop_worker = None

    def _exit_crop_mode(self, apply: bool):
        """按钮未按下（程序化路径）时直接走退出逻辑，避免 toggled 不触发"""
        self._crop_apply = apply
        if self.btn_crop_box.isChecked():
            self.btn_crop_box.setChecked(False)
        else:
            self._on_crop_mode_toggled(False)

    def _push_crop_to_overlay(self):
        """数值框 / 模型 → 覆盖层（程序化回填，不发消息）"""
        if not self._crop_mode:
            return
        crop = self._model.crop()
        self.crop_overlay.set_crop(
            (crop[2], crop[3], crop[0], crop[1]) if crop else None)

    def _on_start_edited(self):
        self._apply_cut_from_text('start')

    def _on_end_edited(self):
        self._apply_cut_from_text('end')

    def _apply_cut_from_text(self, which: str):
        if self._syncing or self._duration <= 0:
            return
        editor = self.input_start if which == 'start' else self.input_end
        value = parse_timecode(editor.text())
        if value is None:
            # 非法输入回退到模型值，不让 UI 停在坏状态
            self._sync_controls_from_model()
            self.status_message.emit("时间码格式无效，已恢复")
            return
        self._set_cut_value(which, value)

    def _set_cut(self, which: str):
        if self._pipeline is None or self._duration <= 0:
            QMessageBox.warning(self, "提示", "请先打开可预览的视频")
            return
        self._set_cut_value(which, self._pipeline.time_pos)

    def _set_cut_value(self, which: str, value: float):
        duration = self._duration
        if which == 'start':
            end = self._model.end if self._model.end is not None else duration
            start = max(0.0, min(value, max(0.0, end - 0.01)))
            self._model.start, self._model.end = start, end
        else:
            start = max(0.0, self._model.start)
            end = max(value, start + 0.01)
            if duration > 0:
                end = min(end, duration)
            self._model.start, self._model.end = start, end
        self._sync_controls_from_model()
        if self._sequence.clips:
            self.timeline.set_playhead(
                self._clip_offset(self._selected) + self._model.start)
            self.label_duration.setText(
                f"/ {format_timecode(self._sequence.total_duration())}")
        else:
            self.timeline.set_range(self._model.start, self._model.end)
        self._update_export_preview()
        self._schedule_preview()

    def _on_range_changed(self, start: float, end: float):
        """时间轴拖动入/出点手柄（序列时间）→ 换算成当前选段的源内时间"""
        if not self._sequence.clips or self._selected < 0:
            return
        clip = self._sequence.clips[self._selected]
        offset = self._clip_offset(self._selected)
        local_start = max(0.0, min(float(start) - offset,
                                   max(0.0, clip.span - 0.01)))
        local_end = max(local_start + 0.01, float(end) - offset)
        if clip.duration > 0:
            local_end = min(local_end, clip.duration)
        clip.start, clip.end = local_start, local_end
        self._model.start, self._model.end = local_start, local_end
        self._syncing = True
        try:
            self.input_start.setText(format_timecode(local_start))
            self.input_end.setText(format_timecode(local_end))
            self._update_selection_label()
        finally:
            self._syncing = False
        self._update_export_preview()
        self._schedule_preview()

    def _on_clip_trim_changed(self, index: int, start: float, end: float):
        """时间轴手柄拖动某一段后的回调（已在时间轴内部更新）"""
        if not (0 <= index < len(self._sequence.clips)):
            return
        clip = self._sequence.clips[index]
        clip.start, clip.end = float(start), float(end)
        if index == self._selected:
            self._model.start, self._model.end = clip.start, clip.end
            self._syncing = True
            try:
                self.input_start.setText(format_timecode(clip.start))
                self.input_end.setText(format_timecode(clip.end))
                self._update_selection_label()
            finally:
                self._syncing = False
            self._schedule_preview()
        self.label_duration.setText(
            f"/ {format_timecode(self._sequence.total_duration())}")
        self._update_export_preview()

    def _update_selection_label(self):
        if self._model.end is None:
            self.label_selection.setText("选区时长：到片尾")
            return
        span = max(0.0, float(self._model.end) - float(self._model.start))
        total = len(self._sequence.clips)
        if total > 1:
            self.label_selection.setText(
                f"第 {self._selected + 1}/{total} 段 · 选区 {span:.3f}s")
        else:
            self.label_selection.setText(f"选区时长：{span:.3f}s")

    # ══════════════════════════════════════════════════════
    #  预览应用 / 播放
    # ══════════════════════════════════════════════════════
    def _preview_frame_aspect(self) -> float:
        """当前预览画面的显示宽高比（0 = 未知）。

        顺序与 FFmpeg 滤镜链一致：源尺寸 → 裁剪 → 旋转；若用户同时填了
        输出宽/高，则以输出宽高比为最终显示比例（scale=w:h 会按其输出）。
        """
        clip = self._current_clip()
        if clip is None:
            return 0.0
        width = int(getattr(clip, 'width', 0) or 0)
        height = int(getattr(clip, 'height', 0) or 0)
        if width <= 0 or height <= 0:
            info = self._pool_info.get(clip.source) or {}
            try:
                width = int(info.get('width') or 0)
                height = int(info.get('height') or 0)
            except (TypeError, ValueError):
                width = height = 0
        if width <= 0 or height <= 0:
            return 0.0
        crop = self._model.crop()
        if crop:
            width, height = int(crop[0]), int(crop[1])
        if int(self._model.rotate or 0) in (90, 270):
            width, height = height, width
        try:
            out_w = int(self._model.width or 0)
            out_h = int(self._model.height or 0)
        except (TypeError, ValueError):
            out_w = out_h = 0
        if out_w > 0 and out_h > 0:
            width, height = out_w, out_h
        if width <= 0 or height <= 0:
            return 0.0
        return width / height

    def _update_preview_aspect(self) -> None:
        """把当前显示比例同步给预览舞台（无视频时隐藏视频层）。"""
        stage = getattr(self, 'preview_stage', None)
        if stage is not None:
            stage.set_frame_aspect(self._preview_frame_aspect())

    def _on_preview_video_resized(self) -> None:
        """视频层尺寸变化：预览滤镜的缩放上限要跟着重建（150ms 防抖）。"""
        if self._pipeline is not None:
            self._schedule_preview()

    def _schedule_preview(self):
        self._update_selection_label()
        self._update_stream_copy_hint()
        self._preview_timer.start()

    def _apply_preview(self, force: bool = False,
                       position: Optional[float] = None):
        """把当前模型应用到 mpv。

        Args:
            force: 即使播放头仍在选区内也回到入点（切源 / 重建预览时用）
            position: 源内定位秒数（``None`` = 当前段入点）；切源时与
                ``_open_pipeline_source`` 的 ``start`` 选项配合，避免异步加载
                期间 ``seek`` 丢失
        """
        if self._duration <= 0:
            return
        if self._pipeline is None:
            return
        clip = self._current_clip()
        desired_source = (self._preview_source_for(clip) if clip is not None
                          else self._media_path)
        if desired_source and self._pipeline_source != desired_source:
            if not self._open_pipeline_source(desired_source):
                return
        quality = self._effective_preview_quality()
        self._pipeline.apply_quality(quality)
        preview_model = self._preview_model_for_source(
            clip, self._pipeline_source)
        width = max(320, self.preview_surface.width())
        height = max(180, self.preview_surface.height())
        if not self._pipeline.apply_model(
                preview_model, width, height, quality=quality) and force:
            self.status_message.emit("预览参数应用失败（不影响导出）")
        self._pipeline.set_ab_loop(self._model.start,
                                   self._model.end if self._model.end is not None
                                   else self._duration)
        offset = self._clip_offset(max(0, self._selected))
        if self._pipeline.paused:
            # 只在播放头不在选区内时才回到入点，避免调参数时画面反复跳走
            current = self._pipeline.time_pos
            end = self._model.end
            outside = current < self._model.start - 1e-6 or (
                end is not None and current > end + 1e-6)
            if outside or force or position is not None:
                target = (self._model.start if position is None
                          else max(0.0, float(position)))
                self._pipeline.seek(target, exact=True)
                self.timeline.set_playhead(offset + target)
                self.label_time.setText(
                    format_timecode(offset + target))
        if clip is not None:
            self._ensure_proxy_for_clip(clip)
        self._update_proxy_indicator()

    def _toggle_play(self):
        if self._pipeline is None:
            return
        clip = self._current_clip()
        if clip is not None:
            self._open_pipeline_source(self._preview_source_for(clip))
        self._pipeline.toggle_pause()
        offset = self._clip_offset(max(0, self._selected))
        if self._pipeline.paused:
            self.btn_play.setText("播放")
            self._play_timer.stop()
            self._last_play_pos = None
            self._play_armed = True
            global_time = offset + min(max(0.0, self._pipeline.time_pos),
                                       clip.span if clip is not None else 0.0)
            self.timeline.set_playhead(global_time)
            self.label_time.setText(format_timecode(global_time))
        else:
            self.btn_play.setText("暂停")
            # 从当前位置重新建立段尾判定基准，避免暂停期间拖动游标后误判
            self._last_play_pos = None
            self._play_armed = True
            self._play_timer.start()

    def _on_play_tick(self):
        clip = self._current_clip()
        if self._pipeline is None or clip is None:
            self._play_timer.stop()
            self._last_play_pos = None
            return
        offset = self._clip_offset(self._selected)
        local = self._pipeline.time_pos
        playing = not self._pipeline.paused
        last = self._last_play_pos
        self._last_play_pos = local
        if playing:
            if not self._play_armed:
                # 刚切到新素材：mpv 的 loadfile 是异步的，time_pos 可能还残留旧
                # 素材的段尾值。等位置回到新段内再做段尾判定，避免连续跳段。
                arm_limit = max(clip.start,
                                clip.out_point - _PLAY_END_GUARD * 2.0)
                if local <= arm_limit:
                    self._play_armed = True
                    # 刚武装的这一拍：last 还是切源前的旧 time_pos，不参与回绕判定
                    last = None
                else:
                    self.timeline.set_playhead(offset)
                    self.label_time.setText(format_timecode(offset))
                    return
            if self._reached_clip_end(clip, local, last):
                if self._advance_to_next_clip():
                    return
        else:
            # 暂停时不做段尾判定；恢复播放时由 _toggle_play 重新定基准
            self._last_play_pos = None
            self._play_armed = True
        global_time = offset + min(max(0.0, local), clip.span)
        self.timeline.set_playhead(global_time)
        self.label_time.setText(format_timecode(global_time))
        if self._pipeline.idle_active and self._pipeline.paused:
            self._play_timer.stop()
            self.btn_play.setText("播放")

    def _reached_clip_end(self, clip, local: float,
                          last: Optional[float]) -> bool:
        """播放位置是否已到当前段结尾。

        两个判据：

        * 提前量 ``_PLAY_END_GUARD``：ab-loop 到出点会立刻回绕，60ms 轮询
          不能保证采到出点前的最后一帧，提前一点切段才不会直接循环回开头；
        * ``time_pos`` 明显倒退：轮询错过提前量时，回绕本身作为兜底。

        用源内出点 ``clip.out_point`` 而不是 ``clip.span``：入点不为 0 的片段
        mpv 的 ``time_pos`` 从入点开始，直接和 span 比会提前跳段。
        """
        if local >= clip.out_point - _PLAY_END_GUARD:
            return True
        return last is not None and local < last - _PLAY_WRAP_GUARD

    def _advance_to_next_clip(self) -> bool:
        """当前段播完 → 切到下一段继续播放；已是最后一段返回 ``False``"""
        next_index = self._selected + 1
        if next_index >= len(self._sequence.clips):
            return False
        if self._pipeline is None or self._pipeline.closed:
            return False
        next_clip = self._sequence.clips[next_index]
        # 与点击切换一致：切源 + 定位合并成 loadfile(start=...)
        self._select_sequence_clip(next_index, position=next_clip.start)
        self._start_timeline_workers()
        if not self._open_pipeline_source(self._preview_source_for(next_clip)):
            return False
        self._pipeline.set_paused(False)
        self._pipeline.seek(next_clip.start, exact=True)
        # 同一素材的不同段切源是空操作，ab-loop 必须显式改到新段范围，
        # 否则播到旧段出点会回绕（表现为又跳回上一段开头）。
        self._pipeline.set_ab_loop(next_clip.start, next_clip.end)
        # 新素材是异步加载的：先关掉段尾判定，等位置落回新段内再恢复
        self._last_play_pos = None
        self._play_armed = False
        self._play_timer.start()
        self.btn_play.setText("暂停")
        return True

    def _on_seek_requested(self, seconds: float):
        """时间轴上的序列时间 → 选段 + 段内 seek（跨段自动切源）"""
        if not self._sequence.clips:
            return
        was_playing = (self._pipeline is not None
                       and not self._pipeline.closed
                       and not self._pipeline.paused)
        index, local = self._sequence.locate(float(seconds))
        if index < 0:
            return
        target = self._sequence.clips[index]
        local = min(max(0.0, local), target.span)
        seek_position = target.start + local
        if index != self._selected:
            # 切段与定位一起做：loadfile(start=...) 保证异步加载后落在目标位置
            self._select_sequence_clip(index, position=seek_position)
            self._start_timeline_workers()
        clip = self._current_clip()
        if clip is None:
            return
        global_time = self._clip_offset(index) + local
        self.timeline.set_playhead(global_time)
        self.label_time.setText(format_timecode(global_time))
        if self._pipeline is not None:
            desired = self._preview_source_for(clip)
            if self._pipeline_source != desired:
                # 切源与定位合并成一次 loadfile(start=...)：异步加载期间单独
                # 发的 seek 可能被丢掉（点击其它段会停在片段开头）
                self._open_pipeline_source(desired,
                                           position=seek_position)
            else:
                self._pipeline.seek(seek_position, exact=True)
            self._pipeline.set_ab_loop(clip.start, clip.end)
            if was_playing:
                # 切段 / 切源会临时暂停播放，seek 后恢复
                self._pipeline.set_paused(False)
                self._play_timer.start()
                self.btn_play.setText("暂停")
            else:
                self._pipeline.set_paused(True)
                self._play_timer.stop()
                self.btn_play.setText("播放")
            self._last_play_pos = None
            self._play_armed = not was_playing

    def _frame_step(self, direction: int):
        if self._pipeline is None:
            return
        self._pipeline.frame_step(direction)
        self._last_play_pos = None
        local = self._pipeline.time_pos
        offset = self._clip_offset(max(0, self._selected))
        clip = self._current_clip()
        span = clip.span if clip is not None else local
        global_time = offset + min(max(0.0, local), span)
        self.timeline.set_playhead(global_time)
        self.label_time.setText(format_timecode(global_time))

    def _jump_keyframe(self, direction: int):
        if not self._keyframes:
            self.status_message.emit("尚未探测到关键帧")
            return
        current = self.timeline.playhead
        target = self.timeline.next_keyframe(current, direction)
        if target is None:
            return
        self._on_seek_requested(target)

    def _set_preview_message(self, text: str):
        self.preview_placeholder.setText(text)
        self.preview_stack.setCurrentWidget(self.preview_placeholder)
        stage = getattr(self, 'preview_stage', None)
        if stage is not None:
            stage.clear()
        for button in (self.btn_play, self.btn_step_back, self.btn_step_forward,
                       self.btn_set_start, self.btn_set_end):
            button.setEnabled(False)
        self.btn_play.setText("播放")
        self._play_timer.stop()

    # ══════════════════════════════════════════════════════
    #  导出
    # ══════════════════════════════════════════════════════
    def _format(self) -> str:
        return str(self.combo_format.currentData() or 'mp4')

    def _on_format_changed(self, _index: int):
        if self._syncing:
            return
        self._apply_format_baseline()
        self._update_export_preview()

    def _apply_format_baseline(self):
        """换格式时把质量恢复成该格式的默认基线（与转换页一致）"""
        try:
            baseline = self._converter.get_default_opts(self._format(), 'video')
        except (AttributeError, TypeError, ValueError):
            baseline = None
        if baseline is not None and baseline.quality is not None:
            self.spin_quality.setValue(int(baseline.quality))

    def _on_stream_copy_toggled(self, checked: bool):
        self._update_stream_copy_hint()
        self.spin_quality.setEnabled(not checked)
        self.check_gpu.setEnabled(not checked and self._gpu_available)
        self.combo_rate_control.setEnabled(not checked)
        self.check_lookahead.setEnabled(not checked)
        self.spin_lookahead.setEnabled(
            not checked and self.check_lookahead.isChecked())

    def _update_stream_copy_hint(self):
        if not self.check_stream_copy.isChecked():
            self.label_stream_copy.setText("")
            return
        if not self._keyframes:
            self.label_stream_copy.setText(
                "无法校验关键帧：未探测到关键帧列表，导出仍按关键帧切割。")
            return
        if self._stream_copy_cut_ok():
            self.label_stream_copy.setText("入点/出点均已对齐关键帧，可无损导出。")
        else:
            self.label_stream_copy.setText(
                "入点/出点不在关键帧上：流复制只能从最近的关键帧开始，"
                "请按 Shift 拖动手柄吸附，或取消流复制改为重编码。")

    def _stream_copy_cut_ok(self) -> bool:
        if not self._keyframes:
            return True
        end = self._model.end if self._model.end is not None else self._duration
        for cut in (self._model.start, end):
            if not any(abs(frame - cut) <= _KEYFRAME_TOLERANCE
                       for frame in self._keyframes):
                return False
        return True

    def _output_dir(self) -> Path:
        """输出目录：用户填写的目录先过 ``validate_output_dir``，非法则回落源目录"""
        from core.validators import validate_output_dir

        text = self.combo_output.currentText().strip()
        if text and text != "与源文件同目录":
            validated = validate_output_dir(text)
            if validated:
                try:
                    Path(validated).mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    logger.warning("创建输出目录失败，使用源文件目录: %s", exc)
                else:
                    return Path(validated)
        source = Path(self._media_path) if self._media_path else Path.cwd()
        return source.parent

    def _update_export_preview(self):
        if not self._sequence.clips:
            self.label_output_preview.setText("把视频拖到时间轴后显示输出文件名")
            return
        first = self._sequence.clips[0]
        target = self._output_dir() / (
            f"{Path(first.source).stem}_edited.{self._format()}")
        segment = self._model.segment_seconds
        count = len(self._sequence.clips)
        prefix = f"{count} 段合并 · " if count > 1 else ""
        if segment:
            parts = target.with_name(f'{target.stem}_part_%03d{target.suffix}')
            self.label_output_preview.setText(
                f"{prefix}将分段保存（每 {segment}s）：{parts}")
        else:
            self.label_output_preview.setText(f"{prefix}将保存为：{target}")

    def _needs_advanced_export(self) -> bool:
        return bool(self._model.has_advanced_effects()
                    or self._model.audio_track is not None)

    def _build_export_options(self) -> ConvertOptions:
        opts = self._model.to_options(
            self._format(), self._duration,
            stream_copy=self.check_stream_copy.isChecked(),
            quality=self.spin_quality.value())
        try:
            baseline = self._converter.get_default_opts(self._format(), 'video')
        except (AttributeError, TypeError, ValueError):
            baseline = None
        if baseline is not None:
            opts = merge_options(baseline, opts)
        opts.use_gpu = (self.check_gpu.isChecked() and self._gpu_available
                        and not opts.stream_copy)
        opts.rate_control = self._rate_control_value()
        opts.lookahead = self._lookahead_value()
        return opts

    def _rate_control_value(self) -> Optional[str]:
        value = self.combo_rate_control.currentData() if hasattr(
            self, 'combo_rate_control') else None
        return str(value) if value else None

    def _lookahead_value(self) -> Optional[int]:
        if not hasattr(self, 'check_lookahead'):
            return None
        return (self.spin_lookahead.value()
                if self.check_lookahead.isChecked() else None)

    def _on_export(self):
        if not self._sequence.clips or self._selected < 0:
            QMessageBox.warning(self, "提示",
                                "请先从视频池把视频拖到时间轴")
            return
        clip = self._current_clip()
        if clip is None or clip.duration <= 0:
            QMessageBox.warning(self, "提示", "当前片段信息不完整")
            return
        problems = self._model.validate(clip.duration)
        if problems:
            QMessageBox.warning(self, "参数不合法", '\n'.join(problems))
            return
        multi = len(self._sequence.clips) > 1
        if multi and self._needs_advanced_export():
            QMessageBox.warning(
                self, "多段序列暂不支持高级处理",
                "多段序列导出目前只支持画面参数（裁剪/旋转/缩放/帧率）与元数据。\n"
                "请先关闭「高级处理」里的变速 / 降噪 / 水印 / 字幕 / 分段等选项，"
                "或只保留一段素材后导出。")
            return
        if multi and self.check_stream_copy.isChecked():
            QMessageBox.warning(
                self, "多段序列不支持流复制",
                "多段合并需要重新编码，请取消「流复制」后再导出。")
            return
        if (not multi and self.check_stream_copy.isChecked()
                and self._keyframes and not self._stream_copy_cut_ok()):
            QMessageBox.warning(
                self, "剪切点不在关键帧",
                "流复制模式只能从关键帧开始切割，当前入点/出点没有对齐关键帧。\n\n"
                "请拖动时间轴手柄（按住 Shift 吸附关键帧），"
                "或者取消“流复制”改为重新编码导出。")
            return
        first_source = self._sequence.clips[0].source
        output = _unique_path(str(
            self._output_dir() /
            f"{Path(first_source).stem}_edited.{self._format()}"))
        use_gpu = (self.check_gpu.isChecked() and self._gpu_available)
        if multi:
            sequence_model = dataclass_replace(self._model, start=0.0, end=None)
            plan = build_sequence_plan(
                self._converter, self._sequence.clips, output, sequence_model,
                quality=self.spin_quality.value(), use_gpu=use_gpu,
                rate_control=self._rate_control_value(),
                lookahead=self._lookahead_value())
            if plan is None:
                QMessageBox.warning(
                    self, "提示",
                    "无法构建多段导出命令：请确认已探测到每段视频的分辨率 / 帧率。")
                return
            self._start_export_plan(plan)
            return
        stream_copy = self.check_stream_copy.isChecked()
        use_gpu = use_gpu and not stream_copy
        if self._needs_advanced_export():
            plan = build_export_plan(
                self._converter, clip.source, output, self._model,
                source_duration=clip.duration,
                quality=self.spin_quality.value(),
                use_gpu=use_gpu,
                rate_control=self._rate_control_value(),
                lookahead=self._lookahead_value(),
                stream_copy=stream_copy)
            if plan is None:
                QMessageBox.warning(self, "提示", "无法构建高级导出命令，请检查参数")
                return
            self._start_export_plan(plan)
            return
        self._start_export(output, self._build_export_options())

    def _start_export(self, output_file: str, opts: ConvertOptions):
        if self.is_converting():
            self.converter_cleanup_for_new_task()
        self._prepare_export_start()
        # 普通单段导出不清空旧分段记录会让 _on_export_done 误报上一次分段目录
        self._last_segments = []
        self._worker = ConvertWorker(
            self._converter, self._media_path, output_file, opts)
        self._wire_export_worker(self._worker)
        self._worker.start()
        self.status_message.emit("正在导出…")

    def _start_export_plan(self, plan):
        if self.is_converting():
            self.converter_cleanup_for_new_task()
        self._prepare_export_start()
        self._last_segments = []
        self._worker = EditExportWorker(
            self._converter, plan, self._media_path)
        self._wire_export_worker(self._worker)
        self._worker.segments_ready.connect(self._on_segments_ready)
        self._worker.start()
        self.status_message.emit("正在导出（高级处理）…")

    def _prepare_export_start(self):
        if self._pipeline is not None:
            self._pipeline.set_paused(True)
            self._play_timer.stop()
            self.btn_play.setText("播放")
        self.progress_panel.clear()
        self.progress_panel.set_converting(True)
        self.btn_export.setEnabled(False)
        self.btn_open_out.setVisible(False)

    def _wire_export_worker(self, worker):
        worker.log.connect(self.progress_panel.append_log)
        worker.progress.connect(self.progress_panel.append_progress)
        worker.progress_pct.connect(self.progress_panel.set_progress_pct)
        worker.eta.connect(self.progress_panel.set_eta)
        worker.done.connect(self._on_export_done)

    def converter_cleanup_for_new_task(self):
        """旧导出仍在跑：按转换页同样方式收尾（杀 ffmpeg + 等线程）"""
        worker = self._worker
        if worker is None:
            return
        try:
            worker.done.disconnect()
            worker.log.disconnect()
            worker.progress.disconnect()
            worker.progress_pct.disconnect()
            worker.eta.disconnect()
        except (TypeError, RuntimeError):
            pass
        segments_signal = getattr(worker, 'segments_ready', None)
        if segments_signal is not None:
            try:
                segments_signal.disconnect()
            except (TypeError, RuntimeError):
                pass
        self._converter.cleanup()
        self._stop_worker(worker)
        self._worker = None

    def _on_segments_ready(self, files):
        self._last_segments = list(files or [])

    def _on_export_done(self, success: bool, output_path: str):
        self._retire_worker(self._worker)
        self._worker = None
        self.progress_panel.set_converting(False)
        self.progress_panel.set_eta('')
        self.btn_export.setEnabled(True)
        if success:
            self.progress_panel.set_progress(100)
            self.progress_panel.set_status("完成", "success")
            if self._last_segments:
                folder = str(Path(self._last_segments[0]).parent)
                self.progress_panel.append_log(
                    'info', f'完成! 已分段导出到: {folder}')
                self.status_message.emit(
                    f"导出完成：{len(self._last_segments)} 段")
                self._last_output = self._last_segments[0]
            else:
                self.progress_panel.append_log(
                    'info', f'完成! 输出: {output_path}')
                self.status_message.emit("导出完成")
                self._last_output = output_path or ''
            self.conversion_done.emit()
            self.btn_open_out.setVisible(bool(self._last_output))
        else:
            self.progress_panel.set_status("失败", "error")
            self.progress_panel.append_log('error', '导出失败')
            self.status_message.emit("导出失败")

    def _on_preview_command(self):
        if not self._sequence.clips or self._selected < 0:
            QMessageBox.warning(self, "提示",
                                "请先从视频池把视频拖到时间轴")
            return
        clip = self._current_clip()
        if clip is None:
            return
        first_source = self._sequence.clips[0].source
        output = _unique_path(str(
            self._output_dir() /
            f"{Path(first_source).stem}_edited.{self._format()}"))
        multi = len(self._sequence.clips) > 1
        if multi:
            plan = build_sequence_plan(
                self._converter, self._sequence.clips, output,
                dataclass_replace(self._model, start=0.0, end=None),
                quality=self.spin_quality.value(),
                use_gpu=(self.check_gpu.isChecked() and self._gpu_available),
                rate_control=self._rate_control_value(),
                lookahead=self._lookahead_value())
            cmd = plan.cmd if plan is not None else None
        elif self._needs_advanced_export():
            plan = build_export_plan(
                self._converter, clip.source, output, self._model,
                source_duration=clip.duration,
                quality=self.spin_quality.value(),
                use_gpu=(self.check_gpu.isChecked() and self._gpu_available),
                rate_control=self._rate_control_value(),
                lookahead=self._lookahead_value(),
                stream_copy=self.check_stream_copy.isChecked())
            cmd = plan.cmd if plan is not None else None
        else:
            cmd = self._converter.build_command(
                clip.source, output, self._build_export_options())
        if cmd is None:
            QMessageBox.warning(self, "提示", "无法构建命令，请检查参数")
            return
        if pc.IS_WINDOWS:
            text = ' '.join(f'"{arg}"' if ' ' in arg else arg for arg in cmd)
        else:
            text = pc.shell_join(cmd)
        box = QMessageBox(self)
        box.setWindowTitle("FFmpeg 命令预览")
        box.setText(text)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.exec()

    def _browse_dir(self):
        directory = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if directory:
            self.combo_output.setCurrentText(directory)

    def _open_output_dir(self):
        if not self._last_output:
            return
        folder = str(Path(self._last_output).parent)
        if not os.path.isdir(folder):
            QMessageBox.warning(self, "提示", f"目录不存在:\n{folder}")
            return
        if not pc.open_path(folder):
            self.status_message.emit("无法打开输出目录")

    # ══════════════════════════════════════════════════════
    #  worker 生命周期 / 清理
    # ══════════════════════════════════════════════════════
    def _stop_worker(self, worker, wait_ms: int = 10000):
        if worker is None:
            return None
        try:
            if worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(wait_ms):
                    logger.warning("worker 未在 %sms 内退出，转后台等待", wait_ms)
                    self._pending_workers.append(worker)
                    worker.finished.connect(
                        lambda w=worker: self._release_pending_worker(w))
                    worker.finished.connect(worker.deleteLater)
                    return worker
            else:
                worker.deleteLater()
        except RuntimeError:
            pass
        return None

    def _retire_worker(self, worker):
        if worker is None:
            return
        if worker is self._worker:
            self._worker = None
        self._pending_workers.append(worker)
        worker.finished.connect(lambda w=worker: self._release_pending_worker(w))
        worker.finished.connect(worker.deleteLater)

    def _release_pending_worker(self, worker):
        try:
            self._pending_workers.remove(worker)
        except (ValueError, RuntimeError):
            pass

    def _stop_preview_workers(self):
        """停止选段/视频池的后台探测线程（单例字段 + 多源 worker 容器）"""
        workers = []
        for attr in ('_sprite_worker', '_keyframe_worker', '_info_worker',
                     '_streams_worker'):
            workers.append(getattr(self, attr, None))
            setattr(self, attr, None)
        workers.extend(self._sprite_workers.values())
        workers.extend(self._info_workers)
        self._sprite_workers.clear()
        self._info_workers = []
        # 探测 ffprobe 由 converter 探测实例持有，worker.cancel 之外再联动收尸
        cancel_probes = getattr(self._converter, 'cancel_probes', None)
        if callable(cancel_probes):
            cancel_probes()
        for worker in workers:
            if worker is None:
                continue
            cancel = getattr(worker, 'cancel', None)
            if callable(cancel):
                try:
                    cancel()
                except RuntimeError:
                    pass
            self._stop_worker(worker, wait_ms=3000)

    def _close_player(self):
        if self._pipeline is not None:
            self._play_timer.stop()
            self._pipeline.close()
            self._pipeline = None
        self._pipeline_source = ''
        self._last_play_pos = None
        self._play_armed = True
        self.preview_stack.setCurrentWidget(self.preview_placeholder)

    def _cleanup_sprites(self):
        roots = list(self._sprite_roots)
        if self._sprites_root:
            roots.append(self._sprites_root)
        self._sprite_roots = []
        self._sprites_root = ''
        for root in dict.fromkeys(roots):
            cleanup_sprites(root)
        self._sprites_by_source.clear()
        if self._sequence.clips:
            self._refresh_timeline()
        else:
            self.timeline.set_sprites(None)

    def _on_cancel(self):
        worker = self._worker
        if worker is None:
            return
        try:
            worker.done.disconnect()
            worker.log.disconnect()
            worker.progress.disconnect()
            worker.progress_pct.disconnect()
            worker.eta.disconnect()
        except (TypeError, RuntimeError):
            pass
        segments_signal = getattr(worker, 'segments_ready', None)
        if segments_signal is not None:
            try:
                segments_signal.disconnect()
            except (TypeError, RuntimeError):
                pass
        self._converter.cleanup()
        self._stop_worker(worker)
        self._worker = None
        self.progress_panel.append_log('warning', '已取消')
        self.progress_panel.set_converting(False)
        self.progress_panel.set_status("已取消", "warning")
        self.btn_export.setEnabled(True)
        self.status_message.emit("导出已取消")

    def cleanup(self):
        """页面销毁 / 窗口关闭：停全部线程、关闭播放器、清理临时缩略图"""
        self._preview_timer.stop()
        self._play_timer.stop()
        self._stop_analysis()
        self._stop_preview_workers()
        self._cancel_proxy_workers()
        crop_worker = self._crop_worker
        self._crop_worker = None
        if crop_worker is not None:
            try:
                crop_worker.cancel()
                crop_worker.wait(2000)
            except RuntimeError:
                pass
        shutil.rmtree(tmp_dir() / 'crop', ignore_errors=True)
        if self._proxy_cache_mode == 'off':
            proxy_cache.clear()
        if self._worker is not None:
            self._converter.cleanup()
            self._stop_worker(self._worker, wait_ms=10000)
            self._worker = None
        self._close_player()
        self._cleanup_sprites()
        self.progress_panel.set_converting(False)
        self.progress_panel.clear()
        self.btn_export.setEnabled(True)
