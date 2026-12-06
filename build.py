# build.py - 打包脚本（GUI / TUI × Slim / Full 可分别打包）
"""把 MediaConverter 打包成独立 exe。

用法::

    python build.py                        # 默认 GUI + Full（内置 FFmpeg，兼容旧用法）
    python build.py --ui gui --variant slim    # GUI 精简版（不内置 FFmpeg）
    python build.py --ui tui --variant full    # TUI 内置 FFmpeg 版
    python build.py --ui both --variant both   # 四种组合全部打包
    python build.py --ui tui --dry-run         # 只打印 PyInstaller 参数，不实际打包
    MC_UI=tui MC_VARIANT=slim python build.py  # 环境变量等价写法

产物（项目根目录）：

- ``MediaConverter/``           GUI Full（内置 FFmpeg）
- ``MediaConverter-slim/``      GUI Slim（运行时本机检测 / winget 安装）
- ``MediaConverterTUI/``        TUI Full（内置 FFmpeg）
- ``MediaConverterTUI-slim/``   TUI Slim

FFmpeg：优先用本地 ``ffmpeg/`` 目录，其次 ``FFMPEG_PATH`` 指向的目录，
可用 ``FFMPEG_AUTO_DOWNLOAD=true`` 自动下载（Full 版必需）。
"""

import argparse
import os
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from core.constants import APP_VERSION

# ============ 配置 ============
FFMPEG_SOURCE = os.environ.get('FFMPEG_PATH', '')
AUTO_DOWNLOAD = os.environ.get('FFMPEG_AUTO_DOWNLOAD', 'false').lower() == 'true'
SKIP_CONFIRM = os.environ.get('FFMPEG_SKIP_CONFIRM', 'false').lower() == 'true'
FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"

# 所有路径基于脚本所在目录，不依赖 CWD
ROOT = Path(__file__).resolve().parent

# 支持的 UI 版本：入口脚本 / 产物名
UI_ENTRY = {
    'gui': 'main.py',
    'tui': 'tui.py',
}
UI_NAME = {
    'gui': 'MediaConverter',
    'tui': 'MediaConverterTUI',
}
UI_DESCRIPTION = {
    'gui': 'GUI 版（PyQt6 窗口）',
    'tui': 'TUI 版（Textual 终端界面）',
}
UI_CHOICES = ('gui', 'tui', 'both')

# 打包变体：slim 不内置 FFmpeg（本机检测 + winget 安装），full 内置 FFmpeg
VARIANTS = ('slim', 'full')
VARIANT_DESCRIPTION = {
    'slim': 'Slim 版（不内置 FFmpeg：本机检测 / winget 自动安装）',
    'full': 'Full 版（内置 FFmpeg，离线可用）',
}
VARIANT_CHOICES = ('slim', 'full', 'both')


def output_name(ui: str, variant: str) -> str:
    """产物（及 exe）名称：Full 版沿用原名，Slim 版加 ``-slim`` 后缀

    Args:
        ui: ``gui`` 或 ``tui``
        variant: ``slim`` 或 ``full``

    Returns:
        str: 产物目录名 / PyInstaller ``--name``
    """
    base = UI_NAME[ui]
    return f'{base}-slim' if variant == 'slim' else base


def download_ffmpeg(target_dir: Path) -> bool:
    """下载并解压 FFmpeg 到 target_dir

    Args:
        target_dir: 目标目录（ffmpeg/）

    Returns:
        bool: 是否成功
    """
    print("[*] 正在下载 FFmpeg...")
    zip_path = target_dir / "ffmpeg.zip"

    try:
        with urllib.request.urlopen(FFMPEG_URL, timeout=120) as resp, \
                open(zip_path, 'wb') as out:
            total = int(resp.headers.get('Content-Length', 0))
            downloaded = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                percent = min(100, int(downloaded * 100 / total)) if total > 0 else 0
                mb = downloaded / 1024 / 1024
                total_mb = total / 1024 / 1024
                sys.stdout.write(f"\r[*] 下载进度: {percent}% ({mb:.1f}/{total_mb:.1f} MB)")
                sys.stdout.flush()
        print("\n[*] 下载完成，正在解压...")

        extract_dir = target_dir / "temp"
        with zipfile.ZipFile(zip_path, 'r') as z:
            base = extract_dir.resolve()
            for member in z.infolist():
                if not member.filename or member.is_dir():
                    continue
                target = (extract_dir / member.filename).resolve()
                if not str(target).startswith(str(base)):
                    raise ValueError(f"非法压缩包路径: {member.filename}")
            z.extractall(extract_dir)

        found = False
        for root, dirs, files in os.walk(extract_dir):
            if 'ffmpeg.exe' in files:
                src_dir = Path(root)
                for f in ['ffmpeg.exe', 'ffprobe.exe']:
                    src = src_dir / f
                    if src.exists():
                        shutil.copy2(src, target_dir / f)
                for dll in src_dir.rglob("*.dll"):
                    shutil.copy2(dll, target_dir / dll.name)
                found = True
                break

        zip_path.unlink(missing_ok=True)
        shutil.rmtree(extract_dir, ignore_errors=True)

        if not found:
            print("[!] 错误：压缩包中未找到 ffmpeg.exe")
            return False
        if not (target_dir / "ffprobe.exe").exists():
            print("[!] 警告：未找到 ffprobe.exe，媒体信息探测将不可用")
        print("[+] FFmpeg 准备完成")
        return True
    except (OSError, urllib.error.URLError, zipfile.BadZipFile, ValueError, TimeoutError) as e:
        print(f"\n[!] 下载失败: {e}")
        return False


def prepare_ffmpeg() -> bool:
    """准备 ffmpeg/ 目录（复制 / 下载）

    Returns:
        bool: 是否可用
    """
    ffmpeg_dir = ROOT / "ffmpeg"
    ffmpeg_dir.mkdir(exist_ok=True)

    if (ffmpeg_dir / "ffmpeg.exe").exists() and (ffmpeg_dir / "ffprobe.exe").exists():
        print("[*] 使用现有的 ffmpeg 文件")
        return True

    if FFMPEG_SOURCE and os.path.exists(FFMPEG_SOURCE):
        print(f"[*] 从 {FFMPEG_SOURCE} 复制 ffmpeg...")
        copied = []
        for f in ['ffmpeg.exe', 'ffprobe.exe']:
            src = Path(FFMPEG_SOURCE) / f
            if src.exists():
                shutil.copy2(src, ffmpeg_dir / f)
                copied.append(f)
                print(f"  [+] {f}")
        dlls = list(Path(FFMPEG_SOURCE).glob("*.dll"))
        for dll in dlls:
            shutil.copy2(dll, ffmpeg_dir / dll.name)
        if dlls:
            print(f"  [+] {len(dlls)} 个 DLL 文件")
        if 'ffmpeg.exe' in copied:
            if 'ffprobe.exe' not in copied:
                print("[!] 警告：未找到 ffprobe.exe，媒体信息探测将不可用")
            return True
        print("[!] 警告：未找到 ffmpeg.exe，请检查 FFMPEG_PATH 环境变量")

    if AUTO_DOWNLOAD:
        print("[*] 本地未找到，尝试自动下载...")
        if download_ffmpeg(ffmpeg_dir):
            return True

    print("\n[!] 未找到 ffmpeg 源文件")
    print("[!] 请设置 FFMPEG_PATH 环境变量指向 ffmpeg/bin 目录，或开启 FFMPEG_AUTO_DOWNLOAD=true")
    return False


def collect_binaries(verbose: bool = True) -> List[Tuple[str, str]]:
    """收集 ffmpeg/ 下要随包分发的二进制

    Args:
        verbose: 是否打印清单

    Returns:
        List[Tuple[str, str]]: (源文件绝对路径, 包内目标目录)
    """
    binaries: List[Tuple[str, str]] = []
    ffmpeg_dir = ROOT / "ffmpeg"
    if not ffmpeg_dir.exists():
        return binaries
    if verbose:
        print("\n[*] 扫描打包文件:")
    for f in ffmpeg_dir.iterdir():
        if f.suffix in ['.exe', '.dll']:
            binaries.append((str(f), '.'))
            if verbose:
                size = f.stat().st_size / 1024 / 1024
                print(f"    {f.name:<20} {size:>6.1f} MB")
    if verbose:
        total = sum(Path(b[0]).stat().st_size for b in binaries) / 1024 / 1024
        print(f"    {'总计':<20} {total:>6.1f} MB")
    return binaries


def pyinstaller_args(
    ui: str,
    variant: str = 'full',
    binaries: Optional[Sequence[Tuple[str, str]]] = None,
) -> List[str]:
    """生成指定 UI × 变体的 PyInstaller 参数

    两种变体的差异：

    - ``slim``：**不**追加 ``--add-binary``，运行时由 ``core/ffmpeg_setup``
      检测本机 FFmpeg（没有则询问 winget 安装）；
    - ``full``：把 ``ffmpeg/`` 中的 exe/dll 内置到 exe 同目录，离线可用。

    Args:
        ui: ``gui`` 或 ``tui``
        variant: ``slim`` 或 ``full``
        binaries: 要内置的二进制（仅 full 使用；None 时自动收集 ffmpeg/）

    Returns:
        List[str]: PyInstaller 参数列表

    Raises:
        ValueError: ui / variant 非法
    """
    if ui not in UI_ENTRY:
        raise ValueError(f"不支持的 UI: {ui}")
    if variant not in VARIANTS:
        raise ValueError(f"不支持的变体: {variant}")

    name = output_name(ui, variant)
    args: List[str] = [
        UI_ENTRY[ui],
        f'--name={name}',
        '--clean',
        '--noconfirm',
    ]

    icon_path = ROOT / "icon.ico"
    if icon_path.exists():
        args.extend(['--icon', str(icon_path)])

    if ui == 'gui':
        args.extend([
            '--windowed',
            '--add-data=ico;ico',
            '--add-data=gui/styles;gui/styles',
        ])
    else:
        # TUI 必须是控制台程序；Textual 的 CSS/数据文件不在 .py 里，需整体收集
        args.extend([
            '--collect-all=textual',
            '--collect-all=rich',
        ])

    if variant == 'full':
        bundled = list(binaries) if binaries is not None else collect_binaries(verbose=False)
        for src, dst in bundled:
            args.append(f'--add-binary={src};{dst}')

    return args


def _copy_dist(name: str) -> bool:
    """把 dist/<名称>/ 复制到项目根下的同名目录

    Args:
        name: 产物名（``--name`` 同值）

    Returns:
        bool: 是否成功
    """
    dist_dir = ROOT / "dist" / name
    exe_path = dist_dir / f"{name}.exe"
    if not exe_path.exists():
        print(f"\n[!] 打包失败（未生成 {exe_path.name}），请检查错误信息")
        return False

    final_dir = ROOT / name
    # 安全护栏：只允许操作项目内的构建输出目录
    if final_dir.resolve() == ROOT.resolve() or ROOT.resolve() not in final_dir.resolve().parents:
        print("[!] 拒绝操作非构建输出目录，已跳过复制")
        return False
    if final_dir.exists():
        shutil.rmtree(final_dir)
    shutil.copytree(dist_dir, final_dir)
    # 便携包附带 GPLv3 许可（与安装包安装目录保持一致）
    license_file = ROOT / "LICENSE"
    if license_file.exists():
        shutil.copy2(license_file, final_dir / "LICENSE")

    dir_size = sum(f.stat().st_size for f in final_dir.rglob('*') if f.is_file()) / 1024 / 1024
    print("\n" + "=" * 60)
    print(f"[+] {name} 打包成功!")
    print(f"[+] 输出目录: {final_dir.absolute()}")
    print(f"[+] 总大小: {dir_size:.1f} MB")
    print(f"[+] 运行方式: {name}/{name}.exe")
    print("=" * 60)
    return True


def build_ui(ui: str, variant: str, binaries: Sequence[Tuple[str, str]]) -> bool:
    """打包单个 UI × 变体并复制产物

    Args:
        ui: ``gui`` 或 ``tui``
        variant: ``slim`` 或 ``full``
        binaries: 要内置的二进制（slim 忽略）

    Returns:
        bool: 是否成功
    """
    name = output_name(ui, variant)
    args = pyinstaller_args(ui, variant, binaries if variant == 'full' else [])
    print(f"\n[*] 开始打包 {UI_DESCRIPTION[ui]} / {VARIANT_DESCRIPTION[variant]} ...")
    print("[*] PyInstaller 参数:")
    for arg in args:
        print(f"    {arg}")

    try:
        # 延迟导入：让 build.py 可被测试导入而不强制安装 PyInstaller
        import PyInstaller.__main__

        PyInstaller.__main__.run(args)
    except (RuntimeError, SystemExit) as e:
        if isinstance(e, SystemExit) and e.code == 0:
            pass
        else:
            print(f"\n[!] 打包错误: {e}")
            return False
    except ImportError:
        print("\n[!] 未安装 PyInstaller，请先执行: pip install pyinstaller>=5.0")
        return False
    finally:
        # PyInstaller 会在项目根留下 .spec；本项目用内联参数构建，随用随删
        _remove_spec(name)

    return _copy_dist(name)


def _remove_spec(name: str) -> None:
    """删除 PyInstaller 在项目根留下的 .spec（本项目始终用内联参数构建）

    Args:
        name: 产物名（spec 文件同名）
    """
    spec_path = ROOT / f"{name}.spec"
    spec_path.unlink(missing_ok=True)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """解析命令行参数

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        argparse.Namespace: 含 ui / variant / dry_run
    """
    parser = argparse.ArgumentParser(
        prog='build.py',
        description=f'MediaConverter v{APP_VERSION} 打包脚本（GUI / TUI × Slim / Full）',
    )
    parser.add_argument(
        '--ui',
        choices=UI_CHOICES,
        default=os.environ.get('MC_UI', 'gui'),
        help='界面版本：gui（默认）/ tui / both',
    )
    parser.add_argument(
        '--variant',
        choices=VARIANT_CHOICES,
        default=os.environ.get('MC_VARIANT', 'full'),
        help='打包变体：full（默认，内置 FFmpeg）/ slim（不内置）/ both',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='只打印 PyInstaller 参数，不实际执行打包',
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
    targets = list(UI_ENTRY) if args.ui == 'both' else [args.ui]
    variants = list(VARIANTS) if args.variant == 'both' else [args.variant]

    print("=" * 60)
    print(f"  MediaConverter v{APP_VERSION} 打包脚本")
    for ui in targets:
        for variant in variants:
            print(f"    - {UI_DESCRIPTION[ui]} / {VARIANT_DESCRIPTION[variant]}")
    print("=" * 60)

    if args.dry_run:
        for ui in targets:
            for variant in variants:
                print(f"\n[*] {UI_DESCRIPTION[ui]} / {variant} 参数:")
                dry_binaries = collect_binaries(verbose=False) if variant == 'full' else []
                for arg in pyinstaller_args(ui, variant, dry_binaries):
                    print(f"    {arg}")
        return 0

    binaries: List[Tuple[str, str]] = []
    if 'full' in variants:
        if not prepare_ffmpeg():
            if SKIP_CONFIRM:
                print("[*] FFMPEG_SKIP_CONFIRM=true，继续打包（Full 版可能没有 ffmpeg 功能）")
            else:
                cont = input("\n是否继续打包? (Full 版可能没有 ffmpeg 功能) [Y/N]: ").strip().upper()
                if cont != 'Y':
                    print("[*] 已取消")
                    return 1
        binaries = collect_binaries()
        if not binaries:
            print("\n[!] Full 版需要 ffmpeg.exe（ffmpeg/ 目录或 FFMPEG_PATH）。")
            print("[!] 可设置 FFMPEG_AUTO_DOWNLOAD=true 自动下载，或改用 --variant slim。")
            return 1
    else:
        print("\n[*] Slim 版：不内置 FFmpeg（运行时本机检测 / winget 自动安装）")

    failed: List[str] = []
    built: List[str] = []
    for ui in targets:
        for variant in variants:
            if build_ui(ui, variant, binaries):
                built.append(output_name(ui, variant))
            else:
                failed.append(output_name(ui, variant))

    print()
    if built:
        print(f"[+] 已生成: {', '.join(built)}")
    if failed:
        print(f"[!] 打包失败: {', '.join(failed)}")
        return 1
    print("[+] 全部完成")
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\n[*] 用户取消")
        sys.exit(130)
    except (OSError, RuntimeError) as e:
        print(f"\n[!] 错误: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
