"""把 build.py 的产物目录压成发布归档（CI 发版与本地手工发版共用）。

- **Windows**：四个 ``.zip``，结构与历史发布包一致（解压后得到 ``MediaConverter/``）；
- **Linux / macOS**：四个 ``.tar.gz``，保留可执行权限位（AppImage / dmg 之外的
  便携归档，解压后同样得到产物目录）；
- **macOS 的 GUI 产物是 ``.app`` 包**（``build.py`` 在 macOS 上复制成
  ``MediaConverter-slim.app``），归档顶层名同样是 ``MediaConverter-slim.app``，
  归档文件名保持 ``MediaConverter-v<版本>-slim.tar.gz`` 不变。

包内路径一律使用 ``/`` 作为分隔符：Windows 上 ``str(Path)`` 会写反斜杠，Linux
解压时会得到一个名为 ``MediaConverter\\_internal\\ffmpeg`` 的怪文件（真实 bug，
不能用 ``str(Path)`` 直接做 ``arcname``）。

**只在 CI 上构建部分变体也是合法输入**：Linux 发版通常只跑
``build.py --ui both --variant slim``，此时 Full 的两个产物目录并不存在 ——
``pack()`` 只打包实际存在的产物目录（缺失的打印提示后跳过），只有**四个都不存在**
时才返回非 0。

用法::

    python pack_release.py                      # 版本取 core.constants.APP_VERSION
    python pack_release.py --dist dist-release   # 指定输出目录（默认 dist-release/，必须在项目内）
    python pack_release.py --version v5.6.0      # 覆盖包名中的版本（默认自动加 v 前缀）

四个输入目录来自 ``build.py --ui both --variant both``：
``MediaConverter/``、``MediaConverter-slim/``、``MediaConverterTUI/``、``MediaConverterTUI-slim/``。

安全约束：``--dist`` 必须位于项目目录内（防止误写项目外路径）；归档先写入同目录
``.partial`` 临时文件，成功后再原子替换，失败不会留下半截产物，也不会破坏已有的
同名归档。
"""

import argparse
import os
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import List, Optional, Sequence

import core.platform_compat as pc
from core.constants import APP_VERSION

ROOT = Path(__file__).resolve().parent
DEFAULT_DIST = ROOT / 'dist-release'

# (产物目录, 发布包名模板)；{v} 由 --version / APP_VERSION 填充，{ext} 是平台归档扩展名
PACKAGES = (
    ('MediaConverter', 'MediaConverter-{v}-full{ext}'),
    ('MediaConverter-slim', 'MediaConverter-{v}-slim{ext}'),
    ('MediaConverterTUI', 'MediaConverterTUI-{v}-full{ext}'),
    ('MediaConverterTUI-slim', 'MediaConverterTUI-{v}-slim{ext}'),
)


# ---------------------------------------------------------------- 命名


def archive_suffix() -> str:
    """当前平台的发布归档扩展名

    Windows 保持 ``.zip``（历史发布包格式）；Linux / macOS 用 ``.tar.gz``，
    tar 能保留可执行权限位，zip 在 POSIX 上不可靠。

    Returns:
        str: ``.zip`` 或 ``.tar.gz``
    """
    return '.zip' if pc.is_windows() else '.tar.gz'


def normalize_version(version: Optional[str] = None) -> str:
    """把版本号规范成包名用的 ``v`` 前缀形式

    Args:
        version: 用户传入的版本（可带或不带 ``v``）；None 时取 ``APP_VERSION``

    Returns:
        str: 形如 ``v5.6.0`` 的版本号
    """
    v = (version or APP_VERSION).strip()
    return v if v.startswith('v') else f'v{v}'


def package_name(folder: str, version: str, suffix: Optional[str] = None) -> str:
    """返回某个产物目录对应的发布包文件名

    Args:
        folder: 产物目录名（如 ``MediaConverter-slim``）
        version: 版本号，已带 ``v`` 前缀（如 ``v5.6.0``）
        suffix: 归档扩展名；None 时按当前平台取（``.zip`` / ``.tar.gz``）

    Returns:
        str: 发布包文件名（如 ``MediaConverter-v5.6.0-full.zip``）

    Raises:
        KeyError: ``folder`` 不是已知的产物目录
    """
    ext = archive_suffix() if suffix is None else suffix
    for name, template in PACKAGES:
        if name == folder:
            return template.format(v=version, ext=ext)
    raise KeyError(f'未知产物目录: {folder}')


def arcname_for(folder: str, relative: Path) -> str:
    """生成归档内的路径：顶层保留产物目录名，分隔符统一为 ``/``

    Args:
        folder: 产物目录名（归档内顶层目录）
        relative: 文件相对产物目录的路径

    Returns:
        str: 形如 ``MediaConverter/_internal/ffmpeg`` 的 POSIX 风格路径
    """
    parts = [folder]
    parts.extend(Path(relative).parts)
    return '/'.join(parts)


# ---------------------------------------------------------------- 归档


#: 打包时排除的运行时残留（相对产物目录的顶层名 / 通配符后缀）。
#: 产物目录里若跑过一次程序，会残留 history/（含本机绝对路径与媒体文件名）、
#: tmp/、converter.log、.DS_Store 等；这些绝不能随发布包公开。
_EXCLUDED_TOP_DIRS = frozenset({'history', 'tmp', '__pycache__'})
_EXCLUDED_SUFFIXES = ('.log', '.pyc', '.pyo')
_EXCLUDED_NAMES = frozenset({'.DS_Store', 'Thumbs.db', '.history.json.lock'})


def _is_excluded(relative: Path) -> bool:
    """产物内的相对路径是否属于应排除的运行时残留"""
    parts = relative.parts
    if not parts:
        return True
    if parts[0] in _EXCLUDED_TOP_DIRS:
        return True
    name = relative.name
    if name in _EXCLUDED_NAMES:
        return True
    if name.endswith(_EXCLUDED_SUFFIXES):
        return True
    return False


def iter_product_files(src_dir: Path) -> List[Path]:
    """列出产物目录下所有**可发布**文件（排序，保证归档顺序稳定）

    排除运行时残留（``history/`` / ``tmp/`` / ``__pycache__`` / 日志 / ``.DS_Store``
    等）：产物目录若被程序运行过，``history/history.json`` 会含本机绝对路径与
    媒体文件名，``converter.log`` 含硬件与路径细节，一旦打进 zip/tar.gz 并随
    ``SHA256SUMS.txt`` 公开就是隐私泄露。

    Args:
        src_dir: 产物目录

    Returns:
        List[Path]: 可发布文件路径列表（已排序）
    """
    files: List[Path] = []
    for path in sorted(src_dir.rglob('*')):
        if not path.is_file():
            continue
        if _is_excluded(path.relative_to(src_dir)):
            continue
        files.append(path)
    return files


def _partial_path(out_path: Path) -> Path:
    """归档写入时使用的同目录临时文件（成功后 ``os.replace`` 到最终路径）。"""
    return out_path.with_name(f'.{out_path.name}.partial')


def _remove_quietly(path: Path) -> None:
    """删除临时文件；清理失败不掩盖原始错误。"""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def make_zip(src_dir: Path, zip_path: Path, compresslevel: int = 6) -> None:
    """把目录压成 zip，zip 内保留目录本身作为顶层前缀

    先写同目录 ``.partial`` 临时文件，成功后再原子替换目标文件：写盘中途失败
    不会留下损坏的 ``.zip``，也不会提前删掉已有的旧归档。

    Args:
        src_dir: 待压缩的产物目录
        zip_path: 输出 zip 路径（父目录自动创建）
        compresslevel: 压缩级别（1 最快 / 9 最小）
    """
    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    files = iter_product_files(src_dir)
    partial = _partial_path(zip_path)
    _remove_quietly(partial)
    try:
        with zipfile.ZipFile(partial, 'w', zipfile.ZIP_DEFLATED,
                             compresslevel=compresslevel) as zf:
            for path in files:
                arcname = arcname_for(src_dir.name, path.relative_to(src_dir))
                zf.write(path, arcname)
        os.replace(partial, zip_path)
    except OSError:
        _remove_quietly(partial)
        raise


def archive_mode(path: Path, stat_mode: int) -> int:
    """计算 tar 内的文件权限位

    在 POSIX 构建机上直接沿用源文件权限（可执行位天然保留）。Windows 没有
    可执行位（``os.chmod`` 只切换只读属性，``stat`` 恒为 0o666/0o444），因此
    按一条保守规则补偿：**无扩展名的文件**（Linux/macOS 的 ``MediaConverter``
    主程序、``ffmpeg``）视为可执行，其余按 0o644。

    Args:
        path: 文件路径
        stat_mode: ``stat().st_mode``

    Returns:
        int: tar 记录用的权限位
    """
    if pc.is_windows():
        return 0o755 if not path.suffix else 0o644
    return stat_mode & 0o7777


def make_tar_gz(src_dir: Path, tar_path: Path) -> None:
    """把目录压成 tar.gz，保留可执行权限位（Linux / macOS 便携归档）

    与 :func:`make_zip` 一样先写 ``.partial`` 临时文件再原子替换。

    Args:
        src_dir: 待压缩的产物目录
        tar_path: 输出 ``.tar.gz`` 路径（父目录自动创建）
    """
    tar_path = Path(tar_path)
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    entries = [path for path in sorted(src_dir.rglob('*'))
               if not _is_excluded(path.relative_to(src_dir))]
    partial = _partial_path(tar_path)
    _remove_quietly(partial)
    try:
        with tarfile.open(partial, 'w:gz') as tf:
            # 顶层目录条目单独写入，解压时目录权限也能保留（zip 不需要，保持历史结构）
            tf.addfile(tf.gettarinfo(str(src_dir), arcname=src_dir.name))
            for path in entries:
                relative = path.relative_to(src_dir)
                arcname = arcname_for(src_dir.name, relative)
                if path.is_symlink():
                    # .app 内的 Frameworks 软链：只记录链接本身，不跟随
                    info = tf.gettarinfo(str(path), arcname=arcname)
                    tf.addfile(info)
                elif path.is_dir():
                    info = tf.gettarinfo(str(path), arcname=arcname)
                    tf.addfile(info)
                else:
                    info = tf.gettarinfo(str(path), arcname=arcname)
                    info.mode = archive_mode(path, info.mode)
                    with open(path, 'rb') as handle:
                        tf.addfile(info, handle)
        os.replace(partial, tar_path)
    except OSError:
        _remove_quietly(partial)
        raise


def make_archive(src_dir: Path, out_path: Path) -> None:
    """按输出文件名选择归档格式（``.tar.gz`` / ``.zip``）

    Args:
        src_dir: 待压缩的产物目录
        out_path: 输出路径
    """
    if out_path.name.lower().endswith('.tar.gz'):
        make_tar_gz(src_dir, out_path)
    else:
        make_zip(src_dir, out_path)


# ---------------------------------------------------------------- 入口


def product_source(root: Path, folder: str) -> Optional[Path]:
    """定位某个变体的产物路径

    普通平台是 ``<folder>/``（PyInstaller onedir 目录）；macOS 的 GUI
    ``--windowed`` 产物是 ``<folder>.app`` 包（``build.py`` 原样复制到项目根）。

    Args:
        root: 项目根目录（产物目录位于其下）
        folder: 产物目录名（如 ``MediaConverter-slim``）

    Returns:
        Optional[Path]: 实际存在的产物路径；两种形式都不存在时返回 None
    """
    plain = root / folder
    if plain.is_dir():
        return plain
    bundle = root / f'{folder}.app'
    if bundle.is_dir():
        return bundle
    return None


def pack(root: Path, dist: Path, version: str) -> List[Path]:
    """打包当前实际存在的全部产物目录

    CI 上按平台只构建部分变体（例如 Linux 只跑 ``--variant slim``），因此缺失的
    产物目录只跳过并提示，不算失败；四个都不存在才抛 :class:`FileNotFoundError`。

    Args:
        root: 项目根目录（产物目录位于其下）
        dist: 输出目录
        version: 版本号（用于包名，建议带 ``v`` 前缀）

    Returns:
        List[Path]: 已生成的归档路径

    Raises:
        FileNotFoundError: 四个产物目录都不存在
        ValueError: ``dist`` 不在 ``root`` 项目目录内（防止误写项目外路径）
    """
    root_resolved = Path(root).resolve()
    dist = Path(dist)
    dist_resolved = dist.resolve()
    if dist_resolved == root_resolved or root_resolved not in dist_resolved.parents:
        raise ValueError(
            f'输出目录必须在项目目录内: {dist}（项目根: {root_resolved}）')

    sources = [(folder, product_source(root, folder)) for folder, _ in PACKAGES]
    present = [(folder, src) for folder, src in sources if src is not None]
    if not present:
        missing = ', '.join(folder for folder, _ in PACKAGES)
        raise FileNotFoundError(f'没有可打包的产物目录（缺少: {missing}）')

    skipped = [folder for folder, src in sources if src is None]
    if skipped:
        print(f'[*] 跳过未构建的产物目录: {", ".join(skipped)}', flush=True)

    dist.mkdir(parents=True, exist_ok=True)
    produced: List[Path] = []
    for folder, src in present:
        dst = dist / package_name(folder, version)
        print(f'[*] 压缩 {src.name} -> {dst.name} ...', flush=True)
        make_archive(src, dst)
        print(f'[+] {dst.name}  {dst.stat().st_size / 1024 / 1024:.1f} MiB', flush=True)
        produced.append(dst)
    return produced


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """解析命令行参数

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        argparse.Namespace: 含 dist / version
    """
    parser = argparse.ArgumentParser(
        prog='pack_release.py',
        description='把 build.py 的产物目录压成发布归档（Windows .zip / POSIX .tar.gz）',
    )
    parser.add_argument('--dist', default=str(DEFAULT_DIST),
                        help='输出目录（默认 dist-release/；必须在项目目录内）')
    parser.add_argument(
        '--version',
        default=None,
        help=f'包名中的版本号（默认取 APP_VERSION={APP_VERSION}，自动补 v 前缀）',
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """打包入口

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        int: 进程退出码（0 成功）
    """
    args = parse_args(argv)
    version = normalize_version(args.version)
    print('=' * 60)
    print(f'  发布包打包（版本 {version}，格式 {archive_suffix()}，平台 {pc.current_platform()}）')
    for folder, _template in PACKAGES:
        print(f'    - {folder}/ -> {package_name(folder, version)}')
    print('=' * 60)

    try:
        produced = pack(ROOT, Path(args.dist), version)
    except FileNotFoundError as e:
        print(f'[!] {e}')
        print('[!] 请先运行: python build.py --ui both --variant both'
              '（也可以只在当前平台构建 slim 变体）')
        return 1
    except ValueError as e:
        print(f'[!] {e}')
        print('[!] --dist 必须位于项目目录内（默认 dist-release/），拒绝写入项目外路径')
        return 1
    except OSError as e:
        print(f'[!] 写入发布包失败: {e}')
        print('[!] 请检查磁盘空间 / 目录权限后重试（已有归档未被破坏）')
        return 1

    total = sum(p.stat().st_size for p in produced) / 1024 / 1024
    print(f'\n[+] 已生成 {len(produced)} 个发布包，总计 {total:.1f} MiB')
    print(f'[+] 输出目录: {Path(args.dist).resolve()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
