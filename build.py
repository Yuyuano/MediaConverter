# build.py - 打包脚本（GUI / TUI 可分别打包）
"""把 MediaConverter 打包成独立 exe。

用法::

    python build.py                      # 默认打包 GUI 版（兼容旧用法）
    python build.py --ui gui             # 只打包 GUI：dist/MediaConverter
    python build.py --ui tui             # 只打包 TUI：dist/MediaConverterTUI
    python build.py --ui both            # 依次打包两套
    python build.py --ui tui --dry-run   # 只打印 PyInstaller 参数，不实际打包
    MC_UI=tui python build.py            # 环境变量等价写法

FFmpeg：优先用本地 ``ffmpeg/`` 目录，其次 ``FFMPEG_PATH`` 指向的目录，
可用 ``FFMPEG_AUTO_DOWNLOAD=true`` 自动下载；``FFMPEG_SKIP_CONFIRM=true``
在缺少 FFmpeg 时跳过交互确认（CI 用）。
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


def pyinstaller_args(ui: str, binaries: Optional[Sequence[Tuple[str, str]]] = None) -> List[str]:
    """生成指定 UI 版本的 PyInstaller 参数

    GUI 与 TUI 的差异：
    - GUI 走 ``main.py`` + ``--windowed``，需要 QSS/图标资源；
    - TUI 走 ``tui.py`` 且**保留控制台**（否则终端界面无法显示），
      并用 ``--collect-all`` 收集 Textual/Rich 的 tcss 与数据文件。

    Args:
        ui: ``gui`` 或 ``tui``
        binaries: 要内置的二进制（None 时自动收集 ffmpeg/）

    Returns:
        List[str]: PyInstaller 参数列表

    Raises:
        ValueError: ui 非法
    """
    if ui not in UI_ENTRY:
        raise ValueError(f"不支持的 UI: {ui}")

    args: List[str] = [
        UI_ENTRY[ui],
        f'--name={UI_NAME[ui]}',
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

    for src, dst in (binaries if binaries is not None else collect_binaries(verbose=False)):
        args.append(f'--add-binary={src};{dst}')

    return args


def _copy_dist(ui: str) -> bool:
    """把 dist/<名称>/ 复制到项目根下的同名目录

    Args:
        ui: ``gui`` 或 ``tui``

    Returns:
        bool: 是否成功
    """
    name = UI_NAME[ui]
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

    dir_size = sum(f.stat().st_size for f in final_dir.rglob('*') if f.is_file()) / 1024 / 1024
    print("\n" + "=" * 60)
    print(f"[+] {UI_DESCRIPTION[ui]} 打包成功!")
    print(f"[+] 输出目录: {final_dir.absolute()}")
    print(f"[+] 总大小: {dir_size:.1f} MB")
    print(f"[+] 运行方式: {name}/{name}.exe")
    print("=" * 60)
    return True


def build_ui(ui: str, binaries: Sequence[Tuple[str, str]]) -> bool:
    """调用 PyInstaller 打包单个 UI 版本并复制产物

    Args:
        ui: ``gui`` 或 ``tui``
        binaries: 要内置的二进制

    Returns:
        bool: 是否成功
    """
    args = pyinstaller_args(ui, binaries)
    print(f"\n[*] 开始打包 {UI_DESCRIPTION[ui]} ...")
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
        _remove_spec(ui)

    return _copy_dist(ui)


def _remove_spec(ui: str) -> None:
    """删除 PyInstaller 在项目根留下的 .spec（本项目始终用内联参数构建）

    Args:
        ui: ``gui`` 或 ``tui``
    """
    spec_path = ROOT / f"{UI_NAME[ui]}.spec"
    spec_path.unlink(missing_ok=True)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """解析命令行参数

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        argparse.Namespace: 含 ui / dry_run
    """
    parser = argparse.ArgumentParser(
        prog='build.py',
        description=f'MediaConverter v{APP_VERSION} 打包脚本（GUI / TUI 分别打包）',
    )
    parser.add_argument(
        '--ui',
        choices=UI_CHOICES,
        default=os.environ.get('MC_UI', 'gui'),
        help='要打包的界面版本：gui（默认）/ tui / both',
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

    print("=" * 60)
    print(f"  MediaConverter v{APP_VERSION} 打包脚本 — {' + '.join(UI_DESCRIPTION[u] for u in targets)}")
    print("=" * 60)

    if args.dry_run:
        for ui in targets:
            print(f"\n[*] {UI_DESCRIPTION[ui]} 参数:")
            for arg in pyinstaller_args(ui):
                print(f"    {arg}")
        return 0

    if not prepare_ffmpeg():
        if SKIP_CONFIRM:
            print("[*] FFMPEG_SKIP_CONFIRM=true，继续打包")
        else:
            cont = input("\n是否继续打包? (可能没有 ffmpeg 功能) [Y/N]: ").strip().upper()
            if cont != 'Y':
                print("[*] 已取消")
                return 1

    binaries = collect_binaries()

    failed: List[str] = []
    for ui in targets:
        if not build_ui(ui, binaries):
            failed.append(ui)

    if failed:
        print(f"\n[!] 打包失败: {', '.join(failed)}")
        return 1
    print(f"\n[+] 全部完成: {', '.join(UI_NAME[u] for u in targets)}")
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
