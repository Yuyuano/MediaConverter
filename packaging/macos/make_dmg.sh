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
  VOL_NAME                     挂载卷名（默认取 .app 去掉 .app 后缀的名字）
  MACOS_SIGN_IDENTITY          Developer ID Application 证书名；不设置时使用 ad-hoc
                               签名（Gatekeeper 仍会提示未验证开发者）
  MACOS_NOTARY_KEYCHAIN_PROFILE  notarytool keychain profile（可选，优先于账号密码）
  MACOS_NOTARY_APPLE_ID / MACOS_NOTARY_PASSWORD / MACOS_NOTARY_TEAM_ID
                                Apple ID 公证凭据（可选；三项齐全才执行公证）

版本号唯一来源是 core/constants.py，不支持环境变量覆盖
（读不到时才退回 .app/Contents/Info.plist；两者都读不到直接失败）。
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
# 签名由内到外逐项进行：先嵌套的 dylib / so / 可执行文件，再 .framework，最后 .app 本体。
# 不使用 Apple 明确不推荐的 codesign --deep（它只适合临时调试，会掩盖嵌套签名问题）。
# 配置了 MACOS_SIGN_IDENTITY 时使用 hardened runtime + 时间戳 + entitlements，并强制
# 启用 entitlements（PyInstaller 冻结程序在 hardened runtime 下需要 JIT/库校验豁免）；
# 没有证书时退回 ad-hoc 签名并提示用户仍可在「系统设置 → 隐私与安全性」里放行。
ENTITLEMENTS="$SCRIPT_DIR/entitlements.plist"

sign_nested_code() {
    local identity=$1
    local sign_args=(--force --sign "$identity")
    if [ "$identity" != "-" ]; then
        sign_args+=(--options runtime --timestamp)
    fi
    while IFS= read -r -d '' item; do
        codesign "${sign_args[@]}" "$item"
    done < <(find "$APP_PATH/Contents" -type f \
        \( -name '*.dylib' -o -name '*.so' -o -name '*.so.*' -o -perm -111 \) -print0)
    while IFS= read -r -d '' framework; do
        codesign "${sign_args[@]}" "$framework"
    done < <(find "$APP_PATH/Contents" -type d -name '*.framework' -print0)
}

sign_app() {
    local identity=$1
    sign_nested_code "$identity"
    if [ "$identity" = "-" ]; then
        codesign --force --sign - "$APP_PATH"
        return 0
    fi
    local bundle_args=(--force --sign "$identity" --options runtime --timestamp)
    if [ -f "$ENTITLEMENTS" ]; then
        bundle_args+=(--entitlements "$ENTITLEMENTS")
    fi
    codesign "${bundle_args[@]}" "$APP_PATH"
}

if ! command -v codesign >/dev/null 2>&1; then
    echo "[!] 未找到 codesign（应在 macOS 系统自带），无法签名 .app" >&2
    exit 1
fi

SIGN_IDENTITY=${MACOS_SIGN_IDENTITY:-}
if [ -n "$SIGN_IDENTITY" ]; then
    echo "[*] 使用 Developer ID 证书签名: ${SIGN_IDENTITY}"
    if ! sign_app "$SIGN_IDENTITY"; then
        echo "[!] Developer ID 签名失败（已配置 MACOS_SIGN_IDENTITY，拒绝产出坏签名 dmg）" >&2
        exit 1
    fi
else
    echo "[*] 未配置 MACOS_SIGN_IDENTITY：使用 ad-hoc 签名"
    echo "    Gatekeeper 仍会提示未验证开发者；正式发布请在 CI secrets 配置"
    echo "    Developer ID 证书 + notarization 凭据（见 docs/agent-guides/build-and-release.md）"
    if ! sign_app "-"; then
        echo "[!] ad-hoc 签名失败（不影响 dmg 生成）" >&2
    fi
fi
if codesign --verify --strict --verbose=2 "$APP_PATH" >/dev/null 2>&1; then
    echo "[+] codesign 校验通过（由内到外逐项签名，未使用 deep 模式）"
elif [ -n "$SIGN_IDENTITY" ]; then
    echo "[!] codesign 校验失败（已配置 MACOS_SIGN_IDENTITY）" >&2
    exit 1
else
    echo "[!] ad-hoc codesign 校验未通过（不影响 dmg 生成）" >&2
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

# 可选公证：仅在配置了 notarization 凭据且已有 Developer ID 签名时执行。
# 公证失败（含 staple 失败）直接让脚本以非 0 退出，不发布未公证的「已签名」包。
NOTARY_PROFILE=${MACOS_NOTARY_KEYCHAIN_PROFILE:-}
NOTARY_APPLE_ID=${MACOS_NOTARY_APPLE_ID:-}
NOTARY_PASSWORD=${MACOS_NOTARY_PASSWORD:-}
NOTARY_TEAM_ID=${MACOS_NOTARY_TEAM_ID:-}
if [ -n "$NOTARY_PROFILE" ] \
        || { [ -n "$NOTARY_APPLE_ID" ] && [ -n "$NOTARY_PASSWORD" ] && [ -n "$NOTARY_TEAM_ID" ]; }; then
    if [ -z "$SIGN_IDENTITY" ]; then
        echo "[!] 已配置 notarization 凭据但未配置 MACOS_SIGN_IDENTITY：ad-hoc 签名无法公证，跳过" >&2
    elif ! command -v xcrun >/dev/null 2>&1; then
        echo "[!] 未找到 xcrun，无法执行 notarytool" >&2
        exit 1
    else
        echo "[*] 提交 Apple notarytool 公证（--wait）..."
        if [ -n "$NOTARY_PROFILE" ]; then
            xcrun notarytool submit "$OUT_PATH" --keychain-profile "$NOTARY_PROFILE" --wait
        else
            xcrun notarytool submit "$OUT_PATH" \
                --apple-id "$NOTARY_APPLE_ID" \
                --password "$NOTARY_PASSWORD" \
                --team-id "$NOTARY_TEAM_ID" \
                --wait
        fi
        echo "[*] 将公证票据 staple 到 dmg..."
        xcrun stapler staple "$OUT_PATH"
        xcrun stapler validate "$OUT_PATH"
        echo "[+] 公证 + staple 完成"
    fi
else
    echo "[*] 未配置 notarization 凭据（MACOS_NOTARY_*）：跳过公证（用户首次打开需手动放行）"
fi

echo "[+] 已生成: $OUT_PATH"
