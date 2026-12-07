#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 Inno Setup 把四个便携版目录打成 Windows 安装包。

**仅支持 Windows**：Inno Setup 与它产出的 ``*-setup.exe`` 都是 Windows 专有，
在 Linux / macOS 上本脚本会打印一行提示并直接返回 0（不报错、不影响 CI），
POSIX 的发布包请分别用 ``pack_release.py``（.tar.gz）、
``packaging/linux/build_appimage.sh``（AppImage）、``packaging/macos/make_dmg.sh``（dmg）。

前置条件：
1. 已运行 ``build.py --ui both --variant both`` 生成四个产物目录；
2. 已安装 Inno Setup 6/7（默认自动查找，或用 ``--iscc`` / ``ISCC_PATH`` 指定）。

用法::

    python build_installer.py                    # 编译全部四个安装包
    python build_installer.py --variant gui-full # 只编译一个变体
    python build_installer.py --iscc "D:\\Inno Setup 7\\ISCC.exe"
    python build_installer.py --dry-run          # 只打印命令

输出：``dist-release/installer/MediaConverter[-TUI]-v<版本>-<full|slim>-setup.exe``。
安装包元数据（作者 / 网址 / 版权 / 许可）在 ``installer/common.iss`` 中维护。
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core import platform_compat as pc  # noqa: E402
from core.constants import APP_VERSION  # noqa: E402

OUTPUT_DIR = ROOT / 'dist-release' / 'installer'

# 变体 key -> (安装脚本, 便携版目录, 主程序 exe, 安装包前缀)
VARIANTS: Dict[str, Dict[str, str]] = {
    'gui-full': {
        'script': 'installer/gui-full.iss',
        'source': 'MediaConverter',
        'exe': 'MediaConverter.exe',
        'prefix': 'MediaConverter',
    },
    'gui-slim': {
        'script': 'installer/gui-slim.iss',
        'source': 'MediaConverter-slim',
        'exe': 'MediaConverter-slim.exe',
        'prefix': 'MediaConverter',
    },
    'tui-full': {
        'script': 'installer/tui-full.iss',
        'source': 'MediaConverterTUI',
        'exe': 'MediaConverterTUI.exe',
        'prefix': 'MediaConverterTUI',
    },
    'tui-slim': {
        'script': 'installer/tui-slim.iss',
        'source': 'MediaConverterTUI-slim',
        'exe': 'MediaConverterTUI-slim.exe',
        'prefix': 'MediaConverterTUI',
    },
}

ISCC_CANDIDATES = (
    Path(r'D:\Inno Setup 7\ISCC.exe'),
    Path(r'C:\Program Files (x86)\Inno Setup 7\ISCC.exe'),
    Path(r'C:\Program Files\Inno Setup 7\ISCC.exe'),
    Path(r'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'),
    Path(r'C:\Program Files\Inno Setup 6\ISCC.exe'),
)

# Inno Setup 脚本里定义的变体 key 与文件名里的变体名一致
_VARIANT_NAME = {
    'gui-full': 'full',
    'gui-slim': 'slim',
    'tui-full': 'full',
    'tui-slim': 'slim',
}


def find_iscc(explicit: Optional[str] = None) -> Optional[str]:
    """定位 ISCC.exe（命令行参数 > 环境变量 > 常见安装路径 > PATH）。"""
    if explicit:
        path = Path(explicit)
        return str(path) if path.is_file() else None
    env = os.environ.get('ISCC_PATH', '').strip()
    if env and Path(env).is_file():
        return env
    for candidate in ISCC_CANDIDATES:
        if candidate.is_file():
            return str(candidate)
    return shutil.which('iscc')


def output_name(variant: str) -> str:
    """安装包文件名。"""
    info = VARIANTS[variant]
    return f"{info['prefix']}-v{APP_VERSION}-{_VARIANT_NAME[variant]}-setup.exe"


def check_prereqs(variant: str) -> List[str]:
    """返回该变体缺失的前置条件（空列表表示可以编译）。"""
    info = VARIANTS[variant]
    missing: List[str] = []
    source = ROOT / info['source']
    if not (source / info['exe']).is_file():
        missing.append(f"便携版目录缺失: {source / info['exe']}（先运行 build.py）")
    if not (source / 'LICENSE').is_file():
        missing.append(f"便携版目录缺少 LICENSE: {source / 'LICENSE'}（重新运行 build.py）")
    if not (ROOT / 'LICENSE').is_file():
        missing.append('LICENSE 文件缺失（GPLv3 许可页需要）')
    if not (ROOT / 'ico' / 'Miku.ico').is_file():
        missing.append('ico/Miku.ico 缺失（安装包图标需要）')
    if not (ROOT / info['script']).is_file():
        missing.append(f"安装脚本缺失: {info['script']}")
    return missing


def compile_variant(iscc: str, variant: str) -> bool:
    """调用 ISCC 编译单个安装包，返回是否成功。"""
    info = VARIANTS[variant]
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        iscc,
        f'/DAPP_VERSION={APP_VERSION}',
        str(ROOT / info['script']),
    ]
    print(f"\n[*] 编译 {variant}: {output_name(variant)}")
    print('    ' + pc.shell_join(cmd))
    result = subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        # 抑制 ISCC 控制台窗口闪烁（Windows；POSIX 返回空字典）
        **pc.no_window_kwargs(),
    )
    target = OUTPUT_DIR / output_name(variant)
    if result.returncode != 0 or not target.is_file():
        print(f"[!] 编译失败（退出码 {result.returncode}）")
        tail = (result.stdout or '') + (result.stderr or '')
        print('\n'.join(tail.strip().splitlines()[-40:]))
        return False
    print(f"[+] 生成: {target}  ({target.stat().st_size / 1024 / 1024:.1f} MB)")
    return True


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog='build_installer.py',
        description=f'用 Inno Setup 打包 MediaConverter v{APP_VERSION} 安装包',
    )
    parser.add_argument(
        '--variant',
        choices=[*VARIANTS.keys(), 'all'],
        default='all',
        help='要编译的变体（默认 all）',
    )
    parser.add_argument('--iscc', help='ISCC.exe 路径（默认自动查找）')
    parser.add_argument('--dry-run', action='store_true', help='只打印命令，不编译')
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)

    if not pc.is_windows():
        # Inno Setup 只支持 Windows：非 Windows 上友好退出（返回 0，不算失败）
        print(f'[*] Inno Setup 安装包仅在 Windows 上构建（当前平台: {pc.current_platform()}），已跳过。')
        print('    Linux 发布包: python pack_release.py + bash packaging/linux/build_appimage.sh')
        print('    macOS 发布包: python pack_release.py + bash packaging/macos/make_dmg.sh')
        return 0

    iscc = find_iscc(args.iscc)
    variants = list(VARIANTS) if args.variant == 'all' else [args.variant]

    if not iscc:
        print('[!] 未找到 ISCC.exe（Inno Setup 命令行编译器）')
        print('    请用 --iscc "路径\\ISCC.exe" 指定，或设置环境变量 ISCC_PATH')
        return 2
    print(f'[*] ISCC: {iscc}')
    print(f'[*] 版本: {APP_VERSION}')

    for variant in variants:
        missing = check_prereqs(variant)
        if missing:
            print(f'\n[!] {variant} 前置条件不满足:')
            for item in missing:
                print(f'    - {item}')
            return 1

    print(f'[*] 输出目录: {OUTPUT_DIR}')
    if args.dry_run:
        for variant in variants:
            info = VARIANTS[variant]
            print(f'    {iscc} /DAPP_VERSION={APP_VERSION} {ROOT / info["script"]}')
        return 0

    failed = [variant for variant in variants if not compile_variant(iscc, variant)]
    if failed:
        print(f"\n[!] 编译失败: {', '.join(failed)}")
        return 1
    print('\n[+] 全部安装包编译完成:')
    for variant in variants:
        target = OUTPUT_DIR / output_name(variant)
        print(f'    {target.name}  {target.stat().st_size / 1024 / 1024:.1f} MB')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
