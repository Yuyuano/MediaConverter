"""通用容器组件：卡片（Card）与页头（PageHeader）。

所有页面共用，保证「卡片内边距 / 标题层级 / 间距」全局一致，
避免每个页面各写一份 QFrame + 手工 setContentsMargins。

窄宽度处理
----------
* 卡片副标题用 `ElidedLabel`：空间不够时省略号，而不是被裁掉半个字。
* 页头用 `ResponsiveRow`：放不下时工具按钮自动换到标题下方一行。
"""
from PyQt6.QtWidgets import (
    QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSizePolicy,
)
from PyQt6.QtCore import Qt

from gui import design as D
from gui.widgets.responsive import ElidedLabel, ResponsiveRow


class Card(QFrame):
    """带可选标题栏的卡片容器。

    用法::

        card = Card("输出设置", hint="必填")
        card.add(widget)          # 追加到内容区
        card.add_layout(layout)
    """

    def __init__(self, title: str = "", hint: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(D.CARD_PADDING, D.CARD_PADDING,
                                D.CARD_PADDING, D.CARD_PADDING)
        root.setSpacing(D.SPACE_MD)

        self._header = QWidget()
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(D.SPACE_SM)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("cardTitle")
        header_layout.addWidget(self.title_label)
        header_layout.addStretch()
        self.hint_label = ElidedLabel(hint)
        self.hint_label.setObjectName("cardHint")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.hint_label, 1)
        # 先挂到布局（获得父控件）再设置可见性：无父控件的 QWidget 本身就是
        # 顶层窗口，提前 setVisible(True) 会让 Windows 闪出一个独立小窗口。
        root.addWidget(self._header)
        self._header.setVisible(bool(title))

        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(D.FORM_SPACING)
        root.addLayout(self.body)

    # ── 内容 API ──
    def add(self, widget):
        self.body.addWidget(widget)
        return widget

    def add_layout(self, layout):
        self.body.addLayout(layout)
        return layout

    def add_stretch(self, stretch: int = 1):
        self.body.addStretch(stretch)

    def set_title(self, text: str):
        self.title_label.setText(text)
        self._header.setVisible(bool(text))

    def set_hint(self, text: str):
        self.hint_label.setText(text)


class PageHeader(QWidget):
    """页面标题栏：标题 + 一句话说明 + 右侧工具区（窄宽度自动换行）。"""

    def __init__(self, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("pageHeader")

        text_col = QWidget()
        text_layout = QVBoxLayout(text_col)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("pageTitle")
        text_layout.addWidget(self.title_label)
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("pageSubtitle")
        self.subtitle_label.setWordWrap(True)      # 窄窗口换行，不裁断
        text_layout.addWidget(self.subtitle_label)
        # 必须等挂进布局（有父控件）后再控制可见性，否则会闪出独立小窗口
        self.subtitle_label.setVisible(bool(subtitle))

        actions = QWidget()
        self.actions = QHBoxLayout(actions)
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(D.SPACE_SM)
        self.actions.addStretch()

        self._row = ResponsiveRow([text_col, actions], stretches=[1, 0],
                                  spacing=D.SPACE_MD, parent=self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._row)

    def set_title(self, title: str, subtitle: str = ""):
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)
        self.subtitle_label.setVisible(bool(subtitle))

    def add_action(self, widget):
        self.actions.addWidget(widget)
        return widget


def field_label(text: str) -> QLabel:
    """表单字段标签（统一样式，不在控件里写 setStyleSheet）。"""
    lbl = QLabel(text)
    lbl.setObjectName("fieldLabel")
    lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
    return lbl
