#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Release 说明生成器（scripts/release_notes.py）测试

约定：说明正文直接取 CHANGELOG 对应版本段落，标题为 ``# MediaConverter v<版本>``，
底部保留一行完整 CHANGELOG 链接（与 v5.6.0 及更早版本的 Release 说明一致）。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

import release_notes  # noqa: E402

CHANGELOG_SAMPLE = """# 更新日志

## v9.9.9（2026-01-01）

### 新增 / 变更

- 第一项改动
- 第二项改动

### 工程 / CI

- 流水线改动

## v9.9.8（2025-12-31）

- 老版本改动
"""


class TestExtractSection(unittest.TestCase):
    """版本段落提取"""

    def test_extracts_section_body(self):
        body = release_notes.extract_section(CHANGELOG_SAMPLE, '9.9.9')
        self.assertIn('- 第一项改动', body)
        self.assertIn('### 工程 / CI', body)
        self.assertNotIn('## v9.9.9', body, '标题行不应出现在正文里')

    def test_stops_at_next_version(self):
        body = release_notes.extract_section(CHANGELOG_SAMPLE, '9.9.9')
        self.assertNotIn('老版本改动', body)

    def test_accepts_v_prefix_and_whitespace(self):
        self.assertIn('- 第一项改动',
                      release_notes.extract_section(CHANGELOG_SAMPLE, '  v9.9.9 '))

    def test_missing_version_returns_none(self):
        self.assertIsNone(release_notes.extract_section(CHANGELOG_SAMPLE, '1.0.0'))

    def test_does_not_match_longer_version(self):
        """9.9 不能匹配到 9.9.9 的段落"""
        self.assertIsNone(release_notes.extract_section(CHANGELOG_SAMPLE, '9.9'))


class TestBuildNotes(unittest.TestCase):
    """说明正文组装"""

    def test_header_content_and_footer(self):
        notes, found = release_notes.build_notes(
            CHANGELOG_SAMPLE, 'v9.9.9', url='https://github.com/example/repo')
        self.assertTrue(found)
        lines = notes.splitlines()
        self.assertEqual(lines[0], '# MediaConverter v9.9.9')
        self.assertIn('- 第二项改动', notes)

        last = [line for line in lines if line.strip()][-1]
        self.assertIn('完整更新日志', last, 'CHANGELOG 链接必须在说明底部')
        self.assertEqual(
            last, '**完整更新日志**：https://github.com/example/repo/blob/main/CHANGELOG.md')

    def test_missing_section_falls_back(self):
        notes, found = release_notes.build_notes(
            CHANGELOG_SAMPLE, '1.0.0', url='https://github.com/example/repo')
        self.assertFalse(found)
        self.assertIn('# MediaConverter v1.0.0', notes)
        self.assertIn(release_notes.MISSING_NOTE, notes)
        self.assertIn('完整更新日志', notes)

    def test_notes_end_with_single_newline(self):
        notes, _ = release_notes.build_notes(CHANGELOG_SAMPLE, '9.9.9')
        self.assertTrue(notes.endswith('\n'))
        self.assertFalse(notes.endswith('\n\n'))


class TestRealChangelog(unittest.TestCase):
    """仓库真实 CHANGELOG 与当前版本"""

    def test_current_version_section_exists(self):
        from core.constants import APP_VERSION
        text = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
        body = release_notes.extract_section(text, APP_VERSION)
        self.assertIsNotNone(body, f'CHANGELOG.md 缺少 v{APP_VERSION} 段落，发版说明会变成兜底文案')

    def test_cli_writes_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'notes.md'
            code = release_notes.main(['--version', '9.9.9', '--output', str(out),
                                       '--changelog', str(ROOT / 'CHANGELOG.md')])
            self.assertEqual(code, 0)
            content = out.read_text(encoding='utf-8')
        self.assertIn('# MediaConverter v9.9.9', content)
        self.assertIn('完整更新日志', content)

    def test_cli_strict_rejects_missing_section(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'notes.md'
            code = release_notes.main(['--version', '9.9.9', '--strict',
                                       '--output', str(out),
                                       '--changelog', str(ROOT / 'CHANGELOG.md')])
        self.assertNotEqual(code, 0, '发版流水线不允许静默退化成兜底说明')


if __name__ == '__main__':
    unittest.main()
