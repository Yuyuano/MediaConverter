# 打包、安装包与 CI

## build.py（PyInstaller）

```bash
python build.py                      # 默认：Windows=GUI Full；POSIX=GUI Slim
python build.py --ui gui|tui|both --variant full|slim|both
python build.py --ui tui --variant slim --dry-run    # 只打印参数
```

- 变体：`full` 内置 FFmpeg（名字 `MediaConverter` / `MediaConverterTUI`），`slim` 不内置（`*-slim`）。
- 平台差异（全部经 `core/platform_compat`）：
  - `--add-data/--add-binary` 分隔符用 `path_sep()`（Windows `;`、POSIX `:`）；
  - 图标：Windows `ico/Miku.ico`，macOS `build/icons/MediaConverter.icns`（先跑 `packaging/gen_icon.py`，存在才传），Linux 不传；
  - Windows 额外生成 `--version-file`（主程序版本资源：公司 / 产品 / 版权，降低 SmartScreen 误报）；
  - GUI 在 macOS 用 `--windowed` 产出 `.app`；TUI 永远保留控制台；
  - POSIX 的 full 只接受本地 ffmpeg/ffprobe（含 `.so*`/`.dylib`），**不支持自动下载**（Windows 才有 gyan.dev 下载）。
- FFmpeg 下载完整性：可用 `FFMPEG_URL` 固定到具体构建，并设置 `FFMPEG_SHA256` 校验下载包；`FFMPEG_REQUIRE_HASH=true` 时没有哈希直接拒绝打包（CI/正式发版应开启）。
- `import PyInstaller.__main__` 必须留在 `build_ui()` 内部（延迟导入），否则没装 PyInstaller 的环境无法 `import build`。
- PyInstaller 成功时抛 `SystemExit(0)`，`build.py` 同时捕获 `RuntimeError` 与 `SystemExit`；`FFMPEG_SKIP_CONFIRM=true` 跳过交互确认。
- 内置 FFmpeg 在 onedir 里位于 `_internal/`，`FFmpegManager.base_dir = sys._MEIPASS` 已指向它。

### 预览运行库（libmpv）

- 把运行库放进仓库根 `libmpv/`（Windows `libmpv-2.dll`，POSIX `libmpv.so*` / `libmpv.dylib`，可选 `opengl32sw.dll`）后，`build.py` 会给 **GUI 的 Slim 与 Full 都** `--add-binary` 到包根（`python-mpv` 在 `mpv.py` 同目录找 DLL，冻结后即 `_MEIPASS`）；TUI 永远不加。目录为空或不存在**不阻断打包**，运行时剪辑页自动降级为「无预览但可编辑 / 导出」。
- 运行库**不随源码分发**（`.gitignore` 忽略 `libmpv/*`，只提交 `libmpv/README.md`）。
- **Windows GUI 官方 CI 发布包（Slim / Full）已内置 libmpv**：`scripts/fetch_libmpv.py` 在 Windows build job 的打包步骤之前下载**固定版本**（SourceForge shinchiro `mpv-dev-x86_64-*.7z`）、校验 `LIBMPV_SHA256`、用 `7z` 解压出 `libmpv-2.dll`，并下载 / 校验 `LICENSE.GPL` / `Copyright` 随包；任一步失败 job 直接失败（不会产出没有预览的 Windows GUI 包）。升级流程：改 `LIBMPV_*` / `LICENSE_FILES` 常量 → `--sha256` 算新哈希 → 更新 `libmpv/README.md` 版本表。
- Linux / macOS 发布包当前不内置 libmpv（AppImage / dmg 未做运行库打包），缺库时自动降级；获取方式、许可与版本兼容见 `libmpv/README.md` 与 `docs/agent-guides/video-editing.md`。

## pack_release.py（发布包）

```bash
python pack_release.py [--dist dist-release] [--version 5.7.1]
```

- Windows → `*.zip`；Linux / macOS → `*.tar.gz`（tar 能保留可执行位）。
- **归档内路径必须是 `/`**：用 `arcname_for()`，不要直接 `str(Path)`（Windows 反斜杠会让 Linux 解压出畸形文件名）。
- 按**实际存在的**产物目录打包（缺的跳过并提示），四个都不存在才失败。
- 纯函数 `package_name()` / `archive_suffix()` / `arcname_for()` 有单测，CI 与本地发版共用，不要各写一套命名。

## packaging/（AppImage / dmg / 图标）

```bash
python packaging/gen_icon.py                      # -> build/icons/MediaConverter-256.png + .icns
bash packaging/linux/build_appimage.sh MediaConverter-slim dist-release
bash packaging/macos/make_dmg.sh MediaConverter-slim.app dist-release
```

- `gen_icon.py` 只用 PyQt6（不需要 Pillow / iconutil）。**必须用文件路径执行**：`python packaging/gen_icon.py`；不要 `python -m packaging.gen_icon`（PyPI 的 `packaging` 包会遮蔽这个隐式命名空间包），也不要在 `packaging/` 里加 `__init__.py`。
- AppImage：脚本构造 AppDir（`usr/bin` 放整个 onedir、`.desktop`、256px 图标、`AppRun`），调用 `appimagetool`；CI 里用 `$APPIMAGETOOL` + `APPIMAGETOOL_EXTRACT=1`（无 FUSE 时 `--appimage-extract-and-run`）。`AppRun` 是显式 shell 脚本（`chmod 755`），不依赖产物权限位；`.desktop` 的 `Exec` 带 `%F`，TUI 产物自动改成 `Terminal=true`。
- dmg：暂存目录里放 `.app` + `/Applications` 软链，再用 `hdiutil create -srcfolder` 生成，用户可直接拖入「应用程序」。版本号只从 `core/constants.py` 读（读不到才退回 Info.plist，再读不到直接失败），**不再支持 `APP_VERSION` 环境变量覆盖**。
- **bash 变量陷阱**：变量紧跟中文/全角字符时必须写 `${VAR}`，macOS 自带 bash 3.2 会把多字节首字节吃进变量名（真实 CI 失败：`OUT_NAME<?>: unbound variable`）。`tests/test_pack_release.py`（`TestPackagingScripts`）会静态扫描这条以及 shebang / `set -euo pipefail` / LF 换行。

## Inno Setup 安装包（仅 Windows）

```bash
python build_installer.py [--iscc "D:\Inno Setup 7\ISCC.exe"] [--variant gui-full] [--dry-run]
```

- 产物：`dist-release/installer/MediaConverter[-TUI]-v<版本>-<full|slim>-setup.exe`；非 Windows 直接提示并 `return 0`。
- **Release 必须包含 setup.exe**：`release.yml` 找不到/装不上 Inno Setup 时直接让 job 失败（不再静默跳过），并断言 4 个 zip / 4 个 setup / 1 个 AppImage / 1 个 dmg / 3 个 tar.gz。
- `installer/common.iss` 集中维护发布者 / 网址 / 版权 / 许可页 / 图标 / 安装范围 / 快捷方式；四个变体各自独立 `AppId`（可并存）。`tests/test_build_installer.py` 现在会校验 BOM、AppId 唯一性、`users-modify`、语言文件路径等静态契约。
- 硬约束：
  - `.iss` 与 `.isl` 必须是 **UTF-8 with BOM**（版权行含 `©` / `·`）；
  - 版本通过 `ISCC /DAPP_VERSION=<ver>` 传入，**值不要加引号**（带引号会写进 `VersionInfoProductVersion` 报 invalid）；
  - `AppId={{{#APP_ID}}` 展开成 `{GUID}`（`{{` 是字面花括号）；
  - `{autopf}` 配合 `PrivilegesRequired=lowest` + `PrivilegesRequiredOverridesAllowed=dialog` 支持「当前用户 / 所有用户」；
  - `{app}\history`、`{app}\tmp` 必须给 `users-modify`（运行期要写盘）；
  - 中文语言文件随仓库提供（`installer/Languages/ChineseSimplified.isl`），`MessagesFile` 指相对路径，**不要**指 `compiler:Languages\...`（runner 没有）。

## CI（GitHub Actions）

`.github/workflows/ci.yml`（push main / PR / 手动）：

| job | 平台 | 内容 |
|---|---|---|
| `lint` | windows + ubuntu | `ruff check .` |
| `test` | windows + ubuntu + macos | 全量 unittest + `build.py --dry-run`；失败上传 `history/*.log` |
| `package` | windows + ubuntu + macos（仅 main push） | Windows onedir、Linux AppImage、macOS `.app` + dmg，产物存 7 天；**打包后真实执行产物冒烟**（`MC_GUI_SMOKE=1` / `MC_TUI_SMOKE=1`） |

`.github/workflows/release.yml`（`v*` 标签 / 手动）：版本号用 `python -c` 读取 → 三平台测试闸门 → build 矩阵（Windows 四件套 + Inno Setup；Linux tar.gz + AppImage；macOS tar.gz + dmg）→ `release-assets` job 汇总并校验 zip/tar.gz/AppImage/dmg 四类资产齐全 → 用 `scripts/release_notes.py` 生成说明 → `gh release create/upload --clobber`。

**`SHA256SUMS.txt` 硬断言**：汇总 job 在资产重命名之后生成校验文件，并逐个断言「每个 zip / setup.exe / tar.gz / AppImage / dmg 都能在文件里查到」。客户端校验是 fail-closed（拿不到校验值就拒绝安装），CI 漏传一条等于该变体的自动更新全部失效，所以这里必须 `::error::` 失败而不是告警。

**Release 说明规则**：正文直接取 `CHANGELOG.md` 中该版本的段落（`### 子标题` 与列表原样保留），首行是 `# MediaConverter v<版本>`，**底部固定一行**「**完整更新日志**：<仓库>/blob/main/CHANGELOG.md」（与 v5.6.0 及更早版本一致）。因此：

- 发版前必须在 `CHANGELOG.md` 写好该版本段落：`release.yml` 用 `scripts/release_notes.py --strict`，缺段落会**直接失败**（不会退化为兜底文案）；
- 本地预览：`python scripts/release_notes.py`（默认取 `APP_VERSION`）；
- 相关测试：`tests/test_release_notes.py`。

CI 环境要点：

- 三平台统一 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8` / `QT_QPA_PLATFORM=offscreen` / `MEDIACONVERTER_NO_UPDATE_CHECK=1`；
- Ubuntu 先装无头 Qt 依赖（`libgl1 libegl1 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libdbus-1-3 libfontconfig1 libglib2.0-0`，24.04 上 glib 包名是 `libglib2.0-0t64`，workflow 已双名 fallback）；
- 测试不需要本机 FFmpeg（全 mock）；只有 Windows Full 打包用 `FFMPEG_AUTO_DOWNLOAD=true`；
- 发版只需改 `core/constants.py` 的 `APP_VERSION` + 打 `v<版本>` 标签。**tag 必须恰好等于 `v<APP_VERSION>`**：
  `release.yml` 的 `version` job 会在任何构建开始前硬校验，不一致直接 `::error::` 失败（历史上只告警，
  结果产出「Release 挂在 vX、资产名是 vY」，更新器按 tag 拼包名找不到资产后会退化成忽略版本号的容错匹配，可能装回旧版）。
- 依赖安装统一走 `requirements-dev.txt`（= `requirements.txt` + 锁版本的 `ruff` / `pyinstaller`），
  **不要在 workflow 里裸 `pip install ruff` / `pip install pyinstaller`**，否则 CI 与本地会因工具版本漂移而不一致。
- GitHub Actions 全部 pin 到 commit SHA（注释保留 `# v7`），不要退回 `@v7` 这类可变 tag。

## 发版流程

1. 改 `core/constants.py` 的 `APP_VERSION` 与 `CHANGELOG.md`；
2. 本地 `ruff check .` + 全量测试（跨平台以 CI 的 ubuntu / macos job 为准）；
3. `git tag v<版本> && git push origin v<版本>` 触发 release 流水线；
4. 在 Actions 页面核对三平台资产（zip / tar.gz / AppImage / dmg / setup.exe）。
