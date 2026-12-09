#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨平台应用图标生成：``ico/Miku.ico`` → 256x256 PNG（+ macOS ``.icns``）

打包链路需要的图标资源与平台相关：

- **Windows**：直接使用 ``ico/Miku.ico``（``build.py`` 的 ``--icon``）；
- **Linux**：AppImage / ``.desktop`` 需要 256x256 PNG（本脚本的
  ``build/icons/MediaConverter-256.png``）；
- **macOS**：PyInstaller 的 ``--icon`` 需要 ``.icns``（本脚本把同一张 256x256
  PNG 封装进 ``icns`` 的 ``ic08`` 块，无需 ``iconutil`` / Pillow 等额外依赖）。

只依赖已在 ``requirements.txt`` 里的 PyQt6；在无显示环境（CI / 无头服务器）
也能跑：脚本会在创建 ``QGuiApplication`` 之前设置 ``QT_QPA_PLATFORM=offscreen``
（已显式设置时尊重原值）。

用法::

    python packaging/gen_icon.py                       # 生成 PNG + icns
    python packaging/gen_icon.py --no-icns             # 只生成 PNG
    python packaging/gen_icon.py --out build/icons/MediaConverter-256.png
"""

import argparse
import os
import struct
import sys
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_SRC = ROOT / 'ico' / 'Miku.ico'
DEFAULT_ICON_DIR = ROOT / 'build' / 'icons'
DEFAULT_PNG = DEFAULT_ICON_DIR / 'MediaConverter-256.png'
DEFAULT_ICNS = DEFAULT_ICON_DIR / 'MediaConverter.icns'

#: 生成的图标边长（AppImage hicolor/256x256 + icns ic08 都要求 256x256）
ICON_SIZE = 256

#: icns 中 256x256 PNG 的块类型（Apple Icon Image Format：ic08 = 256x256）
_ICNS_TYPE_256 = b'ic08'


def prepare_qt_platform() -> None:
    """无显示环境下切换到 Qt 的 offscreen 平台插件

    必须在创建 ``QGuiApplication`` 之前调用；用户已显式设置
    ``QT_QPA_PLATFORM`` 时不做覆盖（例如 macOS 上想用 cocoa 插件）。
    """
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def _ensure_app():
    """确保存在一个 QGuiApplication（QImage 读写图片格式依赖插件加载）

    Returns:
        QGuiApplication: 进程内唯一的应用实例
    """
    prepare_qt_platform()
    from PyQt6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        app = QGuiApplication([sys.argv[0]])
    return app


def load_source_image(src: Path):
    """读取源图标（``.ico`` 可能含多尺寸，Qt 会选取合适的最大图）

    Args:
        src: 源图标路径

    Returns:
        QImage: 已读取的图片（调用方需保证非空）

    Raises:
        FileNotFoundError: 源文件不存在
        ValueError: 源文件不是 Qt 能识别的图片
    """
    from PyQt6.QtGui import QImage

    if not src.is_file():
        raise FileNotFoundError(f'找不到源图标: {src}')
    image = QImage(str(src))
    if image.isNull():
        raise ValueError(f'无法读取源图标（不是有效图片）: {src}')
    return image


def render_square(image, size: int = ICON_SIZE):
    """把任意尺寸图片缩放并居中到 ``size × size`` 的透明画布

    Args:
        image: 源 QImage
        size: 目标边长

    Returns:
        QImage: ``size × size`` 的 ARGB32 图片
    """
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QImage, QPainter

    canvas = QImage(size, size, QImage.Format.Format_ARGB32)
    canvas.fill(Qt.GlobalColor.transparent)
    scaled = image.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    painter = QPainter(canvas)
    try:
        painter.drawImage((size - scaled.width()) // 2, (size - scaled.height()) // 2, scaled)
    finally:
        painter.end()
    return canvas


def image_to_png_bytes(image) -> bytes:
    """把 QImage 编码成 PNG 字节串

    Args:
        image: QImage

    Returns:
        bytes: PNG 数据

    Raises:
        RuntimeError: Qt 编码失败
    """
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        if not image.save(buffer, 'PNG'):
            raise RuntimeError('Qt 无法把图片编码为 PNG')
        return bytes(buffer.data())
    finally:
        buffer.close()


def build_icns(png_bytes: bytes, icns_type: bytes = _ICNS_TYPE_256) -> bytes:
    """把 PNG 封装成 Apple Icon Image（icns）字节串

    icns 结构：``'icns'`` + 文件总长度（大端 32 位）+ 若干「块」；
    每个块 = 4 字节类型 + 块长度（含 8 字节头）+ 数据。``ic07``~``ic14`` 与
    ``icp4``/``icp5`` 块的数据可以直接是 PNG，因此无需 ``iconutil``。

    Args:
        png_bytes: PNG 数据
        icns_type: icns 块类型（默认 ``ic08`` = 256x256）

    Returns:
        bytes: icns 文件内容

    Raises:
        ValueError: 块类型长度不是 4 字节
    """
    if len(icns_type) != 4:
        raise ValueError('icns 块类型必须是 4 字节')
    chunk = icns_type + struct.pack('>I', 8 + len(png_bytes)) + png_bytes
    return b'icns' + struct.pack('>I', 8 + len(chunk)) + chunk


def write_png(src: Path, dst: Path, size: int = ICON_SIZE) -> Path:
    """读取源图标并写出指定边长的 PNG

    Args:
        src: 源图标
        dst: 输出 PNG 路径（父目录自动创建）
        size: 输出边长

    Returns:
        Path: 输出路径
    """
    image = render_square(load_source_image(src), size)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(dst), 'PNG'):
        raise RuntimeError(f'写出 PNG 失败: {dst}')
    return dst


def write_icns(png_path: Path, icns_path: Path) -> Path:
    """基于已生成的 256x256 PNG 写出 macOS ``.icns``

    Args:
        png_path: 源 PNG（须为 256x256）
        icns_path: 输出 icns 路径（父目录自动创建）

    Returns:
        Path: 输出路径
    """
    icns_path.parent.mkdir(parents=True, exist_ok=True)
    icns_path.write_bytes(build_icns(png_path.read_bytes()))
    return icns_path


def generate(
    src: Optional[Path] = None,
    out_png: Optional[Path] = None,
    out_icns: Optional[Path] = None,
    size: int = ICON_SIZE,
) -> tuple:
    """生成打包用图标资源（PNG + 可选 icns）

    Args:
        src: 源图标（默认 ``ico/Miku.ico``）
        out_png: 输出 PNG（默认 ``build/icons/MediaConverter-256.png``）
        out_icns: 输出 icns（默认 ``build/icons/MediaConverter.icns``；None 表示不生成）
        size: 输出边长

    Returns:
        tuple: ``(png 路径, icns 路径或 None)``
    """
    _ensure_app()
    src = src or DEFAULT_SRC
    out_png = out_png or DEFAULT_PNG
    png_path = write_png(src, out_png, size)
    icns_path = None
    if out_icns:
        icns_path = write_icns(png_path, out_icns)
    return png_path, icns_path


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """解析命令行参数

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        argparse.Namespace: 含 src / out / icns / size
    """
    parser = argparse.ArgumentParser(
        prog='gen_icon.py',
        description='把 ico/Miku.ico 转成打包用的 256x256 PNG（并可选生成 macOS .icns）',
    )
    parser.add_argument('--src', default=str(DEFAULT_SRC), help='源图标（默认 ico/Miku.ico）')
    parser.add_argument('--out', default=str(DEFAULT_PNG),
                        help='输出 PNG（默认 build/icons/MediaConverter-256.png）')
    parser.add_argument('--icns', default=str(DEFAULT_ICNS),
                        help='输出 icns（默认 build/icons/MediaConverter.icns）')
    parser.add_argument('--size', type=int, default=ICON_SIZE, help='输出边长（默认 256）')
    parser.add_argument('--no-icns', action='store_true', help='只生成 PNG，不生成 icns')
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """脚本入口

    Args:
        argv: 参数列表（None 时取 sys.argv[1:]）

    Returns:
        int: 进程退出码（0 成功）
    """
    args = parse_args(argv)
    try:
        png_path, icns_path = generate(
            Path(args.src),
            Path(args.out),
            None if args.no_icns else Path(args.icns),
            args.size,
        )
    except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
        print(f'[!] 生成图标失败: {exc}')
        return 1

    print(f'[+] PNG : {png_path}  ({png_path.stat().st_size} 字节)')
    if icns_path is not None:
        print(f'[+] ICNS: {icns_path}  ({icns_path.stat().st_size} 字节)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
