import os
import copy
import re
from datetime import datetime
from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QTableWidget, QTableWidgetItem, QHeaderView, QFileDialog,
    QComboBox, QSpinBox, QGroupBox, QMessageBox, QProgressBar,
    QAbstractItemView, QCheckBox, QTextEdit, QLineEdit, QSizePolicy
)
from PyQt6.QtCore import Qt, pyqtSignal, QThread
from PyQt6.QtGui import QDragEnterEvent, QDropEvent

from core.options import MAX_LOOKAHEAD, RATE_CONTROLS, ConvertOptions
from core.converter import MediaConverter
from core.constants import ALL_MEDIA_EXTS, VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS
from core.validators import validate_output_dir
from core import platform_compat as pc
from gui import design as D
from gui.theme import format_log_html
from gui.workers.convert_worker import BatchWorker


_VIDEO_FORMATS = ["mp4", "avi", "mkv", "mov", "webm", "wmv", "gif"]
_IMAGE_FORMATS = ["jpg", "png", "webp", "bmp"]
_AUDIO_FORMATS = ["mp3", "wav", "aac", "flac", "ogg", "m4a"]
_FORMATS_BY_TYPE = {'video': _VIDEO_FORMATS, 'image': _IMAGE_FORMATS, 'audio': _AUDIO_FORMATS}

#: 码率控制模式 → 中文标签（仅硬件编码生效）
_RATE_CONTROL_LABELS = {
    'vbr': 'VBR（可变码率）',
    'cbr': 'CBR（固定码率）',
    'cq': 'CQ（恒定质量）',
    'cqp': 'CQP（恒定 QP）',
}

#: Windows 文件名非法字符（含 NUL）
_WINDOWS_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00]')
#: POSIX 只禁止路径分隔符 ``/`` 与 NUL；``:`` ``*`` ``?`` 等都是合法字符
_POSIX_INVALID_FILENAME_RE = re.compile(r'[/\x00]')
#: Windows 保留设备名（带扩展名同样非法，如 ``CON.txt``）
_WINDOWS_RESERVED_NAMES = frozenset(
    ['CON', 'PRN', 'AUX', 'NUL']
    + [f'COM{i}' for i in range(1, 10)]
    + [f'LPT{i}' for i in range(1, 10)]
)


def _input_media_type(ext: str) -> str:
    if ext in VIDEO_EXTS or ext == '.gif':
        return 'video'
    if ext in IMAGE_EXTS:
        return 'image'
    return 'audio'


def _safe_name_part(s: str) -> str:
    """把路径/名称片段清洗为合法、无穿越风险的文件名组件。

    Windows：替换非法字符、给保留设备名（CON/PRN/AUX/NUL/COM1-9/LPT1-9）加
    下划线前缀、去掉结尾空格与点；其它平台只禁止 ``/`` 与 NUL —— ``:``、
    ``*``、``?`` 在 Linux/macOS 上是合法文件名字符，不应被改写。
    """
    if pc.IS_WINDOWS:
        s = _WINDOWS_INVALID_FILENAME_RE.sub('_', s)
        s = s.replace('..', '_')
        s = s.strip(' ._')
        if s.split('.')[0].strip().upper() in _WINDOWS_RESERVED_NAMES:
            s = f'_{s}'
        return s or 'file'
    s = _POSIX_INVALID_FILENAME_RE.sub('_', s)
    s = s.replace('..', '_')     # 穿越风险在所有平台都要消除
    s = s.strip(' ._')
    return s or 'file'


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


class BatchDialog(QDialog):

    def __init__(self, converter: MediaConverter, parent=None, *,
                 hardware_acceleration: bool = True):
        super().__init__(parent)
        self._converter = converter
        self._hardware_acceleration = bool(hardware_acceleration)
        self._files = []
        self._worker = None
        self._pending_worker = None
        self._is_running = False
        self._paused = False
        self._cancelled = False
        self._task_rows = []
        self._format_combos = []
        self.setWindowTitle("批量转换")
        self.setMinimumSize(780, 600)
        self.resize(880, 700)
        self.setAcceptDrops(True)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(D.PAGE_MARGIN, D.PAGE_MARGIN, D.PAGE_MARGIN, D.PAGE_MARGIN)
        layout.setSpacing(D.SPACE_LG)

        header = QLabel("批量转换")
        header.setObjectName("pageTitle")
        sub = QLabel("拖入文件或文件夹，统一设置格式与命名规则后一次转换")
        sub.setObjectName("pageSubtitle")
        head_col = QVBoxLayout()
        head_col.setContentsMargins(0, 0, 0, 0)
        head_col.setSpacing(2)
        head_col.addWidget(header)
        head_col.addWidget(sub)
        layout.addLayout(head_col)

        file_group = QGroupBox("文件列表")
        file_layout = QVBoxLayout(file_group)
        file_layout.setSpacing(D.SPACE_SM)

        self.table = QTableWidget()
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["格式", "文件名", "路径", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 90)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(36)
        file_layout.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(D.SPACE_SM)
        self.btn_add = QPushButton("添加文件")
        D.apply_control_height(self.btn_add, D.H_BUTTON)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self._add_files)
        self.btn_add_folder = QPushButton("添加文件夹")
        D.apply_control_height(self.btn_add_folder, D.H_BUTTON)
        self.btn_add_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_folder.clicked.connect(self._add_folder)
        self.btn_remove = QPushButton("移除选中")
        D.apply_control_height(self.btn_remove, D.H_BUTTON)
        self.btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_up = QPushButton("上移")
        D.apply_control_height(self.btn_up, D.H_BUTTON)
        self.btn_up.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_up.setToolTip("调整任务顺序（开始前生效）")
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))
        self.btn_down = QPushButton("下移")
        D.apply_control_height(self.btn_down, D.H_BUTTON)
        self.btn_down.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_down.clicked.connect(lambda: self._move_selected(1))
        self.btn_clear = QPushButton("清空")
        self.btn_clear.setObjectName("dangerBtn")
        D.apply_control_height(self.btn_clear, D.H_BUTTON)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self._clear_all)
        btn_row.addWidget(self.btn_add)
        btn_row.addWidget(self.btn_add_folder)
        btn_row.addWidget(self.btn_remove)
        btn_row.addWidget(self.btn_up)
        btn_row.addWidget(self.btn_down)
        btn_row.addWidget(self.btn_clear)
        btn_row.addStretch()
        self.label_count = QLabel("0 个文件")
        btn_row.addWidget(self.label_count)
        file_layout.addLayout(btn_row)
        layout.addWidget(file_group, 2)

        settings_group = QGroupBox("转换设置")
        settings_layout = QVBoxLayout(settings_group)
        settings_layout.setSpacing(D.SPACE_SM)

        row1 = QHBoxLayout()
        row1.setSpacing(D.SPACE_SM)
        row1.addWidget(QLabel("并发数:"))
        self.spin_workers = QSpinBox()
        self.spin_workers.setRange(1, 4)
        self.spin_workers.setValue(2)
        D.apply_control_height(self.spin_workers, D.H_INPUT)
        self.spin_workers.setMinimumWidth(72)
        row1.addWidget(self.spin_workers)

        self.check_gpu = QCheckBox("GPU 加速", self)
        self.check_gpu.setEnabled(bool(self._converter.gpu_type))
        self.check_gpu.setChecked(bool(self._converter.gpu_type)
                                  and self._hardware_acceleration)
        self.check_gpu.setVisible(False)
        self._converter_gpu_type = self._converter.gpu_type
        gpu_hint = QLabel("GPU 加速由「设置 → 性能」统一控制")
        gpu_hint.setObjectName("dialogHint")
        row1.addWidget(gpu_hint)
        row1.addStretch()
        settings_layout.addLayout(row1)

        row_encoder = QHBoxLayout()
        row_encoder.setSpacing(D.SPACE_SM)
        row_encoder.addWidget(QLabel("码率控制:"))
        self.combo_rate_control = QComboBox()
        self.combo_rate_control.addItem("自动（跟随质量 / 码率）", "")
        for _value in RATE_CONTROLS:
            self.combo_rate_control.addItem(
                _RATE_CONTROL_LABELS.get(_value, _value.upper()), _value)
        self.combo_rate_control.setToolTip(
            "仅硬件编码生效；CBR / VBR 优先使用码率，其余使用质量值")
        D.apply_control_height(self.combo_rate_control, D.H_INPUT)
        self.combo_rate_control.setMinimumWidth(160)
        row_encoder.addWidget(self.combo_rate_control)

        self.check_lookahead = QCheckBox("启用 lookahead")
        self.check_lookahead.setToolTip(
            "硬件编码的前瞻帧数；软件 libx264 / libx265 同样支持")
        self.spin_lookahead = QSpinBox()
        self.spin_lookahead.setRange(0, MAX_LOOKAHEAD)
        self.spin_lookahead.setValue(16)
        self.spin_lookahead.setSuffix(" 帧")
        self.spin_lookahead.setEnabled(False)
        D.apply_control_height(self.spin_lookahead, D.H_INPUT)
        self.spin_lookahead.setMinimumWidth(96)
        self.check_lookahead.toggled.connect(self.spin_lookahead.setEnabled)
        row_encoder.addWidget(self.check_lookahead)
        row_encoder.addWidget(self.spin_lookahead)
        row_encoder.addStretch()
        settings_layout.addLayout(row_encoder)

        row2 = QHBoxLayout()
        row2.setSpacing(D.SPACE_SM)
        row2.addWidget(QLabel("文件名模板:"))
        self.input_template = QLineEdit("{原名}_converted")
        self.input_template.setToolTip(
            "可用变量: {原名} {格式} {序号} {日期} {原路径}"
        )
        D.apply_control_height(self.input_template, D.H_INPUT)
        row2.addWidget(self.input_template, 1)

        self.btn_batch_output = QPushButton("输出目录…")
        D.apply_control_height(self.btn_batch_output, D.H_BUTTON)
        self.btn_batch_output.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch_output.clicked.connect(self._select_batch_output)
        row2.addWidget(self.btn_batch_output)

        self.label_batch_output = QLabel("与源文件同目录")
        self.label_batch_output.setObjectName("dialogHint")
        row2.addWidget(self.label_batch_output, 1)
        settings_layout.addLayout(row2)

        template_btns = QHBoxLayout()
        template_btns.setSpacing(D.SPACE_XS)
        template_btns.addWidget(QLabel("插入变量:"))
        for var in ["{原名}", "{格式}", "{序号}", "{日期}", "{原路径}"]:
            btn = QPushButton(var)
            btn.setFixedHeight(26)
            btn.setObjectName("varBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked, v=var: self._insert_template_var(v))
            template_btns.addWidget(btn)
        template_btns.addStretch()
        settings_layout.addLayout(template_btns)

        layout.addWidget(settings_group)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(D.SPACE_SM)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(D.PROGRESS_HEIGHT)
        progress_row.addWidget(self.progress_bar, 1)
        self.label_status = QLabel("就绪")
        self.label_status.setObjectName("dialogHint")
        self.label_status.setMinimumWidth(120)
        self.label_status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        progress_row.addWidget(self.label_status)
        layout.addLayout(progress_row)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.log_view.setMinimumHeight(110)
        self.log_view.setPlaceholderText("转换日志将显示在这里…")
        layout.addWidget(self.log_view, 1)

        action_row = QHBoxLayout()
        action_row.setSpacing(D.SPACE_SM)
        self.btn_start = QPushButton("开始批量转换")
        self.btn_start.setObjectName("primaryBtn")
        D.apply_control_height(self.btn_start, D.H_BUTTON_PRIMARY)
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.clicked.connect(self._start_batch)
        self.btn_pause = QPushButton("暂停")
        D.apply_control_height(self.btn_pause, D.H_BUTTON)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pause.setToolTip("暂停后不再启动新任务；正在转换的任务会继续完成")
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_cancel = QPushButton("取消")
        D.apply_control_height(self.btn_cancel, D.H_BUTTON)
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self._cancel_batch)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_close, D.H_BUTTON)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.close)
        action_row.addStretch()
        action_row.addWidget(self.btn_start)
        action_row.addWidget(self.btn_pause)
        action_row.addWidget(self.btn_cancel)
        action_row.addWidget(self.btn_close)
        layout.addLayout(action_row)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        paths = [u.toLocalFile() for u in event.mimeData().urls()]
        self._add_paths(paths)

    def _insert_template_var(self, var: str):
        cursor = self.input_template.cursorPosition()
        text = self.input_template.text()
        new_text = text[:cursor] + var + text[cursor:]
        self.input_template.setText(new_text)
        self.input_template.setCursorPosition(cursor + len(var))

    def _add_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择文件")
        if files:
            self._add_paths(files)

    def _add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择文件夹")
        if not folder:
            return
        try:
            entries = list(Path(folder).iterdir())
        except OSError as exc:
            # 选中无权限目录（System Volume Information、OneDrive 占位目录等）
            # 不能让异常从 Qt 槽里逃出去：PyQt6 会直接 abort 整个进程。
            QMessageBox.warning(self, "无法读取文件夹", f"{folder}\n\n{exc}")
            return
        paths = [str(f) for f in entries
                 if f.is_file() and f.suffix.lower() in ALL_MEDIA_EXTS]
        self._add_paths(paths)

    def _guess_default_format(self, ext: str) -> str:
        if ext in IMAGE_EXTS:
            return "jpg"
        elif ext in AUDIO_EXTS:
            return "mp3"
        return "mp4"

    def _add_paths(self, paths):
        for p in paths:
            if not os.path.isfile(p):
                continue
            ext = Path(p).suffix.lower()
            if ext not in ALL_MEDIA_EXTS:
                continue
            if p in self._files:
                continue
            self._files.append(p)
            row = self.table.rowCount()
            self.table.insertRow(row)

            fmt_combo = QComboBox()
            fmt_combo.addItems(_FORMATS_BY_TYPE[_input_media_type(ext)])
            fmt_combo.setCurrentText(self._guess_default_format(ext))
            fmt_combo.setFixedHeight(28)
            self.table.setCellWidget(row, 0, fmt_combo)
            self._format_combos.append(fmt_combo)

            self.table.setItem(row, 1, QTableWidgetItem(Path(p).name))
            self.table.setItem(row, 2, QTableWidgetItem(p))
            self.table.setItem(row, 3, QTableWidgetItem("等待中"))
        self.label_count.setText(f"{len(self._files)} 个文件")

    def _remove_selected(self):
        if self._is_running:
            return
        rows = sorted(set(idx.row() for idx in self.table.selectedIndexes()), reverse=True)
        for row in rows:
            self.table.removeRow(row)
            if row < len(self._files):
                self._files.pop(row)
            if row < len(self._format_combos):
                self._format_combos.pop(row)
        self.label_count.setText(f"{len(self._files)} 个文件")

    def _move_selected(self, delta: int):
        """上移 / 下移选中任务（仅在开始前生效，顺序即提交顺序）。"""
        if self._is_running:
            return
        rows = sorted(set(idx.row() for idx in self.table.selectedIndexes()))
        if len(rows) != 1:
            return
        row = rows[0]
        target = row + int(delta)
        if target < 0 or target >= len(self._files):
            return
        self._files[row], self._files[target] = self._files[target], self._files[row]
        self._format_combos[row], self._format_combos[target] = (
            self._format_combos[target], self._format_combos[row])
        self._rebuild_table(select_row=target)

    def _rebuild_table(self, select_row: int = -1):
        """按当前 ``_files`` / ``_format_combos`` 顺序重建文件表。"""
        formats = [combo.currentText() for combo in self._format_combos]
        self.table.setRowCount(0)
        self._format_combos = []
        for index, path in enumerate(self._files):
            ext = Path(path).suffix.lower()
            self.table.insertRow(index)
            fmt_combo = QComboBox()
            fmt_combo.addItems(_FORMATS_BY_TYPE[_input_media_type(ext)])
            if index < len(formats):
                fmt_combo.setCurrentText(formats[index])
            else:
                fmt_combo.setCurrentText(self._guess_default_format(ext))
            fmt_combo.setFixedHeight(28)
            self.table.setCellWidget(index, 0, fmt_combo)
            self._format_combos.append(fmt_combo)
            self.table.setItem(index, 1, QTableWidgetItem(Path(path).name))
            self.table.setItem(index, 2, QTableWidgetItem(path))
            self.table.setItem(index, 3, QTableWidgetItem("等待中"))
        if 0 <= select_row < self.table.rowCount():
            self.table.selectRow(select_row)
        self.label_count.setText(f"{len(self._files)} 个文件")

    def _clear_all(self):
        if self._is_running:
            return
        self.table.setRowCount(0)
        self._files.clear()
        self._format_combos.clear()
        self.label_count.setText("0 个文件")

    def _start_batch(self):
        if not self._files:
            QMessageBox.warning(self, "提示", "请先添加文件")
            return
        if len(self._format_combos) != len(self._files):
            QMessageBox.warning(self, "提示", "文件列表不完整，请重新添加")
            return

        template = self.input_template.text().strip() or "{原名}_converted"
        output_dir_override = getattr(self, '_batch_output_dir', '')

        tasks = []
        self._task_rows = []
        self._cancelled = False
        seen_outputs = set()
        for i, f in enumerate(self._files):
            p = Path(f)
            fmt = self._format_combos[i].currentText()
            ext = f'.{fmt}'
            if ext in VIDEO_EXTS or fmt == 'gif':
                media_type = 'video'
            elif ext in IMAGE_EXTS:
                media_type = 'image'
            else:
                media_type = 'audio'
            if media_type != _input_media_type(p.suffix.lower()):
                self._append_log('warning', f"跳过 {p.name}: 输出格式 {fmt} 与输入类型不匹配")
                self.table.setItem(i, 3, QTableWidgetItem("已跳过"))
                continue
            base_opts = self._converter.get_default_opts(fmt, media_type)
            base_opts.use_gpu = self.check_gpu.isChecked() and bool(self._converter_gpu_type)
            if media_type == 'video':
                base_opts.rate_control = (
                    self.combo_rate_control.currentData() or None)
                base_opts.lookahead = (
                    self.spin_lookahead.value()
                    if self.check_lookahead.isChecked() else None)

            stem = self._render_template(template, p.stem, fmt, i + 1, str(p.parent))
            if output_dir_override:
                validated = validate_output_dir(output_dir_override)
                if validated is None:
                    QMessageBox.warning(self, "提示", f"无效输出目录: {output_dir_override}")
                    return
                out_dir = Path(validated)
                try:
                    out_dir.mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    QMessageBox.warning(self, "提示", f"无法创建输出目录: {output_dir_override}\n{e}")
                    return
                output = str(out_dir / f"{stem}.{fmt}")
            else:
                output = str(p.parent / f"{stem}.{fmt}")
            if output in seen_outputs:
                output = str(Path(output).parent / f"{stem}_{i + 1}.{fmt}")
            output = _unique_path(output)
            seen_outputs.add(output)
            tasks.append((f, output, copy.deepcopy(base_opts)))
            self._task_rows.append(i)

        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_pause.setEnabled(True)
        self.btn_pause.setText("暂停")
        self._paused = False
        self.btn_add.setEnabled(False)
        self.btn_add_folder.setEnabled(False)
        self.btn_remove.setEnabled(False)
        self.btn_up.setEnabled(False)
        self.btn_down.setEnabled(False)
        self.btn_clear.setEnabled(False)
        self.label_status.setText("转换中...")
        self.progress_bar.setRange(0, len(tasks))
        self.progress_bar.setValue(0)
        self.log_view.clear()
        self._is_running = True

        self._worker = BatchWorker(
            self._converter, tasks, self.spin_workers.value()
        )
        self._worker.task_done.connect(self._on_task_done)
        self._worker.all_done.connect(self._on_all_done)
        self._worker.progress_pct.connect(self._on_progress_pct)
        self._worker.log.connect(self._append_log)
        self._worker.done.connect(self._on_worker_done)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _select_batch_output(self):
        d = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if d:
            self._batch_output_dir = d
            self.label_batch_output.setText(d)
        else:
            self._batch_output_dir = ''
            self.label_batch_output.setText("与源文件同目录")

    def _render_template(self, template: str, stem: str, fmt: str,
                         index: int, source_dir: str) -> str:
        # 先清洗模板字面量（防穿越），再替换变量；变量值各自单独清洗，
        # 避免变量展开后再次被全局替换破坏（如 {原路径} 中的反斜杠）。
        result = template.replace('..', '_').replace('/', '_').replace('\\', '_')
        result = result.replace("{原名}", _safe_name_part(stem))
        result = result.replace("{格式}", _safe_name_part(fmt))
        result = result.replace("{序号}", f"{index:03d}")
        result = result.replace("{日期}", datetime.now().strftime("%Y%m%d"))
        result = result.replace("{原路径}", _safe_name_part(source_dir))
        return result

    def _on_task_done(self, task_id, input_file, success):
        if 0 < task_id <= len(self._task_rows):
            row = self._task_rows[task_id - 1]
        else:
            row = task_id - 1
        if 0 <= row < self.table.rowCount():
            status = "成功" if success else ("已取消" if success is None else "失败")
            self.table.setItem(row, 3, QTableWidgetItem(status))
        done = sum(1 for i in range(self.table.rowCount())
                   if self.table.item(i, 3)
                   and self.table.item(i, 3).text() in ("成功", "失败", "已取消", "已跳过"))
        total = self.table.rowCount()
        if total > 0:
            overall_pct = int(done * 100 / total)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(overall_pct)
        self.label_status.setText(f"进度: {done}/{total}")

    def _on_progress_pct(self, pct: int):
        pass

    def _append_log(self, lvl: str, msg: str):
        cursor = self.log_view.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertHtml(format_log_html(lvl, msg))
        cursor.insertBlock()
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_worker_done(self, success, message):
        """批量线程的业务完成信号：保底恢复按钮（all_done 丢失时也能收尾）。"""
        if not self._is_running:
            return
        self._set_idle()
        if self._cancelled:
            self.label_status.setText("已取消")
        elif not self.label_status.text().startswith("完成"):
            self.label_status.setText("批量转换结束")

    def _on_worker_finished(self):
        """原生 QThread.finished：线程真正结束后再释放对象。"""
        worker = self.sender() or self._worker
        if worker is self._worker:
            self._worker = None
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _on_all_done(self, success_count, total):
        if not self._is_running:
            return
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self._set_idle()
        if self._cancelled:
            self.label_status.setText("已取消")
        else:
            self.label_status.setText(f"完成: {success_count}/{total} 成功")

    def _set_idle(self):
        self._is_running = False
        self._paused = False
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText("暂停")
        self.btn_add.setEnabled(True)
        self.btn_add_folder.setEnabled(True)
        self.btn_remove.setEnabled(True)
        self.btn_up.setEnabled(True)
        self.btn_down.setEnabled(True)
        self.btn_clear.setEnabled(True)

    def _toggle_pause(self):
        """暂停 / 恢复批量队列（正在转换的任务不会中断）。"""
        if not (self._worker and self._worker.isRunning()):
            return
        if self._paused:
            self._worker.resume()
            self._paused = False
            self.btn_pause.setText("暂停")
            self.label_status.setText("转换中...")
        else:
            self._worker.pause()
            self._paused = True
            self.btn_pause.setText("恢复")
            self.label_status.setText("已暂停（当前任务完成后不再启动新任务）")

    def _cancel_batch(self):
        if self._worker and self._worker.isRunning():
            self._cancelled = True
            self._worker.requestInterruption()
            self._worker.cancel()
            if not self._worker.wait(10000):
                # 不把 _is_running 置 False：否则随后到达的 all_done 会被丢弃，
                # 按钮会永久停在禁用态。这里只提示"正在停止"，等线程自己收尾。
                self.label_status.setText("正在停止后台任务，请稍候...")
                return
            self.label_status.setText("已取消")

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            self._is_running = False
            try:
                self._worker.log.disconnect()
                self._worker.progress.disconnect()
                self._worker.progress_pct.disconnect()
                self._worker.eta.disconnect()
                self._worker.task_done.disconnect()
                self._worker.all_done.disconnect()
                self._worker.done.disconnect()
            except (TypeError, RuntimeError):
                pass
            self._worker.requestInterruption()
            self._worker.cancel()
            if not self._worker.wait(10000):
                self._pending_worker = self._worker
                self._worker.finished.connect(self._pending_worker.deleteLater)
            self._worker = None
        super().closeEvent(event)
