#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 文件类弹窗：覆盖确认 / 单行输入 / 视频拼接 / 批量转换 / 命令预览

从 :mod:`tui.app` 拆出的 ``ModalScreen`` 子类（Tier 1 纯搬运，文案与交互
原样保留）。弹窗只通过 ``self.app`` 的公开能力与主应用交互；不 import
``tui.app``（避免循环导入），由 :mod:`tui.app` re-export 这些类。
"""

from pathlib import Path
from typing import List, Optional, Tuple

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static, Switch, TextArea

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
            yield Static(self._target, id='overwrite-path')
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
                 placeholder: str = '', value: str = ''):
        super().__init__()
        self._title = title
        self._label = label
        self._placeholder = placeholder
        self._value = value

    def compose(self) -> ComposeResult:
        with Vertical(id='prompt-box'):
            yield Static(self._title, classes='title')
            if self._label:
                yield Static(self._label, id='prompt-label')
            yield Input(value=self._value, placeholder=self._placeholder,
                        id='prompt-input')
            with Horizontal(classes='button-row'):
                yield Button(t('确定', 'OK'), variant='primary', id='prompt-ok')
                yield Button(t('取消', 'Cancel'), id='prompt-cancel')

    def on_mount(self) -> None:
        self.query_one('#prompt-input', Input).focus()

    def _submit(self) -> None:
        text = self.query_one('#prompt-input', Input).value.strip()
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


class ConcatModal(ModalScreen[Optional[Tuple[List[str], str, bool]]]):
    """视频拼接：每行一个路径，按行顺序合并。"""

    CSS = """
    ConcatModal { align: center middle; }
    #concat-box { width: 90%; height: 80%; padding: 1 2;
                  border: round $primary; background: $surface; }
    #concat-box .title { text-style: bold; }
    #concat-hint { color: $text-muted; margin-bottom: 1; }
    #concat-inputs { height: 1fr; }
    #concat-output { margin-top: 1; }
    #concat-copy-row { height: auto; align-vertical: middle; margin-top: 1; }
    #concat-copy-row Label { margin-left: 1; padding-top: 1; }
    .button-row { height: auto; align-horizontal: center; margin-top: 1; }
    .button-row Button { margin: 0 1; }
    """
    BINDINGS = [('escape', 'cancel', t('取消', 'Cancel'))]

    def __init__(self, initial_input: str = ''):
        super().__init__()
        self._initial_input = initial_input

    def compose(self) -> ComposeResult:
        with Vertical(id='concat-box'):
            yield Static(t('视频拼接', 'Concatenate videos'), classes='title')
            yield Static(
                t('每行一个视频路径，按行顺序拼接；流复制最快且无损。',
                  'One video path per line, joined in order; stream copy is fastest and lossless.'),
                id='concat-hint',
            )
            yield TextArea(
                text=self._initial_input,
                id='concat-inputs',
                placeholder=t('第一段视频路径\n第二段视频路径',
                              'First video path\nSecond video path'),
            )
            yield Input(
                value=self._default_output(),
                placeholder=t('输出文件路径（如 merged.mp4）', 'Output path (e.g. merged.mp4)'),
                id='concat-output',
            )
            with Horizontal(id='concat-copy-row'):
                yield Switch(value=True, id='concat-copy')
                yield Label(t('流复制（无损，推荐）', 'Stream copy (lossless, recommended)'))
            with Horizontal(classes='button-row'):
                yield Button(t('开始拼接', 'Start'), variant='primary', id='concat-go')
                yield Button(t('取消', 'Cancel'), id='concat-cancel')

    def _default_output(self) -> str:
        first = self._initial_input.strip()
        if not first:
            return ''
        source = Path(first)
        return str(source.with_name(f'{source.stem}_concat.mp4'))

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _start(self) -> None:
        lines = self.query_one('#concat-inputs', TextArea).text.splitlines()
        inputs = [line.strip().strip('"').strip("'") for line in lines]
        inputs = [line for line in inputs if line]
        output = self.query_one('#concat-output', Input).value.strip()
        if len(inputs) < 2:
            self.app.notify(
                t('请至少填写 2 个视频路径', 'Enter at least two video paths'),
                severity='warning', title=t('视频拼接', 'Concatenate'))
            return
        if not output:
            self.app.notify(
                t('请填写输出文件路径', 'Enter an output path'),
                severity='warning', title=t('视频拼接', 'Concatenate'))
            return
        stream_copy = bool(self.query_one('#concat-copy', Switch).value)
        self.dismiss((inputs, output, stream_copy))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'concat-go':
            self._start()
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
                yield Static(self._command_text, id='cmd-text')
            with Horizontal(classes='button-row'):
                yield Button(t('关闭', 'Close'), id='close')

    def action_close(self) -> None:
        """Esc 关闭"""
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """任意按钮关闭"""
        self.dismiss(None)
