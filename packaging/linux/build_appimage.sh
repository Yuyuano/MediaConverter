#!/usr/bin/env bash
# 把 build.py 的 Linux onedir 产物打包成 AppImage。
#
# 用法:
#   bash packaging/linux/build_appimage.sh <PyInstaller 产物目录> <输出目录>
#   bash packaging/linux/build_appimage.sh MediaConverter-slim dist-release
#
# 示例（完整链路）:
#   python build.py --ui both --variant slim
#   bash packaging/linux/build_appimage.sh MediaConverter dist-release
#
# 需要 appimagetool（AppImage 官方工具）：
#   - 用环境变量 APPIMAGETOOL=/path/to/appimagetool 指定；或
#   - 放在 PATH 里；或
#   - 什么也没有时脚本会打印下载地址并以非 0 退出（不静默跳过）。
# 若 appimagetool 是 AppImage 本体而系统没有 FUSE（常见于容器 / CI），
# 设置 APPIMAGETOOL_EXTRACT=1 让脚本加 --appimage-extract-and-run 运行。
set -euo pipefail

usage() {
    cat <<'EOF'
用法: build_appimage.sh <PyInstaller 产物目录> <输出目录>

  <PyInstaller 产物目录>  build.py 生成的 onedir 目录（如 MediaConverter/）
  <输出目录>              AppImage 输出目录（如 dist-release/）

环境变量:
  APPIMAGETOOL          appimagetool 可执行文件路径（默认在 PATH 中查找）
  APPIMAGETOOL_EXTRACT  设为 1 时给 appimagetool 加 --appimage-extract-and-run
  APPIMAGETOOL_RUNTIME  固定版本的 type2-runtime 文件路径；传入后 appimagetool
                        使用 --runtime-file 内嵌指定 runtime，不再联网下载 latest
  ARCH                  目标架构（默认 uname -m，如 x86_64 / aarch64）

版本号唯一来源是 core/constants.py，不支持环境变量覆盖
（避免产出与 tag 不一致的资产名）。
EOF
}

if [ "$#" -ne 2 ]; then
    usage >&2
    exit 2
fi

APP_DIR=$1
OUT_DIR=$2

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/../.." && pwd)

if [ ! -d "$APP_DIR" ]; then
    echo "[!] 产物目录不存在: $APP_DIR" >&2
    echo "[!] 请先运行: python build.py --ui both --variant slim" >&2
    exit 1
fi
mkdir -p "$OUT_DIR"
OUT_DIR=$(cd -- "$OUT_DIR" && pwd)

PRODUCT=$(basename -- "$APP_DIR")

# 主程序名 = 产物目录名（PyInstaller --name 与目录同名）；再兜底常见命名
APP_EXEC_NAME=""
for candidate in "$PRODUCT" "MediaConverter" "MediaConverter-slim" "MediaConverterTUI" "MediaConverterTUI-slim"; do
    if [ -f "$APP_DIR/$candidate" ]; then
        APP_EXEC_NAME=$candidate
        break
    fi
done
if [ -z "$APP_EXEC_NAME" ]; then
    echo "[!] 在 $APP_DIR 中找不到主程序（期望 ${PRODUCT}）" >&2
    exit 1
fi
chmod +x "$APP_DIR/$APP_EXEC_NAME"

# 版本号唯一来源：core/constants.py（不允许环境变量覆盖，避免产出与 tag 不一致的资产名）
VERSION=""
if command -v python3 >/dev/null 2>&1; then
    VERSION=$(cd -- "$REPO_ROOT" && python3 -c 'from core.constants import APP_VERSION; print(APP_VERSION)' 2>/dev/null || true)
fi
if [ -z "$VERSION" ]; then
    echo "[!] 无法从 core/constants.py 读取 APP_VERSION" >&2
    exit 1
fi

ARCH=${ARCH:-$(uname -m)}

# 256x256 图标：由 packaging/gen_icon.py 生成（需要 PyQt6，已在 requirements.txt）
ICON_PNG="$REPO_ROOT/build/icons/MediaConverter-256.png"
if [ ! -f "$ICON_PNG" ]; then
    if command -v python3 >/dev/null 2>&1; then
        echo "[*] 未找到图标，尝试生成: build/icons/MediaConverter-256.png"
        (cd -- "$REPO_ROOT" && python3 packaging/gen_icon.py --no-icns) || true
    fi
fi
if [ ! -f "$ICON_PNG" ]; then
    echo "[!] 缺少 256x256 图标: $ICON_PNG" >&2
    echo "[!] 请先运行: python packaging/gen_icon.py" >&2
    exit 1
fi

# appimagetool 定位
APPIMAGETOOL=${APPIMAGETOOL:-}
if [ -z "$APPIMAGETOOL" ]; then
    APPIMAGETOOL=$(command -v appimagetool || true)
fi
if [ -z "$APPIMAGETOOL" ] || [ ! -x "$APPIMAGETOOL" ]; then
    echo "[!] 未找到 appimagetool" >&2
    echo "    下载地址: https://github.com/AppImage/appimagetool/releases" >&2
    echo "    下载后 chmod +x，并用 APPIMAGETOOL=/path/to/appimagetool 重新运行。" >&2
    exit 1
fi

WORK_DIR=$(mktemp -d "$OUT_DIR/.appimage-build.XXXXXX")
cleanup() {
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

APPDIR="$WORK_DIR/AppDir"
mkdir -p "$APPDIR/usr/bin" \
         "$APPDIR/usr/share/icons/hicolor/256x256/apps" \
         "$APPDIR/usr/share/applications"

echo "[*] 构造 AppDir: $APPDIR"
# onedir 的全部内容平铺进 usr/bin（_internal/ 等按原结构保留）
cp -a "$APP_DIR/." "$APPDIR/usr/bin/"

# .desktop：以仓库模板为基准，把 Exec 换成真实可执行名（保留 %F 以便文件管理器传参）
DESKTOP_SRC="$SCRIPT_DIR/mediaconverter.desktop"
DESKTOP_DST="$APPDIR/usr/share/applications/mediaconverter.desktop"
sed -e "s|^Exec=.*|Exec=$APP_EXEC_NAME %F|" "$DESKTOP_SRC" > "$DESKTOP_DST"
# TUI 版本需要终端才能显示界面
case "$PRODUCT" in
    *TUI*) sed -i 's|^Terminal=false|Terminal=true|' "$DESKTOP_DST" ;;
esac
cp -f "$ICON_PNG" "$APPDIR/usr/share/icons/hicolor/256x256/apps/mediaconverter.png"
cp -f "$ICON_PNG" "$APPDIR/mediaconverter.png"
# AppDir 根目录也放一份 .desktop，供 appimagetool 做桌面集成
cp -f "$DESKTOP_DST" "$APPDIR/mediaconverter.desktop"

# AppRun 用显式脚本而不是软链：软链依赖源文件的可执行位，产物从 Windows 拷贝
# 回来或权限位丢失时会直接 "Permission denied"；脚本自己 chmod 后 exec。
cat > "$APPDIR/AppRun" <<APPRUN_EOF
#!/bin/sh
exec "\${APPDIR}/usr/bin/$APP_EXEC_NAME" "\$@"
APPRUN_EOF
chmod 755 "$APPDIR/AppRun"

OUT_NAME="${PRODUCT}-v${VERSION}-${ARCH}.AppImage"
OUT_PATH="$OUT_DIR/$OUT_NAME"

echo "[*] 运行 appimagetool（ARCH=${ARCH}）"
# appimagetool 1.9.x 默认会在构建时从 type2-runtime 的 latest release 下载 runtime
# （与工具本体一样属于可变上游）。CI 通过 APPIMAGETOOL_RUNTIME 传入已校验 SHA256
# 的固定 runtime，并用 --runtime-file 内嵌，避免构建期再拉取未校验的 latest。
APPIMAGETOOL_ARGS=()
if [ -n "${APPIMAGETOOL_EXTRACT:-}" ]; then
    APPIMAGETOOL_ARGS+=(--appimage-extract-and-run)
fi
if [ -n "${APPIMAGETOOL_RUNTIME:-}" ]; then
    if [ ! -f "$APPIMAGETOOL_RUNTIME" ]; then
        echo "[!] APPIMAGETOOL_RUNTIME 指向的文件不存在: $APPIMAGETOOL_RUNTIME" >&2
        exit 1
    fi
    APPIMAGETOOL_ARGS+=(--runtime-file "$APPIMAGETOOL_RUNTIME")
fi
ARCH="$ARCH" "$APPIMAGETOOL" "${APPIMAGETOOL_ARGS[@]}" "$APPDIR" "$OUT_PATH"

if [ ! -f "$OUT_PATH" ]; then
    echo "[!] appimagetool 未生成 $OUT_PATH" >&2
    exit 1
fi

chmod +x "$OUT_PATH"
echo "[+] 已生成: $OUT_PATH"
