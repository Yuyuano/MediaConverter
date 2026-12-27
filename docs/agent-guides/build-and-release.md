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
- FFmpeg 下载完整性：可用 `FFMPEG_URL` 固定到具体构建，并设置 `FFMPEG_SHA256` 校验下载包；`FFMPEG_REQUIRE_HASH` **默认 `true`**（没设哈希直接拒绝打包，本地真要跳过校验才显式设 `false`）。`release.yml` 的 Windows 打包步骤钉死了 gyan.dev 具体 build URL + SHA256 + `FFMPEG_REQUIRE_HASH=true`，不要退回滚动 URL 或去掉环境变量。
- `import PyInstaller.__main__` 必须留在 `build_ui()` 内部（延迟导入），否则没装 PyInstaller 的环境无法 `import build`。
- PyInstaller 成功时抛 `SystemExit(0)`，`build.py` 同时捕获 `RuntimeError` 与 `SystemExit`；`FFMPEG_SKIP_CONFIRM=true` 跳过交互确认。
- 内置 FFmpeg 在 onedir 里位于 `_internal/`，`FFmpegManager.base_dir = sys._MEIPASS` 已指向它。
- **下载解压安全**：`safe_extract_zip()` 用 `PurePosixPath` 拒绝 `..`/绝对路径成员，并在解压前用 `resolve().is_relative_to()` 校验所有成员都落在目标目录内（防 `../temp-evil/` 前缀绕过）；校验全部成员后才解压，失败清理半成品。
- **打包白名单**：`is_bundled_binary()` 只收 `ffmpeg`/`ffprobe` 本体 + `av*-*.dll`/`sw*-*.dll`（POSIX `libav*`/`libsw*`）；`is_libmpv_binary()` 只收 `libmpv-2.dll` / `libmpv.dll` / `opengl32sw.dll`（POSIX `libmpv.so*` / `libmpv.dylib`）。下载与本地收集不再 `rglob("*.dll")`；白名单外文件打印「未在打包白名单，已忽略」告警，不进入发布包（`is_unlisted_binary()`）。
- **交互确认**：`input()` 捕获 `EOFError` 按 `N`（取消并返回 1），无 tty 的 CI/容器不会裸 traceback。

### 预览运行库（libmpv）

- 把运行库放进仓库根 `libmpv/`（Windows `libmpv-2.dll`，POSIX `libmpv.so*` / `libmpv.dylib`，可选 `opengl32sw.dll`）后，`build.py` 会给 **GUI 的 Slim 与 Full 都** `--add-binary` 到包根（`python-mpv` 在 `mpv.py` 同目录找 DLL，冻结后即 `_MEIPASS`）；TUI 永远不加。目录为空或不存在**不阻断打包**，运行时剪辑页自动降级为「无预览但可编辑 / 导出」。
- 运行库**不随源码分发**（`.gitignore` 忽略 `libmpv/*`，只提交 `libmpv/README.md`）。
- **Windows GUI 官方 CI 发布包（Slim / Full）已内置 libmpv**：`scripts/fetch_libmpv.py` 在 Windows build job 的打包步骤之前下载**固定版本**（SourceForge shinchiro `mpv-dev-x86_64-*.7z`）、校验 `LIBMPV_SHA256`、用 `7z` 解压出 `libmpv-2.dll`，并下载 / 校验 `LICENSE.GPL` / `Copyright` 随包；任一步失败 job 直接失败（不会产出没有预览的 Windows GUI 包）。脚本会 `os.walk(followlinks=False)` 跳过符号链接资产、解压前用 `7z l -slt` 列出成员做越界/符号链接校验、`--dest` 必须位于项目内、许可证先下到 0700 临时目录并重读校验后再 `os.replace`。升级流程：改 `LIBMPV_*` / `LICENSE_FILES` 常量 → `--sha256` 算新哈希 → 更新 `libmpv/README.md` 版本表。
- Linux / macOS 发布包当前不内置 libmpv（AppImage / dmg 未做运行库打包），缺库时自动降级；获取方式、许可与版本兼容见 `libmpv/README.md` 与 `docs/agent-guides/video-editing.md`。

## pack_release.py（发布包）

```bash
python pack_release.py [--dist dist-release] [--version 5.7.2]
```

- Windows → `*.zip`；Linux / macOS → `*.tar.gz`（tar 能保留可执行位）。
- `--dist` 必须在项目目录内（拒绝项目外与项目根，`pack()` 内 `resolve()` 归属断言，违规抛 `ValueError`）；归档先写同目录 `.<name>.partial` 再 `os.replace` 原子替换（失败保留旧归档、清理临时文件，不再先 `unlink()`）；`main()` 捕获 `ValueError` / `OSError` 给中文提示，不裸 traceback。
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
- AppImage：脚本构造 AppDir（`usr/bin` 放整个 onedir、`.desktop`、256px 图标、`AppRun`），调用 `appimagetool`；CI 里用 `$APPIMAGETOOL` + `APPIMAGETOOL_EXTRACT=1`（无 FUSE 时 `--appimage-extract-and-run`）。**工具与 runtime 都固定版本 + SHA256**：新增 `packaging/linux/fetch_appimagetool.py`（appimagetool `1.9.1`，type2-runtime `20251108`；大小与 SHA256 常量已核对 GitHub Release API 并真实下载验证），`ci.yml` / `release.yml` 统一调用它下载校验，`build_appimage.sh` 用 `APPIMAGETOOL_RUNTIME` + `--runtime-file` 内嵌固定 runtime（避免 appimagetool 1.9.x 构建时自取 latest runtime）；升级须同步 `packaging/linux/fetch_appimagetool.py` 常量与 `tests/test_review_build.py` 锁定值。`AppRun` 是显式 shell 脚本（`chmod 755`），不依赖产物权限位；`.desktop` 的 `Exec` 带 `%F`，TUI 产物自动改成 `Terminal=true`。
- dmg：暂存目录里放 `.app` + `/Applications` 软链，再用 `hdiutil create -srcfolder` 生成，用户可直接拖入「应用程序」。版本号只从 `core/constants.py` 读（读不到才退回 Info.plist，再读不到直接失败），**不再支持 `APP_VERSION` 环境变量覆盖**。签名改为**由内到外**逐项 `codesign`（嵌套 dylib/so/可执行文件 → `.framework` → `.app` 本体），**移除不推荐的 `--deep`**；配置 `MACOS_SIGN_IDENTITY` 时使用 hardened runtime + timestamp + `packaging/macos/entitlements.plist`，失败硬退出；未配置时保持 ad-hoc 并提示。可选公证：`MACOS_NOTARY_KEYCHAIN_PROFILE` 或 `MACOS_NOTARY_APPLE_ID` / `MACOS_NOTARY_PASSWORD` / `MACOS_NOTARY_TEAM_ID` 齐全时执行 `notarytool submit --wait` + `stapler staple/validate`，失败非 0。`release.yml` 在配置 P12 secret 时导入临时 keychain，签名/公证 secrets 只注入对应步骤。
- **bash 变量陷阱**：变量紧跟中文/全角字符时必须写 `${VAR}`，macOS 自带 bash 3.2 会把多字节首字节吃进变量名（真实 CI 失败：`OUT_NAME<?>: unbound variable`）。`tests/test_pack_release.py`（`TestPackagingScripts`）会静态扫描这条以及 shebang / `set -euo pipefail` / LF 换行。

## Inno Setup 安装包（仅 Windows）

```bash
python build_installer.py [--iscc "C:\Program Files (x86)\Inno Setup 7\ISCC.exe"] [--variant gui-full] [--dry-run]
```

- 产物：`dist-release/installer/MediaConverter[-TUI]-v<版本>-<full|slim>-setup.exe`；非 Windows 直接提示并 `return 0`。
- **Release 必须包含 setup.exe**：`release.yml` 找不到/装不上 Inno Setup 时直接让 job 失败（不再静默跳过），并按当前生效矩阵断言 4 个 zip / 4 个 setup / 2 个 tar.gz / 1 个 AppImage（macOS 发版暂停，无 dmg；以 `release.yml` 的 `require_count` 为准）。CI 用 Chocolatey **固定版本** `choco install innosetup --version=6.7.1 --no-progress -y`（6.4.3 已不在源中）。
- `installer/common.iss` 集中维护发布者 / 网址 / 版权 / 许可页 / 图标 / 安装范围 / 快捷方式；四个变体各自独立 `AppId`（可并存）。新增 `[UninstallDelete] Type: filesandordirs; Name: "{app}\tmp"`：卸载清理运行期临时目录（`history/` 有意保留）。`tests/test_build_installer.py` 会校验 BOM、AppId 唯一性、`users-modify`、语言文件路径、卸载清理与可选签名等静态契约。
- **可选代码签名（Windows）**：`build_installer.py` 的 `signing_iscc_args()` 读取 `WINDOWS_CERT_PFX` / `WINDOWS_CERT_PASSWORD`（+ 可选 `WINDOWS_SIGNTOOL` / `WINDOWS_TIMESTAMP_URL`），生成 Inno `/Smediaconverter=$q<signtool>$q sign /fd sha256 /f $q<pfx>$q /p $q<pw>$q /tr $q<url>$q /td sha256 $f` 与 `/DSIGNTOOL_NAME=mediaconverter`；`common.iss` 用 `#ifdef SIGNTOOL_NAME` → `SignTool=...`。证书缺失时清晰提示并照常出未签名包；密码在命令打印与 ISCC 失败输出中脱敏。`release.yml` 从 `WINDOWS_CERT_PFX_BASE64` 解码 PFX 到 `RUNNER_TEMP`、定位 signtool、用完删除；缺 secret 时记录并跳过。**真实签名仍需仓库 secrets + 证书**。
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
| `lint` | windows + ubuntu | `ruff check .`（全仓含 F401/F841 未使用导入 / 变量）+ `python -m mypy`（core + scripts 纯脚本） |
| `test` | windows + ubuntu + macos | 全量 unittest + `build.py --dry-run`；**失败时不再上传 `history/*.json` / `*.log`**（含本机绝对路径与媒体路径，改看 job 日志） |
| `package` | windows + ubuntu + macos（仅 main push） | Windows onedir、Linux AppImage、macOS `.app` + dmg，产物存 7 天；**打包后真实执行产物冒烟**（`MC_GUI_SMOKE=1` / `MC_TUI_SMOKE=1`） |

- `ci.yml` 顶层声明最小权限 `permissions: contents: read`（与 `release.yml` / `docs.yml` 一致；不申请写权限）。
- **mypy**：CI 的 `lint` job（windows + ubuntu）与 `release.yml` 的 `test` job（windows + ubuntu）都在安装锁文件依赖后运行 `python -m mypy`。当前覆盖 `core/` + 6 个纯脚本（`scripts/gen_requirements_lock.py`、`release_notes.py`、`fetch_libmpv.py`、`mpv_smoke.py`、`verify_release.py`、`e2e_smoke.py`），`gui/`、`tui/` 与入口 / 打包脚本存量未纳入（配置见 `pyproject.toml` 的 `[tool.mypy]`）。
- **依赖锁定**：CI 统一 `python -m pip install --require-hashes -r requirements.lock`（27 包 / 342 条哈希，覆盖三平台 wheel+sdist；`requirements.txt` / `requirements-dev.txt` 保留给本地开发，`requirements-dev.txt` 另含 `ruff` / `mypy` / `pyinstaller`）。升级 `requirements*.txt` 后用 `python scripts/gen_requirements_lock.py --prefer-installed` 重新生成锁文件并提交（`--check` 校验、`--verify` 预演安装）；删除所有裸 `pip install --upgrade pip`，避免工具漂移。
- **锁文件离线门禁**：`ci.yml` 的 `lint` job 在安装依赖前运行 `python scripts/gen_requirements_lock.py --check-direct`（不联网、不调 pip：解析 `requirements-dev.txt` 含 `-r requirements.txt` 的直接 `name==version` pin，与 `requirements.lock` 逐包比对版本，并比对锁文件头部的直接依赖清单集合，覆盖新增 / 升级 / 删除直接依赖三类漂移），同时 `tests/test_review_build.py::TestRequirementsLock` 在 `test` job 的三平台 unittest 里再跑同一校验与篡改样例。Dependabot 只改 `requirements*.txt` 不会更新 lock，只改声明的 PR 会直接失败；收到 PR 需本地执行 `--prefer-installed` 重新生成 `requirements.lock` 并提交。
- 依赖安装与 `build.py` 白名单、AppImage 固定工具版本均见上；workflow 里的第三方 action 保持 40 位 SHA 钉版本。
- **日志级别**：GUI/TUI 入口默认 `INFO`，仅 `MEDIACONVERTER_DEBUG=1`（精确值）时 `DEBUG`；`history/converter.log` 不再默认写 DEBUG 噪声。
- **自检开关**（随发布产物分发，供 CI/打包验证；不读输入、不写用户数据、不联网）：
  - `MC_GUI_SMOKE=1` 或 `--self-test`（GUI）：只创建 `QApplication` + `ThemeManager`、不进事件循环；退出码 `0` 通过 / `1` QSS 为空 / 异常向上抛出；只认精确 `'1'`。
  - `MC_TUI_SMOKE=1`（TUI）：无头启动 App、不交互；退出码 `0` 通过 / 非 0 失败 / `130` 取消；自检分支默认 `MEDIACONVERTER_NO_UPDATE_CHECK=1` 不联网；只认精确 `'1'`。
  - 任何能设置环境变量或传参的人都能让正式程序静默秒退且退出码 0——仅用于自动化验证，不要在生产启动脚本里设置。

### 签名与公证（可选，需要仓库 secrets / 证书）

| 平台 | 依赖的 secrets / 环境变量 | 行为 |
|---|---|---|
| Windows setup.exe | `WINDOWS_CERT_PFX_BASE64`、`WINDOWS_CERT_PASSWORD`（可选 `WINDOWS_SIGNTOOL`） | 解码到 `RUNNER_TEMP` 的 PFX → `build_installer.py` 生成 Inno `SignTool` 参数 → 签完删除；缺失时打印「跳过签名」并产出未签名包 |
| macOS dmg/.app | `MACOS_CERT_P12_BASE64`、`MACOS_CERT_PASSWORD`、`MACOS_SIGN_IDENTITY`、可选 `MACOS_NOTARY_*` | 导入临时 keychain → `make_dmg.sh` 由内到外 codesign（hardened runtime + entitlements）→ 可选 notarytool + stapler；缺失时保持 ad-hoc 并提示 |

> 未配置证书时构建仍可成功（非阻断），但产物没有可验证的发布者签名；要消除 SmartScreen / Gatekeeper 提示必须配置上述 secrets。首次配置后建议先 `workflow_dispatch` 手动跑一次发布流程核对签名/公证输出。

`.github/workflows/release.yml`（`v*` 标签 / 手动）：版本号用 `python -c` 读取 → 测试闸门 → build 矩阵（Windows 四件套 + Inno Setup；Linux tar.gz + AppImage）→ `release-assets` job 汇总并校验资产齐全（当前 **4 类**：4 zip / 4 setup.exe / 2 tar.gz / 1 AppImage）→ 用 `scripts/release_notes.py` 生成说明 → `gh release create/upload --clobber`。

> **macOS 发版暂时停用**：GitHub 的 macOS runner 近期长期容量不足，测试闸门排队 15 分钟拿不到机器会被取消，连带整个发版失败。macOS 的打包 / 签名 / dmg 步骤仍在 workflow 里（`if: runner.os == 'macOS'`），恢复时需：① build 与 test 矩阵加回 `macos-latest`；② 资产断言改回 tar.gz 3 / dmg 1；③ 同步本文件 setup 段的资产断言与 README 的平台说明。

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
- 依赖安装统一走 `requirements.lock`（`--require-hashes`；本地开发继续用 `requirements-dev.txt` = `requirements.txt` + 锁版本的 `ruff` / `mypy` / `pyinstaller`），
  **不要在 workflow 里裸 `pip install ruff` / `pip install pyinstaller` / `--upgrade pip`**，否则 CI 与本地会因工具版本漂移而不一致。
- GitHub Actions 全部 pin 到 commit SHA（注释保留 `# v7`），不要退回 `@v7` 这类可变 tag。

## 发版流程

1. 改 `core/constants.py` 的 `APP_VERSION` 与 `CHANGELOG.md`；
2. 本地 `ruff check .` + `python -m mypy` + 全量测试（跨平台以 CI 的 ubuntu / macos job 为准）；
3. `git tag v<版本> && git push origin v<版本>` 触发 release 流水线；
4. 在 Actions 页面核对当前生效平台的资产（zip / tar.gz / AppImage / setup.exe；恢复 macOS 后含 dmg）。
