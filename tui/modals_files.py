#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 文件类弹窗：覆盖确认 / 单行输入 / 批量转换 / 命令预览

从 :mod:`tui.app` 拆出的 ``ModalScreen`` 子类（Tier 1 纯搬运，文案与交互
原样保留）。弹窗只通过 ``self.app`` 的公开能力与主应用交互；不 import
``tui.app``（避免循环导入），由 :mod:`tui.app` re-export 这些类。
"""

from typing import Optional

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, TextArea

from .i18n import t


class OverwriteModal(ModalScreen[str]):
    """输出文件已存在：覆盖 / 自动改名 / 取消"""

    CSS = """
    OverwriteModal { align: center middle; }
    #overwrite-box { width: 68; height: auto; padding: 1 2;
                     border: round $warning; background: $surface; }
    #overwrite-box .title { text-style: bold; }
    #overwrite-path { color: $text-muted; margin: 1 0; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'cancel', t('取消', 'Cancel'))]

    def __init__(self, target: str):
        super().__init__()
        self._target = target

    def compose(self) -> ComposeResult:
        with Vertical(id='overwrite-box'):
            yield Static(t('输出文件已存在', 'Output file already exists'), classes='title')
            # 路径可能包含 [ ] 等用户字符：禁止 markup，避免 MarkupError 或被吞字
            yield Static(self._target, id='overwrite-path', markup=False)
            with Horizontal(classes='button-row'):
                yield Button(t('覆盖', 'Overwrite'), variant='warning', id='overwrite')
                yield Button(t('自动改名', 'Auto rename'), variant='primary', id='rename')
                yield Button(t('取消', 'Cancel'), id='cancel')

    def action_cancel(self) -> None:
        """Esc 视为取消"""
        self.dismiss('cancel')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """按钮 → 返回选择"""
        self.dismiss(event.button.id or 'cancel')


class TextPromptModal(ModalScreen[Optional[str]]):
    """单行文本输入弹窗（预设命名 / 导入导出路径）。"""

    CSS = """
    TextPromptModal { align: center middle; }
    #prompt-box { width: 72; height: auto; padding: 1 2;
                  border: round $primary; background: $surface; }
    #prompt-box .title { text-style: bold; }
    #prompt-label { color: $text-muted; margin: 1 0; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'cancel', t('取消', 'Cancel'))]

    def __init__(self, title: str, label: str = '',
                 placeholder: str = '', value: str = '',
                 strip: bool = True):
        super().__init__()
        self._title = title
        self._label = label
        self._placeholder = placeholder
        self._value = value
        # 预设名去空白；路径保留首尾空格（合法路径可能以空格开头/结尾）
        self._strip = strip

    def compose(self) -> ComposeResult:
        with Vertical(id='prompt-box'):
            yield Static(self._title, classes='title', markup=False)
            if self._label:
                yield Static(self._label, id='prompt-label', markup=False)
            yield Input(value=self._value, placeholder=self._placeholder,
                        id='prompt-input')
            with Horizontal(classes='button-row'):
                yield Button(t('确定', 'OK'), variant='primary', id='prompt-ok')
                yield Button(t('取消', 'Cancel'), id='prompt-cancel')

    def on_mount(self) -> None:
        self.query_one('#prompt-input', Input).focus()

    def _submit(self) -> None:
        text = self.query_one('#prompt-input', Input).value
        if self._strip:
            text = text.strip()
        self.dismiss(text or None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == 'prompt-input':
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'prompt-ok':
            self._submit()
        else:
            self.dismiss(None)


class BatchModal(ModalScreen[Optional[str]]):
    """批量转换：多行粘贴文件路径（每行一个）"""

    CSS = """
    BatchModal { align: center middle; }
    #batch-box { width: 90%; height: 80%; padding: 1 2;
                 border: round $primary; background: $surface; }
    #batch-box .title { text-style: bold; }
    #batch-hint { color: $text-muted; margin-bottom: 1; }
    #batch-input { height: 1fr; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'cancel', t('取消', 'Cancel'))]

    def compose(self) -> ComposeResult:
        with Vertical(id='batch-box'):
            yield Static(t('批量转换', 'Batch conversion'), classes='title')
            yield Static(
                t('每行一个文件路径；行序即任务顺序，使用左栏当前的格式与参数。',
                  'One file path per line; line order is task order, '
                  'using the current format and options.'),
                id='batch-hint',
            )
            yield TextArea(
                id='batch-input',
                placeholder=t('粘贴文件路径，每行一个', 'Paste file paths, one per line'),
            )
            with Horizontal(classes='button-row'):
                yield Button(t('上移行', 'Move line up'), id='move-up')
                yield Button(t('下移行', 'Move line down'), id='move-down')
            with Horizontal(classes='button-row'):
                yield Button(t('开始转换', 'Start'), variant='primary', id='go')
                yield Button(t('取消', 'Cancel'), id='cancel')

    def _move_line(self, delta: int) -> None:
        """把光标所在行上移 / 下移（批量任务重排）。"""
        area = self.query_one('#batch-input', TextArea)
        row, _column = area.cursor_location
        lines = area.text.splitlines()
        target = row + int(delta)
        if not (0 <= row < len(lines) and 0 <= target < len(lines)):
            return
        lines[row], lines[target] = lines[target], lines[row]
        area.text = '\n'.join(lines)
        area.move_cursor((target, 0))

    def action_cancel(self) -> None:
        """Esc 视为取消"""
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """开始 → 返回文本；取消 → None；上移 / 下移 → 重排当前行"""
        button_id = event.button.id
        if button_id == 'go':
            self.dismiss(self.query_one('#batch-input', TextArea).text)
        elif button_id == 'move-up':
            self._move_line(-1)
        elif button_id == 'move-down':
            self._move_line(1)
        else:
            self.dismiss(None)


class CommandModal(ModalScreen[None]):
    """FFmpeg 命令预览（只读）"""

    CSS = """
    CommandModal { align: center middle; }
    #cmd-box { width: 90%; height: 80%; padding: 1 2;
               border: round $accent; background: $surface; }
    #cmd-box .title { text-style: bold; }
    #cmd-scroll { height: 1fr; margin: 1 0; border: round $panel; padding: 0 1; }
    .button-row { height: auto; align-horizontal: center; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'close', t('关闭', 'Close'))]

    def __init__(self, command_text: str):
        super().__init__()
        self._command_text = command_text

    def compose(self) -> ComposeResult:
        with Vertical(id='cmd-box'):
            yield Static(t('FFmpeg 命令预览', 'FFmpeg command preview'), classes='title')
            with VerticalScroll(id='cmd-scroll'):
                # 命令里含用户路径 / filter 参数（如 [hevc @ 0x…]）：禁止 markup
                yield Static(self._command_text, id='cmd-text', markup=False)
            with Horizontal(classes='button-row'):
                yield Button(t('关闭', 'Close'), id='close')

    def action_close(self) -> None:
        """Esc 关闭"""
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """任意按钮关闭"""
        self.dismiss(None)


class ConfirmModal(ModalScreen[bool]):
    """通用确认弹窗（覆盖已有文件等破坏性操作前确认）"""

    CSS = """
    ConfirmModal { align: center middle; }
    #confirm-box { width: 72; height: auto; padding: 1 2;
                   border: round $warning; background: $surface; }
    #confirm-box .title { text-style: bold; }
    #confirm-message { color: $text-muted; margin: 1 0; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'cancel', t('取消', 'Cancel'))]

    def __init__(self, title: str, message: str, confirm_label: str = ''):
        super().__init__()
        self._title = title
        self._message = message
        self._confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id='confirm-box'):
            yield Static(self._title, classes='title', markup=False)
            yield Static(self._message, id='confirm-message', markup=False)
            with Horizontal(classes='button-row'):
                yield Button(
                    self._confirm_label or t('确认', 'Confirm'),
                    variant='warning', id='confirm-ok',
                )
                yield Button(t('取消', 'Cancel'), id='confirm-cancel')

    def action_cancel(self) -> None:
        """Esc 视为取消"""
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """确认 → True；取消 → False"""
        self.dismiss(event.button.id == 'confirm-ok')
