#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 CHANGELOG.md 生成 GitHub Release 说明正文

约定（与 v5.6.0 及更早版本的 Release 说明一致）：

* 第一行是标题 ``# MediaConverter v<版本>``；
* 正文直接取 ``CHANGELOG.md`` 里该版本的段落（保留 ``###`` 子标题与列表）；
* **底部**保留一行指向完整 CHANGELOG 的链接。

用法::

    python scripts/release_notes.py                       # 版本取 core.constants.APP_VERSION，输出到 stdout
    python scripts/release_notes.py --output notes.md     # 写文件（CI 用）
    python scripts/release_notes.py --version 5.6.2 --changelog CHANGELOG.md
    python scripts/release_notes.py --strict --output notes.md   # 发版流水线用：缺段落即失败

找不到对应版本段落时默认不失败：输出标题 + 提示 + 底部链接，并往 stderr 打 warning；
``--strict`` 时返回非 0（发版必须写 CHANGELOG）。
"""

import argparse
import re
import sys
from pathlib import Path
from typing import Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CHANGELOG_NAME = 'CHANGELOG.md'
MISSING_NOTE = '该版本的更新说明暂未写入 CHANGELOG，请查看完整更新日志。'


def repo_url() -> str:
    """仓库地址（优先取 core.constants，便于测试替换）"""
    try:
        from core.constants import APP_REPO_URL
        return APP_REPO_URL
    except ImportError:  # pragma: no cover - 仅在脱离项目结构运行时可触发
        return 'https://github.com/Yuyuano/MediaConverter'


def changelog_url(url: Optional[str] = None) -> str:
    """完整 CHANGELOG 的链接（Release 说明底部那行）"""
    base = (url or repo_url()).rstrip('/')
    return f'{base}/blob/main/{CHANGELOG_NAME}'


def normalize_version(version: str) -> str:
    """去掉 ``v`` 前缀与空白，统一成 ``5.6.2`` 形式"""
    text = str(version or '').strip()
    if text[:1] in ('v', 'V'):
        text = text[1:]
    return text.strip()


def extract_section(changelog_text: str, version: str) -> Optional[str]:
    """从 CHANGELOG 文本里取出该版本的正文（不含版本标题行）

    Args:
        changelog_text: CHANGELOG.md 全文
        version: 版本号（可带 ``v`` 前缀）

    Returns:
        Optional[str]: 段落正文（去掉首尾空行）；找不到返回 None
    """
    target = normalize_version(version)
    if not target:
        return None
    heading_re = re.compile(
        r'^##\s+v?' + re.escape(target) + r'(?=$|[\s（(])',
        re.IGNORECASE,
    )
    lines = changelog_text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if heading_re.match(line):
            start = index + 1
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start, len(lines)):
        if lines[index].startswith('## '):
            end = index
            break
    body = '\n'.join(lines[start:end]).strip()
    return body or None


def build_notes(changelog_text: str, version: str, url: Optional[str] = None) -> Tuple[str, bool]:
    """组装 Release 说明

    Args:
        changelog_text: CHANGELOG.md 全文
        version: 版本号
        url: 仓库地址（默认取 core.constants.APP_REPO_URL）

    Returns:
        Tuple[str, bool]: (说明正文, 是否在 CHANGELOG 中找到了该版本)
    """
    clean = normalize_version(version)
    body = extract_section(changelog_text, clean)
    found = body is not None
    parts = [f'# MediaConverter v{clean}', '', body or MISSING_NOTE, '', f'**完整更新日志**：{changelog_url(url)}']
    return '\n'.join(parts).strip() + '\n', found


def default_version() -> str:
    """当前项目版本（core.constants.APP_VERSION）"""
    from core.constants import APP_VERSION
    return APP_VERSION


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='从 CHANGELOG 生成 Release 说明')
    parser.add_argument('--version', help='版本号（默认取 core.constants.APP_VERSION）')
    parser.add_argument('--changelog', default=str(ROOT / CHANGELOG_NAME), help='CHANGELOG 路径')
    parser.add_argument('--output', help='输出文件（默认写 stdout）')
    parser.add_argument(
        '--strict', action='store_true',
        help='CHANGELOG 缺少该版本段落时直接失败（发版流水线必须开启）')
    args = parser.parse_args(argv)

    version = normalize_version(args.version or default_version())
    path = Path(args.changelog)
    try:
        text = path.read_text(encoding='utf-8')
    except OSError as exc:
        print(f'[!] 读取 CHANGELOG 失败: {exc}', file=sys.stderr)
        return 1

    notes, found = build_notes(text, version)
    if not found:
        print(f'[!] CHANGELOG 中未找到 v{version} 的段落，已输出兜底说明', file=sys.stderr)
        if args.strict:
            print(f'[!] --strict 模式：拒绝发布缺少 CHANGELOG 段落的 v{version}', file=sys.stderr)
            return 1

    if args.output:
        out = Path(args.output)
        try:
            out.write_text(notes, encoding='utf-8')
        except OSError as exc:
            print(f'[!] 写入 {out} 失败: {exc}', file=sys.stderr)
            return 1
        print(f'[+] 已生成 Release 说明: {out}')
    else:
        print(notes, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
