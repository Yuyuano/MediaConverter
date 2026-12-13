#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载并安装 libmpv 预览运行库（Windows GUI 打包用）。

背景
----
Windows GUI 的剪辑页实时预览依赖 libmpv（``libmpv-2.dll``）。普通用户不像
FFmpeg 那样容易自行获取运行库，因此发布流水线（``.github/workflows/release.yml``
的 Windows build job）在打包前运行本脚本：**固定版本 + SHA256 校验 + 附带许可证**，
随后 ``build.py`` 自动把 ``libmpv/`` 下的运行库 ``--add-binary`` 进 GUI 包
（GUI 的 **Slim / Full 都内置**；TUI 没有预览，永远不内置）。

数据来源（固定版本，不使用 latest）
----------------------------------
- 运行库：shinchiro 的 mpv Windows 构建，SourceForge ``mpv-player-windows``
  项目 ``/libmpv/`` 目录下的 ``mpv-dev-x86_64-<build>.7z``（见常量
  ``LIBMPV_URL`` / ``LIBMPV_SHA256``）；
- 许可证：与该构建对应的 mpv 源码提交下的 ``LICENSE.GPL``（GPLv2 全文）与
  ``Copyright``。上游 7z 只含 ``libmpv-2.dll`` / ``libmpv.dll.a`` / 头文件，
  **不含**许可证文本，所以这里按固定原址（raw.githubusercontent.com，pin 到
  提交）单独下载、同样校验 SHA256 后写入 ``libmpv/``，供 GUI 发布包随附。

用法::

    python scripts/fetch_libmpv.py                     # 下载到仓库 libmpv/
    python scripts/fetch_libmpv.py --dest libmpv       # 显式指定输出目录
    python scripts/fetch_libmpv.py --check             # 只校验 URL 可达 + 打印固定版本常量
    python scripts/fetch_libmpv.py --sha256 some.7z    # 打印文件 SHA256（维护常量用）

安全约束
--------
- 下载的压缩包与解压内容放在 ``--dest``（默认 ``libmpv/``）下的临时目录，
  无论成功失败都会清理（CI 构建目录不是用户数据；不写用户临时目录）；
- 压缩包的 SHA256 必须与 ``LIBMPV_SHA256`` 一致，**没有跳过校验的开关**；
- 许可证文件同样固定 URL + SHA256，缺失即失败（发布包必须随附许可证）。

维护：升级版本时改 ``LIBMPV_*`` / ``LICENSE_FILES`` 常量，用 ``--sha256`` 算出
新压缩包哈希，并更新 ``libmpv/README.md`` 的版本表（测试只校验格式与行为，不联网）。
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

# ============ 固定版本常量（升级时同步更新 libmpv/README.md） ============

#: mpv 自身版本（与 libmpv-2.dll 的 FileVersion 一致）
LIBMPV_VERSION = 'v0.42.0-5-g55d3feb45'
#: shinchiro 构建编号（当日日期 + mpv git 提交短哈希）
LIBMPV_BUILD = '20261108-git-55d3feb45c'
#: 该构建对应的 mpv 上游提交（许可证文件也 pin 到这个提交）
LIBMPV_MPV_COMMIT = '55d3feb45c'

#: 固定版本的下载地址（SourceForge shinchiro ``mpv-player-windows`` / ``libmpv``）；
#: 末尾 ``/download`` 是 SourceForge 的稳定入口，会重定向到具体镜像。
LIBMPV_URL = (
    'https://sourceforge.net/projects/mpv-player-windows/files/libmpv/'
    f'mpv-dev-x86_64-{LIBMPV_BUILD}.7z/download'
)
#: 压缩包 SHA256（已与 GitHub 同名 release 资产的 sha256 digest 交叉核对）
LIBMPV_SHA256 = '7c147cb7ceaba717414e782ef4398de728f679db6e86daaa8aeb175670cb7994'
#: 压缩包大小（字节，解压前；下载后先校验大小再校验 SHA256，错包更早报错）
LIBMPV_ARCHIVE_SIZE = 31_733_282

#: 压缩包内需要安装的运行库文件名
LIBMPV_DLL_NAME = 'libmpv-2.dll'
#: 运行库最小合理大小（字节）：shinchiro 的 libmpv-2.dll 静态链接 FFmpeg，约 116 MiB；
#: 明显偏小说明解压不完整 / 拿错包，直接失败而不是把坏库打进发布包。
LIBMPV_DLL_MIN_SIZE = 50 * 1024 * 1024

#: 许可证文件：(安装文件名, 固定 URL, SHA256)。pin 到 LIBMPV_MPV_COMMIT。
LICENSE_FILES: Tuple[Tuple[str, str, str], ...] = (
    (
        'LICENSE.GPL',
        f'https://raw.githubusercontent.com/mpv-player/mpv/{LIBMPV_MPV_COMMIT}/LICENSE.GPL',
        'edaef632cbb643e4e7a221717a6c441a4c1a7c918e6e4d56debc3d8739b233f6',
    ),
    (
        'Copyright',
        f'https://raw.githubusercontent.com/mpv-player/mpv/{LIBMPV_MPV_COMMIT}/Copyright',
        'bfe9ee4cceabcb8ecbfadf208d04156f73d801e6a57369a5606bb8341e204a23',
    ),
)

#: 仓库根目录（本脚本在 ``<repo>/scripts/`` 下）与默认输出目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = PROJECT_ROOT / 'libmpv'

#: HTTP User-Agent（SourceForge / GitHub raw 对空 UA 有时不友好）
USER_AGENT = 'MediaConverter-fetch-libmpv/1.0'

#: SHA256 十六进制格式
_HEX64 = re.compile(r'^[0-9a-f]{64}$')


class FetchError(RuntimeError):
    """libmpv 获取失败（下载 / 校验 / 解压 / 复制 / 许可证）。

    携带可直接展示给维护者的中文原因；``main()`` 捕获后返回非 0 退出码。
    """


# ------------------------------------------------------------------ 基础工具


def sha256_file(path: Path) -> str:
    """计算文件 SHA256（小写十六进制）

    Args:
        path: 待计算的文件

    Returns:
        str: 64 位小写十六进制 SHA256
    """
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_constants() -> None:
    """校验本模块的固定版本常量可用（防止占位符 / latest / 哈希笔误进 CI）

    Raises:
        FetchError: 任一常量非法
    """
    if not str(LIBMPV_VERSION).strip():
        raise FetchError('LIBMPV_VERSION 为空：必须写明固定的 mpv 版本')
    if not LIBMPV_URL.startswith(('https://', 'http://')):
        raise FetchError(f'LIBMPV_URL 不是 HTTP(S) 地址: {LIBMPV_URL}')
    if 'latest' in LIBMPV_URL.lower():
        raise FetchError('LIBMPV_URL 不能指向 latest：必须固定到具体版本')
    if not LIBMPV_URL.lower().endswith(('.7z', '/download')):
        raise FetchError(f'LIBMPV_URL 不是 7z 包地址: {LIBMPV_URL}')
    if not _HEX64.match(str(LIBMPV_SHA256).lower()):
        raise FetchError('LIBMPV_SHA256 必须是 64 位十六进制字符串')
    if int(LIBMPV_ARCHIVE_SIZE) <= 0:
        raise FetchError('LIBMPV_ARCHIVE_SIZE 必须是正整数')
    for filename, url, expected_sha256 in LICENSE_FILES:
        if not filename:
            raise FetchError('LICENSE_FILES 中存在空文件名')
        if not url.startswith('https://'):
            raise FetchError(f'许可证 {filename} 的 URL 必须是 HTTPS: {url}')
        if not _HEX64.match(str(expected_sha256).lower()):
            raise FetchError(f'许可证 {filename} 的 SHA256 必须是 64 位十六进制')


def _verify_sha256(actual: str, expected: str, label: str) -> None:
    """比较 SHA256，不一致抛出带期望/实际值的错误

    Args:
        actual: 实际 SHA256（小写 hex）
        expected: 期望 SHA256（大小写均可）
        label: 用于报错的对象名

    Raises:
        FetchError: 哈希不一致
    """
    if actual != str(expected).lower():
        raise FetchError(f'{label} SHA256 不匹配：期望 {expected}，实际 {actual}')


def download_file(
    url: str,
    target: Path,
    *,
    label: str = '文件',
    expected_size: Optional[int] = None,
    show_progress: bool = False,
) -> str:
    """下载 URL 到 target 并返回其 SHA256（不负责比对期望值）

    Args:
        url: 下载地址
        target: 本地保存路径（父目录会自动创建）
        label: 日志 / 报错里使用的名称
        expected_size: 期望字节数（Content-Length 与实际写入都要等于它）
        show_progress: 是否打印下载进度（大文件用）

    Returns:
        str: 下载内容的 SHA256（小写十六进制）

    Raises:
        FetchError: 网络错误 / 大小不符
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    downloaded = 0
    try:
        with urllib.request.urlopen(
                urllib.request.Request(url, headers={'User-Agent': USER_AGENT}),
                timeout=180) as response, open(target, 'wb') as out:
            total = int(response.headers.get('Content-Length') or 0)
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                if show_progress:
                    percent = min(100, int(downloaded * 100 / total)) if total > 0 else 0
                    total_text = f'{total / 1024 / 1024:.1f} MiB' if total > 0 else '未知大小'
                    sys.stdout.write(
                        f'\r[*] 下载进度: {percent:>3}% '
                        f'({downloaded / 1024 / 1024:.1f}/{total_text})')
                    sys.stdout.flush()
    except (OSError, urllib.error.URLError, ValueError) as exc:
        target.unlink(missing_ok=True)
        raise FetchError(f'{label}下载失败: {url} -> {exc}') from exc
    if show_progress:
        sys.stdout.write('\n')
        sys.stdout.flush()
    if expected_size is not None and downloaded != int(expected_size):
        target.unlink(missing_ok=True)
        raise FetchError(
            f'{label}大小不符：期望 {expected_size} 字节，实际 {downloaded} 字节'
            f'（可能拿错版本 / 下载被截断）')
    return digest.hexdigest()


# ------------------------------------------------------------------ 7z 解压


def find_7z() -> Optional[str]:
    """查找可用的 7z / 7zr / 7za 可执行文件

    Windows runner 自带 7-Zip 但通常不在 PATH，因此同时探测
    ``%ProgramFiles%\\7-Zip\\7z.exe`` 与 ``%ProgramFiles(x86)%\\7-Zip\\7z.exe``。

    Returns:
        Optional[str]: 可执行文件路径；找不到返回 None
    """
    for name in ('7z', '7zr', '7za'):
        executable = shutil.which(name)
        if executable:
            return executable
    if os.name == 'nt':
        for root in (os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)')):
            if not root:
                continue
            for name in ('7z.exe', '7zr.exe'):
                candidate = os.path.join(root, '7-Zip', name)
                if os.path.isfile(candidate):
                    return candidate
    return None


def _run_7z(executable: str, archive: Path, target: Path) -> None:
    """调用 7z/7zr/7za 解压压缩包（失败抛 FetchError，带命令输出尾部）

    Args:
        executable: 7z 可执行文件路径
        archive: 压缩包路径
        target: 解压目标目录
    """
    command = [executable, 'x', str(archive), f'-o{target}', '-y']
    try:
        process = subprocess.run(
            command, capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        raise FetchError(f'调用 7z 失败（{executable}）: {exc}') from exc
    if process.returncode != 0:
        output = (process.stderr or process.stdout or '').strip().splitlines()
        detail = ' / '.join(output[-5:]) if output else '（无输出）'
        raise FetchError(f'7z 解压失败（退出码 {process.returncode}）: {detail}')


def _extract_with_py7zr(archive: Path, target: Path) -> None:
    """用可选依赖 py7zr 解压（7z / 7zr 都不存在时的兜底）

    shinchiro 的 mpv-dev 7z 使用 BCJ2 过滤器，py7zr 目前不支持，会在
    ``UnsupportedCompressionMethodError`` 处失败；这里转成带安装提示的 FetchError。

    Args:
        archive: 压缩包路径
        target: 解压目标目录
    """
    try:
        import py7zr
        from py7zr.exceptions import ArchiveError
    except ImportError as exc:
        raise FetchError(
            '未找到 7z / 7zr 可执行文件，且未安装 py7zr。\n'
            '    请安装 7-Zip（Windows runner 自带 7z.exe），或执行 pip install py7zr') from exc
    target.mkdir(parents=True, exist_ok=True)
    try:
        with py7zr.SevenZipFile(archive, 'r') as handle:
            handle.extractall(path=target)
    except (ArchiveError, OSError, ValueError) as exc:
        raise FetchError(
            'py7zr 解压失败（shinchiro 的 mpv-dev 7z 含 BCJ2 过滤器，py7zr 不支持；'
            f'请改用 7-Zip 的 7z.exe）: {exc}') from exc


def extract_archive(archive: Path, target: Path) -> None:
    """解压 7z：依次尝试 7z / 7zr / 7za、py7zr

    Args:
        archive: 压缩包路径
        target: 解压目标目录

    Raises:
        FetchError: 所有方式都失败（错误信息包含各方式的原因）
    """
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    problems: List[str] = []
    executable = find_7z()
    if executable:
        try:
            _run_7z(executable, archive, target)
            return
        except FetchError as exc:
            problems.append(str(exc))
    try:
        _extract_with_py7zr(archive, target)
        return
    except FetchError as exc:
        problems.append(str(exc))
    raise FetchError('解压失败（7z / 7zr / 7za / py7zr 均未成功）:\n  - '
                     + '\n  - '.join(problems))


# ------------------------------------------------------------------ 安装资产


def is_wanted_asset(name: str) -> bool:
    """判断压缩包内的文件是否需要安装到 ``libmpv/``

    只认 ``libmpv-2.dll`` 与上游许可证 / 说明文档（``LICENSE*`` / ``README*``）；
    头文件（``include/mpv/*.h``）、导入库（``libmpv.dll.a``）等一律忽略。

    Args:
        name: 压缩包内文件名（不含目录）

    Returns:
        bool: 需要安装时为 True
    """
    lowered = name.lower()
    if lowered == LIBMPV_DLL_NAME.lower():
        return True
    return lowered.startswith('license') or lowered.startswith('readme')


def _target_name(name: str) -> str:
    """安装后的文件名（避免覆盖本项目的 ``libmpv/README.md`` 文档）

    Args:
        name: 压缩包内文件名

    Returns:
        str: ``libmpv/`` 下的目标文件名；上游 README.md 换成 ``README.upstream.md``
    """
    if name.lower() == 'readme.md':
        return 'README.upstream.md'
    return name


def copy_assets(extract_dir: Path, dest: Path) -> List[str]:
    """把解压目录里的运行库 / 许可证 / 说明文档复制到 dest

    Args:
        extract_dir: 7z 解压目录
        dest: 目标目录（``libmpv/``）

    Returns:
        List[str]: 已复制文件名（按名称排序）

    Raises:
        FetchError: 解压目录为空 / 压缩包内没有 ``libmpv-2.dll``
    """
    extract_dir = Path(extract_dir)
    dest = Path(dest)
    if not extract_dir.is_dir():
        raise FetchError(f'解压目录不存在: {extract_dir}')
    dest.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    for path in sorted(extract_dir.rglob('*')):
        if not path.is_file() or not is_wanted_asset(path.name):
            continue
        target = dest / _target_name(path.name)
        shutil.copy2(path, target)
        copied.append(target.name)
    if not (dest / LIBMPV_DLL_NAME).is_file():
        raise FetchError(
            f'压缩包内未找到 {LIBMPV_DLL_NAME}（可能不是 mpv-dev 构建包），'
            f'已接触文件: {", ".join(copied) if copied else "无"}')
    return sorted(set(copied))


def fetch_licenses(dest: Path) -> List[Path]:
    """下载并按 SHA256 校验 libmpv 许可证文件到 dest

    上游 mpv-dev 7z 不含许可证文本（只有 DLL / 导入库 / 头文件），所以按
    ``LICENSE_FILES`` 的固定 URL 单独获取，保证 GUI 发布包能随附 GPLv2 全文与
    Copyright 声明。

    Args:
        dest: 目标目录（``libmpv/``）

    Returns:
        List[Path]: 已写入的许可证文件

    Raises:
        FetchError: 下载失败或 SHA256 不匹配
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    fetched: List[Path] = []
    for filename, url, expected_sha256 in LICENSE_FILES:
        target = dest / filename
        partial = dest / f'.{filename}.part'
        try:
            actual = download_file(url, partial, label=f'libmpv 许可证 {filename}')
            _verify_sha256(actual, expected_sha256, f'libmpv 许可证 {filename}')
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        fetched.append(target)
        print(f'[+] 许可证 {filename}: SHA256 校验通过')
    return fetched


def install_libmpv(dest: Path = DEFAULT_DEST) -> List[Path]:
    """下载 → 校验 SHA256 → 解压 → 安装运行库与许可证

    下载的压缩包与解压目录放在 ``dest`` 下的临时目录（``.libmpv-fetch-*``，
    优先用 ``--dest`` 指定的路径，不碰用户数据），结束后（含失败路径）清理。

    Args:
        dest: 输出目录（默认仓库根 ``libmpv/``）

    Returns:
        List[Path]: 安装的文件列表

    Raises:
        FetchError: 任一步失败
    """
    _validate_constants()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    # 清理上次异常退出可能残留的临时目录（都在 libmpv/ 内，不涉及用户数据）
    for stale in dest.glob('.libmpv-fetch-*'):
        if stale.is_dir():
            shutil.rmtree(stale, ignore_errors=True)
    temp_root = Path(tempfile.mkdtemp(prefix='.libmpv-fetch-', dir=str(dest)))
    try:
        archive = temp_root / 'mpv-dev-x86_64.7z'
        size_mib = LIBMPV_ARCHIVE_SIZE / 1024 / 1024
        print(f'[*] 下载 libmpv {LIBMPV_VERSION}（构建 {LIBMPV_BUILD}，'
              f'压缩包约 {size_mib:.1f} MiB）')
        print(f'    {LIBMPV_URL}')
        actual = download_file(
            LIBMPV_URL, archive, label='libmpv 压缩包',
            expected_size=LIBMPV_ARCHIVE_SIZE, show_progress=True)
        _verify_sha256(actual, LIBMPV_SHA256, 'libmpv 压缩包')
        print('[+] 压缩包 SHA256 校验通过')

        extract_dir = temp_root / 'extract'
        print('[*] 解压（7z / 7zr / py7zr）...')
        extract_archive(archive, extract_dir)
        names = copy_assets(extract_dir, dest)
        print(f'[+] 已安装: {", ".join(names)}')

        dll = dest / LIBMPV_DLL_NAME
        dll_size = dll.stat().st_size
        if dll_size < LIBMPV_DLL_MIN_SIZE:
            raise FetchError(
                f'{LIBMPV_DLL_NAME} 大小异常（{dll_size} 字节，'
                f'应至少 {LIBMPV_DLL_MIN_SIZE} 字节）：解压不完整或拿错包')
        print(f'[+] {LIBMPV_DLL_NAME} 大小正常（{dll_size / 1024 / 1024:.1f} MiB）')

        licenses = fetch_licenses(dest)
        print(f'[+] libmpv 安装完成: {dest.resolve()}')
        return [dest / name for name in names] + licenses
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


# ------------------------------------------------------------------ 维护辅助


def _probe_url(url: str) -> None:
    """只探测 URL 可达（HEAD；不支持 HEAD 的镜像退回 1 字节 Range GET）

    Args:
        url: 待探测地址

    Raises:
        FetchError: 不可达 / HTTP 错误
    """
    request = urllib.request.Request(
        url, method='HEAD', headers={'User-Agent': USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status = getattr(response, 'status', 200)
            if 200 <= int(status) < 400:
                return
            raise FetchError(f'URL 返回 HTTP {status}: {url}')
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 405, 501):
            raise FetchError(f'URL 不可达（HTTP {exc.code}）: {url}') from exc
    except (OSError, urllib.error.URLError) as exc:
        raise FetchError(f'URL 不可达: {url} -> {exc}') from exc

    range_request = urllib.request.Request(
        url, headers={'User-Agent': USER_AGENT, 'Range': 'bytes=0-0'})
    try:
        with urllib.request.urlopen(range_request, timeout=60) as response:
            response.read(1)
    except (OSError, urllib.error.URLError) as exc:
        raise FetchError(f'URL 不可达（HEAD 与 Range GET 均失败）: {url} -> {exc}') from exc


def run_check() -> int:
    """``--check``：打印固定版本常量并校验 URL 可达（不下载压缩包）

    Returns:
        int: 0 表示常量合法且 URL 可达
    """
    try:
        _validate_constants()
    except FetchError as exc:
        print(f'[!] {exc}')
        return 1
    print(f'[*] libmpv 版本: {LIBMPV_VERSION}（构建 {LIBMPV_BUILD}）')
    print(f'[*] 下载 URL:    {LIBMPV_URL}')
    print(f'[*] 压缩包 SHA256: {LIBMPV_SHA256}')
    print(f'[*] 压缩包大小: {LIBMPV_ARCHIVE_SIZE} 字节'
          f'（约 {LIBMPV_ARCHIVE_SIZE / 1024 / 1024:.1f} MiB）')
    print('[*] 许可证: ' + ', '.join(
        f'{name}({sha[:12]}…)' for name, _url, sha in LICENSE_FILES))
    try:
        _probe_url(LIBMPV_URL)
    except FetchError as exc:
        print(f'[!] {exc}')
        return 1
    print('[+] URL 可达（只发 HEAD 请求，未下载压缩包）')
    return 0


def _run_sha256(path: Path) -> int:
    """``--sha256 FILE``：打印文件 SHA256（维护 LIBMPV_SHA256 用）

    Args:
        path: 待计算文件

    Returns:
        int: 0 成功 / 1 文件不存在
    """
    path = Path(path)
    if not path.is_file():
        print(f'[!] 文件不存在: {path}')
        return 1
    print(f'{sha256_file(path)}  {path.name}')
    return 0


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """解析命令行参数

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        argparse.Namespace: 含 dest / check / sha256
    """
    parser = argparse.ArgumentParser(
        prog='fetch_libmpv.py',
        description='下载固定版本的 libmpv 运行库（Windows GUI 预览用），'
                    '校验 SHA256 并安装到 libmpv/。',
    )
    parser.add_argument(
        '--dest',
        type=Path,
        default=DEFAULT_DEST,
        help=f'输出目录（默认: {DEFAULT_DEST}）',
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        '--check',
        action='store_true',
        help='只校验固定 URL 可达并打印版本 / SHA256，不下载压缩包',
    )
    group.add_argument(
        '--sha256',
        type=Path,
        metavar='FILE',
        help='打印文件 SHA256（维护 LIBMPV_SHA256 常量用）',
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """脚本入口

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        int: 进程退出码（0 成功）
    """
    args = parse_args(argv)
    if args.sha256 is not None:
        return _run_sha256(args.sha256)
    if args.check:
        return run_check()
    try:
        installed = install_libmpv(Path(args.dest))
    except FetchError as exc:
        print(f'[!] {exc}', file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f'[!] libmpv 获取失败: {exc}', file=sys.stderr)
        return 1
    total_mib = sum(item.stat().st_size for item in installed) / 1024 / 1024
    print('=' * 60)
    print(f'[+] libmpv {LIBMPV_VERSION} 已就绪: {Path(args.dest).resolve()}'
          f'（{total_mib:.1f} MiB）')
    print('[*] Windows GUI 的 Slim / Full 打包都会内置；TUI 没有预览，不内置。')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\n[*] 已取消')
        sys.exit(130)
