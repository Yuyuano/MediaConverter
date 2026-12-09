#!/usr/bin/env bash
# 把 build.py 的 macOS .app 产物打包成 dmg 磁盘映像。
#
# 用法:
#   bash packaging/macos/make_dmg.sh <MediaConverter.app 路径> <输出目录>
#   bash packaging/macos/make_dmg.sh MediaConverter.app dist-release
#
# 示例（完整链路）:
#   python build.py --ui gui --variant slim     # macOS 上 GUI 会产出 .app
#   bash packaging/macos/make_dmg.sh MediaConverter-slim.app dist-release
#
# 仅支持 macOS：hdiutil 是 macOS 系统命令。其它平台会打印提示并以非 0 退出。
set -euo pipefail

usage() {
    cat <<'EOF'
用法: make_dmg.sh <MediaConverter.app 路径> <输出目录>

  <MediaConverter.app 路径>  build.py 生成的 .app 包
  <输出目录>                 dmg 输出目录（如 dist-release/）

环境变量:
  APP_VERSION  包名里的版本号（默认从 core/constants.py 读取，读不到再退回
               .app/Contents/Info.plist，最后 unknown）
  VOL_NAME     挂载卷名（默认取 .app 去掉 .app 后缀的名字）
EOF
}

if [ "$(uname -s)" != "Darwin" ]; then
    echo "[!] make_dmg.sh 仅支持 macOS（hdiutil 是系统命令），当前系统: $(uname -s)" >&2
    echo "[!] Windows 请用 python pack_release.py / python build_installer.py；Linux 请用 packaging/linux/build_appimage.sh" >&2
    exit 1
fi

if [ "$#" -ne 2 ]; then
    usage >&2
    exit 2
fi

APP_PATH=$1
OUT_DIR=$2

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/../.." && pwd)

if [ ! -d "$APP_PATH" ]; then
    echo "[!] .app 包不存在: $APP_PATH" >&2
    echo "[!] 请先运行: python build.py --ui gui --variant slim" >&2
    exit 1
fi
if ! command -v hdiutil >/dev/null 2>&1; then
    echo "[!] 未找到 hdiutil（应在 macOS 系统自带）" >&2
    exit 1
fi

mkdir -p "$OUT_DIR"
OUT_DIR=$(cd -- "$OUT_DIR" && pwd)

APP_NAME=$(basename -- "$APP_PATH")
PRODUCT=${APP_NAME%.app}
VOL_NAME=${VOL_NAME:-$PRODUCT}

VERSION=""
if command -v python3 >/dev/null 2>&1; then
    VERSION=$(cd -- "$REPO_ROOT" && python3 -c 'from core.constants import APP_VERSION; print(APP_VERSION)' 2>/dev/null || true)
fi
if [ -z "$VERSION" ] && [ -f "$APP_PATH/Contents/Info.plist" ] \
        && command -v /usr/libexec/PlistBuddy >/dev/null 2>&1; then
    VERSION=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' \
        "$APP_PATH/Contents/Info.plist" 2>/dev/null || true)
fi
if [ -z "$VERSION" ]; then
    echo "[!] 无法确定版本号（core/constants.py 与 Info.plist 都读不到）" >&2
    exit 1
fi

ARCH=$(uname -m)
OUT_NAME="${PRODUCT}-v${VERSION}-${ARCH}.dmg"
OUT_PATH="$OUT_DIR/$OUT_NAME"

echo "[*] 生成 dmg: ${OUT_NAME}（卷名 ${VOL_NAME}）"
# 没有开发者证书时做 ad-hoc 签名：至少能避免 Gatekeeper 直接报「已损坏」，
# 用户仍可在「系统设置 → 隐私与安全性」里放行。正式发布建议配置证书 + notarytool。
if command -v codesign >/dev/null 2>&1; then
    codesign --force --deep --sign - "$APP_PATH" \
        || echo "[!] ad-hoc 签名失败（不影响 dmg 生成）" >&2
fi
# 暂存目录里加 /Applications 软链，用户打开 dmg 后可以直接拖入「应用程序」。
STAGE_DIR=$(mktemp -d "${TMPDIR:-/tmp}/mediaconverter-dmg.XXXXXX")
cleanup_stage() {
    rm -rf "$STAGE_DIR"
}
trap cleanup_stage EXIT
cp -a "$APP_PATH" "$STAGE_DIR/"
ln -s /Applications "$STAGE_DIR/Applications"

# -ov 覆盖同名输出；UDZO = zlib 压缩的只读 dmg（发布常用格式）
hdiutil create \
    -volname "$VOL_NAME" \
    -srcfolder "$STAGE_DIR" \
    -ov \
    -format UDZO \
    "$OUT_PATH"

if [ ! -f "$OUT_PATH" ]; then
    echo "[!] hdiutil 未生成 $OUT_PATH" >&2
    exit 1
fi

echo "[+] 已生成: $OUT_PATH"
