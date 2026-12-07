#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 文档结构契约测试

`AGENTS.md` 是给 AI agent 的入口文档，必须保持「短、规范、可路由」：
根文件只放项目概览 / 必备命令 / 全局护栏 / 上下文路由，细节拆到模块文档按需加载。
否则根文件会无限膨胀，最终超出 agent 的上下文预算而丢失内容。
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
AGENTS = ROOT / 'AGENTS.md'

REQUIRED_SECTIONS = (
    '# Project Overview',
    '## Essential Commands',
    '## Global Guardrails',
    '## Context Routing',
)

#: 根文档行数上限（超过说明该拆分了）
MAX_ROOT_LINES = 200

#: 必须存在的模块 / 主题文档
MODULE_DOCS = (
    ROOT / 'core' / 'Agent.md',
    ROOT / 'gui' / 'Agent.md',
    ROOT / 'tui' / 'Agent.md',
    ROOT / 'docs' / 'agent-guides' / 'platform.md',
    ROOT / 'docs' / 'agent-guides' / 'ffmpeg-and-gpu.md',
    ROOT / 'docs' / 'agent-guides' / 'build-and-release.md',
    ROOT / 'docs' / 'agent-guides' / 'testing.md',
)

_LINK_RE = re.compile(r'\]\(([^)]+)\)')


def _root_text() -> str:
    return AGENTS.read_text(encoding='utf-8')


def _routing_links(text: str) -> list:
    """取出 Context Routing 段落里的相对链接（忽略外链与锚点）"""
    section = text.split('## Context Routing', 1)
    if len(section) != 2:
        return []
    links = []
    for target in _LINK_RE.findall(section[1]):
        target = target.split('#', 1)[0].strip()
        if not target or target.startswith('http'):
            continue
        links.append(target)
    return links


class TestAgentsDocStructure(unittest.TestCase):
    """根 AGENTS.md 的格式与体积约束"""

    def test_root_exists(self):
        self.assertTrue(AGENTS.is_file(), '缺少根 AGENTS.md')

    def test_root_within_line_budget(self):
        lines = _root_text().splitlines()
        self.assertLessEqual(
            len(lines), MAX_ROOT_LINES,
            f'AGENTS.md 已 {len(lines)} 行，超过 {MAX_ROOT_LINES} 行上限：'
            '请把细节拆到模块文档并在 Context Routing 里挂链接')

    def test_required_sections(self):
        text = _root_text()
        for heading in REQUIRED_SECTIONS:
            with self.subTest(heading=heading):
                self.assertIn(heading, text, f'缺少章节: {heading}')

    def test_sections_in_order(self):
        text = _root_text()
        positions = [text.index(h) for h in REQUIRED_SECTIONS]
        self.assertEqual(positions, sorted(positions), '章节顺序应为 概览 → 命令 → 护栏 → 路由')

    def test_context_routing_links_exist(self):
        links = _routing_links(_root_text())
        self.assertGreaterEqual(len(links), 4, 'Context Routing 至少要挂 4 条模块文档')
        for target in links:
            with self.subTest(target=target):
                self.assertTrue((ROOT / target).is_file(), f'路由指向的文档不存在: {target}')

    def test_module_docs_are_meaningful(self):
        for path in MODULE_DOCS:
            with self.subTest(doc=path.name):
                self.assertTrue(path.is_file(), f'缺少模块文档: {path.relative_to(ROOT)}')
                lines = path.read_text(encoding='utf-8').splitlines()
                self.assertGreaterEqual(len(lines), 20,
                                        f'{path.relative_to(ROOT)} 内容过少（{len(lines)} 行）')
                self.assertTrue(lines[0].startswith('# '), '模块文档应有 H1 标题')

    def test_global_guardrails_cover_key_rules(self):
        """护栏必须覆盖平台隔离与产物目录两条最容易被违反的硬约束"""
        text = _root_text()
        guardrails = text.split('## Global Guardrails', 1)[1].split('## Context Routing', 1)[0]
        self.assertIn('platform_compat', guardrails)
        self.assertIn('history/', guardrails)


class TestPosixSimulationScript(unittest.TestCase):
    """POSIX 预演脚本存在且可导入（避免文档指向不存在的工具）"""

    def test_script_exists(self):
        self.assertTrue((ROOT / 'scripts' / 'sim_posix_tests.py').is_file())

    def test_docs_mention_script(self):
        testing_doc = (ROOT / 'docs' / 'agent-guides' / 'testing.md').read_text(encoding='utf-8')
        self.assertIn('sim_posix_tests.py', testing_doc)


if __name__ == '__main__':
    unittest.main()
