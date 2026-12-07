#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""POSIX 平台预演：在 Windows 开发机上把 ``core.platform_compat`` 钉成 Linux，
跑完整测试套件，提前发现「只写了 Windows 期望」或「假设 Windows 路径语义」的用例。

用法::

    python scripts/sim_posix_tests.py            # 全量
    python scripts/sim_posix_tests.py tests.test_updater tests.test_ffmpeg   # 指定模块

退出码 0 表示零失败。注意：本脚本只是**近似**预演（Path 仍是 Windows 语义、
真实子进程/系统命令不会变），最终以 GitHub Actions 的 ubuntu / macos job 为准。
"""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# GUI 测试需要无头平台；更新检查要关掉（测试里也会设，这里兜底）
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('MEDIACONVERTER_NO_UPDATE_CHECK', '1')

import core.platform_compat as pc  # noqa: E402


def _pin_posix() -> None:
    """把平台标志改成 Linux（模块常量在运行期被业务代码读取，改属性即可生效）"""
    pc.IS_WINDOWS = False
    pc.IS_MACOS = False
    pc.IS_LINUX = True
    pc.AUTO_UPDATE_SUPPORTED = False
    pc.EXE_SUFFIX = ''
    pc.FFMPEG_EXE = 'ffmpeg'
    pc.FFPROBE_EXE = 'ffprobe'


def main(argv) -> int:
    _pin_posix()
    if argv:
        names = argv
        loader = unittest.defaultTestLoader
        suite = unittest.TestSuite(loader.loadTestsFromName(name) for name in names)
    else:
        suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), top_level_dir=str(ROOT))

    result = unittest.TextTestRunner(verbosity=0).run(suite)
    failures = result.failures + result.errors
    print('\n=== FAILURES ===')
    for test, _ in failures:
        print(test.id())
    print(f'\nfail={len(result.failures)} error={len(result.errors)} run={result.testsRun}')
    return 0 if not failures else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
