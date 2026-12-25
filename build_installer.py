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
    python build_installer.py --iscc "C:\\Program Files (x86)\\Inno Setup 7\\ISCC.exe"
    python build_installer.py --dry-run          # 只打印命令

输出：``dist-release/installer/MediaConverter[-TUI]-v<版本>-<full|slim>-setup.exe``。
安装包元数据（作者 / 网址 / 版权 / 许可）在 ``installer/common.iss`` 中维护。

可选代码签名（默认关闭，本地无证书构建照常）：
    设置环境变量 ``WINDOWS_CERT_PFX``（PFX 证书路径）与 ``WINDOWS_CERT_PASSWORD``
    （证书密码）后，本脚本会通过 ISCC ``/S`` 定义 signtool 命令并传入
    ``/DSIGNTOOL_NAME=mediaconverter``，让 Inno Setup 同时签名 setup.exe 与
    卸载程序（``installer/common.iss`` 的 ``#ifdef SIGNTOOL_NAME`` 段）。
    可选：``WINDOWS_SIGNTOOL``（默认 ``signtool.exe``，可在 PATH 或指定绝对路径）、
    ``WINDOWS_TIMESTAMP_URL``（默认 ``http://timestamp.digicert.com``）。
    证书只能由 CI secrets / 环境变量提供，**不要**写进仓库；证书缺失时打印清晰提示
    并照常产出未签名安装包。密码不会出现在打印的命令 / ISCC 输出里（已脱敏），
    但仍会出现在本进程与 ISCC/signtool 的命令行参数中（临时 CI runner 可接受，
    见 ``docs/reviews/2026-12-21-audit-build.md`` 的残余风险说明）。
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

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
    # 只查标准安装位置：不把开发者个人盘符（如 D:\Inno Setup 7）当默认候选，
    # 否则在别人机器上会先命中一个不存在 / 非预期的路径。CI 由 release.yml
    # 显式传 --iscc，本地可用 --iscc / ISCC_PATH 覆盖。
    Path(r'C:\Program Files (x86)\Inno Setup 7\ISCC.exe'),
    Path(r'C:\Program Files\Inno Setup 7\ISCC.exe'),
    Path(r'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'),
    Path(r'C:\Program Files\Inno Setup 6\ISCC.exe'),
)

#: ISCC 编译超时（秒）：ISCC 卡死时不能让整个发版 job 挂到 workflow 的 60 分钟上限
ISCC_TIMEOUT_SECONDS = 1800

#: 代码签名环境变量与 Inno SignTool 名称（证书只由环境变量 / CI secrets 提供）
SIGN_PFX_ENV = 'WINDOWS_CERT_PFX'
SIGN_PASSWORD_ENV = 'WINDOWS_CERT_PASSWORD'
SIGNTOOL_ENV = 'WINDOWS_SIGNTOOL'
TIMESTAMP_URL_ENV = 'WINDOWS_TIMESTAMP_URL'
DEFAULT_TIMESTAMP_URL = 'http://timestamp.digicert.com'
SIGNTOOL_NAME = 'mediaconverter'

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


def _escape_inno_sign_value(value: str, label: str) -> str:
    """转义 Inno SignTool 命令里的字面值。

    Inno Setup 的 Sign Tool 命令会展开 ``$f`` / ``$p`` / ``$q`` / ``$$``，因此
    密码或路径里的 ``$`` 必须写成 ``$$``；双引号会破坏命令拼装，直接拒绝
    （引用由调用方用 ``$q`` 包裹）。

    Args:
        value: 原始值
        label: 报错里的字段名

    Returns:
        str: 可安全嵌入 SignTool 命令的文本

    Raises:
        ValueError: 值里含双引号
    """
    if '"' in value:
        raise ValueError(f'{label} 不能包含双引号')
    return value.replace('$', '$$')


def signing_iscc_args() -> Optional[List[str]]:
    """构造 Inno 代码签名所需的 ISCC 参数（未配置证书时返回 None）。

    只有同时提供 ``WINDOWS_CERT_PFX`` 与 ``WINDOWS_CERT_PASSWORD`` 才启用签名；
    未配置时返回 None，本地构建照常产出未签名安装包（由调用方打印清晰提示）。

    Returns:
        Optional[List[str]]: ``['/Smediaconverter=<signtool 命令>',
        '/DSIGNTOOL_NAME=mediaconverter']``；未配置时 None

    Raises:
        ValueError: 已配置证书但文件不存在 / 缺少密码 / 参数含非法字符
    """
    pfx_raw = os.environ.get(SIGN_PFX_ENV, '').strip()
    if not pfx_raw:
        return None
    pfx = Path(pfx_raw)
    if not pfx.is_file():
        raise ValueError(f'{SIGN_PFX_ENV} 指向的证书文件不存在: {pfx}')
    password = os.environ.get(SIGN_PASSWORD_ENV, '')
    if not password:
        raise ValueError(f'已设置 {SIGN_PFX_ENV} 但缺少 {SIGN_PASSWORD_ENV}（证书密码）')
    signtool = os.environ.get(SIGNTOOL_ENV, '').strip() or 'signtool.exe'
    timestamp_url = (
        os.environ.get(TIMESTAMP_URL_ENV, '').strip() or DEFAULT_TIMESTAMP_URL)
    quote = '$q'  # Inno Setup 的 Sign Tool 特殊序列：$q 展开为双引号（官方推荐写法）
    command = (
        f'{quote}{_escape_inno_sign_value(signtool, SIGNTOOL_ENV)}{quote} sign /fd sha256 '
        f'/f {quote}{_escape_inno_sign_value(str(pfx), SIGN_PFX_ENV)}{quote} '
        f'/p {quote}{_escape_inno_sign_value(password, SIGN_PASSWORD_ENV)}{quote} '
        f'/tr {quote}{_escape_inno_sign_value(timestamp_url, TIMESTAMP_URL_ENV)}{quote} '
        f'/td sha256 $f'
    )
    # /S 定义具体签名命令，/D 打开 common.iss 里的 SignTool 指令
    return [f'/S{SIGNTOOL_NAME}={command}', f'/DSIGNTOOL_NAME={SIGNTOOL_NAME}']


def redact_command(cmd: Sequence[str]) -> str:
    """把命令拼成可打印文本，并对 ``/S<name>=<签名命令>`` 脱敏（避免泄露证书密码）。"""
    redacted: List[str] = []
    for arg in cmd:
        if arg.startswith(f'/S{SIGNTOOL_NAME}=') or arg.startswith(f'-s{SIGNTOOL_NAME}='):
            redacted.append(f'{arg.split("=", 1)[0]}=<已脱敏>')
        else:
            redacted.append(arg)
    return pc.shell_join(redacted)


def redact_secrets(text: str) -> str:
    """把 ISCC 输出里可能回显的证书密码替换为 ``***``（含 Inno 转义后的 ``$$`` 形式）。"""
    password = os.environ.get(SIGN_PASSWORD_ENV, '')
    if not password:
        return text
    for variant in {password, password.replace('$', '$$')}:
        text = text.replace(variant, '***')
    return text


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


def compile_variant(
    iscc: str,
    variant: str,
    sign_args: Optional[Sequence[str]] = None,
) -> bool:
    """调用 ISCC 编译单个安装包，返回是否成功。

    Args:
        iscc: ISCC.exe 路径
        variant: 变体 key（``VARIANTS`` 的键）
        sign_args: :func:`signing_iscc_args` 的返回值（None 表示不签名）

    Returns:
        bool: 编译成功且产物存在时为 True
    """
    info = VARIANTS[variant]
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        iscc,
        f'/DAPP_VERSION={APP_VERSION}',
        *(sign_args or []),
        str(ROOT / info['script']),
    ]
    print(f"\n[*] 编译 {variant}: {output_name(variant)}")
    print('    ' + redact_command(cmd))
    try:
        result = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=ISCC_TIMEOUT_SECONDS,
            # 抑制 ISCC 控制台窗口闪烁（Windows；POSIX 返回空字典）
            **pc.no_window_kwargs(),
        )
    except subprocess.TimeoutExpired:
        print(f"[!] ISCC 编译超时（>{ISCC_TIMEOUT_SECONDS} 秒），已中止: {variant}")
        return False
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[!] 无法执行 ISCC（{iscc}）: {exc}")
        print("    请检查 --iscc / ISCC_PATH 指向的 ISCC.exe 是否存在且可执行")
        return False
    target = OUTPUT_DIR / output_name(variant)
    if result.returncode != 0 or not target.is_file():
        print(f"[!] 编译失败（退出码 {result.returncode}）")
        tail = redact_secrets((result.stdout or '') + (result.stderr or ''))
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
    try:
        sign_args = signing_iscc_args()
    except ValueError as exc:
        print(f'[!] 代码签名配置错误: {exc}')
        print('    请同时提供环境变量 WINDOWS_CERT_PFX / WINDOWS_CERT_PASSWORD，'
              '或清空它们以跳过签名')
        return 2
    if sign_args is None:
        print('[*] 未配置代码签名证书（环境变量 WINDOWS_CERT_PFX / WINDOWS_CERT_PASSWORD）：')
        print('    跳过签名，照常产出未签名安装包（SmartScreen 会提示「未知发布者」；'
              '正式发布请由 CI secrets 提供证书）')
    else:
        print('[*] 已启用 setup.exe / 卸载程序代码签名（证书由环境变量提供，不写入仓库或日志）')
    if args.dry_run:
        for variant in variants:
            info = VARIANTS[variant]
            dry_cmd = [iscc, f'/DAPP_VERSION={APP_VERSION}', *(sign_args or []),
                       str(ROOT / info['script'])]
            print(f'    {redact_command(dry_cmd)}')
        return 0

    failed = [variant for variant in variants
              if not compile_variant(iscc, variant, sign_args)]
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
