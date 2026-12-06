"""通用容器组件：卡片（Card）与页头（PageHeader）。

所有页面共用，保证「卡片内边距 / 标题层级 / 间距」全局一致，
避免每个页面各写一份 QFrame + 手工 setContentsMargins。
"""
from PyQt6.QtWidgets import (
    QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSizePolicy,
)
from PyQt6.QtCore import Qt

from gui import design as D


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
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("cardHint")
        header_layout.addWidget(self.hint_label)
        self._header.setVisible(bool(title))
        root.addWidget(self._header)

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
    """页面标题栏：标题 + 一句话说明 + 右侧工具区。"""

    def __init__(self, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("pageHeader")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(D.SPACE_MD)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("pageTitle")
        text_col.addWidget(self.title_label)
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("pageSubtitle")
        self.subtitle_label.setVisible(bool(subtitle))
        text_col.addWidget(self.subtitle_label)
        layout.addLayout(text_col)
        layout.addStretch()

        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(D.SPACE_SM)
        layout.addLayout(self.actions)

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
