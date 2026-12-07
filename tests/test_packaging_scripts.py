#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打包 shell 脚本静态契约测试（Linux AppImage / macOS dmg）

这些脚本无法在 Windows 上执行，但它们会直接跑在 CI 的 ubuntu / macos runner 上，
所以把「一眼能查出来、却会导致发布失败」的约定固化成用例：

- 必须是 bash + ``set -euo pipefail``；
- 换行必须是 LF（CRLF 的 bash 脚本在 Linux/macOS 上会 ``bad interpreter``）；
- **变量紧跟非 ASCII 字符时必须写成 ``${VAR}``**：macOS 自带的 bash 3.2 会把
  多字节字符的首字节当成变量名的一部分，报 ``OUT_NAME<乱码>: unbound variable``
  （CI 上真实踩过）；
- 平台守卫与必需的命令行参数检查不能丢。
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPTS = (
    ROOT / 'packaging' / 'linux' / 'build_appimage.sh',
    ROOT / 'packaging' / 'macos' / 'make_dmg.sh',
)

# 裸变量紧跟非 ASCII 字符（中文 / 全角括号等）
_BARE_VAR_BEFORE_CJK = re.compile(r'\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7F])')


class TestPackagingScripts(unittest.TestCase):
    """两个打包脚本的静态契约"""

    def test_scripts_exist(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                self.assertTrue(script.is_file(), f'缺少脚本: {script}')

    def test_bash_strict_mode(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                text = script.read_text(encoding='utf-8')
                self.assertTrue(text.startswith('#!/usr/bin/env bash'))
                self.assertIn('set -euo pipefail', text)

    def test_lf_line_endings(self):
        """CRLF 会让 bash 报 bad interpreter"""
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                raw = script.read_bytes()
                self.assertNotIn(b'\r\n', raw, f'{script.name} 必须用 LF 换行')

    def test_no_bare_variable_before_non_ascii(self):
        """bash 3.2（macOS 自带）会把紧跟变量的多字节字符吃进变量名"""
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                text = script.read_text(encoding='utf-8')
                offenders = [
                    line.strip()
                    for line in text.splitlines()
                    if _BARE_VAR_BEFORE_CJK.search(line)
                ]
                self.assertEqual(offenders, [],
                                 f'{script.name} 有裸变量紧跟非 ASCII 字符，请改用 ${{VAR}}')

    def test_appimage_requires_two_args(self):
        text = (ROOT / 'packaging' / 'linux' / 'build_appimage.sh').read_text(encoding='utf-8')
        self.assertIn('if [ "$#" -ne 2 ]', text)
        self.assertIn('APPIMAGETOOL', text)
        self.assertIn('--appimage-extract-and-run', text)

    def test_dmg_guards_darwin(self):
        text = (ROOT / 'packaging' / 'macos' / 'make_dmg.sh').read_text(encoding='utf-8')
        self.assertIn('uname -s', text)
        self.assertIn('Darwin', text)
        self.assertIn('hdiutil create', text)
        self.assertIn('-format UDZO', text)

    def test_dmg_reads_version_from_project_not_plist(self):
        """版本号唯一来源是 core/constants.py：Info.plist 默认 0.0.0 不能进包名"""
        text = (ROOT / 'packaging' / 'macos' / 'make_dmg.sh').read_text(encoding='utf-8')
        self.assertIn('core.constants import APP_VERSION', text)
        self.assertLess(text.index('core.constants import APP_VERSION'),
                        text.index('PlistBuddy'),
                        '应先读项目 APP_VERSION，读不到才退回 Info.plist')

    def test_appimage_reads_version_from_project(self):
        text = (ROOT / 'packaging' / 'linux' / 'build_appimage.sh').read_text(encoding='utf-8')
        self.assertIn('core.constants import APP_VERSION', text)


if __name__ == '__main__':
    unittest.main()
