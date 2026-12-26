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
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSlider, QSpinBox, QSplitter, QStackedWidget,
    QVBoxLayout, QWidget,
)

from core import platform_compat as pc
from core import preview_quality
from core import proxy_cache
from core.constants import VIDEO_EXTS
from core.edit import EditModel, format_timecode, parse_timecode
# 既有测试 / 旧调用仍 patch ``gui.pages.edit_page.<符号>``：导出实现已移到
# gui/pages/edit_controllers_export.py，它在调用时经 edit_page 模块属性取这些
# 符号，因此导入必须保留（即使本模块不直接使用）。
from core.export_plan import build_export_plan  # noqa: F401
from core.options import MAX_LOOKAHEAD, ConvertOptions
from core.paths import tmp_dir
from core.preview_pipeline import (
    MISSING_LIBRARY_HINT, PreviewPipeline, PreviewUnavailable,
)
from core.sequence import Sequence, SequenceClip
from core.sequence_export import build_sequence_plan  # noqa: F401
from core.sprites import cleanup_sprites
from gui import design as D
from gui.helpers import unique_path
from gui.pages.edit_controllers import (
    CropModeController, PreviewProxyController,
)
from gui.pages.edit_controllers_playback import (
    PLAYHEAD_POLL_MS, PlaybackController,
)
from gui.pages.edit_controllers_export import ExportController
from gui.pages.edit_controllers_sequence import SequenceController
from gui.worker_registry import WorkerRegistry
from gui.widgets.card import Card, PageHeader, field_label
from gui.widgets.crop_overlay import CropOverlay
from gui.widgets.edit_advanced import AdvancedPanel
from gui.widgets.media_pool import MediaPool
from gui.widgets.preview_stage import PreviewStage
from gui.widgets.progress_panel import ProgressPanel
from gui.widgets.rate_control import configure_rate_control
from gui.widgets.responsive import ElidedLabel, FieldRow, ResponsiveRow
from gui.widgets.timeline import TimelineView
from gui.workers.analysis_worker import AnalysisWorker, StreamsWorker
from gui.workers.convert_worker import ConvertWorker  # noqa: F401
from gui.workers.edit_export_worker import EditExportWorker  # noqa: F401
from gui.workers.edit_workers import KeyframeWorker, SpriteWorker
from gui.workers.info_worker import InfoWorker

logger = logging.getLogger('MediaConverter')

#: 导出格式（标签, 扩展名, 媒体类型）
_EXPORT_FORMATS = (
    ('MP4', 'mp4', 'video'),
    ('MKV', 'mkv', 'video'),
    ('MOV', 'mov', 'video'),
    ('WebM', 'webm', 'video'),
    ('AVI', 'avi', 'video'),
)

#: 兼容旧引用：唯一输出路径生成器已收敛到 gui.helpers
_unique_path = unique_path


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

    #: 同时在跑的信息探测线程上限（首次导入 200 个文件时不能起 200 个 QThread）
    _INFO_WORKER_LIMIT = 4
    #: 雪碧图缓存条目上限（未被序列引用的旧条目按插入顺序淘汰并清理临时目录）
    _SPRITE_CACHE_LIMIT = 8

    def __init__(self, converter, parent=None):
        super().__init__(parent)
        self._converter = converter
        # 序列状态（_sequence / _selected / _media_path / _duration /
        # _multi_clip / _pending_append / _pending_clip_adds）由
        # SequenceController 持有（P2 GUI #18）；EditPage 保留同名 property。
        # ``_sequence`` 是唯一序列事实来源，``_model`` 只保存当前选段的入/出点
        # 与全局画面/高级参数。
        self._seq_ctrl = SequenceController(self)
        self._file_info = {}
        self._model = EditModel()
        self._pool_info = {}
        self._sprites_by_source = {}
        self._sprite_stamps = {}
        self._sprite_roots = []
        self._sprite_workers = {}
        self._pool_stamps = {}
        self._info_workers = []
        self._info_queue = []
        self._active_info_paths = {}
        self._keyframes_by_source = {}
        self._keyframe_workers = {}
        self._streams_by_source = {}
        self._streams_workers = {}
        self._pipeline_source = ''
        self._pipeline = None
        self._info_worker = None
        self._analysis_worker = None
        self._registry = WorkerRegistry(self)
        self._pending_workers = self._registry.pending
        self._sprites_root = ''
        self._keyframes = []
        self._streams = []
        self._analysis_results = {}
        #: 发起分析时的源 / 选中段：结果返回时用于陈旧守卫（切段后丢弃）
        self._analysis_source = ''
        self._analysis_selected = -1
        #: 序列是否有未导出改动（关闭窗口前提示，避免静默丢弃剪辑结果）
        self._sequence_dirty = False
        # 设置页默认值（启动时由 MainWindow 注入；页面仍允许单次修改）
        self._default_output_dir = ''
        self._preview_quality = preview_quality.DEFAULT_QUALITY
        self._proxy_cache_mode = 'lru'
        # 720p 预览代理（智能档）/ 框选裁剪：状态与行为拆到 edit_controllers
        # （P2 GUI #18）；EditPage 用同名 property / 转发方法保持兼容。
        self._proxy_ctrl = PreviewProxyController(self)
        self._crop_ctrl = CropModeController(self)
        self._play_ctrl = PlaybackController(self)
        self._export_ctrl = ExportController(self)
        self._gpu_available = False
        self._gpu_status = None
        self._hardware_acceleration = True
        self._stacked = False
        self._syncing = False
        self.setObjectName("pageRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(D.EDIT_PREVIEW_DEBOUNCE_MS)
        self._preview_timer.timeout.connect(self._apply_preview)
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(PLAYHEAD_POLL_MS)
        self._play_timer.timeout.connect(self._on_play_tick)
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
        self.preview_surface.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.preview_surface.setSizePolicy(QSizePolicy.Policy.Expanding,
                                           QSizePolicy.Policy.Expanding)
        # mpv 渲染进 preview_surface；preview_stage 按「显示比例」给它分配几何，
        # 不再把视频塞满矩形预览框而留出黑边。
        self.preview_stage = PreviewStage(self.preview_surface)
        self.preview_stage.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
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
        self.check_lookahead = QCheckBox("lookahead")
        self.spin_lookahead = self._spin(0, MAX_LOOKAHEAD, 16)
        configure_rate_control(
            self.combo_rate_control, self.check_lookahead,
            self.spin_lookahead,
            tooltip="仅硬件编码生效；CBR / VBR 优先使用码率，其余使用质量值"
                    "（总开关在「设置 → 性能」）",
            lookahead_tooltip="硬件编码的前瞻帧数；软件 libx264 / libx265 同样支持")
        export_card.add(FieldRow(field_label("码率控制"),
                                 self.combo_rate_control))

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
        # 操作提示统一放进时间轴的 tooltip（上面已设）与卡片副标题，不再在
        # 底部行塞一段 100+ 字的长文案：wordWrap 的 QLabel 在 QHBoxLayout 里
        # 只按单行高度预留空间，实际折行后会压住时间轴控件（实测重叠 28px）。
        bottom.addStretch(1)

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
        # Space 不注册 QShortcut（WindowShortcut 会抢走复选框 / 按钮的空格键；
        # 绑定到不可聚焦控件则永远不触发），改由 keyPressEvent 接收冒泡上来的空格。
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
        # 底部「视频池 + 时间轴」：两者各自 minimumWidth=260，并排在足够宽的
        # 页面里并排显示；极窄页面（< 约 608px）并排会被压到 220/220 导致内容
        # 被裁，此时改为上下排列并解除池的最小宽度 / 高度封顶。
        self._update_bottom_layout()
        # 参数栏在堆叠态容易被预览卡挤到只剩几十像素（实测 70px，入点之后
        # 全部不可见）。给一个「至少三行输入」的最小高度，保证关键参数可见。
        if hasattr(self, 'params_scroll'):
            if stacked:
                self.params_scroll.setMinimumHeight(D.H_INPUT * 3 + D.SPACE_MD * 4)
            else:
                self.params_scroll.setMinimumHeight(0)

    def resizeEvent(self, event):  # noqa: N802 - Qt 接口
        super().resizeEvent(event)
        self._update_bottom_layout()

    def _update_bottom_layout(self):
        """底部视频池 / 时间轴按当前页面宽度决定并排或上下排列。"""
        if not hasattr(self, 'bottom_splitter'):
            return
        vertical = self._stacked and self.width() < (
            D.POOL_MIN_W + D.TIMELINE_MIN_W + 2 * D.CARD_PADDING
            + D.SPACE_SM + 2 * D.PAGE_MARGIN)
        wanted = (Qt.Orientation.Vertical if vertical
                  else Qt.Orientation.Horizontal)
        if self.bottom_splitter.orientation() == wanted:
            return
        self.bottom_splitter.setOrientation(wanted)
        if vertical:
            self.media_pool.setMinimumWidth(0)
            self.media_pool.setMaximumHeight(D.POOL_MIN_W)
            self.bottom_splitter.setSizes([D.POOL_MIN_W, 260])
        else:
            self.media_pool.setMinimumWidth(D.POOL_MIN_W)
            self.media_pool.setMaximumHeight(16777215)
            self.bottom_splitter.setSizes([D.POOL_DEFAULT_W, 640])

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
                recorded = self._pool_stamps.get(normalized)
                if recorded is None or recorded == self._source_stamp(normalized):
                    continue
                # 源文件已被替换（mtime / size 变化）：旧信息 / 轨道 / 雪碧图全部作废
                self._invalidate_source(normalized)
            added.append(normalized)
            self._pool_info.pop(normalized, None)
            self._start_info_worker(normalized)
        if added:
            self._prune_source_caches()
            self.status_message.emit(
                f"已导入 {len(added)} 个视频到视频池，拖到时间轴开始剪辑")
        return added

    def _start_info_worker(self, path: str):
        """启动信息探测；超过并发上限时排队，等前面的 worker 结束再补上。"""
        if path in self._active_info_paths.values():
            return
        if len(self._info_workers) >= self._INFO_WORKER_LIMIT:
            if path not in self._info_queue:
                self._info_queue.append(path)
            return
        worker = InfoWorker(self._converter, path)
        worker.info_ready.connect(self._on_info_ready)
        worker.finished.connect(worker.deleteLater)
        self._info_workers.append(worker)
        self._active_info_paths[worker] = path
        worker.finished.connect(
            lambda w=worker: self._forget_info_worker(w))
        self._info_worker = worker
        worker.start()

    def _forget_info_worker(self, worker):
        try:
            self._info_workers.remove(worker)
        except ValueError:
            return
        self._active_info_paths.pop(worker, None)
        if self._info_worker is worker:
            self._info_worker = None
        self._start_next_info_worker()

    def _start_next_info_worker(self):
        while (self._info_queue
               and len(self._info_workers) < self._INFO_WORKER_LIMIT):
            path = self._info_queue.pop(0)
            if path in self._active_info_paths.values():
                continue
            self._start_info_worker(path)

    @staticmethod
    def _source_stamp(path: str):
        """源文件指纹（mtime_ns + size）：缓存键 / 雪碧图复用必须带上它。"""
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _invalidate_source(self, path: str):
        """源文件被替换 / 移除：作废该路径的信息、轨道、关键帧与雪碧图缓存。"""
        self._pool_info.pop(path, None)
        self._pool_stamps.pop(path, None)
        self._keyframes_by_source.pop(path, None)
        self._streams_by_source.pop(path, None)
        self._drop_sprite(path)
        if path == self._media_path and not self._sequence.clips:
            self._keyframes = []
            self._streams = []
            self.advanced.set_keyframes([])
            self.advanced.set_streams([])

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
        recorded = self._pool_stamps.get(normalized)
        if recorded is not None and recorded != self._source_stamp(normalized):
            self._invalidate_source(normalized)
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
        self._pending_clip_adds.clear()
        self._sequence_dirty = False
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
        self._cleanup_sprites()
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
            self._pending_clip_adds.pop(filepath, None)
            return
        self._pool_info[filepath] = info
        self._pool_stamps[filepath] = self._source_stamp(filepath)
        # InfoWorker 已把 get_streams() 合并进摘要：直接登记，避免 StreamsWorker
        # 对同一文件再跑一次 ffprobe（P2 GUI #10）。没有 'streams' 键（附加探测
        # 失败）时才回退到 StreamsWorker。
        if 'streams' in info:
            streams = [dict(item) for item in (info.get('streams') or [])
                       if isinstance(item, dict)]
            self._streams_by_source[filepath] = streams
            self._backfill_streams(filepath, streams)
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
        pending = self._pending_clip_adds.pop(filepath, None)
        should_append = (filepath == self._pending_append
                         or bool(pending))
        if filepath == self._media_path:
            self._file_info = info
            self._duration = duration
        if should_append:
            self._pending_append = ''
            if pending:
                # 同一文件在信息返回前被拖入多次：按原插入位置从后往前插，
                # 保证每个位置都保留（旧实现以路径为键只留最后一次）。
                for index in sorted(pending, reverse=True):
                    self._append_clip(filepath, index)
            else:
                self._append_clip(filepath, None)
            return
        if filepath == self._media_path and not self._sequence.clips:
            self._pending_append = ''
            self._append_clip(filepath)
            return
        self.status_message.emit(f"已读取: {Path(filepath).name}")

    # ── 序列操作 ────────────────────────────────────────
    # ── 序列控制器兼容代理（P2 GUI #18）──────────────────
    # 状态（_sequence / _selected / _media_path / _duration / _multi_clip /
    # _pending_append / _pending_clip_adds）与实现见
    # gui/pages/edit_controllers_sequence.py；保留同名 property / 转发方法，
    # 兼容旧调用与 tests/test_gui_edit_page.py 的直接访问。
    @property
    def _sequence(self):
        return self._seq_ctrl.sequence

    @_sequence.setter
    def _sequence(self, value):
        self._seq_ctrl.sequence = value

    @property
    def _selected(self) -> int:
        return self._seq_ctrl.selected

    @_selected.setter
    def _selected(self, value: int):
        self._seq_ctrl.selected = int(value)

    @property
    def _media_path(self) -> str:
        return self._seq_ctrl.media_path

    @_media_path.setter
    def _media_path(self, value: str):
        self._seq_ctrl.media_path = str(value or '')

    @property
    def _duration(self) -> float:
        return self._seq_ctrl.duration

    @_duration.setter
    def _duration(self, value: float):
        self._seq_ctrl.duration = float(value or 0.0)

    @property
    def _multi_clip(self) -> bool:
        return self._seq_ctrl.multi_clip

    @_multi_clip.setter
    def _multi_clip(self, value: bool):
        self._seq_ctrl.multi_clip = bool(value)

    @property
    def _pending_append(self) -> str:
        return self._seq_ctrl.pending_append

    @_pending_append.setter
    def _pending_append(self, value: str):
        self._seq_ctrl.pending_append = str(value or '')

    @property
    def _pending_clip_adds(self):
        return self._seq_ctrl.pending_clip_adds

    @_pending_clip_adds.setter
    def _pending_clip_adds(self, value):
        self._seq_ctrl.pending_clip_adds = value

    def _append_clip(self, path: str, index: Optional[int] = None) -> bool:
        return self._seq_ctrl.append_clip(path, index)

    def _on_pool_activated(self, path: str):
        return self._seq_ctrl.on_pool_activated(path)

    def _on_clip_dropped(self, source: str, index: int):
        return self._seq_ctrl.on_clip_dropped(source, index)

    def _on_clip_selected(self, index: int):
        return self._seq_ctrl.on_clip_selected(index)

    def _clip_offset(self, index: int) -> float:
        return self._seq_ctrl.clip_offset(index)

    def _select_sequence_clip(self, index: int,
                              position: Optional[float] = None):
        return self._seq_ctrl.select_sequence_clip(index, position)

    def _refresh_keyframes_for_selected(self):
        return self._seq_ctrl.refresh_keyframes_for_selected()

    def _refresh_timeline(self):
        return self._seq_ctrl.refresh_timeline()

    def _remove_selected_clip(self):
        return self._seq_ctrl.remove_selected_clip()

    def _remove_clip_at(self, index: int):
        return self._seq_ctrl.remove_clip_at(index)

    def _stop_playback_for_edit(self):
        return self._seq_ctrl.stop_playback_for_edit()

    def _split_at_playhead(self):
        return self._seq_ctrl.split_at_playhead()

    def _on_clip_split_requested(self, seconds: float):
        return self._seq_ctrl.on_clip_split_requested(seconds)

    def _split_sequence_at(self, seconds: float) -> bool:
        return self._seq_ctrl.split_sequence_at(seconds)

    def _position_playhead_at_clip_start(self, index: int):
        return self._seq_ctrl.position_playhead_at_clip_start(index)

    def _on_clip_moved(self, from_index: int, to_index: int):
        return self._seq_ctrl.on_clip_moved(from_index, to_index)

    def _global_playhead(self) -> float:
        return self._seq_ctrl.global_playhead()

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

    # ── 时间轴 / 视频池后台探测 ──────────────────────────
    def _start_timeline_workers(self):
        if self._media_path:
            self._start_clip_workers(self._media_path)

    def _start_clip_workers(self, path: str):
        """为一段素材启动缩略图 / 关键帧 / 轨道探测（已缓存则跳过）"""
        stamp = self._source_stamp(path)
        cached = self._sprites_by_source.get(path)
        if cached is not None and self._sprite_stamps.get(path) != stamp:
            # 源文件被替换：旧雪碧图（缓存键不含 mtime）必须作废并清理临时目录
            self._drop_sprite(path)
            cached = None
        if cached is None and path not in self._sprite_workers:
            duration = 0.0
            info = self._pool_info.get(path) or {}
            try:
                duration = float(info.get('duration') or 0.0)
            except (TypeError, ValueError):
                duration = 0.0
            worker = SpriteWorker(self._converter, path, duration)
            self._sprite_workers[path] = worker
            worker.sprites_ready.connect(
                lambda index, source=path, marker=stamp:
                self._on_clip_sprites_ready(source, index, marker))
            worker.failed.connect(self._on_probe_failed)
            worker.finished.connect(worker.deleteLater)
            worker.finished.connect(
                lambda source=path: self._sprite_workers.pop(source, None))
            worker.start()
        if path == self._media_path:
            self._start_selected_workers(path)

    def _start_selected_workers(self, path: str):
        """为选中段启动关键帧 / 轨道探测（按源路径登记，切段不会覆盖旧引用）。"""
        if (path not in self._keyframes_by_source
                and path not in self._keyframe_workers):
            worker = KeyframeWorker(self._converter, path)
            self._keyframe_workers[path] = worker
            worker.keyframes_ready.connect(self._on_keyframes_ready)
            worker.failed.connect(self._on_probe_failed)
            worker.finished.connect(worker.deleteLater)
            worker.finished.connect(
                lambda source=path: self._keyframe_workers.pop(source, None))
            worker.start()
        if (path not in self._streams_by_source
                and path not in self._streams_workers):
            worker = StreamsWorker(self._converter, path)
            self._streams_workers[path] = worker
            worker.streams_ready.connect(self._on_streams_ready)
            worker.failed.connect(self._on_probe_failed)
            worker.finished.connect(worker.deleteLater)
            worker.finished.connect(
                lambda source=path: self._streams_workers.pop(source, None))
            worker.start()

    def _on_probe_failed(self, source: str, message: str):
        """关键帧 / 轨道 / 雪碧图探测失败：写日志并给状态栏提示，不静默。"""
        logger.warning("后台探测失败（%s）: %s", source, message)
        name = Path(source).name if source else '未知文件'
        self.status_message.emit(f"后台探测失败：{name}")

    def _on_clip_sprites_ready(self, path: str, index, stamp=None):
        if index is None:
            return
        if stamp is None:
            stamp = self._source_stamp(path)
        old = self._sprites_by_source.get(path)
        if old is not None and old is not index:
            self._drop_sprite(path)
        self._sprites_by_source[path] = index
        self._sprite_stamps[path] = stamp
        if index.root:
            self._sprite_roots.append(index.root)
        self._enforce_sprite_cache_limit()
        if path == self._media_path:
            self._sprites_root = index.root
            self.timeline.set_sprites(index)
        for position, clip in enumerate(self._sequence.clips):
            if clip.source == path:
                self.timeline.set_clip_sprites(position, index)
        self.status_message.emit("时间轴缩略图已就绪")

    def _drop_sprite(self, path: str, *, cleanup: bool = True):
        """删除某个源路径的雪碧图缓存，并清理它的临时目录（若未被共享）。"""
        index = self._sprites_by_source.pop(path, None)
        self._sprite_stamps.pop(path, None)
        root = getattr(index, 'root', '') if index is not None else ''
        if root:
            try:
                self._sprite_roots.remove(root)
            except ValueError:
                pass
            if self._sprites_root == root:
                self._sprites_root = ''
            if cleanup:
                cleanup_sprites(root)

    def _enforce_sprite_cache_limit(self):
        """限制 ``_sprites_by_source`` 增长：优先淘汰未被当前序列引用的旧条目。"""
        if len(self._sprites_by_source) <= self._SPRITE_CACHE_LIMIT:
            return
        in_use = {clip.source for clip in self._sequence.clips}
        for source in list(self._sprites_by_source):
            if len(self._sprites_by_source) <= self._SPRITE_CACHE_LIMIT:
                break
            if source not in in_use:
                self._drop_sprite(source)

    def _on_keyframes_ready(self, filepath: str, frames):
        self._keyframe_workers.pop(filepath, None)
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
        self._streams_workers.pop(filepath, None)
        values = [dict(stream) for stream in (streams or [])
                  if isinstance(stream, dict)]
        self._streams_by_source[filepath] = values
        self._backfill_streams(filepath, values)
        if filepath != self._media_path:
            return
        self._streams = values
        self.advanced.set_streams(self._streams)

    def _backfill_streams(self, filepath: str, values):
        """把轨道探测结果回填到池信息与已上轨（含已拆分）的片段。"""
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
                info['streams'] = [dict(stream) for stream in values]
                info['audio_codec'] = audio_codec
            for clip in self._sequence.clips:
                if clip.source == filepath:
                    clip.has_audio = has_audio
                    clip.audio_codec = audio_codec

    # ── 预览代理控制器兼容代理（P2 GUI #18）──────────────
    # 状态与方法实现见 gui/pages/edit_controllers.py；这里保留同名 property /
    # 转发方法，兼容旧调用与 tests/test_gui_edit_page.py 的直接访问。
    @property
    def _proxy_paths(self):
        return self._proxy_ctrl.paths

    @_proxy_paths.setter
    def _proxy_paths(self, value):
        self._proxy_ctrl.paths = value

    @property
    def _proxy_workers(self):
        return self._proxy_ctrl.workers

    @_proxy_workers.setter
    def _proxy_workers(self, value):
        self._proxy_ctrl.workers = value

    @property
    def _proxy_progress(self):
        return self._proxy_ctrl.progress

    @_proxy_progress.setter
    def _proxy_progress(self, value):
        self._proxy_ctrl.progress = value

    @property
    def _proxy_failures(self):
        return self._proxy_ctrl.failures

    @_proxy_failures.setter
    def _proxy_failures(self, value):
        self._proxy_ctrl.failures = value

    @property
    def _proxy_sizes(self):
        return self._proxy_ctrl.sizes

    @_proxy_sizes.setter
    def _proxy_sizes(self, value):
        self._proxy_ctrl.sizes = value

    def _proxy_bitrate(self, source: str) -> int:
        return self._proxy_ctrl.bitrate(source)

    def _clip_needs_proxy(self, clip) -> bool:
        return self._proxy_ctrl.clip_needs_proxy(clip)

    def _proxy_display_size(self, clip) -> tuple:
        return self._proxy_ctrl.display_size(clip)

    def _preview_source_for(self, clip) -> str:
        return self._proxy_ctrl.preview_source_for(clip)

    def _effective_preview_quality(self) -> str:
        return self._proxy_ctrl.effective_quality()

    def _preview_model_for_source(self, clip, source: str):
        return self._proxy_ctrl.preview_model_for_source(clip, source)

    def _ensure_proxy_for_clip(self, clip):
        return self._proxy_ctrl.ensure_for_clip(clip)

    def _on_proxy_progress(self, source: str, pct: int):
        return self._proxy_ctrl.on_progress(source, pct)

    def _on_proxy_worker_finished(self, source: str):
        return self._proxy_ctrl.on_worker_finished(source)

    def _on_proxy_ready(self, source: str, proxy: str):
        return self._proxy_ctrl.on_ready(source, proxy)

    def _on_proxy_failed(self, source: str, reason: str):
        return self._proxy_ctrl.on_failed(source, reason)

    def _schedule_proxy_switch(self, source: str) -> bool:
        return self._proxy_ctrl.schedule_switch(source)

    def _switch_preview_to_proxy(self, source: str, proxy: str) -> bool:
        return self._proxy_ctrl.switch_to_proxy(source, proxy)

    def _cancel_proxy_workers(self):
        return self._proxy_ctrl.cancel_workers()

    def _apply_preview_quality(self):
        return self._proxy_ctrl.apply_quality()

    def _apply_proxy_cache_mode(self):
        return self._proxy_ctrl.apply_cache_mode()

    def _update_proxy_indicator(self):
        return self._proxy_ctrl.update_indicator()

    # ══════════════════════════════════════════════════════
    #  高级处理（速度 / 降噪 / 分析 / 字幕 / 水印 / 元数据）
    # ══════════════════════════════════════════════════════
    def _apply_advanced_to_model(self):
        """把面板值写入 EditModel（保留入点/出点与画面参数）"""
        values = self.advanced.get_values()
        self._model = dataclass_replace(self._model, **values)

    def _on_advanced_changed(self):
        self._apply_advanced_to_model()
        self._sequence_dirty = True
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
        # 记录分析发起时的源与选中段：结果返回时做陈旧守卫（切段 / 换源后丢弃）
        self._analysis_source = self._media_path
        self._analysis_selected = self._selected
        worker = AnalysisWorker(self._converter, self._media_path,
                                [kind], self._duration)
        self._analysis_worker = worker
        worker.analysis_done.connect(self._on_analysis_done)
        worker.analysis_failed.connect(self._on_analysis_failed)
        worker.finished.connect(self._on_analysis_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_analysis_done(self, kind: str, result, report):
        if not self._analysis_is_current():
            logger.info("忽略过期分析结果（%s）：分析源已切换", kind)
            return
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
        self._analysis_source = ''
        self._analysis_selected = -1
        self.advanced.set_busy(False)

    def _analysis_is_current(self) -> bool:
        """分析结果是否仍属于当前选中段（无发起记录时按当前段处理，兼容直接调用）。"""
        if not self._analysis_source:
            return True
        return (self._analysis_source == self._media_path
                and self._analysis_selected == self._selected)

    def _stop_analysis(self):
        worker = self._analysis_worker
        self._analysis_worker = None
        self._analysis_source = ''
        self._analysis_selected = -1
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
        self._sequence_dirty = True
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

    # ── 框选裁剪控制器兼容代理（P2 GUI #18）──────────────
    # 状态与方法实现见 gui/pages/edit_controllers.py；保留同名 property /
    # 转发方法，兼容旧调用与测试直接访问。
    @property
    def _crop_mode(self) -> bool:
        return self._crop_ctrl.mode

    @_crop_mode.setter
    def _crop_mode(self, value: bool):
        self._crop_ctrl.mode = bool(value)

    @property
    def _crop_entry(self):
        return self._crop_ctrl.entry

    @_crop_entry.setter
    def _crop_entry(self, value):
        self._crop_ctrl.entry = value

    @property
    def _crop_apply(self) -> bool:
        return self._crop_ctrl.apply

    @_crop_apply.setter
    def _crop_apply(self, value: bool):
        self._crop_ctrl.apply = bool(value)

    @property
    def _crop_worker(self):
        return self._crop_ctrl.worker

    @_crop_worker.setter
    def _crop_worker(self, value):
        self._crop_ctrl.worker = value

    def _on_crop_mode_toggled(self, checked: bool):
        return self._crop_ctrl.on_mode_toggled(checked)

    def _on_crop_frame_ready(self, source: str, path: str):
        return self._crop_ctrl.on_frame_ready(source, path)

    def _on_crop_box_changed(self, x: int, y: int, w: int, h: int):
        return self._crop_ctrl.on_box_changed(x, y, w, h)

    def _on_crop_applied(self):
        return self._crop_ctrl.on_applied()

    def _on_crop_cancelled(self):
        return self._crop_ctrl.on_cancelled()

    def _forget_crop_worker(self, worker):
        return self._crop_ctrl.forget_worker(worker)

    def _exit_crop_mode(self, apply: bool):
        return self._crop_ctrl.exit(apply)

    def _push_crop_to_overlay(self):
        return self._crop_ctrl.push_to_overlay()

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
        self._sequence_dirty = True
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
        self._sequence_dirty = True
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
        self._sequence_dirty = True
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

    # ── 播放控制器兼容代理（P2 GUI #18）──────────────────
    # 状态（_last_play_pos / _play_armed）与实现见
    # gui/pages/edit_controllers_playback.py；保留同名 property / 转发方法，
    # 兼容旧调用与 tests/test_gui_edit_page.py 的直接访问。
    @property
    def _last_play_pos(self) -> Optional[float]:
        return self._play_ctrl.last_play_pos

    @_last_play_pos.setter
    def _last_play_pos(self, value: Optional[float]):
        self._play_ctrl.last_play_pos = value

    @property
    def _play_armed(self) -> bool:
        return self._play_ctrl.armed

    @_play_armed.setter
    def _play_armed(self, value: bool):
        self._play_ctrl.armed = bool(value)

    def keyPressEvent(self, event):
        """空格播放 / 暂停（通过事件冒泡，不抢走控件的空格键）。

        复选框 / 按钮 / 输入框等聚焦时会自行消费 Space，事件不会冒泡到这里；
        焦点在预览画面、时间轴或页面其它不处理空格的控件上时触发播放切换。
        """
        modifiers = event.modifiers()
        if (event.key() == Qt.Key.Key_Space
                and not (modifiers & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.MetaModifier))):
            self._toggle_play()
            event.accept()
            return
        super().keyPressEvent(event)

    def _toggle_play(self):
        return self._play_ctrl.toggle_play()

    def _on_play_tick(self):
        return self._play_ctrl.on_play_tick()

    def _reached_clip_end(self, clip, local: float, last) -> bool:
        return self._play_ctrl.reached_clip_end(clip, local, last)

    def _advance_to_next_clip(self) -> bool:
        return self._play_ctrl.advance_to_next_clip()

    def _on_seek_requested(self, seconds: float):
        return self._play_ctrl.on_seek_requested(seconds)

    def _frame_step(self, direction: int):
        return self._play_ctrl.frame_step(direction)

    def _jump_keyframe(self, direction: int):
        return self._play_ctrl.jump_keyframe(direction)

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
    #  导出控制器兼容代理（P2 GUI #18）
    # ══════════════════════════════════════════════════════
    # 状态（_worker / _last_segments / _last_output）与实现见
    # gui/pages/edit_controllers_export.py；保留同名 property / 转发方法，
    # 兼容旧调用、tests/test_gui_edit_page.py 的直接访问与实例级 patch
    # （如 page._start_export = MagicMock()）。
    @property
    def _worker(self):
        return self._export_ctrl.worker

    @_worker.setter
    def _worker(self, value):
        self._export_ctrl.worker = value

    @property
    def _last_segments(self):
        return self._export_ctrl.last_segments

    @_last_segments.setter
    def _last_segments(self, value):
        self._export_ctrl.last_segments = value

    @property
    def _last_output(self):
        return self._export_ctrl.last_output

    @_last_output.setter
    def _last_output(self, value):
        self._export_ctrl.last_output = value

    def _format(self) -> str:
        return self._export_ctrl.format()

    def _on_format_changed(self, _index: int):
        return self._export_ctrl.on_format_changed(_index)

    def _apply_format_baseline(self):
        return self._export_ctrl.apply_format_baseline()

    def _on_stream_copy_toggled(self, checked: bool):
        return self._export_ctrl.on_stream_copy_toggled(checked)

    def _update_stream_copy_hint(self):
        return self._export_ctrl.update_stream_copy_hint()

    def _stream_copy_cut_ok(self) -> bool:
        return self._export_ctrl.stream_copy_cut_ok()

    def _output_dir(self) -> Path:
        return self._export_ctrl.output_dir()

    def _ensure_output_dir(self) -> Path:
        return self._export_ctrl.ensure_output_dir()

    def has_unsaved_sequence(self) -> bool:
        return self._export_ctrl.has_unsaved_sequence()

    def _update_export_preview(self):
        return self._export_ctrl.update_export_preview()

    def _needs_advanced_export(self) -> bool:
        return self._export_ctrl.needs_advanced_export()

    def _build_export_options(self) -> ConvertOptions:
        return self._export_ctrl.build_export_options()

    def _rate_control_value(self) -> Optional[str]:
        return self._export_ctrl.rate_control_value()

    def _lookahead_value(self) -> Optional[int]:
        return self._export_ctrl.lookahead_value()

    def _on_export(self):
        return self._export_ctrl.on_export()

    def _start_export(self, output_file: str, opts: ConvertOptions):
        return self._export_ctrl.start_export(output_file, opts)

    def _start_export_plan(self, plan):
        return self._export_ctrl.start_export_plan(plan)

    def _prepare_export_start(self):
        return self._export_ctrl.prepare_export_start()

    def _wire_export_worker(self, worker):
        return self._export_ctrl.wire_export_worker(worker)

    def converter_cleanup_for_new_task(self):
        return self._export_ctrl.converter_cleanup_for_new_task()

    def _on_segments_ready(self, files):
        return self._export_ctrl.on_segments_ready(files)

    def _on_export_done(self, success: bool, output_path: str):
        return self._export_ctrl.on_export_done(success, output_path)

    def _on_preview_command(self):
        return self._export_ctrl.on_preview_command()

    def _browse_dir(self):
        return self._export_ctrl.browse_dir()

    def _open_output_dir(self):
        return self._export_ctrl.open_output_dir()

    # ══════════════════════════════════════════════════════
    #  worker 生命周期 / 清理
    # ══════════════════════════════════════════════════════
    def _stop_worker(self, worker, wait_ms: int = 10000):
        return self._registry.stop(worker, wait_ms)

    def _retire_worker(self, worker):
        if worker is None:
            return
        if worker is self._worker:
            self._worker = None
        self._registry.retire(worker)

    def _release_pending_worker(self, worker):
        self._registry.release(worker)

    def wait_pending_workers(self, timeout_ms: int = 2000) -> int:
        """窗口关闭时有界等待仍挂起的 worker（P2 GUI #9）。"""
        return self._registry.wait_pending(timeout_ms)

    def _stop_preview_workers(self):
        """停止选段/视频池的后台探测线程（按源登记的 dict + 信息 worker 队列）。"""
        workers = []
        workers.extend(self._sprite_workers.values())
        workers.extend(self._keyframe_workers.values())
        workers.extend(self._streams_workers.values())
        workers.extend(self._info_workers)
        self._sprite_workers.clear()
        self._keyframe_workers.clear()
        self._streams_workers.clear()
        self._info_workers = []
        self._info_queue = []
        self._active_info_paths.clear()
        self._info_worker = None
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
        # 兜底：未登记到 _sprite_roots 的缓存条目也要清掉临时目录
        for index in self._sprites_by_source.values():
            root = getattr(index, 'root', '')
            if root:
                roots.append(root)
        self._sprite_roots = []
        self._sprites_root = ''
        for root in dict.fromkeys(roots):
            cleanup_sprites(root)
        self._sprites_by_source.clear()
        self._sprite_stamps.clear()
        if self._sequence.clips:
            self._refresh_timeline()
        else:
            self.timeline.set_sprites(None)

    def _prune_source_caches(self):
        """清理既不在视频池也不在时间轴里的源缓存（避免 dict / 临时目录堆积）。"""
        try:
            pool = set(self.media_pool.paths())
        except (AttributeError, TypeError, RuntimeError):
            pool = set()
        active = set(pool) | {clip.source for clip in self._sequence.clips}
        for source in list(self._sprites_by_source):
            if source not in active:
                self._drop_sprite(source)
        for cache in (self._keyframes_by_source, self._streams_by_source,
                      self._pool_info, self._pool_stamps):
            for source in list(cache):
                if source not in active:
                    cache.pop(source, None)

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
        self._crop_ctrl.shutdown()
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
