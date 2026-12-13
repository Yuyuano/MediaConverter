"""单文件转换页。

布局（v2）
---------
::

    ┌ 页头：标题 + 一句话流程说明 ────────────────── [批量转换] ┐
    ├──────────────────── QSplitter（可拖拽，窄窗口自动上下堆叠）──────┤
    │ 左列（选什么）                          │ 右列（怎么转）          │
    │  ① 源文件  drop zone + 媒体信息          │  ③ 转换参数（内部滚动）  │
    │  ② 输出格式 格式芯片 + 用途说明           │                        │
    │  ③ 输出位置 目录 + 输出文件名预览         │                        │
    ├──────────────────────────────────────────────────────────────────┤
    │ 动作条：状态徽标 · 进度条 · 剩余时间 · 日志开关 · 取消 │ 预览命令 · 开始转换 │
    └──────────────────────────────────────────────────────────────────┘

关键改进：主操作与进度永远固定在底部可见（原来夹在参数卡片中间、进度在页面最底部）；
左右分栏把「输入/输出」与「参数」分开，层级清晰；日志默认折叠、出错自动展开。
"""
import os
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QMessageBox,
    QFileDialog, QComboBox, QSplitter, QScrollArea, QSizePolicy, QDialog,
)
from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtGui import QKeySequence, QShortcut

from core.edit import parse_timecode
from core.options import ConvertOptions
from core.options_builder import merge_options
from core.target_size import MIN_VIDEO_KBPS, target_size_to_bitrate
from core import platform_compat as pc
from gui import design as D
from gui.theme import get_theme
from gui.widgets.card import Card, PageHeader
from gui.widgets.responsive import ResponsiveRow
from gui.widgets.file_drop import FileDropWidget
from gui.widgets.format_selector import FormatSelector
from gui.widgets.param_panel import ParamPanel
from gui.widgets.progress_panel import ProgressPanel
from gui.workers.convert_worker import ConvertWorker
from gui.workers.info_worker import InfoWorker

logger = logging.getLogger('MediaConverter')

_PAGE_META = {
    'video': ("视频转换", "选择文件 → 选择输出格式 → 按需调整参数 → 开始转换"),
    'image': ("图片转换", "选择图片 → 选择输出格式 → 调整质量与尺寸 → 开始转换"),
    'audio': ("音频转换", "选择音频 → 选择输出格式 → 调整编码与码率 → 开始转换"),
}


def _unique_path(path: str) -> str:
    p = Path(path)
    if not p.exists():
        return str(p)
    stem, ext = p.stem, p.suffix
    for i in range(1, 10000):
        cand = p.with_name(f"{stem}_{i}{ext}")
        if not cand.exists():
            return str(cand)
    return str(p)


class ConvertPage(QWidget):
    status_message = pyqtSignal(str)
    conversion_done = pyqtSignal()

    def __init__(self, converter, media_type: str):
        super().__init__()
        self._converter = converter
        self._media_type = media_type
        self._current_file = None
        self._file_info = {}
        self._gpu_status = None
        self._hardware_acceleration = True
        self._worker = None
        self._crop_worker = None
        self._info_worker = None
        self._pending_workers = []
        self._last_output = ''
        self._stacked = False
        self.setObjectName("pageRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._init_ui()
        self._connect_signals()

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

        # ── 页头 ──
        title, subtitle = _PAGE_META.get(self._media_type, _PAGE_META['video'])
        self.header = PageHeader(title, subtitle)
        self.btn_batch = QPushButton("批量转换")
        self.btn_batch.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_batch, D.H_BUTTON)
        self.btn_batch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch.setToolTip("一次转换多个文件（Ctrl+B）")
        self.btn_batch.clicked.connect(self._open_batch)
        self.header.add_action(self.btn_batch)
        body_layout.addWidget(self.header)

        # ── 左右分栏 ──
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(8)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(D.CARD_SPACING)
        src_card = Card("源文件", "支持拖放")
        self.file_drop = FileDropWidget()
        src_card.add(self.file_drop)
        left_layout.addWidget(src_card)

        fmt_card = Card("输出格式")
        self.format_selector = FormatSelector(self._media_type)
        fmt_card.add(self.format_selector)
        left_layout.addWidget(fmt_card)

        out_card = Card("输出位置")
        dir_row = QHBoxLayout()
        dir_row.setSpacing(D.SPACE_SM)
        dir_label = QLabel("目录")
        dir_label.setObjectName("fieldLabel")
        dir_row.addWidget(dir_label)
        self.combo_output = QComboBox()
        self.combo_output.addItem("与源文件同目录")
        self.combo_output.setEditable(True)
        D.apply_control_height(self.combo_output, D.H_INPUT)
        self.combo_output.setMinimumWidth(120)
        self.combo_output.setSizePolicy(QSizePolicy.Policy.Expanding,
                                        QSizePolicy.Policy.Fixed)
        self.combo_output.setToolTip("可直接输入路径，或点击右侧浏览")
        self.combo_output.currentTextChanged.connect(lambda _: self._update_output_preview())
        dir_row.addWidget(self.combo_output, 1)
        self.btn_browse = QPushButton("浏览")
        D.apply_control_height(self.btn_browse, D.H_BUTTON)
        self.btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.btn_browse)
        out_card.add_layout(dir_row)

        self.label_output_preview = QLabel("输出文件名将在选择文件与格式后显示")
        self.label_output_preview.setObjectName("cardHint")
        self.label_output_preview.setWordWrap(True)
        out_card.add(self.label_output_preview)
        left_layout.addWidget(out_card)
        left_layout.addStretch()

        # 左列内容不长，但日志抽屉展开后纵向空间会变紧 —— 用滚动区兜底，
        # 避免卡片被压缩导致内部控件重叠。
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        left_scroll.setViewportMargins(0, 0, 4, 0)
        left_scroll.setWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        param_card = Card("转换参数", "高级项默认收起" if self._media_type == 'video' else "")
        self.param_panel = ParamPanel()
        self.param_panel.set_media_type(self._media_type)
        param_card.body.addWidget(self.param_panel, 1)
        if self._media_type == 'video':
            # 视频参数多、需要内部滚动：卡片撑满右列
            right_layout.addWidget(param_card, 1)
        else:
            # 图片 / 音频参数很少：卡片贴合内容，避免大片空白
            param_card.setSizePolicy(QSizePolicy.Policy.Preferred,
                                     QSizePolicy.Policy.Maximum)
            right_layout.addWidget(param_card, 0)
            right_layout.addStretch(1)
        self.param_card = param_card

        self.splitter.addWidget(left_scroll)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 2)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setSizes([400, 620])
        self._left_col = left_scroll
        self._right_col = right
        left_scroll.setMinimumWidth(240)
        right.setMinimumWidth(360)
        body_layout.addWidget(self.splitter, 1)

        outer.addWidget(body, 1)

        # ── 底部动作条（主操作 + 进度始终可见）──
        self.action_bar = QWidget()
        self.action_bar.setObjectName("actionBar")
        self.action_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar = QVBoxLayout(self.action_bar)
        bar.setContentsMargins(D.PAGE_MARGIN, D.SPACE_MD, D.PAGE_MARGIN, D.SPACE_MD)
        bar.setSpacing(D.SPACE_SM)

        self.progress_panel = ProgressPanel()

        # 按钮组：窄窗口时整组换到进度条下方，不会被挤出容器
        btn_group = QWidget()
        btn_layout = QHBoxLayout(btn_group)
        btn_layout.setContentsMargins(0, 0, 0, 0)
        btn_layout.setSpacing(D.SPACE_SM)
        btn_layout.addStretch()

        self.btn_open_out = QPushButton("打开输出目录")
        self.btn_open_out.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_open_out, D.H_BUTTON)
        self.btn_open_out.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_out.setVisible(False)
        self.btn_open_out.clicked.connect(self._open_output_dir)
        btn_layout.addWidget(self.btn_open_out)

        self.btn_preview = QPushButton("预览命令")
        D.apply_control_height(self.btn_preview, D.H_BUTTON)
        self.btn_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview.setToolTip("查看将要执行的 FFmpeg 命令（Ctrl+P）")
        self.btn_preview.clicked.connect(self._on_preview)
        btn_layout.addWidget(self.btn_preview)

        self.btn_convert = QPushButton("开始转换")
        self.btn_convert.setObjectName("primaryBtn")
        D.apply_control_height(self.btn_convert, D.H_BUTTON_PRIMARY)
        self.btn_convert.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_convert.setToolTip("开始转换当前文件（Ctrl+Enter）")
        self.btn_convert.clicked.connect(self._on_convert)
        btn_layout.addWidget(self.btn_convert)

        self._bar_row = ResponsiveRow([self.progress_panel, btn_group],
                                      stretches=[1, 0], spacing=D.SPACE_LG)
        bar.addWidget(self._bar_row)

        outer.addWidget(self.action_bar)

        self._install_shortcuts()

    def _install_shortcuts(self):
        def bind(sequence: str, slot):
            # macOS 上 Ctrl 由 Qt 映射为 Command；辅助函数会额外注册 Meta 别名，
            # 保证 Cmd+O / Ctrl+O 都能触发
            for seq in D.shortcut_sequences(sequence):
                sc = QShortcut(QKeySequence(seq), self)
                sc.setContext(Qt.ShortcutContext.WindowShortcut)
                sc.activated.connect(slot)

        bind("Ctrl+O", self.file_drop.select_file)
        bind("Ctrl+Return", self._on_convert)
        bind("Ctrl+Enter", self._on_convert)
        bind("Ctrl+P", self._on_preview)
        bind("Ctrl+B", self._open_batch)
        bind("Ctrl+L", self.progress_panel.toggle_log)

    # ══════════════════════════════════════════════════════
    #  响应式 / 主题
    # ══════════════════════════════════════════════════════
    def set_stacked(self, stacked: bool):
        """窄窗口下把左右分栏改为上下堆叠。"""
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self.splitter.setOrientation(
            Qt.Orientation.Vertical if stacked else Qt.Orientation.Horizontal)
        # 堆叠时不再需要列最小宽度（否则会把窗口撑宽）
        self._left_col.setMinimumWidth(0)
        self._right_col.setMinimumWidth(0 if stacked else 360)
        if stacked:
            self.splitter.setSizes([320, 460])
        else:
            self.splitter.setSizes([400, 620])

    def refresh_theme(self):
        """主题切换后刷新图标。"""
        self.file_drop.refresh_icons()
        self.param_panel.refresh_icons()
        self.progress_panel.refresh_icons()

    # ══════════════════════════════════════════════════════
    #  信号
    # ══════════════════════════════════════════════════════
    def _connect_signals(self):
        self.file_drop.file_selected.connect(self._on_file_selected)
        self.file_drop.info_requested.connect(self._on_info_requested)
        self.format_selector.format_changed.connect(self._on_format_changed)
        self.progress_panel.cancel_requested.connect(self._on_cancel)
        self.param_panel.crop_detect_requested.connect(self._on_crop_detect)
        self.param_panel.box_crop_requested.connect(self._on_box_crop)
        self.param_panel.preset_applied.connect(self._on_preset_applied)

    def _browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if d:
            self.combo_output.setCurrentText(d)

    def set_default_output_dir(self, directory: str):
        """应用设置页的「默认输出目录」。

        只作默认值：用户已经在当前页手动改过目录时保留用户选择；留空表示
        「与源文件同目录」。
        """
        target = (directory or '').strip()
        previous = getattr(self, '_default_output_dir', '')
        current = self.combo_output.currentText().strip()
        self._default_output_dir = target
        if target and current and current not in ('与源文件同目录', previous):
            # 用户手动改过：不覆盖；清空默认目录（恢复默认）时仍然回到源目录
            return
        self.combo_output.setCurrentText(target or "与源文件同目录")

    def _update_output_preview(self):
        """输出路径预览：让用户在点「开始转换」前就知道文件会落到哪里。"""
        if not self._current_file:
            self.label_output_preview.setText("输出文件名将在选择文件与格式后显示")
            return
        sel = self.format_selector.selected_format
        ext = sel[0] if sel else None
        suffix = "compressed" if self.param_panel.is_compress_enabled() else "converted"
        if not ext:
            self.label_output_preview.setText("尚未选择输出格式")
            return
        stem = Path(self._current_file).stem
        out_text = self.combo_output.currentText().strip()
        where = out_text if out_text and out_text != "与源文件同目录" else "源文件所在目录"
        self.label_output_preview.setText(f"将保存为：{where} / {stem}_{suffix}.{ext}")

    def _get_output_path(self, input_file: str, suffix: str, ext: str) -> str:
        from core.validators import validate_output_dir
        input_path = Path(input_file)
        out_text = self.combo_output.currentText().strip()
        if out_text and out_text != "与源文件同目录":
            validated = validate_output_dir(out_text)
            if validated:
                output_dir = Path(validated)
                try:
                    output_dir.mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    self.status_message.emit(f"无法创建输出目录，使用源文件目录: {e}")
                    output_dir = input_path.parent
            else:
                self.status_message.emit("无效的输出目录，使用源文件目录")
                output_dir = input_path.parent
        else:
            output_dir = input_path.parent
        return str(output_dir / f"{input_path.stem}_{suffix}.{ext}")

    def _on_file_selected(self, filepath: str):
        if not filepath:
            self._current_file = None
            self._file_info = {}
            self.status_message.emit("已清除选择")
            self.file_drop.set_file_info({})
            self._update_output_preview()
            return
        if self._info_worker and self._info_worker.isRunning():
            try:
                self._info_worker.info_ready.disconnect()
            except (TypeError, RuntimeError):
                pass
            self._stop_worker(self._info_worker, 3000)
        self._current_file = filepath
        self._file_info = {}
        self.file_drop.set_file_info({})
        self._info_worker = InfoWorker(self._converter, filepath)
        self._info_worker.info_ready.connect(self._on_info_ready)
        self._info_worker.finished.connect(self._info_worker.deleteLater)
        self._info_worker.start()
        self.status_message.emit("加载文件信息...")
        self._update_output_preview()

    def _on_info_ready(self, filepath: str, info: dict):
        if filepath != self._current_file:
            return
        self._info_worker = None
        if info and info.get('valid'):
            self._file_info = info
            self.file_drop.set_file_info(info)
            self.status_message.emit(f"已选择: {Path(self._current_file).name}")
        else:
            self.file_drop.set_file_info({})
            self.status_message.emit("无法读取文件信息")

    def _on_info_requested(self, filepath: str):
        from gui.dialogs.info_dialog import InfoDialog
        dlg = InfoDialog(self._converter, filepath, self)
        dlg.exec()

    def _on_format_changed(self, fmt: str, media_type: str):
        self.param_panel.set_output_format(fmt if media_type == self._media_type else '')
        if fmt:
            self.status_message.emit(f"输出格式: {fmt.upper()} ({media_type})")
        else:
            self.status_message.emit("未选择输出格式")
        self._update_output_preview()

    def _on_preset_applied(self, record: dict):
        """预设应用后同步输出格式（参数本身已由 ParamPanel 写入控件）。"""
        if record.get('media_type') != self._media_type:
            return
        fmt = str(record.get('format') or '')
        if fmt:
            self.format_selector.select_format(fmt)
        self.status_message.emit(f"已应用预设: {record.get('name', '')}")

    def _on_crop_detect(self, _media_type: str):
        if not self._current_file:
            QMessageBox.warning(self, "提示", "请先选择文件")
            self.param_panel.set_crop_error()
            return
        if hasattr(self, '_crop_worker') and self._crop_worker and self._crop_worker.isRunning():
            return
        from gui.workers.crop_worker import CropWorker
        self._crop_worker = CropWorker(self._converter, self._current_file)
        self._crop_worker.crop_ready.connect(self._on_crop_ready)
        self._crop_worker.finished.connect(self._crop_worker.deleteLater)
        self._crop_worker.start()

    def _current_position(self) -> float:
        """视频框选截帧位置：优先取「片段截取」里的起始时间（解析失败按 0）。"""
        text = self.param_panel.input_start.text().strip()
        if not text:
            return 0.0
        value = parse_timecode(text)
        return value if value is not None else 0.0

    def _on_box_crop(self, media_type: str):
        """「框选裁剪」：在当前文件上框选，应用后回填数值框。"""
        if not self._current_file:
            QMessageBox.warning(self, "提示", "请先选择文件")
            return
        media_type = media_type if media_type in ('video', 'image') else self._media_type
        crop = None
        cw = self.param_panel.spin_crop_w.value()
        ch = self.param_panel.spin_crop_h.value()
        if cw > 0 and ch > 0:
            crop = (self.param_panel.spin_crop_x.value(),
                    self.param_panel.spin_crop_y.value(), cw, ch)
        position = self._current_position() if media_type == 'video' else 0.0
        from gui.dialogs.crop_dialog import CropDialog
        dialog = CropDialog(self._converter, self._current_file, media_type,
                            crop, position, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.result_crop()
        if not result:
            return
        x, y, w, h = result
        self.param_panel.set_crop_result(w, h, x, y)
        self.status_message.emit(f"已应用框选裁剪: {w}×{h}+{x}+{y}")

    def _on_crop_ready(self, result: dict):
        self._crop_worker = None
        if result:
            self.param_panel.set_crop_result(result['w'], result['h'], result['x'], result['y'])
            self.status_message.emit(f"检测到裁剪: {result['w']}×{result['h']}+{result['x']}+{result['y']}")
        else:
            self.param_panel.set_crop_error()
            self.status_message.emit("未检测到黑边或检测失败")

    def _get_options(self, sel=None, with_baseline: bool = True) -> ConvertOptions:
        """收集本页参数。

        Args:
            sel: ``(输出格式, 媒体类型)``。给出时把 core 为该格式准备的默认参数
                作为基线合并进来，使单文件页与批量对话框 / TUI 的结果一致。
            with_baseline: 智能压缩路径传 ``False`` —— 它按目标大小自行反推码率，
                不需要格式默认值（否则会与反推出来的码率冲突）。
        """
        opts = self.param_panel.get_options()
        if with_baseline and sel:
            fmt, media_type = sel
            try:
                baseline = self._converter.get_default_opts(fmt, media_type)
            except (AttributeError, TypeError, ValueError):
                baseline = None
            if baseline is not None:
                opts = merge_options(baseline, opts)
        out_text = self.combo_output.currentText().strip()
        if out_text and out_text != "与源文件同目录":
            opts.output_dir = out_text
        return opts

    def _build_compress_options(self) -> ConvertOptions | None:
        """构建智能压缩参数（预览与执行共用，保证「预览命令 == 实际执行的命令」）。

        按目标大小反推视频码率，再覆盖音频码率与编码预设。**不注入格式默认
        基线**（``with_baseline=False``），否则基线里的 ``quality`` 会与
        ``-b:v`` 打架。无法获取时长时提示用户并返回 ``None``。
        """
        opts = self._get_options(with_baseline=False)
        target_mb = self.param_panel.get_compress_target_mb()
        info = self._file_info or self._converter.get_info(self._current_file)
        try:
            duration = float(info.get('duration', 0) or 0)
        except (ValueError, TypeError):
            duration = 0
        if duration == 0:
            QMessageBox.warning(self, "提示", "无法获取视频时长")
            return None
        bitrate_k = target_size_to_bitrate(duration, target_mb)
        opts.bitrate = f"{bitrate_k}k"
        if bitrate_k == MIN_VIDEO_KBPS:
            self.status_message.emit("目标大小过小，视频码率已使用下限 64k")
        opts.audio_bitrate = "128k"
        opts.preset = 'slow'
        return opts

    def _on_preview(self):
        if not self._current_file:
            QMessageBox.warning(self, "提示", "请先选择文件")
            return
        sel = self.format_selector.selected_format
        if self.param_panel.is_compress_enabled():
            # 智能压缩必须走与 _run_compress 完全相同的参数 / 输出命名，
            # 否则预览的命令和真正执行的命令不一致（缺少 -b:v 等压缩参数）。
            out_ext = sel[0] if sel else 'mp4'
            opts = self._build_compress_options()
            if opts is None:
                return
            output = _unique_path(
                self._get_output_path(self._current_file, "compressed", out_ext))
        else:
            if not sel:
                QMessageBox.warning(self, "提示", "请选择输出格式")
                return
            fmt = sel[0]
            opts = self._get_options(sel)
            output = self._get_output_path(self._current_file, "converted", fmt)
        cmd = self._converter.build_command(self._current_file, output, opts)
        if cmd is None:
            QMessageBox.warning(self, "提示", "无法构建命令，请检查参数")
            return
        # Windows 沿用原来的「按空格加引号」回显；POSIX 用 shlex 规则，
        # 复制到 zsh / bash 时 $、反引号、单引号都不会被再次展开。
        if pc.IS_WINDOWS:
            cmd_text = ' '.join(f'"{arg}"' if ' ' in arg else arg for arg in cmd)
        else:
            cmd_text = pc.shell_join(cmd)
        msg = QMessageBox(self)
        msg.setWindowTitle("FFmpeg 命令预览")
        msg.setText(cmd_text)
        msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        msg.exec()

    def _on_convert(self):
        if not self._current_file:
            QMessageBox.warning(self, "提示", "请先选择文件")
            return

        # 智能压缩自行反推码率，取界面值即可（不注入格式默认值，避免与 -b:v 冲突）
        if self.param_panel.is_compress_enabled():
            opts = self._build_compress_options()
            if opts is None:
                return
            self._run_compress(opts)
            return

        sel = self.format_selector.selected_format
        if not sel:
            QMessageBox.warning(self, "提示", "请选择输出格式")
            return
        fmt, media_type = sel
        opts = self._get_options(sel)
        suffix = "converted"
        output = self._get_output_path(self._current_file, suffix, fmt)
        if Path(output).exists():
            reply = QMessageBox.question(
                self, "文件已存在",
                f"输出文件已存在:\n{output}\n\n是否覆盖？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.status_message.emit("已取消（输出文件已存在）")
                return
        self._start_convert(self._current_file, output, opts)

    def _run_compress(self, opts: ConvertOptions):
        sel = self.format_selector.selected_format
        out_ext = sel[0] if sel else 'mp4'
        output = _unique_path(self._get_output_path(self._current_file, "compressed", out_ext))
        self._start_convert(self._current_file, output, opts)

    def _start_convert(self, input_file: str, output_file: str, opts: ConvertOptions):
        if self._worker and self._worker.isRunning():
            try:
                self._worker.done.disconnect()
                self._worker.log.disconnect()
                self._worker.progress.disconnect()
                self._worker.progress_pct.disconnect()
                self._worker.eta.disconnect()
            except (TypeError, RuntimeError):
                pass
            self._converter.cleanup()
            if self._stop_worker(self._worker) is not None:
                QMessageBox.warning(self, "提示", "旧任务未完全停止，请稍后再试")
                return
            self._worker = None
        self.progress_panel.clear()
        self.progress_panel.set_converting(True)
        self.btn_convert.setEnabled(False)
        self.btn_open_out.setVisible(False)

        self._worker = ConvertWorker(self._converter, input_file, output_file, opts)
        self._worker.log.connect(self.progress_panel.append_log)
        self._worker.progress.connect(self.progress_panel.append_progress)
        self._worker.progress_pct.connect(self.progress_panel.set_progress_pct)
        self._worker.eta.connect(self.progress_panel.set_eta)
        self._worker.done.connect(self._on_convert_done)
        self._worker.start()

    def _stop_worker(self, worker, wait_ms: int = 10000):
        """请求中断并等待线程退出。

        超时未退出的线程绝不 deleteLater（运行中的 QThread 析构会崩溃），
        而是保留 Python 引用至 `finished` 触发后自动清理。
        返回仍存活的 worker 或 None。
        """
        if worker is None:
            return None
        try:
            if worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(wait_ms):
                    logger.warning(f"worker 未在 {wait_ms}ms 内退出，转后台等待")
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
        """业务完成后延迟释放 worker：等原生 finished 再 deleteLater。

        业务信号 ``done`` 在 ``run()`` 返回前发出；此时直接 deleteLater 可能在
        QThread 仍在执行 finally 时析构它（Qt 会 abort）。这里保留引用直到
        原生 ``finished``，再交给 Qt 删除。
        """
        if worker is None:
            return
        if worker is self._worker:
            self._worker = None
        self._pending_workers.append(worker)
        worker.finished.connect(lambda w=worker: self._release_pending_worker(w))
        worker.finished.connect(worker.deleteLater)

    def _release_pending_worker(self, worker):
        try:
            if worker in self._pending_workers:
                self._pending_workers.remove(worker)
        except (ValueError, RuntimeError):
            pass

    def _on_convert_done(self, success: bool, output_path: str):
        self._retire_worker(self._worker)
        self.progress_panel.set_converting(False)
        self.progress_panel.set_eta('')
        self.btn_convert.setEnabled(True)
        if success:
            self.progress_panel.set_progress(100)
            self.progress_panel.set_status("完成", "success")
            self.progress_panel.append_log('info', f'完成! 输出: {output_path}')
            self.status_message.emit("转换完成")
            self.conversion_done.emit()
            self._last_output = output_path or ''
            self.btn_open_out.setVisible(bool(self._last_output))
        else:
            self.progress_panel.set_status("失败", "error")
            self.progress_panel.append_log('error', '转换失败')
            self.status_message.emit("转换失败")

    def _open_output_dir(self):
        if not self._last_output:
            return
        folder = str(Path(self._last_output).parent)
        if not os.path.isdir(folder):
            QMessageBox.warning(self, "提示", f"目录不存在:\n{folder}")
            return
        # 统一走跨平台封装：Windows os.startfile / macOS open / Linux xdg-open
        if not pc.open_path(folder):
            self.status_message.emit("无法打开输出目录")

    # ── 供主窗口 / 托盘菜单查询的接口 ──
    def is_converting(self) -> bool:
        """当前页是否正在转换（托盘「退出」前需要确认）。"""
        worker = getattr(self, '_worker', None)
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def last_output_dir(self) -> str:
        """最近一次成功输出所在目录；没有时返回空串。"""
        if not self._last_output:
            return ''
        return str(Path(self._last_output).parent)

    def _on_cancel(self):
        if self._worker and self._worker.isRunning():
            try:
                self._worker.done.disconnect()
                self._worker.log.disconnect()
                self._worker.progress.disconnect()
                self._worker.progress_pct.disconnect()
                self._worker.eta.disconnect()
            except (TypeError, RuntimeError):
                pass
            self._converter.cleanup()
            self._stop_worker(self._worker)
            self._worker = None
            self.progress_panel.append_log('warning', '已取消')
            self.progress_panel.set_converting(False)
            self.progress_panel.set_status("已取消", "warning")
            self.btn_convert.setEnabled(True)

    def _open_batch(self):
        if self.is_converting():
            QMessageBox.warning(self, "提示", "当前有转换任务正在进行，请等待完成或取消后再进行批量转换")
            return
        from gui.dialogs.batch_dialog import BatchDialog
        dlg = BatchDialog(self._converter, self,
                          hardware_acceleration=self._hardware_acceleration)
        dlg.exec()

    def set_hardware_acceleration(self, enabled: bool):
        """应用设置页的全局硬件加速开关（页面不再提供 GPU 复选框）。"""
        self._hardware_acceleration = bool(enabled)
        self.param_panel.set_hardware_acceleration(enabled)

    def set_gpu_available(self, available: bool, gpu_name: str = '', gpu_type: str = ''):
        self.param_panel.set_gpu_available(available, gpu_name, gpu_type)

    def set_gpu_status(self, status):
        """缓存并转发显卡检测结论（core.ffmpeg.GPUStatus，可能为 None）。"""
        self._gpu_status = status
        self.param_panel.set_gpu_status(status)

    def load_file(self, filepath: str):
        self.file_drop.set_file(filepath)

    def select_format(self, fmt: str):
        self.format_selector.select_format(fmt)

    def clear(self):
        self._current_file = None
        self._file_info = {}
        self.file_drop.clear()
        self.format_selector.clear_selection()
        self.progress_panel.clear()
        self._update_output_preview()

    def cleanup(self):
        if self._crop_worker:
            try:
                self._crop_worker.crop_ready.disconnect()
            except (TypeError, RuntimeError):
                pass
            self._stop_worker(self._crop_worker, 5000)
            self._crop_worker = None
        if self._worker:
            self._converter.cleanup()
            self._stop_worker(self._worker, 10000)
            self._worker = None
        if self._info_worker:
            try:
                self._info_worker.info_ready.disconnect()
            except (TypeError, RuntimeError):
                pass
            self._stop_worker(self._info_worker, 5000)
            self._info_worker = None
        self.progress_panel.set_converting(False)
        self.progress_panel.clear()
        self.btn_convert.setEnabled(True)
