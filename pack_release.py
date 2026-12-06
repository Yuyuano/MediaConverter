"""把 build.py 的四个产物目录压成发布 zip（CI 发版与本地手工发版共用）。

产物结构与历史发布包一致：zip 内保留产物目录本身，解压后双击
``MediaConverter/MediaConverter.exe`` 即可运行。

用法::

    python pack_release.py                      # 版本取 core.constants.APP_VERSION
    python pack_release.py --dist dist-release   # 指定输出目录（默认 dist-release/）
    python pack_release.py --version v5.6.0      # 覆盖包名中的版本（默认自动加 v 前缀）

四个输入目录来自 ``build.py --ui both --variant both``：
``MediaConverter/``、``MediaConverter-slim/``、``MediaConverterTUI/``、``MediaConverterTUI-slim/``。
任一目录缺失即返回非 0 退出码（CI 会据此判定发布失败）。
"""

import argparse
import sys
import zipfile
from pathlib import Path
from typing import List, Optional, Sequence

from core.constants import APP_VERSION

ROOT = Path(__file__).resolve().parent
DEFAULT_DIST = ROOT / 'dist-release'

# (产物目录, 发布包名模板)；{v} 由 --version / APP_VERSION 填充
PACKAGES = (
    ('MediaConverter', 'MediaConverter-{v}-full.zip'),
    ('MediaConverter-slim', 'MediaConverter-{v}-slim.zip'),
    ('MediaConverterTUI', 'MediaConverterTUI-{v}-full.zip'),
    ('MediaConverterTUI-slim', 'MediaConverterTUI-{v}-slim.zip'),
)


def normalize_version(version: Optional[str] = None) -> str:
    """把版本号规范成包名用的 ``v`` 前缀形式

    Args:
        version: 用户传入的版本（可带或不带 ``v``）；None 时取 ``APP_VERSION``

    Returns:
        str: 形如 ``v5.6.0`` 的版本号
    """
    v = (version or APP_VERSION).strip()
    return v if v.startswith('v') else f'v{v}'


def package_name(folder: str, version: str) -> str:
    """返回某个产物目录对应的发布包文件名

    Args:
        folder: 产物目录名（如 ``MediaConverter-slim``）
        version: 版本号，已带 ``v`` 前缀（如 ``v5.6.0``）

    Returns:
        str: 发布包文件名

    Raises:
        KeyError: ``folder`` 不是已知的产物目录
    """
    for name, template in PACKAGES:
        if name == folder:
            return template.format(v=version)
    raise KeyError(f'未知产物目录: {folder}')


def make_zip(src_dir: Path, zip_path: Path, compresslevel: int = 6) -> None:
    """把目录压成 zip，zip 内保留目录本身作为顶层前缀

    Args:
        src_dir: 待压缩的产物目录
        zip_path: 输出 zip 路径（父目录需已存在）
        compresslevel: 压缩级别（1 最快 / 9 最小）
    """
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=compresslevel) as zf:
        for path in sorted(src_dir.rglob('*')):
            if path.is_dir():
                continue
            arcname = Path(src_dir.name) / path.relative_to(src_dir)
            zf.write(path, str(arcname))


def pack(root: Path, dist: Path, version: str) -> List[Path]:
    """打包全部四个产物目录

    Args:
        root: 项目根目录（产物目录位于其下）
        dist: 输出目录
        version: 版本号（用于包名，建议带 ``v`` 前缀）

    Returns:
        List[Path]: 已生成的 zip 路径

    Raises:
        FileNotFoundError: 缺少某个产物目录
    """
    missing = [name for name, _ in PACKAGES if not (root / name).is_dir()]
    if missing:
        raise FileNotFoundError('缺少打包产物目录: ' + ', '.join(missing))

    dist.mkdir(parents=True, exist_ok=True)
    produced: List[Path] = []
    for folder, _template in PACKAGES:
        src = root / folder
        dst = dist / package_name(folder, version)
        print(f'[*] 压缩 {folder} -> {dst.name} ...', flush=True)
        make_zip(src, dst)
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
        description='把 build.py 的四个产物目录压成发布 zip',
    )
    parser.add_argument('--dist', default=str(DEFAULT_DIST), help='输出目录（默认 dist-release/）')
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
    print(f'  发布包打包（版本 {version}）')
    for folder, _template in PACKAGES:
        print(f'    - {folder}/ -> {package_name(folder, version)}')
    print('=' * 60)

    try:
        produced = pack(ROOT, Path(args.dist), version)
    except FileNotFoundError as e:
        print(f'[!] {e}')
        print('[!] 请先运行: .venv\\Scripts\\python build.py --ui both --variant both')
        return 1

    total = sum(p.stat().st_size for p in produced) / 1024 / 1024
    print(f'\n[+] 已生成 {len(produced)} 个发布包，总计 {total:.1f} MiB')
    print(f'[+] 输出目录: {Path(args.dist).resolve()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
