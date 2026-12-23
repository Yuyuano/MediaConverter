"""源文件选择区：整块可点击 / 可拖放的 drop zone + 文件信息条。

可用性要点
----------
* 整个虚线区域都是点击热区（原来只有下方一个小按钮），拖放与点击同等重要。
* 选中后 drop zone 收敛为一行「文件名 + 更换提示」，把空间让给媒体信息。
* 媒体信息用「类型徽标 + 文件名 + 元信息」三层呈现，替换原来的一长串纯文本。
"""
import os
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFileDialog,
)
from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QIcon, QPixmap

from core.constants import ALL_MEDIA_EXTS, VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS
from gui import design as D
from gui import anim
from gui.helpers import escape_rich_text
from gui.theme import get_theme
from gui.widgets.responsive import ElidedLabel

_HINT_IDLE = "拖入媒体文件，或点击此处选择"
_HINT_SUB = "支持视频 / 图片 / 音频常见格式"
_HINT_DRAG = "松开鼠标以载入文件"
_HINT_SELECTED = "点击或拖入其他文件以更换"


class FileDropWidget(QWidget):
    file_selected = pyqtSignal(str)
    info_requested = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self._filepath = None
        self._init_ui()

    # ── 构建 ────────────────────────────────────────────
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(D.SPACE_SM)

        # drop zone：图标 + 主文案 + 副文案，整体可点击
        self.drop_label = QWidget()
        self.drop_label.setObjectName("dropZone")
        self.drop_label.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.drop_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.drop_label.setMinimumHeight(132)
        zone = QVBoxLayout(self.drop_label)
        zone.setContentsMargins(D.SPACE_LG, D.SPACE_LG, D.SPACE_LG, D.SPACE_LG)
        zone.setSpacing(D.SPACE_XS)
        zone.addStretch()

        self._zone_icon = QLabel()
        self._zone_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._zone_icon.setFixedHeight(32)
        zone.addWidget(self._zone_icon)

        self._zone_title = QLabel(_HINT_IDLE)
        self._zone_title.setObjectName("dropTitle")
        self._zone_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._zone_title.setWordWrap(True)     # 窄窗口换行，不裁断
        zone.addWidget(self._zone_title)

        self._zone_sub = QLabel(_HINT_SUB)
        self._zone_sub.setObjectName("dropSub")
        self._zone_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._zone_sub.setWordWrap(True)
        zone.addWidget(self._zone_sub)
        zone.addStretch()

        self.drop_label.mousePressEvent = lambda _e: self._select_file()
        layout.addWidget(self.drop_label)

        # 文件信息条（选中后出现）
        self._info_row = QWidget()
        info_layout = QHBoxLayout(self._info_row)
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setSpacing(D.SPACE_SM)

        self._type_icon = QLabel("")
        self._type_icon.setObjectName("typeIcon")
        self._type_icon.setFixedSize(36, 36)
        self._type_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        info_layout.addWidget(self._type_icon)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        self._name_label = ElidedLabel("")
        self._name_label.setObjectName("fileName")
        text_col.addWidget(self._name_label)
        self.file_info_label = QLabel("")
        self.file_info_label.setObjectName("fileInfo")
        self.file_info_label.setWordWrap(True)
        # 元信息来自文件探测（含格式名等外部文本）：按纯文本显示
        self.file_info_label.setTextFormat(Qt.TextFormat.PlainText)
        text_col.addWidget(self.file_info_label)
        info_layout.addLayout(text_col, 1)

        self.btn_info = QPushButton("媒体信息")
        self.btn_info.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_info, D.H_BUTTON)
        self.btn_info.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_info.setToolTip("查看完整媒体信息 / 导出")
        self.btn_info.clicked.connect(self._request_info)
        info_layout.addWidget(self.btn_info)

        self.btn_clear = QPushButton("清除")
        self.btn_clear.setObjectName("ghostBtn")
        D.apply_control_height(self.btn_clear, D.H_BUTTON)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setToolTip("移除当前文件")
        self.btn_clear.clicked.connect(self.clear)
        info_layout.addWidget(self.btn_clear)

        self._info_row.setVisible(False)
        layout.addWidget(self._info_row)

        self._apply_icons()

    # ── 图标 ────────────────────────────────────────────
    def _icon_pixmap(self, name: str, variant: str, size: int) -> QPixmap:
        tm = get_theme()
        if tm is None:
            return QPixmap()
        path = tm.icon_path(name, variant)
        if not path:
            return QPixmap()
        # 按设备像素比渲染，避免 150% / 200% 缩放下 SVG 图标被放大发虚
        ratio = max(1.0, float(self.devicePixelRatioF()))
        pixmap = QIcon(path).pixmap(QSize(int(size * ratio), int(size * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        return pixmap

    def _apply_icons(self, state: str = ""):
        name = {'drag': 'upload', 'selected': 'video'}.get(state, 'upload')
        variant = 'accent' if state in ('drag', 'selected') else 'muted'
        self._zone_icon.setPixmap(self._icon_pixmap(name, variant, 28))

    def refresh_icons(self):
        """主题切换后调用。"""
        self._apply_icons(self.drop_label.property("state") or "")

    # ── 拖放 ────────────────────────────────────────────
    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                if path and Path(path).suffix.lower() in ALL_MEDIA_EXTS:
                    self._set_drop_state("drag")
                    event.acceptProposedAction()
                    return
            event.ignore()

    def dragLeaveEvent(self, event):
        self._reset_drop_style()

    def dropEvent(self, event: QDropEvent):
        self._reset_drop_style()
        urls = event.mimeData().urls()
        for url in urls:
            path = url.toLocalFile()
            if path and Path(path).suffix.lower() in ALL_MEDIA_EXTS and os.path.isfile(path):
                self.set_file(path)
                return
        for url in urls:
            path = url.toLocalFile()
            if path and os.path.isfile(path):
                self.set_file(path)
                return

    def _set_drop_state(self, state: str):
        """切换 drop zone 视觉状态（动态属性 + QSS 三态）。"""
        self.drop_label.setProperty("state", state)
        self.drop_label.style().unpolish(self.drop_label)
        self.drop_label.style().polish(self.drop_label)
        self._apply_icons(state)
        if state == "drag":
            self._zone_title.setText(_HINT_DRAG)
            self._zone_sub.setVisible(False)
        elif state == "selected":
            self._zone_title.setText(_HINT_SELECTED)
            self._zone_sub.setVisible(False)
        else:
            self._zone_title.setText(_HINT_IDLE)
            self._zone_sub.setVisible(True)

    def _reset_drop_style(self):
        self._set_drop_state("selected" if self._filepath else "")

    # ── 选择 ────────────────────────────────────────────
    def select_file(self):
        """打开文件选择对话框（快捷键 Ctrl+O 也走这里）。"""
        self._select_file()

    def _select_file(self):
        # 过滤串用「所有文件 (*)」：GTK / macOS 原生对话框里星号点星号会看不到
        # 没有扩展名的文件。
        path, _ = QFileDialog.getOpenFileName(
            self, "选择媒体文件",
            filter="媒体文件 (*.mp4 *.avi *.mkv *.mov *.webm *.wmv *.flv *.m4v "
                   "*.jpg *.jpeg *.png *.bmp *.webp *.gif *.tiff "
                   "*.mp3 *.wav *.aac *.flac *.ogg *.m4a *.wma);;所有文件 (*)"
        )
        if path:
            self.set_file(path)

    def _request_info(self):
        if self._filepath:
            self.info_requested.emit(self._filepath)

    def _type_badge(self, ext: str) -> str:
        if ext in VIDEO_EXTS or ext == '.gif':
            return "视频"
        if ext in IMAGE_EXTS:
            return "图片"
        if ext in AUDIO_EXTS:
            return "音频"
        return "文件"

    # ── 公开接口 ────────────────────────────────────────
    def set_file(self, path: str):
        if not os.path.isfile(path):
            return
        ext = Path(path).suffix.lower()
        if ext not in ALL_MEDIA_EXTS:
            # 先清空旧选择：否则界面显示"不支持的格式"，但页面的 _current_file
            # 仍指向上一个文件，点开始转换会静默转换旧文件。
            self.clear()
            self._name_label.setText(f"不支持的格式：{ext}")
            self._type_icon.setText("!")
            self._show_info_row()
            return
        self._filepath = path
        name = Path(path).name
        try:
            size_mb = os.path.getsize(path) / (1024 * 1024)
        except OSError:
            size_mb = 0
        self._type_icon.setText(ext.lstrip('.').upper()[:4])
        self._name_label.setText(name)
        self._name_label.setToolTip(escape_rich_text(path))
        self.file_info_label.setText(f"大小 {size_mb:.1f} MB")
        self._show_info_row()
        self._set_drop_state("selected")
        self.file_selected.emit(path)

    @property
    def filepath(self) -> str:
        return self._filepath

    def clear(self):
        if not self._filepath:
            return
        self._filepath = None
        self._name_label.setText("")
        self.file_info_label.setText("")
        self._set_drop_state("")
        self._hide_info_row()
        self.file_selected.emit('')

    # ── 信息条进出场（WinUI「Bare Minimum」：线性淡入淡出 83ms）──
    def _show_info_row(self):
        if self._info_row.isVisible():
            return
        self._info_row.setVisible(True)
        anim.fade_in(self._info_row)

    def _hide_info_row(self):
        if not self._info_row.isVisible():
            return
        anim.fade_out(self._info_row,
                      on_finished=lambda: self._info_row.setVisible(False))

    def set_file_info(self, info: dict):
        if not info.get('valid'):
            return
        parts = []
        if info.get('codec'):
            parts.append(f"编码 {info['codec']}")
        w, h = info.get('width', 0), info.get('height', 0)
        if w and h:
            res_desc = ''
            if w >= 3840:
                res_desc = ' 4K'
            elif w >= 1920:
                res_desc = ' 1080p'
            elif w >= 1280:
                res_desc = ' 720p'
            parts.append(f"分辨率 {w}×{h}{res_desc}")
        fps = info.get('fps', 0)
        if fps:
            parts.append(f"帧率 {fps} FPS")
        dur = info.get('duration', 0)
        if dur:
            if dur < 60:
                parts.append(f"时长 {int(dur)} 秒")
            elif dur < 3600:
                parts.append(f"时长 {int(dur // 60)}:{int(dur % 60):02d}")
            else:
                parts.append(
                    f"时长 {int(dur // 3600)}:{int((dur % 3600) // 60):02d}:{int(dur % 60):02d}")
        size_mb = info.get('size_mb', 0)
        if size_mb:
            if size_mb < 1024:
                parts.append(f"大小 {size_mb:.1f} MB")
            else:
                parts.append(f"大小 {size_mb / 1024:.2f} GB")
        if parts:
            self.file_info_label.setText("  ·  ".join(parts))
