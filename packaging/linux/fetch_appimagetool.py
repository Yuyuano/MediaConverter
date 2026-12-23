#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载并校验 AppImage 构建工具（appimagetool + type2-runtime）。

背景：发布流水线在 runner 上以完整权限执行 appimagetool，产物直接发布。旧流程从
上游 ``continuous`` 标签下载可变的 appimagetool，且 appimagetool 1.9.x 在构建时
还会自行从 ``type2-runtime`` 的 latest release 下载 runtime —— 两者都是移动目标、
无校验。本脚本把工具本体与 runtime 都固定到具体 release + SHA256（与
``scripts/fetch_libmpv.py`` 同一套 fail-closed 做法），任一校验失败直接非 0 退出。

用法::

    python packaging/linux/fetch_appimagetool.py --dest tmp/appimage-tools
    python packaging/linux/fetch_appimagetool.py --dest tmp/appimage-tools --arch aarch64

产物：``<dest>/appimagetool.AppImage``（chmod +x）与 ``<dest>/runtime``。
CI 里把二者分别传给 ``build_appimage.sh`` 的 ``APPIMAGETOOL`` /
``APPIMAGETOOL_RUNTIME``（后者让 appimagetool 用 ``--runtime-file`` 内嵌固定 runtime，
不再联网下载 latest）。

升级流程：改 ``APPIMAGETOOL_VERSION`` / ``APPIMAGETOOL_URLS`` /
``APPIMAGETOOL_SHA256`` / ``APPIMAGETOOL_SIZE`` 与 ``RUNTIME_VERSION`` /
``RUNTIME_URLS`` / ``RUNTIME_SHA256`` / ``RUNTIME_SIZE``（哈希取自 GitHub Release
API 的 asset digest 或自行下载后用 ``--sha256`` 计算），再更新
``tests/test_review_build.py`` 中锁定的常量。

本脚本只做下载 + SHA256 校验，不执行下载到的文件；校验通过的 AppImage 由
``build_appimage.sh`` 通过 ``--appimage-extract-and-run`` 运行。
"""

import argparse
import hashlib
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[2]

#: appimagetool 固定版本（GitHub Release，不是 ``continuous`` 移动标签）
APPIMAGETOOL_VERSION = '1.9.1'
#: 各架构 appimagetool 资产 URL（已核对 GitHub Release 1.9.1）
APPIMAGETOOL_URLS: Dict[str, str] = {
    'x86_64': (
        'https://github.com/AppImage/appimagetool/releases/download/1.9.1/'
        'appimagetool-x86_64.AppImage'),
    'aarch64': (
        'https://github.com/AppImage/appimagetool/releases/download/1.9.1/'
        'appimagetool-aarch64.AppImage'),
}
#: 各架构 appimagetool 的 SHA256（GitHub Release asset digest）
APPIMAGETOOL_SHA256: Dict[str, str] = {
    'x86_64': 'ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0',
    'aarch64': 'f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158',
}
#: 各架构 appimagetool 的字节数
APPIMAGETOOL_SIZE: Dict[str, int] = {
    'x86_64': 15_092_216,
    'aarch64': 14_678_536,
}

#: 固定 type2-runtime 版本：appimagetool 嵌入 AppImage 的启动 runtime
RUNTIME_VERSION = '20251108'
#: 各架构 runtime URL
RUNTIME_URLS: Dict[str, str] = {
    'x86_64': (
        'https://github.com/AppImage/type2-runtime/releases/download/20251108/'
        'runtime-x86_64'),
    'aarch64': (
        'https://github.com/AppImage/type2-runtime/releases/download/20251108/'
        'runtime-aarch64'),
}
#: 各架构 runtime 的 SHA256（GitHub Release asset digest）
RUNTIME_SHA256: Dict[str, str] = {
    'x86_64': '2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d',
    'aarch64': '00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444',
}
#: 各架构 runtime 的字节数
RUNTIME_SIZE: Dict[str, int] = {
    'x86_64': 944_632,
    'aarch64': 936_456,
}

#: 下载大小硬上限（256 MiB）：防止 URL 被篡改 / 上游异常时无限写盘
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024
#: HTTP User-Agent
USER_AGENT = 'MediaConverter-fetch-appimagetool/1.0'


class FetchError(RuntimeError):
    """下载 / 校验失败（可读的中文错误，调用方据此非 0 退出）。"""


def normalize_arch(machine: Optional[str] = None) -> str:
    """把 ``uname -m`` / ``platform.machine()`` 归一成受支持的架构名。

    Args:
        machine: 架构字符串；None 时取 ``platform.machine()``

    Returns:
        str: ``x86_64`` 或 ``aarch64``

    Raises:
        FetchError: 不支持的架构
    """
    import platform

    raw = (machine if machine is not None else platform.machine()).strip().lower()
    if raw in ('x86_64', 'amd64', 'x64'):
        return 'x86_64'
    if raw in ('aarch64', 'arm64'):
        return 'aarch64'
    raise FetchError(
        f'不支持的架构: {raw}（仅支持 x86_64 / aarch64；其他架构未固定校验值，拒绝下载）')


def sha256_file(path: Path) -> str:
    """计算文件 SHA256（小写十六进制）。"""
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def download_verified(
    url: str,
    target: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    label: str = '文件',
) -> Path:
    """下载 ``url`` 到 ``target``，校验大小与 SHA256；失败删除半成品并抛错。

    Args:
        url: 下载地址（必须是 https）
        target: 本地保存路径（父目录自动创建）
        expected_sha256: 期望 SHA256（64 位十六进制）
        expected_size: 期望字节数
        label: 日志 / 报错里的名称

    Returns:
        Path: 校验通过后的本地文件路径

    Raises:
        FetchError: URL 非 https / 网络错误 / 大小或哈希不符
    """
    if not url.startswith('https://'):
        raise FetchError(f'{label} 下载地址必须是 https: {url}')
    if len(expected_sha256) != 64 or any(c not in '0123456789abcdef' for c in expected_sha256):
        raise FetchError(f'{label} 的期望 SHA256 不是 64 位小写十六进制')
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    _safe_unlink(target)
    digest = hashlib.sha256()
    downloaded = 0
    limit = min(MAX_DOWNLOAD_BYTES, int(expected_size))
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=180) as response, open(target, 'wb') as out:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                if downloaded > limit:
                    raise FetchError(f'{label} 超过大小上限（{limit} 字节），已中止下载')
    except FetchError:
        _safe_unlink(target)
        raise
    except (OSError, urllib.error.URLError, ValueError) as exc:
        _safe_unlink(target)
        raise FetchError(f'{label} 下载失败: {url} -> {exc}') from exc

    if downloaded != int(expected_size):
        _safe_unlink(target)
        raise FetchError(
            f'{label} 大小不符：期望 {expected_size} 字节，实际 {downloaded} 字节')
    actual = digest.hexdigest()
    if actual != expected_sha256:
        _safe_unlink(target)
        raise FetchError(
            f'{label} SHA256 不匹配：期望 {expected_sha256}，实际 {actual}')
    return target


def fetch_tools(dest_dir: Path, arch: str) -> Dict[str, Path]:
    """下载并校验 appimagetool 与 runtime 到 ``dest_dir``。

    Args:
        dest_dir: 输出目录
        arch: 归一化后的架构（``x86_64`` / ``aarch64``）

    Returns:
        Dict[str, Path]: ``{'appimagetool': 路径, 'runtime': 路径}``

    Raises:
        FetchError: 架构不支持或下载 / 校验失败
    """
    if arch not in APPIMAGETOOL_URLS or arch not in RUNTIME_URLS:
        raise FetchError(f'架构 {arch} 没有固定的 appimagetool / runtime 校验值')
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    appimagetool_path = dest_dir / 'appimagetool.AppImage'
    runtime_path = dest_dir / 'runtime'

    print(f'[*] 下载 appimagetool {APPIMAGETOOL_VERSION} ({arch}) ...')
    download_verified(
        APPIMAGETOOL_URLS[arch], appimagetool_path,
        expected_sha256=APPIMAGETOOL_SHA256[arch],
        expected_size=APPIMAGETOOL_SIZE[arch],
        label='appimagetool',
    )
    appimagetool_path.chmod(0o755)
    print(f'[+] appimagetool SHA256 校验通过: {appimagetool_path}')

    print(f'[*] 下载 type2-runtime {RUNTIME_VERSION} ({arch}) ...')
    download_verified(
        RUNTIME_URLS[arch], runtime_path,
        expected_sha256=RUNTIME_SHA256[arch],
        expected_size=RUNTIME_SIZE[arch],
        label='type2-runtime',
    )
    print(f'[+] type2-runtime SHA256 校验通过: {runtime_path}')
    return {'appimagetool': appimagetool_path, 'runtime': runtime_path}


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog='fetch_appimagetool.py',
        description='下载固定版本 + SHA256 校验的 appimagetool 与 type2-runtime（Linux AppImage 构建用）',
    )
    parser.add_argument('--dest', default=str(PROJECT_ROOT / 'tmp' / 'appimage-tools'),
                        help='输出目录（默认 tmp/appimage-tools）')
    parser.add_argument('--arch', default='', help='目标架构（默认自动探测；支持 x86_64 / aarch64）')
    parser.add_argument('--sha256', metavar='FILE',
                        help='只打印指定文件的 SHA256（维护固定版本常量用），不下载')
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.sha256:
        target = Path(args.sha256)
        if not target.is_file():
            print(f'[!] 文件不存在: {target}')
            return 2
        print(sha256_file(target))
        return 0
    try:
        arch = normalize_arch(args.arch or None)
        paths = fetch_tools(Path(args.dest), arch)
    except FetchError as exc:
        print(f'[!] {exc}')
        return 1
    print(f'[+] 工具就绪（{arch}）：')
    print(f'    APPIMAGETOOL={paths["appimagetool"]}')
    print(f'    APPIMAGETOOL_RUNTIME={paths["runtime"]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
