"""转换进度与日志面板。

结构：状态徽标 + 进度条 + 剩余时间 + 「日志」折叠开关 + 取消按钮。
日志默认折叠（保持页面整洁），出现 warning / error 时自动展开，
避免用户「转换失败却看不到原因」。
"""
import html
import time

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QProgressBar, QTextEdit,
    QPushButton, QLabel, QSizePolicy,
)
from PyQt6.QtCore import pyqtSignal, Qt, QPropertyAnimation, QTimer
from PyQt6.QtGui import QIcon

from gui import anim
from gui import design as D
from gui.theme import format_log_html, get_theme

#: 日志块上限：长转换的进度行无限累积会拖慢 QTextEdit 布局与滚动
_LOG_MAX_BLOCKS = 2000
#: 进度动画最小间隔（秒）：ffmpeg 进度行可能每几十毫秒一条，节流到 ≤10Hz
_PROGRESS_MIN_INTERVAL_S = 0.1


class ProgressPanel(QWidget):
    cancel_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._log_visible = False
        self._init_ui()

    # ── 构建 ────────────────────────────────────────────
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(D.SPACE_SM)

        row = QHBoxLayout()
        row.setSpacing(D.SPACE_SM)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("badge")
        self.status_label.setFixedHeight(22)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setMinimumWidth(56)
        row.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)          # WinUI 细条不显示文字
        self.progress_bar.setFixedHeight(D.PROGRESS_HEIGHT)
        row.addWidget(self.progress_bar, 1)

        self.label_pct = QLabel("0%")
        self.label_pct.setObjectName("etaLabel")
        self.label_pct.setMinimumWidth(40)
        self.label_pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.label_pct)

        self.label_eta = QLabel("")
        self.label_eta.setObjectName("etaLabel")
        self.label_eta.setMinimumWidth(72)
        self.label_eta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.label_eta)

        self.btn_log = QPushButton("日志")
        self.btn_log.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_log, D.H_BUTTON)
        self.btn_log.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_log.setToolTip("展开 / 折叠转换日志")
        self.btn_log.clicked.connect(lambda: self.set_log_visible(not self._log_visible))
        row.addWidget(self.btn_log)

        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setObjectName("dangerBtn")
        self.btn_cancel.setEnabled(False)
        D.apply_control_height(self.btn_cancel, D.H_BUTTON)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.cancel_requested.emit)
        row.addWidget(self.btn_cancel)

        layout.addLayout(row)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(D.LOG_HEIGHT)
        # 横向策略用 Ignored：日志内容再长也不参与宽度计算，避免把动作条撑成两行
        self.log_view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.log_view.setPlaceholderText("选择文件并开始转换，日志将显示在这里…")
        self.log_view.setVisible(False)
        self.log_view.document().setMaximumBlockCount(_LOG_MAX_BLOCKS)
        layout.addWidget(self.log_view)

        self._anim = None
        self._pending_progress = None
        self._last_anim_ts = 0.0
        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.timeout.connect(self._flush_progress_anim)
        self._apply_icons()

    # ── 图标 / 状态 ─────────────────────────────────────
    def _apply_icons(self):
        tm = get_theme()
        if tm is None:
            return
        name = 'chevron-down' if self._log_visible else 'chevron-right'
        path = tm.icon_path(name, 'muted')
        if path:
            self.btn_log.setIcon(QIcon(path))

    def refresh_icons(self):
        """主题切换后调用。"""
        self._apply_icons()

    def set_status(self, text: str, level: str = ""):
        """更新状态徽标。level: '' | success | warning | error。"""
        self.status_label.setText(text)
        self.status_label.setProperty("level", level)
        obj = {'success': 'badgeSuccess', 'warning': 'badgeWarning',
               'error': 'badgeError'}.get(level, 'badge')
        self.status_label.setObjectName(obj)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def set_log_visible(self, visible: bool, animated: bool = True):
        """展开 / 折叠日志抽屉（带高度过渡）。"""
        self._log_visible = visible
        self._apply_icons()
        if not animated:
            self.log_view.setVisible(visible)
            self.log_view.setMaximumHeight(D.LOG_HEIGHT)
            return
        if visible:
            self.log_view.setMaximumHeight(0)
            self.log_view.setVisible(True)
            anim.animate_height(
                self.log_view, 0, D.LOG_HEIGHT,
                on_finished=lambda: self.log_view.setMaximumHeight(D.LOG_HEIGHT))
        else:
            anim.animate_height(
                self.log_view, self.log_view.height(), 0,
                on_finished=lambda: self.log_view.setVisible(False))

    def toggle_log(self):
        self.set_log_visible(not self._log_visible)

    # ── 进度 ────────────────────────────────────────────
    def set_converting(self, converting: bool):
        self.btn_cancel.setEnabled(converting)
        if converting:
            self.progress_bar.setValue(0)
            self.progress_bar.setRange(0, 0)
            self.label_pct.setText("…")
            self.set_status("转换中", "")
        else:
            self.progress_bar.setRange(0, 100)

    def set_progress(self, value: int):
        self._animate_progress(value)

    def set_progress_pct(self, pct: int):
        self._animate_progress(pct)

    def _animate_progress(self, target: int):
        target = max(0, min(100, int(target)))
        self.label_pct.setText(f"{target}%")
        self._pending_progress = target
        if not anim.motion_enabled():
            self._progress_timer.stop()
            self._pending_progress = None
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(int(target))
            return
        elapsed = time.monotonic() - self._last_anim_ts
        if elapsed >= _PROGRESS_MIN_INTERVAL_S:
            self._flush_progress_anim()
        elif not self._progress_timer.isActive():
            self._progress_timer.start(
                max(1, int((_PROGRESS_MIN_INTERVAL_S - elapsed) * 1000)))

    def _flush_progress_anim(self):
        """把挂起的进度目标落到唯一的复用动画上（WinUI 既有元素点到点）。"""
        target = self._pending_progress
        if target is None:
            return
        self._pending_progress = None
        self._progress_timer.stop()
        self.progress_bar.setRange(0, 100)
        animation = self._anim
        if animation is None:
            animation = QPropertyAnimation(self.progress_bar, b"value", self)
            animation.setDuration(anim.DURATION_NORMAL)
            animation.setEasingCurve(anim.EASE_MOVE)
            self._anim = animation
        try:
            if animation.state() == QPropertyAnimation.State.Running:
                animation.stop()
            animation.setStartValue(self.progress_bar.value())
            animation.setEndValue(int(target))
            animation.start()
        except RuntimeError:
            self._anim = None
            self.progress_bar.setValue(int(target))
            return
        self._last_anim_ts = time.monotonic()

    # ── 日志 ────────────────────────────────────────────
    def _append_html(self, html_text: str):
        cursor = self.log_view.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertHtml(html_text)
        cursor.insertBlock()
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _muted_color(self) -> str:
        tm = get_theme()
        if tm is not None:
            return tm.tokens.get('text_tertiary', '#a6adc8')
        return '#a6adc8'

    def append_log(self, level: str, message: str):
        if level in ('warning', 'error') and not self._log_visible:
            self.set_log_visible(True)   # 出问题时自动展开，别让用户找不到原因
        self._append_html(format_log_html(level, message))

    def append_progress(self, message: str):
        escaped = html.escape(message)
        color = self._muted_color()
        doc = self.log_view.document()
        block = doc.lastBlock()
        text = block.text()
        if text.startswith("  frame=") or "  ●" in text or "  [进度]" in text:
            cursor = self.log_view.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            cursor.select(cursor.SelectionType.BlockUnderCursor)
            cursor.removeSelectedText()
            cursor.insertHtml(f'  <span style="color:{color}">{escaped}</span>')
        else:
            self._append_html(f'  <span style="color:{color}">{escaped}</span>')

    def set_eta(self, eta_text: str):
        self.label_eta.setText(eta_text)

    def clear(self):
        self._progress_timer.stop()
        self._pending_progress = None
        self._last_anim_ts = 0.0
        if self._anim is not None:
            try:
                if self._anim.state() == QPropertyAnimation.State.Running:
                    self._anim.stop()
            except RuntimeError:
                pass
        self.progress_bar.setValue(0)
        self.log_view.clear()
        self.label_eta.setText('')
        self.label_pct.setText('0%')
        self.set_status("就绪", "")
