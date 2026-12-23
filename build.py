# build.py - 打包脚本（GUI / TUI × Slim / Full，Windows / Linux / macOS）
"""把 MediaConverter 打包成独立可执行程序（PyInstaller onedir）。

用法::

    python build.py                            # 默认 GUI + 平台缺省变体（Windows full / POSIX slim）
    python build.py --ui gui --variant slim    # GUI 精简版（不内置 FFmpeg）
    python build.py --ui tui --variant full    # TUI 内置 FFmpeg 版
    python build.py --ui both --variant both   # 四种组合全部打包
    python build.py --ui tui --dry-run         # 只打印 PyInstaller 参数，不实际打包
    MC_UI=tui MC_VARIANT=slim python build.py  # 环境变量等价写法

产物（项目根目录）：

- ``MediaConverter/``           GUI Full（内置 FFmpeg）
- ``MediaConverter-slim/``      GUI Slim（运行时本机检测 / 自动安装）
- ``MediaConverterTUI/``        TUI Full（内置 FFmpeg）
- ``MediaConverterTUI-slim/``   TUI Slim
- macOS 的 GUI ``--windowed`` 会额外产出 ``MediaConverter.app`` / ``MediaConverter-slim.app``

平台差异（统一走 :mod:`core.platform_compat`，不在本文件散落 ``os.name`` 判断）：

- ``--add-data`` / ``--add-binary`` 的源:目标分隔符用 ``path_sep()``
  （Windows ``;``，Linux / macOS ``:`` —— 硬编码 ``;`` 会让 POSIX 构建直接报错）；
- 产物主程序名用 ``app_executable()``（Windows 带 ``.exe``）；
- 图标：Windows 用 ``ico/Miku.ico``，macOS 用 ``build/icons/MediaConverter.icns``
  （由 ``packaging/gen_icon.py`` 生成，存在才传），Linux 不传 ``--icon``；
- Full 变体：Windows 保持 gyan.dev 自动下载 + 收集 ``.dll``；**Linux / macOS 只接受
  本地已有的 ffmpeg / ffprobe（连同 ``.so*`` / ``.dylib`` 依赖），不会自动下载**。
  随包二进制走显式白名单（ffmpeg/ffprobe 本体 + ``av*-*.dll`` / ``sw*-*.dll`` /
  ``libav*`` / ``libsw*``）；白名单外的可执行文件只告警不打包。
- GUI 预览运行库：``libmpv/`` 下有运行库时，**GUI 的 Slim / Full 都会内置**（TUI
  没有预览，永远不内置）；只认 ``libmpv-2.dll`` / ``libmpv.dll`` / ``opengl32sw.dll``
  （POSIX 的 ``libmpv.so*`` / ``libmpv.dylib``）；官方 Windows CI 用
  ``scripts/fetch_libmpv.py`` 获取。

发布归档（``pack_release.py``）与平台安装包脚本：``packaging/linux/build_appimage.sh``
（AppImage）、``packaging/macos/make_dmg.sh``（dmg）、``build_installer.py``（Inno Setup，仅 Windows）。
"""

import argparse
import os
import plistlib
import re
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import List, Optional, Sequence, Tuple

import core.platform_compat as pc
from core.constants import APP_VERSION

# ============ 配置 ============
FFMPEG_SOURCE = os.environ.get('FFMPEG_PATH', '')
AUTO_DOWNLOAD = os.environ.get('FFMPEG_AUTO_DOWNLOAD', 'false').lower() == 'true'
SKIP_CONFIRM = os.environ.get('FFMPEG_SKIP_CONFIRM', 'false').lower() == 'true'
FFMPEG_URL = os.environ.get(
    'FFMPEG_URL',
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip")
#: 下载包的期望 SHA256；CI 应固定到某个具体构建并设置该值（配合 FFMPEG_REQUIRE_HASH）
FFMPEG_SHA256 = os.environ.get('FFMPEG_SHA256', '').strip().lower()
#: 默认要求哈希：未设置 FFMPEG_SHA256 时拒绝打包，避免把未经校验的第三方
#: 二进制打进官方发布包（本地需要完全跳过校验时显式设 false）。
FFMPEG_REQUIRE_HASH = os.environ.get(
    'FFMPEG_REQUIRE_HASH', 'true').lower() == 'true'

# 所有路径基于脚本所在目录，不依赖 CWD
ROOT = Path(__file__).resolve().parent
# 跨平台图标资源目录（packaging/gen_icon.py 生成，build/ 已在 .gitignore 中）
ICONS_DIR = ROOT / "build" / "icons"
# macOS 的 PyInstaller 图标（.icns 必须由 gen_icon.py 生成后才会传入）
ICNS_PATH = ICONS_DIR / "MediaConverter.icns"
# Windows 的 PyInstaller 图标（复用 ico/Miku.ico，避免仓库里存两份 269KB 副本）
WINDOWS_ICON = ROOT / "ico" / "Miku.ico"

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

# 打包变体：slim 不内置 FFmpeg（本机检测 + 自动安装），full 内置 FFmpeg
VARIANTS = ('slim', 'full')
VARIANT_DESCRIPTION = {
    'slim': 'Slim 版（不内置 FFmpeg：运行时本机检测）',
    'full': 'Full 版（内置 FFmpeg，离线可用）',
}
VARIANT_CHOICES = ('slim', 'full', 'both')


# ---------------------------------------------------------------- 平台辅助


def default_variant() -> str:
    """平台缺省打包变体

    Windows 有 FFmpeg 自动下载链路，沿用历史缺省 ``full``；Linux / macOS
    只接受本机已有二进制，缺省改用 ``slim``，避免默认命令直接失败。

    Returns:
        str: ``full``（Windows）或 ``slim``（POSIX）
    """
    return 'full' if pc.is_windows() else 'slim'


def executable_name(name: str) -> str:
    """产物主程序文件名（按平台补 ``.exe``）

    Args:
        name: 不带后缀的产物名（如 ``MediaConverter``）

    Returns:
        str: Windows 为 ``MediaConverter.exe``，其它平台原样返回
    """
    return pc.app_executable(name)


def ffmpeg_binary_names() -> Tuple[str, str]:
    """当前平台 FFmpeg / FFprobe 的文件名

    Windows 为 ``ffmpeg.exe`` / ``ffprobe.exe``；Linux / macOS 为 ``ffmpeg`` / ``ffprobe``。

    Returns:
        Tuple[str, str]: (ffmpeg 文件名, ffprobe 文件名)
    """
    suffix = '.exe' if pc.is_windows() else ''
    return 'ffmpeg' + suffix, 'ffprobe' + suffix


def pair_arg(flag: str, src: str, dst: str) -> str:
    """生成 ``--add-data`` / ``--add-binary`` 参数

    PyInstaller 的源/目标分隔符在 Windows 是 ``;``，在 Linux / macOS 是 ``:``，
    必须用 :func:`core.platform_compat.path_sep` 而不是硬编码。

    Args:
        flag: ``--add-data`` 或 ``--add-binary``
        src: 源文件 / 目录
        dst: 包内目标目录

    Returns:
        str: 形如 ``--add-binary=C:/ffmpeg/ffmpeg.exe;.`` 的参数
    """
    return f'{flag}={src}{pc.path_sep()}{dst}'


#: Windows Full 版允许随包的 FFmpeg 运行库：``<name>-<major>.dll``（gyan.dev
#: essentials 构建为 avcodec / avdevice / avfilter / avformat / avutil /
#: swresample / swscale）。**不再**接受任意 ``.exe`` / ``.dll``。
_FFMPEG_WINDOWS_DLL_RE = re.compile(r'^(?:av|sw)[a-z0-9]+-\d+\.dll$')
#: POSIX 的 FFmpeg 动态库：``libavcodec.so.60`` / ``libavutil.dylib`` 等。
_FFMPEG_POSIX_LIB_RE = re.compile(
    r'^lib(?:av|sw)[a-z0-9]+(?:\.so(?:\.[0-9]+)*|(?:\.\d+)*\.dylib)$')


def is_bundled_binary(path: Path) -> bool:
    """判断文件是否需要随 Full 版内置（**显式白名单**，不是「任意 .exe/.dll」）

    只接受 FFmpeg 发行包里已知的运行文件：

    - Windows：``ffmpeg.exe`` / ``ffprobe.exe`` 本体 + ``av*-*.dll`` / ``sw*-*.dll``
      （如 ``avcodec-62.dll``、``avutil-60.dll``、``swresample-6.dll``）；
      ``ffplay.exe``、任意 ``foo.dll``、``libmpvX.dll`` 等一律不打包；
    - Linux / macOS：``ffmpeg`` / ``ffprobe`` 本体 + ``libav*`` / ``libsw*``
      动态库（``libavcodec.so.60``、``libavutil.dylib`` 等）。

    白名单外的文件由 :func:`is_unlisted_binary` 判定并在 :func:`collect_binaries`
    里告警；这样本机 ``ffmpeg/`` 目录被塞进无关文件时不会静默进发布包。

    Args:
        path: 待判断的文件

    Returns:
        bool: True 表示需要内置
    """
    name = path.name.lower()
    ffmpeg_name, ffprobe_name = ffmpeg_binary_names()
    if name in (ffmpeg_name.lower(), ffprobe_name.lower()):
        return True
    if pc.is_windows():
        return bool(_FFMPEG_WINDOWS_DLL_RE.match(name))
    return bool(_FFMPEG_POSIX_LIB_RE.match(name))


def is_unlisted_binary(path: Path) -> bool:
    """判断文件是否「像可执行程序 / 动态库」但不在打包白名单内（仅用于告警）。

    Args:
        path: 候选文件

    Returns:
        bool: True 表示应提示用户「已忽略该文件」
    """
    if not path.is_file():
        return False
    name = path.name.lower()
    if name.endswith(('.exe', '.dll', '.dylib', '.so')) or '.so.' in name:
        return True
    # POSIX 的 ffmpeg / ffprobe 与某些自编译产物没有后缀；无后缀文件一律提示
    return not path.suffix


def dependency_files(source_dir: Path) -> List[Path]:
    """列出目录下需要随包分发的动态库（``.dll`` / ``.so*`` / ``.dylib``）

    Args:
        source_dir: 候选目录

    Returns:
        List[Path]: 依赖库文件（按名称排序，目录不存在时为空）
    """
    if not source_dir.is_dir():
        return []
    result: List[Path] = []
    for item in sorted(source_dir.iterdir()):
        if not item.is_file():
            continue
        name = item.name.lower()
        if pc.is_windows():
            if name.endswith('.dll'):
                result.append(item)
        elif '.so' in name or name.endswith('.dylib'):
            result.append(item)
    return result


def icon_args() -> List[str]:
    """按平台生成 PyInstaller 图标参数

    - Windows：``ico/Miku.ico``
    - macOS：``build/icons/MediaConverter.icns``（``packaging/gen_icon.py`` 生成，存在才传）
    - Linux：不传 ``--icon``（图标由 AppImage / .desktop 使用 256x256 PNG）

    Returns:
        List[str]: 图标参数；不需要或文件不存在时为空列表
    """
    if pc.is_windows():
        icon = WINDOWS_ICON
    elif pc.is_macos():
        icon = ICNS_PATH
    else:
        return []
    return ['--icon', str(icon)] if icon.exists() else []


def _version_tuple(version: str) -> Tuple[int, int, int, int]:
    """把 ``5.6.6`` 转成 PyInstaller/VERSIONINFO 需要的 4 段元组"""
    parts = []
    for raw in str(version).split('.'):
        digits = ''.join(ch for ch in raw if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    parts = (parts + [0, 0, 0, 0])[:4]
    return tuple(parts)  # type: ignore[return-value]


def windows_version_file(name: str) -> Path:
    """生成 Windows 主程序的版本资源文件（属性页 / 杀软识别用）

    PyInstaller 默认不写版本资源；未签名的 onedir 若连版本/公司/产品名都没有，
    SmartScreen 与杀软的误报面更大，用户属性页也看不到版本。
    """
    version = APP_VERSION
    four = _version_tuple(version)
    content = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={four},
    prodvers={four},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', '\\u9047\\u7f18'),
        StringStruct('FileDescription', '{name}'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', '{name}'),
        StringStruct('OriginalFilename', '{pc.app_executable(name)}'),
        StringStruct('ProductName', '{name}'),
        StringStruct('ProductVersion', '{version}'),
        StringStruct('LegalCopyright', 'Copyright \\u00a9 2026 \\u9047\\u7f18 \\u00b7 GPLv3')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    path = ROOT / 'build' / f'{name}-version.txt'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


# ---------------------------------------------------------------- FFmpeg


def output_name(ui: str, variant: str) -> str:
    """产物（及主程序）名称：Full 版沿用原名，Slim 版加 ``-slim`` 后缀

    Args:
        ui: ``gui`` 或 ``tui``
        variant: ``slim`` 或 ``full``

    Returns:
        str: 产物目录名 / PyInstaller ``--name``
    """
    base = UI_NAME[ui]
    return f'{base}-slim' if variant == 'slim' else base


def _copy_local_ffmpeg(source_dir: Path, target_dir: Path) -> bool:
    """从本地目录复制 ffmpeg / ffprobe 及其依赖库到 ``ffmpeg/``

    Args:
        source_dir: 源目录（``FFMPEG_PATH`` 指向的目录）
        target_dir: 目标目录（项目的 ``ffmpeg/``）

    Returns:
        bool: 是否复制到了 ffmpeg 主程序
    """
    ffmpeg_name, ffprobe_name = ffmpeg_binary_names()
    copied: List[str] = []
    for name in (ffmpeg_name, ffprobe_name):
        src = source_dir / name
        if src.is_file():
            shutil.copy2(src, target_dir / name)
            copied.append(name)
            print(f"  [+] {name}")
    libs = dependency_files(source_dir)
    for lib in libs:
        shutil.copy2(lib, target_dir / lib.name)
    if libs:
        print(f"  [+] {len(libs)} 个依赖库")
    return ffmpeg_name in copied


def _sha256_file(path: Path) -> str:
    """文件 SHA256（小写 hex）"""
    import hashlib

    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def safe_extract_zip(zip_path: Path, extract_dir: Path) -> None:
    """把 zip 解压到 ``extract_dir``，逐成员校验路径必须落在目标目录内（防 zip-slip）。

    旧实现用 ``str(target).startswith(str(base))`` 做前缀判断：成员
    ``../temp-evil/x.exe`` 解析后是 ``<ffmpeg>/temp-evil/x.exe``，字符串前缀仍然
    以 ``<ffmpeg>/temp`` 开头 → 校验被绕过。这里改用 ``Path.resolve()`` +
    ``is_relative_to()``，并额外拒绝绝对路径、``..`` 段与空成员；校验全部成员后
    才调用 ``extractall``。

    Args:
        zip_path: zip 文件
        extract_dir: 解压目标目录（不需要预先存在）

    Raises:
        ValueError: 成员路径越界（绝对路径 / 含 ``..`` / 解析后不在目标目录内）
        zipfile.BadZipFile: 压缩包损坏
        OSError: 读写失败
    """
    extract_dir = Path(extract_dir)
    base = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, 'r') as archive:
        for member in archive.infolist():
            if not member.filename:
                continue
            # 先按 POSIX 语义检查 ``..`` / 绝对路径（Windows 的 zip 可能带反斜杠）
            posix_name = member.filename.replace('\\', '/')
            parts = PurePosixPath(posix_name).parts
            if posix_name.startswith('/') or '..' in parts:
                raise ValueError(f"非法压缩包路径: {member.filename}")
            target = (extract_dir / member.filename).resolve()
            if target == base or not target.is_relative_to(base):
                raise ValueError(f"非法压缩包路径: {member.filename}")
        archive.extractall(extract_dir)


def download_ffmpeg(target_dir: Path) -> bool:
    """下载并解压 FFmpeg 到 target_dir（仅 Windows）

    gyan.dev 只提供 Windows 构建；Linux / macOS 走系统包管理器或用户本地安装，
    构建脚本不做自动下载。

    Args:
        target_dir: 目标目录（ffmpeg/）

    Returns:
        bool: 是否成功
    """
    if not pc.is_windows():
        print("[!] 自动下载仅支持 Windows（gyan.dev 提供的是 Windows 构建）")
        return False
    if FFMPEG_REQUIRE_HASH and not FFMPEG_SHA256:
        print("[!] FFMPEG_REQUIRE_HASH=true 但未设置 FFMPEG_SHA256，拒绝打包")
        return False

    ffmpeg_name, ffprobe_name = ffmpeg_binary_names()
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
        if not FFMPEG_SHA256:
            print("[!] 警告：未设置 FFMPEG_SHA256，无法校验下载的 FFmpeg（建议 CI 固定）")
        else:
            actual = _sha256_file(zip_path)
            if actual != FFMPEG_SHA256:
                print(f"[!] FFmpeg 下载包 SHA256 不匹配：期望 {FFMPEG_SHA256}，实际 {actual}")
                return False
            print("[+] FFmpeg 下载包 SHA256 校验通过")

        extract_dir = target_dir / "temp"
        safe_extract_zip(zip_path, extract_dir)

        found = False
        for root, dirs, files in os.walk(extract_dir):
            if ffmpeg_name in files:
                src_dir = Path(root)
                for f in (ffmpeg_name, ffprobe_name):
                    src = src_dir / f
                    if src.exists():
                        shutil.copy2(src, target_dir / f)
                # 只复制白名单内的 FFmpeg 运行库；ffplay.exe / 任意 *.dll 不再全量打包
                for item in sorted(src_dir.iterdir()):
                    if not item.is_file():
                        continue
                    if item.name in (ffmpeg_name, ffprobe_name):
                        continue
                    if is_bundled_binary(item):
                        shutil.copy2(item, target_dir / item.name)
                    elif is_unlisted_binary(item):
                        print(f"[!] 未在打包白名单，已忽略: {item.name}")
                found = True
                break

        zip_path.unlink(missing_ok=True)
        shutil.rmtree(extract_dir, ignore_errors=True)

        if not found:
            print(f"[!] 错误：压缩包中未找到 {ffmpeg_name}")
            return False
        if not (target_dir / ffprobe_name).exists():
            print(f"[!] 警告：未找到 {ffprobe_name}，媒体信息探测将不可用")
        print("[+] FFmpeg 准备完成")
        return True
    except (OSError, urllib.error.URLError, zipfile.BadZipFile, ValueError, TimeoutError) as e:
        print(f"\n[!] 下载失败: {e}")
        zip_path.unlink(missing_ok=True)
        shutil.rmtree(target_dir / "temp", ignore_errors=True)
        return False


def prepare_ffmpeg() -> bool:
    """准备 ``ffmpeg/`` 目录（本地复制；Windows 可回退到自动下载）

    Returns:
        bool: 是否可用
    """
    ffmpeg_dir = ROOT / "ffmpeg"
    ffmpeg_dir.mkdir(exist_ok=True)
    ffmpeg_name, ffprobe_name = ffmpeg_binary_names()

    if (ffmpeg_dir / ffmpeg_name).exists() and (ffmpeg_dir / ffprobe_name).exists():
        print("[*] 使用现有的 ffmpeg 文件")
        return True

    if FFMPEG_SOURCE and os.path.exists(FFMPEG_SOURCE):
        print(f"[*] 从 {FFMPEG_SOURCE} 复制 ffmpeg...")
        if _copy_local_ffmpeg(Path(FFMPEG_SOURCE), ffmpeg_dir):
            if not (ffmpeg_dir / ffprobe_name).exists():
                print(f"[!] 警告：未找到 {ffprobe_name}，媒体信息探测将不可用")
            return True
        print(f"[!] 警告：未找到 {ffmpeg_name}，请检查 FFMPEG_PATH 环境变量")

    if not pc.is_windows():
        # POSIX：不自动下载，只接受本机已有二进制，缺了给明确提示并让调用方失败
        if AUTO_DOWNLOAD:
            print("[!] Linux / macOS 上不支持自动下载 FFmpeg（FFMPEG_AUTO_DOWNLOAD 仅 Windows 有效）")
        print(f"[!] 未找到 {ffmpeg_name} / {ffprobe_name}")
        print("    请用 FFMPEG_PATH 指向已安装的 FFmpeg 目录（如 /usr/bin），")
        print("    或把 ffmpeg 与 ffprobe 放进项目的 ffmpeg/ 目录；也可改用 --variant slim。")
        return False

    if AUTO_DOWNLOAD:
        print("[*] 本地未找到，尝试自动下载...")
        if download_ffmpeg(ffmpeg_dir):
            return True

    print("\n[!] 未找到 ffmpeg 源文件")
    print("[!] 请设置 FFMPEG_PATH 环境变量指向 ffmpeg/bin 目录，或开启 FFMPEG_AUTO_DOWNLOAD=true")
    return False


def collect_binaries(verbose: bool = True) -> List[Tuple[str, str]]:
    """收集 ``ffmpeg/`` 下要随包分发的二进制与依赖库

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
    for f in sorted(ffmpeg_dir.iterdir()):
        if not f.is_file():
            continue
        if is_bundled_binary(f):
            binaries.append((str(f), '.'))
            if verbose:
                size = f.stat().st_size / 1024 / 1024
                print(f"    {f.name:<20} {size:>6.1f} MB")
        elif verbose and is_unlisted_binary(f):
            print(f"    [!] 未在打包白名单，已忽略: {f.name}")
    if verbose:
        total = sum(Path(b[0]).stat().st_size for b in binaries) / 1024 / 1024
        print(f"    {'总计':<20} {total:>6.1f} MB")
    return binaries


# ---------------------------------------------------------------- libmpv（视频剪辑预览）


#: 可选预览运行库目录：放入 Windows 的 ``libmpv-2.dll``（或 POSIX 的
#: ``libmpv.so*`` / ``libmpv.dylib``、软件 OpenGL 的 ``opengl32sw.dll``）后，
#: **GUI 的 Slim / Full 都会**把它们内置到包根（python-mpv 会在 ``mpv.py``
#: 同目录查找）；TUI 没有预览，永远不内置。官方 Windows CI 由
#: ``scripts/fetch_libmpv.py`` 下载固定版本并校验 SHA256。
LIBMPV_DIR = ROOT / "libmpv"

#: libmpv 预览运行库显式白名单：Windows 只认这三个文件名（与
#: ``scripts/fetch_libmpv.py`` 的固定构建产物一致），不再接受任意 ``libmpv*``。
LIBMPV_WINDOWS_NAMES = frozenset({'libmpv-2.dll', 'libmpv.dll', 'opengl32sw.dll'})
#: POSIX 的 libmpv 动态库：``libmpv.so`` / ``libmpv.so.2`` / ``libmpv.dylib`` 等。
_LIBMPV_POSIX_RE = re.compile(r'^libmpv(?:\.so(?:\.[0-9]+)*|(?:\.\d+)*\.dylib)$')


def is_libmpv_binary(path: Path) -> bool:
    """判断文件是否是随包分发的 mpv 预览运行库（显式白名单）

    只接受 ``libmpv-2.dll`` / ``libmpv.dll`` / ``opengl32sw.dll``（Windows）与
    ``libmpv.so*`` / ``libmpv.dylib``（POSIX）。本机 ``libmpv/`` 里混入的
    ``libmpvX.dll``、``foo.dll`` 等不会被打进发布包。

    Args:
        path: 候选文件

    Returns:
        bool: 命中白名单时为 True
    """
    if not path.is_file():
        return False
    name = path.name.lower()
    if name in LIBMPV_WINDOWS_NAMES:
        return True
    return bool(_LIBMPV_POSIX_RE.match(name))


def _looks_like_libmpv_runtime(name: str) -> bool:
    """文件名是否像运行库（用于对白名单外的文件告警，许可证 / 文档不告警）。"""
    lower = name.lower()
    return (lower.startswith('libmpv') or lower == 'opengl32sw.dll'
            or lower.endswith(('.dll', '.dylib', '.so')) or '.so.' in lower)


def collect_libmpv_binaries(verbose: bool = True) -> List[Tuple[str, str]]:
    """收集 ``libmpv/`` 下的预览运行库

    目录不存在 / 为空时返回空列表：**不阻断打包**，运行时剪辑页自动降级为
    「无预览但可编辑/导出」。**GUI 的 Slim / Full 都会内置**（Slim 只是不内置
    FFmpeg）；TUI 由调用方排除（没有预览）。

    Args:
        verbose: 是否对白名单外、看起来像运行库的文件打印告警

    Returns:
        List[Tuple[str, str]]: (源文件绝对路径, 包内目标目录)；目标固定为
            ``.``（包根），因为 python-mpv 在 ``mpv.py`` 同目录找 DLL。
    """
    if not LIBMPV_DIR.is_dir():
        return []
    result: List[Tuple[str, str]] = []
    for path in sorted(LIBMPV_DIR.iterdir()):
        if is_libmpv_binary(path):
            result.append((str(path), '.'))
        elif verbose and path.is_file() and _looks_like_libmpv_runtime(path.name):
            print(f"[!] libmpv/ 中未在白名单的运行库，已忽略: {path.name}")
    return result


def collect_libmpv_licenses() -> List[Path]:
    """收集 ``libmpv/`` 下需要随 GUI 包分发的许可证文件

    ``scripts/fetch_libmpv.py`` 会把 mpv 的 ``LICENSE.GPL``（GPLv2 全文）与
    ``Copyright`` 放进 ``libmpv/``；GUI 发布包随附它们（TUI 不内置 libmpv，
    不需要）。项目自身的 GPLv3 ``LICENSE`` 仍由 :func:`_copy_dist` 单独复制。

    Returns:
        List[Path]: ``LICENSE*`` / ``Copyright`` 文件（不存在时为空）
    """
    if not LIBMPV_DIR.is_dir():
        return []
    result: List[Path] = []
    for path in sorted(LIBMPV_DIR.iterdir()):
        if not path.is_file():
            continue
        name = path.name.lower()
        if name.startswith('license') or name == 'copyright':
            result.append(path)
    return result


# ---------------------------------------------------------------- PyInstaller


def pyinstaller_args(
    ui: str,
    variant: str = 'full',
    binaries: Optional[Sequence[Tuple[str, str]]] = None,
) -> List[str]:
    """生成指定 UI × 变体的 PyInstaller 参数

    两种变体的差异只在 FFmpeg：

    - ``slim``：**不**追加 FFmpeg 的 ``--add-binary``，运行时由
      ``core/ffmpeg_setup`` 检测本机 FFmpeg（没有则引导安装）；
    - ``full``：把 ``ffmpeg/`` 中的二进制与依赖库内置，离线可用。

    预览运行库与变体无关：``ui == 'gui'`` 且 ``libmpv/`` 有运行库时，GUI 的
    ``slim`` / ``full`` 都会内置（TUI 没有预览，永远不加）。

    平台差异见模块文档（分隔符 / 图标 / 可执行名）。

    Args:
        ui: ``gui`` 或 ``tui``
        variant: ``slim`` 或 ``full``
        binaries: 要内置的 FFmpeg 二进制（仅 full 使用；None 时自动收集 ffmpeg/）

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

    args.extend(icon_args())
    if pc.is_windows():
        # 主程序版本资源（属性页 / SmartScreen / 杀软识别）
        args.extend(['--version-file', str(windows_version_file(name))])

    if ui == 'gui':
        # GUI 是窗口程序：Windows/Linux 不弹控制台，macOS 需要 --windowed 才产出 .app
        args.extend([
            '--windowed',
            pair_arg('--add-data', 'ico', 'ico'),
            pair_arg('--add-data', 'gui/styles', 'gui/styles'),
        ])
    else:
        # TUI 必须是控制台程序（不传 --windowed）；Textual 的 CSS/数据文件不在 .py 里
        args.extend([
            '--collect-all=textual',
            '--collect-all=rich',
        ])

    if variant == 'full':
        bundled = list(binaries) if binaries is not None else collect_binaries(verbose=False)
        for src, dst in bundled:
            args.append(pair_arg('--add-binary', src, dst))

    if ui == 'gui':
        # 视频剪辑预览运行库：只要 libmpv/ 有运行库就内置，**不区分 slim / full**
        # （普通用户不像 FFmpeg 那样容易自行下载 libmpv；见 scripts/fetch_libmpv.py）。
        # TUI 没有预览，不内置。
        for src, dst in collect_libmpv_binaries(verbose=False):
            args.append(pair_arg('--add-binary', src, dst))

    return args


def dist_directory(name: str) -> Path:
    """PyInstaller 产物目录（macOS GUI 的 ``--windowed`` 会额外产出 ``.app``）

    Args:
        name: 产物名（``--name`` 同值）

    Returns:
        Path: 优先返回 ``dist/<name>.app``（macOS 且存在），否则 ``dist/<name>``
    """
    base = ROOT / "dist"
    if pc.is_macos():
        bundle = base / f"{name}.app"
        if bundle.is_dir():
            return bundle
    return base / name


def find_product_executable(product_dir: Path, name: str) -> Optional[Path]:
    """在产物目录中定位主程序（兼容 macOS ``.app`` 的 Contents/MacOS 布局）

    Args:
        product_dir: 产物目录
        name: 不带后缀的产物名

    Returns:
        Optional[Path]: 主程序路径；找不到返回 None
    """
    exe_name = executable_name(name)
    candidates = [
        product_dir / exe_name,
        product_dir / 'Contents' / 'MacOS' / name,          # .app 包（POSIX 无后缀）
        product_dir / 'Contents' / 'MacOS' / exe_name,      # .app 包（防御性）
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _stamp_macos_bundle_version(app_dir: Path) -> bool:
    """把 macOS ``.app`` 的 Info.plist 版本号写成 ``APP_VERSION``

    PyInstaller 生成的 ``Info.plist`` 里 ``CFBundleShortVersionString`` /
    ``CFBundleVersion`` 默认是 ``0.0.0``：不修正的话「关于本机」显示 0.0.0，
    dmg 包名（``make_dmg.sh`` 读 Info.plist）也会变成 ``*-v0.0.0-*.dmg``。

    Args:
        app_dir: ``*.app`` 目录

    Returns:
        bool: 是否写入成功（非 .app 布局返回 False）
    """
    plist_path = Path(app_dir) / 'Contents' / 'Info.plist'
    if not plist_path.is_file():
        return False
    try:
        with open(plist_path, 'rb') as handle:
            data = plistlib.load(handle)
        data['CFBundleShortVersionString'] = APP_VERSION
        data['CFBundleVersion'] = APP_VERSION
        with open(plist_path, 'wb') as handle:
            plistlib.dump(data, handle)
        return True
    except (OSError, ValueError) as exc:
        print(f"[!] 写入 .app 版本号失败: {exc}")
        return False


def _copy_dist(name: str, ui: Optional[str] = None) -> bool:
    """把 ``dist/<名称>``（或 ``.app``）复制到项目根下的同名目录

    Args:
        name: 产物名（``--name`` 同值）
        ui: ``gui`` / ``tui``；为 ``gui`` 时额外随包附带 ``libmpv/`` 的许可证
            （TUI 不内置 libmpv，不需要）

    Returns:
        bool: 是否成功
    """
    product_dir = dist_directory(name)
    exe_path = find_product_executable(product_dir, name)
    if exe_path is None:
        print(f"\n[!] 打包失败（未生成 {executable_name(name)}），请检查错误信息")
        return False

    final_dir = ROOT / product_dir.name
    # 安全护栏：只允许操作项目内的构建输出目录
    if final_dir.resolve() == ROOT.resolve() or ROOT.resolve() not in final_dir.resolve().parents:
        print("[!] 拒绝操作非构建输出目录，已跳过复制")
        return False
    if final_dir.exists():
        shutil.rmtree(final_dir)
    # symlinks=True：macOS .app 内的 Frameworks 软链必须原样保留
    shutil.copytree(product_dir, final_dir, symlinks=True)

    # 便携包附带 GPLv3 许可（与安装包安装目录保持一致）
    license_file = ROOT / "LICENSE"
    if license_file.exists():
        if final_dir.suffix == '.app':
            resources = final_dir / 'Contents' / 'Resources'
            resources.mkdir(parents=True, exist_ok=True)
            shutil.copy2(license_file, resources / "LICENSE")
        else:
            shutil.copy2(license_file, final_dir / "LICENSE")

    # GUI 包随附 libmpv 的 GPLv2 许可证（scripts/fetch_libmpv.py 校验后写入 libmpv/）
    if ui == 'gui':
        preview_licenses = collect_libmpv_licenses()
        if preview_licenses:
            if final_dir.suffix == '.app':
                preview_license_dir = final_dir / 'Contents' / 'Resources'
            else:
                preview_license_dir = final_dir
            preview_license_dir.mkdir(parents=True, exist_ok=True)
            for preview_license in preview_licenses:
                shutil.copy2(preview_license, preview_license_dir / preview_license.name)
            print("[+] 已附带 libmpv 许可证: "
                  + ', '.join(path.name for path in preview_licenses))

    # macOS：把 PyInstaller 默认的 0.0.0 换成真实版本（dmg 包名也读这里）
    if final_dir.suffix == '.app' and _stamp_macos_bundle_version(final_dir):
        print(f"[+] 已写入 .app 版本号: {APP_VERSION}")

    dir_size = sum(f.stat().st_size for f in final_dir.rglob('*') if f.is_file()) / 1024 / 1024
    exe_rel = exe_path.relative_to(product_dir).as_posix()
    print("\n" + "=" * 60)
    print(f"[+] {name} 打包成功!")
    print(f"[+] 输出目录: {final_dir.absolute()}")
    print(f"[+] 总大小: {dir_size:.1f} MB")
    print(f"[+] 运行方式: {final_dir.name}/{exe_rel}")
    if pc.is_macos() and final_dir.suffix == '.app':
        print(f"[+] 生成 dmg: bash packaging/macos/make_dmg.sh \"{final_dir}\" dist-release")
    elif pc.is_linux():
        print(f"[+] 生成 AppImage: bash packaging/linux/build_appimage.sh \"{final_dir}\" dist-release")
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

    return _copy_dist(name, ui=ui)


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
        default=os.environ.get('MC_UI') or 'gui',
        help='界面版本：gui（默认）/ tui / both',
    )
    parser.add_argument(
        '--variant',
        choices=VARIANT_CHOICES,
        default=os.environ.get('MC_VARIANT') or default_variant(),
        help='打包变体：full（内置 FFmpeg）/ slim（不内置）；'
             '缺省 Windows 为 full，Linux / macOS 为 slim',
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
    print(f"  MediaConverter v{APP_VERSION} 打包脚本（{pc.current_platform()}）")
    for ui in targets:
        for variant in variants:
            print(f"    - {UI_DESCRIPTION[ui]} / {VARIANT_DESCRIPTION[variant]}")
    print("=" * 60)
    if 'gui' in targets:
        preview_libs = collect_libmpv_binaries()
        if preview_libs:
            print("[*] 将内置 libmpv 预览运行库（GUI 的 Slim / Full 都会内置）: "
                  + ', '.join(Path(src).name for src, _dst in preview_libs))
        else:
            print("[*] 未找到 libmpv/ 运行库：视频剪辑页预览将自动降级"
                  "（选区/参数/导出不受影响）")

    if args.dry_run:
        for ui in targets:
            for variant in variants:
                print(f"\n[*] {UI_DESCRIPTION[ui]} / {variant} 参数:")
                # verbose=True：dry-run 也把白名单外的文件告警打印出来（便于提前发现
                # ffmpeg/ 里混入的未知二进制），但不执行 PyInstaller / 下载。
                dry_binaries = collect_binaries(verbose=True) if variant == 'full' else []
                if variant == 'full' and not dry_binaries and not pc.is_windows():
                    print(f"    [!] 未找到本地 {ffmpeg_binary_names()[0]}："
                          f"Linux / macOS 的 Full 版不会自动下载（--dry-run 仅打印参数）")
                for arg in pyinstaller_args(ui, variant, dry_binaries):
                    print(f"    {arg}")
        return 0

    binaries: List[Tuple[str, str]] = []
    if 'full' in variants:
        if not prepare_ffmpeg():
            if not pc.is_windows():
                # POSIX：Full 只接受本地已有二进制，缺失直接失败（不交互询问、不下载）
                print("\n[!] Full 版需要本机已有的 ffmpeg / ffprobe。")
                print("[!] 想让程序运行时自动检测本机 FFmpeg，请改用 --variant slim。")
                return 1
            if SKIP_CONFIRM:
                print("[*] FFMPEG_SKIP_CONFIRM=true，继续打包（Full 版可能没有 ffmpeg 功能）")
            else:
                try:
                    cont = input(
                        "\n是否继续打包? (Full 版可能没有 ffmpeg 功能) [Y/N]: ").strip().upper()
                except EOFError:
                    # 无 tty（CI / 容器 / stdin 被重定向）时按「不继续」处理，
                    # 避免以裸 traceback 退出
                    print("[!] 未检测到交互输入（EOF），按 N 处理")
                    cont = 'N'
                if cont != 'Y':
                    print("[*] 已取消")
                    return 1
        binaries = collect_binaries()
        if not binaries:
            print(f"\n[!] Full 版需要 ffmpeg 二进制（ffmpeg/ 目录或 FFMPEG_PATH）。")
            if pc.is_windows():
                print("[!] 可设置 FFMPEG_AUTO_DOWNLOAD=true 自动下载，或改用 --variant slim。")
            else:
                print("[!] Linux / macOS 不支持自动下载：请把 ffmpeg / ffprobe 放进 ffmpeg/ 目录，")
                print("[!] 或用 FFMPEG_PATH 指向已安装目录（如 /usr/bin），也可改用 --variant slim。")
            return 1
    else:
        if pc.is_windows():
            print("\n[*] Slim 版：不内置 FFmpeg（运行时本机检测 / winget 自动安装）")
        else:
            print("\n[*] Slim 版：不内置 FFmpeg（运行时检测本机 FFmpeg / 包管理器安装）")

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
