#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 分层与硬性约束的静态检查

用 AST / 源码扫描把「架构约定」变成可回归的测试：

- ``worker.py`` 只做业务：不 import textual / PyQt6 / gui，不调用 call_from_thread；
- ``app.py`` 只做 UI：不直接起子进程、不拼 ffmpeg 参数，UI 更新走 call_from_thread；
- ``log_bridge.py`` 与 textual 无关（入口在 import App 之前就要能用它关闸门）；
- 入口 ``tui.py`` 必须在 import App 之前关闭控制台日志闸门；
- TUI 模块零 ``print``；文案必须 ``t('中文', 'English')`` 成对；
- GUI 与 TUI 互不 import（只共享 core）。
"""

import ast
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

TUI_DIR = ROOT / 'tui'
TUI_MODULES = sorted(p for p in TUI_DIR.glob('*.py'))
ENTRY = ROOT / 'tui.py'


def _imports(path: Path):
    """返回文件里 import 的顶层模块名集合（相对导入记为 '.xxx'）"""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                names.add('.' + (node.module or ''))
            elif node.module:
                names.add(node.module.split('.')[0])
    return names


def _source(path: Path) -> str:
    """读取源码文本"""
    return path.read_text(encoding='utf-8')


def _method_calls(path: Path, method: str):
    """返回文件里对 ``xxx.method(...)`` 的调用节点（docstring 中的同名字样不算）"""
    tree = ast.parse(_source(path))
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == method
    ]


class TestTuiLayering(unittest.TestCase):
    """分层职责与解耦约束"""

    def test_all_tui_modules_present(self):
        """关键分层文件齐全"""
        for name in ('__init__.py', 'app.py', 'worker.py', 'log_bridge.py', 'i18n.py'):
            self.assertTrue((TUI_DIR / name).is_file(), f'缺少 tui/{name}')
        self.assertTrue(ENTRY.is_file(), '缺少 TUI 入口 tui.py')

    def test_worker_has_no_ui_dependencies(self):
        """worker.py 只做业务：不依赖 textual / PyQt6 / gui"""
        imported = _imports(TUI_DIR / 'worker.py')
        for forbidden in ('textual', 'PyQt6', 'gui'):
            self.assertNotIn(forbidden, imported, f'worker.py 不应 import {forbidden}')

    def test_app_posts_ui_updates_via_call_from_thread(self):
        """app.py 的后台事件必须经 call_from_thread 投递"""
        calls = _method_calls(TUI_DIR / 'app.py', 'call_from_thread')
        self.assertGreaterEqual(len(calls), 1, 'app.py 未使用 call_from_thread 投递 UI 更新')

    def test_worker_never_touches_call_from_thread(self):
        """worker.py 不负责 UI 投递（由 app.py 的 call_from_thread 完成）"""
        self.assertEqual(
            _method_calls(TUI_DIR / 'worker.py', 'call_from_thread'), [],
            'worker.py 不应调用 call_from_thread（UI 投递由 app.py 负责）',
        )

    def test_log_bridge_has_no_textual_dependency(self):
        """log_bridge.py 必须能在 import App 之前使用（不得依赖 textual）"""
        self.assertNotIn('textual', _imports(TUI_DIR / 'log_bridge.py'))

    def test_app_is_ui_only(self):
        """app.py 不直接起子进程 / 不拼 ffmpeg 命令，UI 更新统一走 call_from_thread"""
        source = _source(TUI_DIR / 'app.py')
        imported = _imports(TUI_DIR / 'app.py')
        self.assertIn('textual', imported)
        self.assertNotIn('subprocess', imported, 'app.py 不应直接操作子进程（属于 worker 业务）')
        self.assertIn('call_from_thread', source)
        # 业务实现应该在 worker.py，而不是在 UI 层拼参数
        self.assertNotIn("'-c:v'", source)
        self.assertNotIn("'-ss'", source)

    def test_entry_installs_gate_before_importing_app(self):
        """入口必须在 import tui.app 之前关掉控制台日志闸门"""
        source = _source(ENTRY)
        gate_index = source.find('set_console_enabled(False)')
        import_index = source.find('from tui.app import')
        self.assertGreater(gate_index, -1, '入口未关闭控制台日志闸门')
        self.assertGreater(import_index, -1, '入口未导入 App')
        self.assertLess(gate_index, import_index, '必须先关闸门，再 import App')

    def test_no_print_in_tui(self):
        """TUI 模块与入口禁止 print（日志走 logging / RichLog / notify）"""
        pattern = re.compile(r'(?<![\w.])print\s*\(')
        for path in TUI_MODULES + [ENTRY]:
            self.assertIsNone(pattern.search(_source(path)), f'{path.name} 中禁止使用 print')

    def test_tui_does_not_import_gui(self):
        """TUI 与 GUI 解耦：tui/ 下不得 import gui"""
        for path in TUI_MODULES:
            self.assertNotIn('gui', _imports(path), f'{path.name} 不应 import gui')

    def test_gui_does_not_import_tui(self):
        """GUI 侧不反向依赖 TUI"""
        for path in sorted((ROOT / 'gui').rglob('*.py')):
            self.assertNotIn('tui', _imports(path), f'{path.relative_to(ROOT)} 不应 import tui')

    def test_worker_imports_without_textual_or_qt(self):
        """在干净子进程里 import worker，不应带出 textual / PyQt6"""
        code = (
            'import sys;'
            'sys.path.insert(0, %r);'
            'import tui.worker as w;'
            'assert "textual" not in sys.modules, "textual imported";'
            'assert "PyQt6" not in sys.modules, "PyQt6 imported";'
            'print("ok")'
        ) % str(ROOT)
        result = subprocess.run(
            [sys.executable, '-c', code],
            capture_output=True, text=True, timeout=120, cwd=str(ROOT),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ok', result.stdout)

    # ---------------- 跨平台硬约束 ----------------

    def test_no_hardcoded_windows_exe_names(self):
        """TUI 文案不得硬编码 ffmpeg.exe（统一走 platform_compat.FFMPEG_EXE）"""
        for path in TUI_MODULES + [ENTRY]:
            self.assertNotIn(
                'ffmpeg.exe', _source(path),
                f'{path.name} 硬编码了 ffmpeg.exe，请用 platform_compat.FFMPEG_EXE',
            )

    def test_i18n_uses_platform_language_helper(self):
        """系统语言探测走 core.platform_compat.user_language（三平台统一）"""
        source = _source(TUI_DIR / 'i18n.py')
        self.assertIn('platform_compat', source)
        self.assertIn('user_language', source)

    def test_i18n_ctypes_is_local_import(self):
        """i18n 不在模块顶层 import ctypes（冻结时不把 windll 当依赖）"""
        tree = ast.parse(_source(TUI_DIR / 'i18n.py'))
        top_level_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_level_imports.update(
                    alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level_imports.add(node.module.split('.')[0])
        self.assertNotIn('ctypes', top_level_imports)

    def test_app_uses_platform_compat(self):
        """app.py 的平台差异统一走 platform_compat（并做命令回显转义）"""
        source = _source(TUI_DIR / 'app.py')
        self.assertIn('platform_compat', source)
        self.assertIn('shell_join', source)
        self.assertIn('FFMPEG_EXE', source)

    def test_entry_prepare_stdio_is_platform_neutral(self):
        """入口 stdio 处理不再有 win32 提前返回（三平台都要 UTF-8 兜底）"""
        source = _source(ENTRY)
        self.assertNotIn("sys.platform != 'win32'", source)
        self.assertIn("errors='replace'", source)
        self.assertIn("encoding='utf-8'", source)


class TestI18nPairs(unittest.TestCase):
    """文案必须 t('中文', 'English') 成对"""

    @staticmethod
    def _i18n_calls():
        """收集所有 t(...) 调用节点及其所在文件"""
        found = []
        for path in TUI_MODULES:
            tree = ast.parse(_source(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == 't'
                ):
                    found.append((path, node))
        return found

    def test_enough_paired_strings(self):
        """TUI 面向用户的文案量级合理（防止漏接 t()）"""
        self.assertGreaterEqual(len(self._i18n_calls()), 40)

    def test_every_t_call_has_two_text_args(self):
        """t() 要么两个参数都是文案字面量，要么都是转发变量（table 里的成对文案）"""
        literal = (ast.Constant, ast.JoinedStr)
        for path, node in self._i18n_calls():
            self.assertGreaterEqual(
                len(node.args), 2, f'{path.name}: t() 必须同时提供中文与英文文案'
            )
            first, second = node.args[0], node.args[1]
            if not (isinstance(first, literal) or isinstance(second, literal)):
                # 转发式调用（如 t(zh, en)）允许；其成对文案在数据表里校验
                continue
            self.assertIsInstance(
                first, literal, f'{path.name}: t() 中文参数必须是文案字面量'
            )
            self.assertIsInstance(
                second, literal, f'{path.name}: t() 英文参数必须是文案字面量'
            )
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                self.assertRegex(
                    first.value, r'[\u4e00-\u9fff]',
                    f'{path.name}: t() 第一个参数应为中文文案',
                )


if __name__ == '__main__':
    unittest.main()
