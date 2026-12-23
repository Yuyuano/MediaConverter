"""视频池：剪辑页「已导入视频池」面板（独立可复用控件）。

职责
----
* 收集用户导入的视频路径（顶部「添加」按钮 / 从资源管理器拖入），
  按导入顺序展示，并在标题栏提示「拖到时间轴」；
* 展示**页面回填**的时长 / 状态（本控件不碰 ffprobe / FFmpeg，读取文件由页面做）；
* 作为拖拽源：把条目拖到时间轴时输出自定义 MIME ``CLIP_MIME``，payload 为
  UTF-8 JSON（``{"source": 绝对路径, "duration": 秒, ...}``），并附
  ``text/uri-list`` 兼容外部程序；
* 只发信号、不直接改页面 / 时间轴：

  - ``files_added(list)``：用户新导入的**绝对路径**（信号发出时路径**已经**
    加入池内，即 :meth:`MediaPool.add_paths` 已完成；已去重、已过滤非视频）；
  - ``clip_activated(str)``：双击条目（页面可据此追加到时间轴）；
  - ``selection_changed(str)``：当前选中条目路径（无选中为 ``''``）。

接线提示（页面负责）
--------------------
* ``files_added`` 里逐条探测媒体信息，完成后调 :meth:`MediaPool.set_clip_info`
  回填时长 / 状态；本控件只拒绝非视频扩展名，不校验文件是否存在。
  **探测不要依赖 ``add_paths()`` 的返回值**：信号发出时条目已在池内，页面对
  ``files_added`` 里的路径再调一次 ``add_paths`` 会得到 0（表示「已在池中」），
  页面应据「是否已探测过」决定是否启动探测。
* 拖放的 insert index 由时间轴按鼠标 x 坐标计算，池子不猜位置；
  时间轴可用 :func:`payload_from_mime` 读取 payload 里的 ``duration`` 等信息。
* 自定义 MIME 的解析逻辑在 :meth:`MediaPool._paths_from_mime`（静态方法），
  时间轴 / 页面可直接复用。

样式
----
只复用既有 QSS 类（``card`` / ``fileName`` / ``fileInfo`` / ``dialogHint`` /
``ghostBtn``），不新增颜色 / 字号 / QSS 规则；间距与按钮高度全部走
:mod:`gui.design`。
"""
import json
import math
import os
from pathlib import Path

from PyQt6.QtCore import QMimeData, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import (
    QAbstractItemView, QFileDialog, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from core.constants import VIDEO_EXTS
from gui import design as D
from gui.helpers import escape_rich_text
from gui.widgets.card import Card
from gui.widgets.responsive import ElidedLabel, ResponsiveGrid

#: 视频池条目拖到时间轴 / 页面时使用的自定义 MIME 类型。
CLIP_MIME = 'application/x-mediaconverter-clip'

#: 条目数据（路径 / 时长 / 分辨率…）在 ``QListWidgetItem`` 上的用户角色。
CLIP_DATA_ROLE = Qt.ItemDataRole.UserRole

#: 控件自身最小宽度（px）。页面把池子放在时间轴左侧时用
#: :data:`gui.design.POOL_MIN_W`（260）作为实际分栏宽度；控件独立使用时同样
#: 允许缩到 260px（Card 内边距后内容区约 228px）。按钮行由 ResponsiveGrid
#: 自动折行，不会裁切文字；文件名在空间不足时中间省略（保留扩展名），
#: 悬停条目 / 文件名可看完整路径。
POOL_MIN_WIDTH = D.POOL_MIN_W

#: 视频池空状态文案（有内容时隐藏）。
_EMPTY_HINT = "还没有导入视频。点“添加视频”或把视频拖到这里。"

#: 条目第 2 行里「已探测」的状态文案。
_STATUS_READY = "就绪"
#: 条目第 2 行里「探测失败」的状态文案。
_STATUS_FAILED = "无法读取"


def _is_video_path(path: str) -> bool:
    """路径扩展名是否属于视频格式（``core.constants.VIDEO_EXTS``）。"""
    if not isinstance(path, str) or not path.strip():
        return False
    return Path(path.strip()).suffix.lower() in VIDEO_EXTS


def _path_key(path: str) -> str:
    """去重键：``normcase(abspath(path))``。

    Windows 上大小写不敏感（``C:\\A.MP4`` 与 ``c:\\a.mp4`` 视为同一路径），
    POSIX 上保持原样（大小写敏感文件系统是两个文件）。
    """
    if not isinstance(path, str) or not path.strip():
        return ''
    try:
        return os.path.normcase(os.path.abspath(path.strip()))
    except (OSError, ValueError):
        return ''


def _as_seconds(value) -> float:
    """把任意值收敛成非负有限秒数（``None`` / NaN / 负数 → 0）。"""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(seconds) or seconds < 0:
        return 0.0
    return seconds


def _format_duration(seconds: float) -> str:
    """秒 → ``mm:ss.mmm``（超过 1 小时用 ``h:mm:ss.mmm``）。"""
    total_ms = int(round(_as_seconds(seconds) * 1000))
    hours, rem = divmod(total_ms, 3600 * 1000)
    minutes, rem = divmod(rem, 60 * 1000)
    secs, millis = divmod(rem, 1000)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}.{millis:03d}"
    return f"{minutes:02d}:{secs:02d}.{millis:03d}"


def _format_resolution(data: dict) -> str:
    """``1920×1080``（宽高都已知时）；未知返回 ``''``。"""
    try:
        width = int(data.get('width') or 0)
        height = int(data.get('height') or 0)
    except (TypeError, ValueError):
        return ''
    if width > 0 and height > 0:
        return f"{width}×{height}"
    return ''


def _status_text(data: dict) -> str:
    """条目的第 2 行：``时长 mm:ss.mmm · 1920×1080 · 就绪``。

    分辨率为页面回填的已知信息时追加（未知就不写，避免误导）；未知时长显示
    「读取中…」。整行由 ``ElidedLabel`` 绘制，窄面板下省略而不是硬裁。
    """
    if data.get('valid') is False:
        return f"时长 — · {_STATUS_FAILED}"
    duration = _as_seconds(data.get('duration'))
    if duration > 0:
        parts = [f"时长 {_format_duration(duration)}"]
        resolution = _format_resolution(data)
        if resolution:
            parts.append(resolution)
        parts.append(_STATUS_READY)
        return ' · '.join(parts)
    return "时长 读取中…"


def _item_tooltip(data: dict) -> str:
    """条目悬停提示：完整文件名 + 绝对路径 + 完整信息行（不受省略影响）。"""
    path = str(data.get('path') or '')
    name = str(data.get('name') or '') or os.path.basename(path)
    # tooltip 默认按富文本解析：文件名 / 路径是用户可控文本，先转义
    lines = [escape_rich_text(line) for line in (name, path) if line]
    lines.append(_status_text(data))
    if data.get('valid') is False:
        lines.append("无法读取视频信息（可尝试重新添加）")
    return '\n'.join(lines)


def _payload_from_data(data: dict) -> dict:
    """把条目数据转成拖拽 payload（只带已知字段，未知时长不写 duration）。"""
    payload = {'source': data.get('path') or ''}
    duration = _as_seconds(data.get('duration'))
    if duration > 0:
        payload['duration'] = duration
    for key in ('width', 'height'):
        try:
            value = int(data.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            payload[key] = value
    try:
        fps = float(data.get('fps') or 0.0)
    except (TypeError, ValueError):
        fps = 0.0
    if math.isfinite(fps) and fps > 0:
        payload['fps'] = fps
    if isinstance(data.get('has_audio'), bool):
        payload['has_audio'] = data['has_audio']
    return payload


def payload_from_mime(mime) -> dict:
    """从 ``QMimeData`` 里取出视频池 payload；没有 / 损坏时返回 ``{}``。

    时间轴或页面需要 payload 里的 ``duration`` / ``width`` 等字段时可直接调用，
    不必自己 ``json.loads``。
    """
    if mime is None or not mime.hasFormat(CLIP_MIME):
        return {}
    try:
        payload = json.loads(bytes(mime.data(CLIP_MIME)).decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


class _ClipItemWidget(QWidget):
    """两行条目：文件名（中间省略，保留扩展名）+ 时长 / 分辨率 / 状态小字。

    两行都用 :class:`ElidedLabel`：窄面板下绘制省略号而不是把文字硬裁成半个字。
    文件名用 **中间省略**，开头与 ``.mkv`` 等扩展名始终可见；完整文件名、路径与
    信息行放在悬停提示里。

    注意：QSS ``QListWidget::item`` 的 padding 会压扁 ``setItemWidget`` 的条目
    （文字上下被裁），因此 ``material.qss`` 对 ``#mediaPoolList::item`` 取消了
    padding；内边距与行距在这里统一控制，上下各留 ``SPACE_SM``。
    """

    def __init__(self, name: str, info_text: str, parent=None):
        super().__init__(parent)
        self._name = name or ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(D.SPACE_MD, D.SPACE_SM,
                                  D.SPACE_MD, D.SPACE_SM)
        layout.setSpacing(D.SPACE_XS)

        self.name_label = ElidedLabel(self._name,
                                      elide_mode=Qt.TextElideMode.ElideMiddle)
        self.name_label.setObjectName("fileName")
        layout.addWidget(self.name_label)

        self.info_label = ElidedLabel(info_text)
        self.info_label.setObjectName("fileInfo")
        layout.addWidget(self.info_label)

    def set_info_text(self, text: str):
        self.info_label.setText(text)

    def full_name(self) -> str:
        """完整文件名（供测试 / 页面使用，不受显示宽度影响）。"""
        return self._name

    def polished_size_hint(self) -> QSize:
        """按当前样式（QSS 字号）测量条目高度，保证两行文字不被裁断。

        QSS ``QListWidget::item`` 的 ``border-bottom``（1px）画在行高内部，
        ``setItemWidget`` 的控件只能拿到「行高 − 1px」的内容区；这里把边框
        算进 sizeHint，否则两行文字中较矮的一行会被压掉 1px。
        """
        widget = self
        for label in (self.name_label, self.info_label):
            label.ensurePolished()
        widget.ensurePolished()
        hint = widget.sizeHint()
        return QSize(0, max(hint.height(), D.H_BUTTON) + 1)


class _PoolListWidget(QListWidget):
    """视频池列表：只作拖拽源（DragOnly），拖拽时输出自定义 MIME。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("mediaPoolList")
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setToolTip("拖动条目到时间轴添加剪辑（双击直接追加）")

    def mimeData(self, items):  # noqa: N802 - Qt 虚函数名
        """把首个拖拽条目输出成「自定义 MIME + text/uri-list」。"""
        item_list = list(items) if items is not None else []
        if not item_list:
            return QMimeData()
        data = item_list[0].data(CLIP_DATA_ROLE)
        if not isinstance(data, dict) or not data.get('path'):
            # 不是本控件创建的条目：保持 QListWidget 的默认行为
            return super().mimeData(item_list)

        payload = _payload_from_data(data)
        mime = QMimeData()
        mime.setData(CLIP_MIME,
                     json.dumps(payload, ensure_ascii=False).encode('utf-8'))
        source = payload.get('source')
        if source:
            # setUrls 会一并写入 text/uri-list，方便资源管理器 / 其它程序接收
            mime.setUrls([QUrl.fromLocalFile(source)])
        return mime


class MediaPool(QWidget):
    """「已导入视频池」面板：导入 / 去重 / 回填信息 / 拖拽源。

    用法::

        pool = MediaPool()
        pool.files_added.connect(self._probe_pool_files)
        pool.clip_activated.connect(self._append_clip_to_timeline)
        layout.addWidget(pool)
        # 探测完成后回填：
        pool.set_clip_info(path, duration=12.5, valid=True,
                           width=1920, height=1080, fps=30.0, has_audio=True)
    """

    #: 用户新导入的视频绝对路径列表（已去重、已过滤非视频）
    files_added = pyqtSignal(list)
    #: 双击条目：条目路径
    clip_activated = pyqtSignal(str)
    #: 当前选中条目路径（无选中为 ``''``）
    selection_changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("mediaPool")
        self.setAcceptDrops(True)
        self.setMinimumWidth(POOL_MIN_WIDTH)
        self._build_ui()
        self._sync_empty_state()

    # ══════════════════════════════════════════════════════
    #  构建
    # ══════════════════════════════════════════════════════
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.card = Card("视频池", "拖到时间轴")
        root.addWidget(self.card)

        # 顶部按钮行：添加 / 移除 / 清空
        # 面板最小宽度只有 200px（Card 内边距后内容区约 168px），三个按钮用
        # ResponsiveGrid 等宽折行：放得下是一行三列，再窄自动换成两列 / 一列，
        # 保证按钮文字不被裁切；它的 minimumSizeHint 不索取宽度，
        # 因此不会把页面底部的分割器撑得比 design.POOL_MIN_W 更宽。
        self.btn_add = self._tool_button("添加", "添加视频到池")
        self.btn_remove = self._tool_button("移除", "移除所选")
        self.btn_clear = self._tool_button("清空", "清空视频池")
        self.btn_add.clicked.connect(lambda: self._on_add_clicked())
        self.btn_remove.clicked.connect(lambda: self.remove_selected())
        self.btn_clear.clicked.connect(lambda: self.clear())

        self._toolbar = ResponsiveGrid(
            [self.btn_add, self.btn_remove, self.btn_clear],
            spacing=D.SPACE_SM, max_columns=3)
        self.card.add(self._toolbar)

        # 列表 / 空状态：用堆叠布局二选一，空状态与列表互斥显示
        self.list_widget = _PoolListWidget()
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.list_widget.itemSelectionChanged.connect(self._on_selection_changed)

        self.empty_label = QLabel(_EMPTY_HINT)
        self.empty_label.setObjectName("dialogHint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Expanding)

        # 用 QStackedWidget（有父容器）而不是裸 QStackedLayout：直接 addWidget
        # 到无父 layout 时，Qt 会立即显示第一个子控件，而它当时还没有父控件，
        # Windows 上会先映射出一个独立小窗口（启动闪窗的老 bug）。
        self._stack = QStackedWidget()
        self._stack.setSizePolicy(QSizePolicy.Policy.Expanding,
                                  QSizePolicy.Policy.Expanding)
        self._stack.addWidget(self.empty_label)
        self._stack.addWidget(self.list_widget)
        self.card.add(self._stack)

    @staticmethod
    def _tool_button(text: str, tooltip: str) -> QPushButton:
        """统一风格的池子工具按钮（高度走 design，样式复用 ghostBtn）。"""
        button = QPushButton(text)
        button.setObjectName("ghostBtn")
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        D.apply_control_height(button, D.H_BUTTON)
        return button

    # ══════════════════════════════════════════════════════
    #  导入 / 数据回填
    # ══════════════════════════════════════════════════════
    def _on_add_clicked(self):
        """「添加」按钮：文件对话框（过滤器与剪辑页「打开视频」一致）。"""
        filters = '视频文件 (' + ' '.join(
            f'*{ext}' for ext in sorted(VIDEO_EXTS)) + ');;所有文件 (*)'
        paths, _selected = QFileDialog.getOpenFileNames(
            self, "添加视频到视频池", '', filters)
        if not paths:
            return
        added = self._append_paths(paths)
        if added:
            self.files_added.emit(added)

    def add_paths(self, paths: list[str]) -> int:
        """批量加入视频路径（静默，不发信号），返回实际新增条数。

        去重键为 ``normcase(abspath(path))``；空路径 / 非视频扩展名会被忽略。
        本方法不校验文件是否存在（读取失败由页面通过 ``set_clip_info(valid=False)``
        反馈，池子只负责收集与展示）。
        """
        return len(self._append_paths(paths))

    def _append_paths(self, paths) -> list[str]:
        added: list[str] = []
        for raw in paths or []:
            if not isinstance(raw, str):
                continue
            text = raw.strip()
            if not _is_video_path(text):
                continue
            key = _path_key(text)
            if not key or self._find_item(key) is not None:
                continue
            display = os.path.abspath(text)
            self._append_item(display, key)
            added.append(display)
        if added:
            self._sync_empty_state()
        return added

    def _append_item(self, path: str, key: str) -> QListWidgetItem:
        data = {
            'path': path,
            'key': key,
            'name': os.path.basename(path),
            'duration': 0.0,
            'valid': None,
            'width': 0,
            'height': 0,
            'fps': 0.0,
            'has_audio': None,
        }
        item = QListWidgetItem()
        item.setData(CLIP_DATA_ROLE, data)
        item.setToolTip(_item_tooltip(data))

        widget = _ClipItemWidget(data['name'], _status_text(data))
        self.list_widget.addItem(item)
        self.list_widget.setItemWidget(item, widget)
        item.setSizeHint(widget.polished_size_hint())
        return item

    def set_clip_info(self, path: str, duration: float,
                      valid: bool = True, *,
                      width: int = 0, height: int = 0,
                      fps: float = 0.0, has_audio=None) -> None:
        """回填页面探测到的媒体信息（时长 / 状态 / 可选的分辨率等）。

        Args:
            path: 池内条目的路径（与 ``add_paths`` 传入的同一个文件）
            duration: 时长（秒）；``None`` / 0 表示未知，显示「读取中…」
            valid: 是否成功读取；``False`` 显示「无法读取」，``None`` 保持读取中
            width: 视频宽（px），未知传 0；会随拖拽 payload 带给时间轴
            height: 视频高（px），未知传 0
            fps: 帧率，未知传 0
            has_audio: 是否有音轨；``None`` 表示未知（不写入 payload）

        路径不在池内时静默忽略（条目可能已被用户移除）。
        """
        item = self._find_item(_path_key(path))
        if item is None:
            return
        data = dict(item.data(CLIP_DATA_ROLE) or {})
        data['duration'] = _as_seconds(duration)
        data['valid'] = None if valid is None else bool(valid)
        for field, value in (('width', width), ('height', height)):
            try:
                number = int(value or 0)
            except (TypeError, ValueError):
                number = 0
            data[field] = max(0, number)
        try:
            fps_value = float(fps or 0.0)
        except (TypeError, ValueError):
            fps_value = 0.0
        data['fps'] = fps_value if math.isfinite(fps_value) and fps_value > 0 else 0.0
        data['has_audio'] = None if has_audio is None else bool(has_audio)
        item.setData(CLIP_DATA_ROLE, data)

        widget = self.list_widget.itemWidget(item)
        if isinstance(widget, _ClipItemWidget):
            widget.set_info_text(_status_text(data))
            item.setSizeHint(widget.polished_size_hint())
        item.setToolTip(_item_tooltip(data))

    # ══════════════════════════════════════════════════════
    #  查询 / 删除
    # ══════════════════════════════════════════════════════
    def _find_item(self, key: str):
        if not key:
            return None
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            data = item.data(CLIP_DATA_ROLE)
            if isinstance(data, dict) and data.get('key') == key:
                return item
        return None

    def paths(self) -> list[str]:
        """池内全部路径（按导入顺序）。"""
        result = []
        for row in range(self.list_widget.count()):
            data = self.list_widget.item(row).data(CLIP_DATA_ROLE)
            path = data.get('path') if isinstance(data, dict) else ''
            if path:
                result.append(path)
        return result

    def count(self) -> int:
        """池内条目数。"""
        return self.list_widget.count()

    def selected_path(self) -> str:
        """当前选中条目路径；无选中（或多选时取第一个）为 ``''``。"""
        items = self.list_widget.selectedItems()
        if not items:
            return ''
        data = items[0].data(CLIP_DATA_ROLE)
        return data.get('path', '') if isinstance(data, dict) else ''

    def remove_selected(self) -> list[str]:
        """移除选中条目，返回被移除的路径列表（按列表顺序）。"""
        items = sorted(self.list_widget.selectedItems(),
                       key=self.list_widget.row)
        paths = []
        self.list_widget.blockSignals(True)
        for item in items:
            data = item.data(CLIP_DATA_ROLE)
            path = data.get('path', '') if isinstance(data, dict) else ''
            if path:
                paths.append(path)
            self._take_item(item)
        self.list_widget.blockSignals(False)
        self._sync_empty_state()
        if paths:
            self.selection_changed.emit('')
        return paths

    def clear(self) -> None:
        """清空池子（不影响时间轴 / 页面正在编辑的文件）。"""
        had_items = self.list_widget.count() > 0
        self.list_widget.blockSignals(True)
        while self.list_widget.count():
            self._take_item(self.list_widget.item(0))
        self.list_widget.blockSignals(False)
        self._sync_empty_state()
        if had_items:
            self.selection_changed.emit('')

    def _take_item(self, item: QListWidgetItem):
        """移除条目及其自定义条目控件（setItemWidget 的控件需手动释放）。"""
        widget = self.list_widget.itemWidget(item)
        if widget is not None:
            self.list_widget.removeItemWidget(item)
            widget.deleteLater()
        row = self.list_widget.row(item)
        if row >= 0:
            self.list_widget.takeItem(row)

    # ══════════════════════════════════════════════════════
    #  空状态 / 选中状态
    # ══════════════════════════════════════════════════════
    def _sync_empty_state(self):
        has_items = self.list_widget.count() > 0
        self._stack.setCurrentWidget(
            self.list_widget if has_items else self.empty_label)
        self.btn_remove.setEnabled(bool(self.list_widget.selectedItems()))
        self.btn_clear.setEnabled(has_items)

    def _on_selection_changed(self):
        self.btn_remove.setEnabled(bool(self.list_widget.selectedItems()))
        self.selection_changed.emit(self.selected_path())

    def _on_item_double_clicked(self, item: QListWidgetItem):
        data = item.data(CLIP_DATA_ROLE)
        path = data.get('path', '') if isinstance(data, dict) else ''
        if path:
            self.clip_activated.emit(path)

    # ══════════════════════════════════════════════════════
    #  从资源管理器拖入文件
    # ══════════════════════════════════════════════════════
    def dragEnterEvent(self, event: QDragEnterEvent):
        if self._paths_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent):
        if self._paths_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        added = self._append_paths(self._paths_from_mime(event.mimeData()))
        if not added:
            event.ignore()
            return
        event.acceptProposedAction()
        self.files_added.emit(added)

    @staticmethod
    def _paths_from_mime(mime) -> list[str]:
        """解析拖拽 MIME → 视频路径列表（视频池 MIME 或本地文件 URL）。

        * ``CLIP_MIME``：取 JSON 里的 ``source``（来自本控件的条目，天然是视频）；
        * ``text/uri-list``：只保留扩展名属于 ``VIDEO_EXTS`` 的本地文件；
        * 非视频 / 无法解析时返回 ``[]``。时间轴 / 页面可直接复用该方法。
        """
        if mime is None:
            return []
        payload = payload_from_mime(mime)
        source = payload.get('source')
        if isinstance(source, str) and source.strip():
            return [source.strip()]

        if not mime.hasUrls():
            return []
        result = []
        seen = set()
        for url in mime.urls():
            path = url.toLocalFile()
            if not _is_video_path(path):
                continue
            key = _path_key(path)
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            result.append(path)
        return result
