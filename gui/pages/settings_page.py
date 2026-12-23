"""设置页（外观 / 窗口 / 性能 / 预览 / 文件与历史）。

独立设置页面（侧边栏左下角「设置」入口），集中管理原本散落在
「关于」对话框、侧边栏主题按钮与 ``history/settings.json`` 里的偏好：

* 外观：主题（浅色 / 深色，和左下角快捷按钮双向同步）、动画效果；
* 自定义背景：背景图片、是否启用、透明度、模糊、柔和遮罩与填充方式；
* 窗口：关闭到系统托盘；
* 性能：GPU 硬件加速总开关（各转换页 / 剪辑导出 / 批量统一生效）；
* 预览：画质档位（原画 / 标准 / 流畅 / 智能代理）、代理缓存策略与清理、
  libmpv 运行库状态；
* 文件与历史：默认输出目录、历史记录保留上限、清空历史。

页面只负责读写 :class:`core.app_settings.AppSettings` 并发信号；真正把设置
应用到转换页 / 剪辑页 / 主窗口的工作由 ``MainWindow`` 完成，避免页面之间
互相引用。
"""
import logging
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QImageReader
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from core import preview_quality
from core import proxy_cache
from core.app_settings import (
    BACKGROUND_FITS, MAX_BACKGROUND_BLUR, MAX_BACKGROUND_DIM,
    MAX_BACKGROUND_OPACITY, MAX_HISTORY_LIMIT, MIN_BACKGROUND_BLUR,
    MIN_BACKGROUND_DIM, MIN_BACKGROUND_OPACITY, MIN_HISTORY_LIMIT, AppSettings,
)
from core.preview_pipeline import PreviewPipeline
from gui import design as D
from gui.helpers import escape_rich_text
from gui.theme import get_theme
from gui.widgets.card import Card, PageHeader, field_label
from gui.widgets.responsive import FieldRow

logger = logging.getLogger('MediaConverter')

#: 动画效果档位（值 → 中文标签）
_MOTION_ITEMS = (
    ('system', '跟随系统'),
    ('on', '始终开启'),
    ('off', '始终关闭'),
)
#: 代理缓存策略（值 → 中文标签）
_CACHE_ITEMS = (
    ('lru', '持久缓存（LRU，默认，最多 2GB）'),
    ('off', '不缓存（离开片段后删除）'),
)
#: 主题（值 → 中文标签）
_THEME_ITEMS = (
    ('light', '浅色'),
    ('dark', '深色'),
)
#: 背景填充方式（值 → 中文标签）
_BACKGROUND_FIT_ITEMS = (
    ('cover', '铺满（裁剪多余部分）'),
    ('contain', '完整显示（四周留边）'),
    ('stretch', '拉伸铺满'),
)

#: 背景滑条写盘 / 重绘防抖间隔（ms）：松手或停顿后统一保存一次
_BACKGROUND_DEBOUNCE_MS = 160


class _StatsWorker(QThread):
    """后台统计代理缓存占用与历史条数（避免 showEvent 在 GUI 线程扫目录 / 解析 JSON）"""

    done = pyqtSignal(object, object)

    def __init__(self, history=None, parent=None):
        super().__init__(parent)
        self._history = history

    def run(self):
        cache_bytes = None
        try:
            cache_bytes = proxy_cache.total_bytes()
        except OSError as exc:
            logger.debug("读取代理缓存大小失败: %s", exc)
        count = None
        if self._history is not None:
            try:
                count = len(self._history.load_history())
            except (OSError, ValueError) as exc:
                logger.debug("读取历史条数失败: %s", exc)
                count = 0
        self.done.emit(cache_bytes, count)


def _format_bytes(size: int) -> str:
    """把字节数转成人类可读（B / KB / MB / GB）。"""
    value = max(0.0, float(size or 0))
    for unit in ('B', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            if unit == 'B':
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} GB"


class SettingsPage(QWidget):
    """设置页（独立 QWidget，由主窗口 stack 持有）。"""

    status_message = pyqtSignal(str)
    theme_selected = pyqtSignal(str)
    motion_changed = pyqtSignal(str)
    tray_setting_changed = pyqtSignal(bool)
    hardware_acceleration_changed = pyqtSignal(bool)
    preview_quality_changed = pyqtSignal(str)
    proxy_cache_mode_changed = pyqtSignal(str)
    default_output_dir_changed = pyqtSignal(str)
    history_limit_changed = pyqtSignal(int)
    history_cleared = pyqtSignal()
    background_changed = pyqtSignal()

    def __init__(self, app_settings: AppSettings, theme_mgr=None,
                 history_manager=None, parent=None):
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._settings = app_settings or AppSettings.load()
        self._theme_mgr = theme_mgr
        self._history = history_manager
        self._syncing = False
        self._gpu_available = False
        self._gpu_name = ''
        self._gpu_status = None
        # 背景滑条：内存值立即更新（主窗口可实时预览），写盘与重绘信号防抖
        self._background_dirty = False
        self._background_timer = QTimer(self)
        self._background_timer.setSingleShot(True)
        self._background_timer.setInterval(_BACKGROUND_DEBOUNCE_MS)
        self._background_timer.timeout.connect(self._flush_background_change)
        # 缓存 / 历史统计：后台线程计算结果；None = 尚未统计
        self._cache_bytes = None
        self._history_count = None
        self._stats_worker = None
        self._init_ui()
        self.refresh()

    # ══════════════════════════════════════════════════════
    #  UI
    # ══════════════════════════════════════════════════════
    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll, 1)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(D.PAGE_MARGIN, D.PAGE_MARGIN,
                                       D.PAGE_MARGIN, D.SPACE_LG)
        body_layout.setSpacing(D.CARD_SPACING)

        self.header = PageHeader(
            "设置", "外观 / 背景 / 窗口 / 性能 / 预览 / 文件与历史；修改立即生效")
        body_layout.addWidget(self.header)

        body_layout.addWidget(self._build_appearance_card())
        body_layout.addWidget(self._build_background_card())
        body_layout.addWidget(self._build_window_card())
        body_layout.addWidget(self._build_performance_card())
        body_layout.addWidget(self._build_preview_card())
        body_layout.addWidget(self._build_file_history_card())
        body_layout.addStretch()
        scroll.setWidget(body)
        self._scroll = scroll

    # ── 外观 ──
    def _build_appearance_card(self) -> Card:
        card = Card("外观", "主题与动画")
        self.combo_theme = QComboBox()
        for value, label in _THEME_ITEMS:
            self.combo_theme.addItem(label, value)
        self.combo_theme.setMinimumWidth(D.INPUT_MIN_W * 2)
        self.combo_theme.currentIndexChanged.connect(self._on_theme_changed)
        card.add(FieldRow(field_label("主题"), self.combo_theme))

        self.combo_motion = QComboBox()
        for value, label in _MOTION_ITEMS:
            self.combo_motion.addItem(label, value)
        self.combo_motion.setMinimumWidth(D.INPUT_MIN_W * 2)
        self.combo_motion.setToolTip(
            "控制页面切换 / 折叠等界面动画；「跟随系统」读取 Windows 的"
            "「设置 → 辅助功能 → 动画效果」")
        self.combo_motion.currentIndexChanged.connect(self._on_motion_changed)
        card.add(FieldRow(field_label("动画效果"), self.combo_motion))

        hint = QLabel("左下角的主题快捷按钮与本设置双向同步。")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        card.add(hint)
        return card

    # ── 自定义背景 ──
    def _build_background_card(self) -> Card:
        card = Card("自定义背景", "壁纸 / 透明度 / 模糊 / 遮罩")
        self.chk_background = QCheckBox("启用自定义背景图片")
        self.chk_background.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_background.setToolTip(
            "启用后会显示壁纸，并把页面 / 卡片切换为半透明表面；"
            "选择图片后会自动启用。")
        self.chk_background.toggled.connect(
            lambda _checked: self._on_background_changed(immediate=True))
        card.add(self.chk_background)

        self.label_background = QLabel("未选择图片")
        self.label_background.setObjectName("dialogHint")
        self.label_background.setWordWrap(True)
        self.label_background.setTextFormat(Qt.TextFormat.PlainText)
        card.add(self.label_background)

        buttons = QWidget()
        button_row = QHBoxLayout(buttons)
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(D.SPACE_SM)
        self.btn_background_pick = QPushButton("选择图片…")
        self.btn_background_pick.setCursor(Qt.CursorShape.PointingHandCursor)
        D.apply_control_height(self.btn_background_pick, D.H_BUTTON)
        self.btn_background_pick.clicked.connect(self._on_pick_background)
        button_row.addWidget(self.btn_background_pick)
        self.btn_background_clear = QPushButton("清除背景")
        self.btn_background_clear.setObjectName("ghostBtn")
        self.btn_background_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        D.apply_control_height(self.btn_background_clear, D.H_BUTTON)
        self.btn_background_clear.clicked.connect(self._on_clear_background)
        button_row.addWidget(self.btn_background_clear)
        button_row.addStretch(1)
        card.add(buttons)

        self.slider_background_opacity, self.label_background_opacity = (
            self._add_background_slider(
                card, "图片透明度",
                MIN_BACKGROUND_OPACITY, MAX_BACKGROUND_OPACITY, "%",
                self._settings.background_opacity,
                "0% = 完全隐藏，100% = 完整显示背景图片"))
        self.slider_background_blur, self.label_background_blur = (
            self._add_background_slider(
                card, "背景模糊",
                MIN_BACKGROUND_BLUR, MAX_BACKGROUND_BLUR, " px",
                self._settings.background_blur,
                "模糊壁纸细节，降低与前景文字的视觉竞争（0–30 px）"))
        self.slider_background_dim, self.label_background_dim = (
            self._add_background_slider(
                card, "柔和遮罩",
                MIN_BACKGROUND_DIM, MAX_BACKGROUND_DIM, "%",
                self._settings.background_dim,
                "在壁纸上叠一层当前主题的底色，数值越高内容越清晰（0–80%）"))

        self.combo_background_fit = QComboBox()
        for value, text in _BACKGROUND_FIT_ITEMS:
            self.combo_background_fit.addItem(text, value)
        self.combo_background_fit.setMinimumWidth(D.INPUT_MIN_W * 4)
        self.combo_background_fit.currentIndexChanged.connect(
            lambda _index: self._on_background_changed(immediate=True))
        card.add(FieldRow(field_label("填充方式"), self.combo_background_fit))

        hint = QLabel(
            "支持 JPG / PNG / WEBP / BMP / GIF；设置立即生效并保存。"
            "建议用 16:9 或更高分辨率的横图。")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        card.add(hint)
        return card

    def _add_background_slider(self, card: Card, title: str,
                               minimum: int, maximum: int, suffix: str,
                               value: int, tooltip: str):
        host = QWidget()
        layout = QHBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(D.SPACE_SM)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(minimum, maximum)
        slider.setValue(int(value))
        slider.setMinimumWidth(180)
        slider.setToolTip(tooltip)
        slider.valueChanged.connect(self._on_background_changed)
        slider.sliderReleased.connect(self._flush_background_change)
        layout.addWidget(slider, 1)
        label = QLabel(f"{int(value)}{suffix}")
        label.setObjectName("dialogHint")
        label.setMinimumWidth(52)
        label.setAlignment(Qt.AlignmentFlag.AlignRight |
                           Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(label)
        card.add(FieldRow(field_label(title), host))
        return slider, label

    # ── 窗口 ──
    def _build_window_card(self) -> Card:
        card = Card("窗口", "系统托盘")
        self.chk_close_to_tray = QCheckBox("关闭窗口时缩小到系统托盘")
        self.chk_close_to_tray.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_close_to_tray.setToolTip(
            "默认开启：点窗口关闭按钮后程序收进托盘继续运行，双击托盘图标恢复；"
            "取消勾选则关闭即退出。部分 Linux 桌面没有托盘时会直接退出。")
        self.chk_close_to_tray.toggled.connect(self._on_tray_changed)
        card.add(self.chk_close_to_tray)

        hint = QLabel(
            "首次关闭时若尚未选择，会先询问「缩小到托盘 / 直接关闭」并记住选择。")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        card.add(hint)
        return card

    # ── 性能 ──
    def _build_performance_card(self) -> Card:
        card = Card("性能", "GPU 硬件加速")

        self.chk_hardware = QCheckBox("启用硬件加速（GPU 编码）")
        self.chk_hardware.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_hardware.setToolTip(
            "检测到可用显卡时使用 GPU 编码，显著提升转换速度；"
            "关闭后所有转换 / 剪辑导出统一使用 CPU。"
            "未检测到可用 GPU 时会自动回退 CPU。")
        self.chk_hardware.toggled.connect(self._on_hardware_changed)
        card.add(self.chk_hardware)

        self.label_hardware = QLabel("硬件加速：检测中…")
        self.label_hardware.setObjectName("dialogHint")
        self.label_hardware.setWordWrap(True)
        card.add(self.label_hardware)

        hint = QLabel(
            "该开关统一控制转换页、批量转换与剪辑导出的 GPU 编码；"
            "码率控制 / lookahead 等编码器细节仍在各页参数中调整。")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        card.add(hint)
        return card

    # ── 预览 ──
    def _build_preview_card(self) -> Card:
        card = Card("预览", "画质 / 代理缓存 / 运行库")

        self.combo_quality = QComboBox()
        for value in preview_quality.QUALITY_VALUES:
            self.combo_quality.addItem(
                preview_quality.QUALITY_LABELS.get(value, value), value)
        self.combo_quality.setMinimumWidth(D.INPUT_MIN_W * 3)
        self.combo_quality.setToolTip(
            "原画：源画质优先；标准：降低 GPU 缩放与后处理；"
            "流畅：实时降到 720p；智能代理：≤1080p 走流畅，"
            ">1080p 在后台生成 720p 代理（导出始终用原片）。")
        self.combo_quality.currentIndexChanged.connect(
            self._on_preview_quality_changed)
        card.add(FieldRow(field_label("画质档位"), self.combo_quality))

        self.combo_cache = QComboBox()
        for value, label in _CACHE_ITEMS:
            self.combo_cache.addItem(label, value)
        self.combo_cache.setMinimumWidth(D.INPUT_MIN_W * 3)
        self.combo_cache.currentIndexChanged.connect(
            self._on_cache_mode_changed)
        card.add(FieldRow(field_label("代理缓存"), self.combo_cache))

        self.label_cache = QLabel("代理缓存：—")
        self.label_cache.setObjectName("dialogHint")
        self.label_cache.setWordWrap(True)
        card.add(self.label_cache)

        self.label_libmpv = QLabel("预览运行库：—")
        self.label_libmpv.setObjectName("dialogHint")
        self.label_libmpv.setWordWrap(True)
        card.add(self.label_libmpv)

        action_row = QWidget()
        row = QHBoxLayout(action_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(D.SPACE_SM)
        self.btn_clear_cache = QPushButton("清理预览缓存")
        self.btn_clear_cache.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_clear_cache, D.H_BUTTON)
        self.btn_clear_cache.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_cache.clicked.connect(self._on_clear_cache)
        row.addWidget(self.btn_clear_cache)
        row.addStretch()
        card.add(action_row)
        return card

    # ── 文件与历史 ──
    def _build_file_history_card(self) -> Card:
        card = Card("文件与历史", "默认输出目录 / 历史记录")

        self.input_output_dir = QLineEdit()
        self.input_output_dir.setPlaceholderText("留空 = 与源文件同目录")
        self.input_output_dir.setMinimumWidth(D.INPUT_MIN_W * 4)
        self.input_output_dir.setToolTip(
            "仅作为转换页 / 剪辑导出的初始目录，单次任务仍可修改；"
            "留空表示与源文件同目录。")
        self.input_output_dir.editingFinished.connect(
            self._on_output_dir_edited)
        self.btn_browse_dir = QPushButton("浏览")
        D.apply_control_height(self.btn_browse_dir, D.H_BUTTON)
        self.btn_browse_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse_dir.clicked.connect(self._on_browse_output_dir)
        self.btn_reset_dir = QPushButton("恢复默认")
        D.apply_control_height(self.btn_reset_dir, D.H_BUTTON)
        self.btn_reset_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_dir.clicked.connect(self._on_reset_output_dir)
        card.add(FieldRow(field_label("默认输出目录"),
                          self.input_output_dir, self.btn_browse_dir,
                          self.btn_reset_dir, stretches=[1, 0, 0]))

        self.spin_history_limit = QSpinBox()
        self.spin_history_limit.setRange(MIN_HISTORY_LIMIT, MAX_HISTORY_LIMIT)
        self.spin_history_limit.setMinimumWidth(D.INPUT_MIN_W)
        self.spin_history_limit.setToolTip(
            "只保留最近 N 条历史记录；调小后会立即裁剪。")
        self.spin_history_limit.valueChanged.connect(
            self._on_history_limit_changed)
        self.label_history_count = QLabel("当前记录：—")
        self.label_history_count.setObjectName("dialogHint")
        card.add(FieldRow(field_label("历史保留"), self.spin_history_limit,
                          self.label_history_count, stretches=[0, 1]))

        self.btn_clear_history = QPushButton("清空历史记录")
        self.btn_clear_history.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_clear_history, D.H_BUTTON)
        self.btn_clear_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_history.clicked.connect(self._on_clear_history)
        clear_row = QWidget()
        clear_layout = QHBoxLayout(clear_row)
        clear_layout.setContentsMargins(0, 0, 0, 0)
        clear_layout.setSpacing(D.SPACE_SM)
        clear_layout.addWidget(self.btn_clear_history)
        clear_layout.addStretch()
        card.add(clear_row)
        return card

    # ══════════════════════════════════════════════════════
    #  刷新 / 应用
    # ══════════════════════════════════════════════════════
    def refresh(self):
        """从当前设置 / 主题 / 历史 / 缓存重新填充控件（不触发保存）。"""
        self._syncing = True
        try:
            current_theme = (getattr(self._theme_mgr, 'current', 'light')
                             if self._theme_mgr is not None else 'light')
            self._select_data(self.combo_theme, current_theme)
            self._select_data(self.combo_motion, self._settings.motion_mode)
            self.chk_background.setChecked(
                bool(self._settings.background_enabled)
                and bool(self._settings.background_image))
            self._select_data(
                self.combo_background_fit,
                self._settings.background_fit or 'cover')
            self.slider_background_opacity.setValue(
                int(self._settings.background_opacity))
            self.slider_background_blur.setValue(
                int(self._settings.background_blur))
            self.slider_background_dim.setValue(
                int(self._settings.background_dim))
            self._refresh_background_ui()
            self.chk_close_to_tray.setChecked(bool(self._settings.close_to_tray))
            self.chk_hardware.setChecked(
                bool(self._settings.hardware_acceleration))
            self._refresh_hardware_label()
            self._select_data(self.combo_quality,
                              preview_quality.normalize_quality(
                                  self._settings.preview_quality))
            self._select_data(self.combo_cache,
                              self._settings.proxy_cache_mode)
            self.input_output_dir.setText(self._settings.default_output_dir)
            self.spin_history_limit.setValue(int(self._settings.history_limit))
            self._render_stats_labels()
        finally:
            self._syncing = False
        if self.isVisible():
            self._request_stats()

    def set_theme(self, name: str):
        """外部切换主题后同步下拉框（不发信号，避免环回）。"""
        self._syncing = True
        try:
            self._select_data(self.combo_theme, name)
        finally:
            self._syncing = False

    @staticmethod
    def _select_data(combo: QComboBox, value: str):
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _refresh_cache_label(self):
        """用缓存值刷新缓存标签（不扫目录；真实统计由后台线程完成）。"""
        self._render_stats_labels()

    def _refresh_history_label(self):
        """用缓存值刷新历史条数（不解析 JSON；真实统计由后台线程完成）。"""
        self._render_stats_labels()

    def _render_stats_labels(self):
        if self._cache_bytes is None:
            self.label_cache.setText("代理缓存：统计中…")
        else:
            self.label_cache.setText(
                f"代理缓存：{_format_bytes(int(self._cache_bytes))}（上限 2GB）")
        if self._history is None:
            self.label_history_count.setText("当前记录：—")
        elif self._history_count is None:
            self.label_history_count.setText("当前记录：统计中…")
        else:
            self.label_history_count.setText(
                f"当前记录：{int(self._history_count)} 条")

    def _request_stats(self):
        """异步统计缓存占用与历史条数（同一时刻只跑一个后台线程）。"""
        if self._stats_worker is not None:
            return
        worker = _StatsWorker(self._history, self)
        worker.done.connect(self._on_stats_ready)
        worker.finished.connect(self._on_stats_finished)
        self._stats_worker = worker
        worker.start()

    def _on_stats_ready(self, cache_bytes, history_count):
        self._cache_bytes = cache_bytes
        if history_count is not None:
            self._history_count = history_count
        self._render_stats_labels()

    def _on_stats_finished(self):
        worker = self._stats_worker
        self._stats_worker = None
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def cleanup(self):
        """窗口关闭：停掉后台统计线程（不 terminate，等原生 finished）。"""
        timer = getattr(self, '_background_timer', None)
        if timer is not None:
            timer.stop()
        worker = self._stats_worker
        self._stats_worker = None
        if worker is None:
            return
        try:
            worker.done.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            if worker.isRunning():
                worker.requestInterruption()
                if worker.wait(1000):
                    worker.deleteLater()
                else:
                    worker.finished.connect(worker.deleteLater)
            else:
                worker.deleteLater()
        except RuntimeError:
            pass

    def _refresh_libmpv_label(self):
        if PreviewPipeline.available():
            self.label_libmpv.setText("预览运行库：libmpv 可用（原生解码预览）")
        else:
            self.label_libmpv.setText(
                "预览运行库：未找到 libmpv，剪辑预览将自动降级"
                "（编辑 / 导出不受影响）")

    # ── 硬件加速状态 ──
    def set_gpu_available(self, available: bool, gpu_name: str = '',
                          gpu_type: str = ''):
        """主窗口显卡检测结果 → 刷新「性能」卡说明。"""
        self._gpu_available = bool(available)
        self._gpu_name = gpu_name or gpu_type or ''
        self._refresh_hardware_label()

    def set_gpu_status(self, status):
        """接收 ``core.ffmpeg.GPUStatus``（可能为 None），展示型号 / 原因。"""
        if status is None:
            return
        usable = getattr(status, 'usable', False)
        if not isinstance(usable, bool):
            return
        self._gpu_status = status
        self._gpu_available = usable
        self._gpu_name = (getattr(status, 'hardware_name', '')
                          or getattr(status, 'hardware_type', '') or '')
        self._refresh_hardware_label()

    def _refresh_hardware_label(self):
        if not self._settings.hardware_acceleration:
            text = "硬件加速：已关闭（转换 / 剪辑导出统一使用 CPU 编码）"
        elif self._gpu_available:
            text = f"硬件加速：已启用（{self._gpu_name or 'GPU 编码'}）"
        else:
            status = self._gpu_status
            detail = ''
            if status is not None:
                detail = (str(getattr(status, 'message', '') or '').splitlines()[0]
                          if getattr(status, 'message', None) else '')
                if not detail:
                    detail = str(getattr(status, 'reason', '') or '')
            text = ("硬件加速：未启用（" + detail + "，使用 CPU）"
                    if detail else
                    "硬件加速：未检测到可用 GPU，使用 CPU；检测到后会自动启用")
        self.label_hardware.setText(text)

    def _on_hardware_changed(self, checked: bool):
        if self._syncing:
            return
        self._settings.set_hardware_acceleration(bool(checked))
        self._refresh_hardware_label()
        self.hardware_acceleration_changed.emit(bool(checked))
        self.status_message.emit(
            "硬件加速：已开启" if checked else "硬件加速：已关闭（CPU 编码）")

    def showEvent(self, event):  # noqa: N802 - Qt 接口
        super().showEvent(event)
        self.refresh()
        self._refresh_libmpv_label()
        # 缓存占用 / 历史条数走后台线程，showEvent 不再在 GUI 线程扫目录 / 解析 JSON
        self._request_stats()

    # ══════════════════════════════════════════════════════
    #  信号处理
    # ══════════════════════════════════════════════════════
    def _on_theme_changed(self, _index: int):
        if self._syncing:
            return
        name = self.combo_theme.currentData()
        if not name:
            return
        self.theme_selected.emit(str(name))

    # ── 自定义背景 ──
    def _refresh_background_ui(self):
        path = self._settings.background_image
        exists = bool(path) and Path(path).is_file()
        if not path:
            text = "未选择图片"
        elif exists:
            text = Path(path).name
        else:
            text = f"{Path(path).name}（文件不存在）"
        self.label_background.setText(text)
        # 路径是用户可控文本：tooltip 默认按富文本解析，转义避免被当标签
        self.label_background.setToolTip(escape_rich_text(path))
        self.chk_background.setEnabled(exists)
        self.btn_background_clear.setEnabled(bool(path))
        for widget in (self.slider_background_opacity,
                       self.slider_background_blur,
                       self.slider_background_dim,
                       self.combo_background_fit):
            widget.setEnabled(exists)
        self.label_background_opacity.setText(
            f"{self.slider_background_opacity.value()}%")
        self.label_background_blur.setText(
            f"{self.slider_background_blur.value()} px")
        self.label_background_dim.setText(
            f"{self.slider_background_dim.value()}%")

    def _apply_background_values_in_memory(self):
        """把界面值写入内存中的 AppSettings（不落盘；盘由防抖/立即路径统一写）。"""
        fit = self.combo_background_fit.currentData() or 'cover'
        if fit not in BACKGROUND_FITS:
            fit = 'cover'
        settings = self._settings
        settings.background_enabled = self.chk_background.isChecked()
        settings.background_opacity = self.slider_background_opacity.value()
        settings.background_blur = self.slider_background_blur.value()
        settings.background_dim = self.slider_background_dim.value()
        settings.background_fit = str(fit)

    def _flush_background_change(self):
        """把防抖合并后的背景改动落盘并通知主窗口重绘（松手 / 停顿后触发）。"""
        timer = getattr(self, '_background_timer', None)
        if timer is not None:
            timer.stop()
        if not self._background_dirty:
            return
        self._background_dirty = False
        if self._syncing:
            return
        fit = self.combo_background_fit.currentData() or 'cover'
        if fit not in BACKGROUND_FITS:
            fit = 'cover'
        self._settings.set_background(
            enabled=self.chk_background.isChecked(),
            opacity=self.slider_background_opacity.value(),
            blur=self.slider_background_blur.value(),
            dim=self.slider_background_dim.value(),
            fit=str(fit))
        self.background_changed.emit()
        self.status_message.emit("自定义背景已更新")

    def _on_background_changed(self, *_args, immediate: bool = False):
        self._refresh_background_ui()
        if self._syncing:
            return
        # 内存值立即更新（MainWindow 触发重绘时读到的是最新值）；写盘与
        # background_changed 合并到停顿 160ms / 松手后，避免每 tick 原子写盘 +
        # 整窗模糊重建。
        self._apply_background_values_in_memory()
        self._background_dirty = True
        if immediate:
            self._flush_background_change()
        else:
            self._background_timer.start()

    def _on_pick_background(self):
        current = self._settings.background_image
        start = (str(Path(current).expanduser().parent)
                 if current else str(Path.home()))
        path, _filter = QFileDialog.getOpenFileName(
            self, "选择背景图片", start,
            "图片文件 (*.jpg *.jpeg *.png *.webp *.bmp *.gif);;所有文件 (*)")
        if not path:
            return
        reader = QImageReader(path)
        if not reader.canRead():
            QMessageBox.warning(
                self, "无法读取图片",
                escape_rich_text(
                    f"无法读取这张图片：\n{path}\n{reader.errorString()}"))
            return
        self._settings.set_background(enabled=True, image=path)
        self.refresh()
        self.background_changed.emit()
        self.status_message.emit(f"背景图片已选择：{Path(path).name}")

    def _on_clear_background(self):
        self._settings.set_background(enabled=False, image='')
        self.refresh()
        self.background_changed.emit()
        self.status_message.emit("自定义背景已清除")

    def _on_motion_changed(self, _index: int):
        if self._syncing:
            return
        mode = self.combo_motion.currentData() or 'system'
        self._settings.set_motion_mode(str(mode))
        self.motion_changed.emit(str(mode))

    def _on_tray_changed(self, checked: bool):
        if self._syncing:
            return
        self._settings.set_close_to_tray(bool(checked))
        self.tray_setting_changed.emit(bool(checked))

    def _on_preview_quality_changed(self, _index: int):
        if self._syncing:
            return
        quality = self.combo_quality.currentData() or preview_quality.DEFAULT_QUALITY
        self._settings.set_preview_quality(str(quality))
        self.preview_quality_changed.emit(str(quality))
        self.status_message.emit(
            f"预览画质已切换：{self.combo_quality.currentText()}")

    def _on_cache_mode_changed(self, _index: int):
        if self._syncing:
            return
        mode = self.combo_cache.currentData() or 'lru'
        self._settings.set_proxy_cache_mode(str(mode))
        self.proxy_cache_mode_changed.emit(str(mode))
        self._refresh_cache_label()

    def _on_clear_cache(self):
        try:
            freed = proxy_cache.clear()
        except OSError as exc:
            self.status_message.emit(f"清理预览缓存失败：{exc}")
            return
        self._cache_bytes = 0
        self._refresh_cache_label()
        self.status_message.emit(f"已清理预览缓存（{_format_bytes(freed)}）")

    def _on_output_dir_edited(self):
        if self._syncing:
            return
        self._apply_output_dir(self.input_output_dir.text().strip())

    def _on_browse_output_dir(self):
        directory = QFileDialog.getExistingDirectory(
            self, "选择默认输出目录",
            self.input_output_dir.text().strip() or str(Path.home()))
        if directory:
            self.input_output_dir.setText(directory)
            self._apply_output_dir(directory)

    def _on_reset_output_dir(self):
        self.input_output_dir.clear()
        self._apply_output_dir('')

    def _apply_output_dir(self, directory: str):
        self._settings.set_default_output_dir(directory)
        self.default_output_dir_changed.emit(directory)
        self.status_message.emit(
            "默认输出目录已更新" if directory else "默认输出目录已恢复为「与源文件同目录」")

    def _on_history_limit_changed(self, value: int):
        if self._syncing:
            return
        self._settings.set_history_limit(int(value))
        self.history_limit_changed.emit(int(self._settings.history_limit))
        if self.isVisible():
            self._request_stats()

    def _on_clear_history(self):
        if self._history is None:
            return
        answer = QMessageBox.question(
            self, "清空历史记录",
            "确定清空所有转换历史记录吗？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._history.clear_history()
        except OSError as exc:
            self.status_message.emit(f"清空历史失败：{exc}")
            return
        self._history_count = 0
        self._refresh_history_label()
        self.history_cleared.emit()
        self.status_message.emit("历史记录已清空")

    # ── 测试 / 主窗口用 ──
    def settings(self) -> AppSettings:
        """返回底层设置对象（测试用）。"""
        return self._settings
