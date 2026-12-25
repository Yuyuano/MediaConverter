# 构建 / 发布 / 供应链修复覆盖报告（build 域）

- 任务：`task-7`（P1 构建 8 条 + P2 构建 12 条 + P2 GUI #13；P2 构建 #7/#11 归 updater 域，未动）
- 日期：2026-12-23
- 工作树：本机仓库根（未 commit / push / tag；P0 对 `build.py`、`release.yml` 的 FFmpeg 固定 URL+SHA256+REQUIRE_HASH 已保留）
- 未改动：`docs/**`、`*/Agent.md`、`AGENTS.md`、`core/**`、`gui/**`、`tui/**`、`tui.py`、`scripts/fetch_libmpv.py`、`scripts/e2e_smoke.py`、`tests/test_review_regressions.py`、`tests/fakes.py`
- 新增文件：`scripts/gen_requirements_lock.py`、`requirements.lock`、`packaging/linux/fetch_appimagetool.py`、`packaging/macos/entitlements.plist`、`tests/test_review_build.py`
- 修改文件：`build.py`、`pack_release.py`、`build_installer.py`、`main.py`、`installer/common.iss`、`packaging/linux/build_appimage.sh`、`packaging/macos/make_dmg.sh`、`.github/workflows/ci.yml`、`.github/workflows/release.yml`、`.gitignore`、`scripts/probe_edit.py`、`scripts/check_convert.py`、`scripts/check_edit_export.py`、`scripts/verify_features.py`、`tests/test_build_installer.py`、`tests/test_pack_release.py`

---

## 一、逐条映射

### P1 — 构建 / 发布 / 供应链（8 条）

| # | 报告问题 | 状态 | 改动文件 | 测试 / 证据 |
|---|---|---|---|---|
| 1 | `ci.yml` 无 `permissions:` | **已修复** | `.github/workflows/ci.yml`（顶层 `permissions: contents: read`，与 release/docs 一致；不申请写权限） | `TestWorkflowHardening.test_ci_has_minimal_permissions`、`test_release_has_minimal_top_level_permissions` |
| 2 | `download_ffmpeg` zip-slip（`str.startswith` 前缀绕过） | **已修复** | `build.py`：新增 `safe_extract_zip()`（`PurePosixPath` 拒绝绝对路径/`..` + `resolve().is_relative_to()`，校验全部成员后才 `extractall`）；失败时清理半成品 zip / temp 目录 | `TestZipSlip`（`../temp-evil/x.exe`、反斜杠/绝对/嵌套 `..` 被拒；合法嵌套可解压；`download_ffmpeg` 端到端拒绝恶意 zip 且不产生 `temp-evil`） |
| 3 | appimagetool 从可变 `continuous` 下载且无校验 | **已修复**（并堵住 runtime 二次下载） | 新增 `packaging/linux/fetch_appimagetool.py`：appimagetool 固定 `1.9.1` + SHA256 + 大小；type2-runtime 固定 `20251108` + SHA256 + 大小（appimagetool 1.9.x 构建时默认会自行下载 latest runtime，故加 `--runtime-file` 一并钉死）；`ci.yml`/`release.yml` 两处都改为调用该脚本并传 `APPIMAGETOOL_RUNTIME`；`build_appimage.sh` 支持 `--runtime-file` | `TestAppImageToolPin`（常量锁定、无 `continuous`/`latest`、哈希/大小校验失败删文件、非 https 拒绝）；**实测**：脚本真实下载 15,092,216 B + 944,632 B 并对 SHA256 校验通过；`bash -n` 通过 |
| 4 | 发布产物无签名 | **已实现（条件签名，真实签名需 secrets/证书）** | **Windows**：`installer/common.iss` 增加 `#ifdef SIGNTOOL_NAME` → `SignTool={#SIGNTOOL_NAME}`；`build_installer.py` 新增 `signing_iscc_args()`：环境变量 `WINDOWS_CERT_PFX`/`WINDOWS_CERT_PASSWORD`（+ 可选 `WINDOWS_SIGNTOOL`/`WINDOWS_TIMESTAMP_URL`）存在时生成 `/Smediaconverter=$q<signtool>$q sign /fd sha256 /f $q<pfx>$q /p $q<pw>$q /tr $q<url>$q /td sha256 $f` + `/DSIGNTOOL_NAME=mediaconverter`；证书缺失时清晰提示并照常出未签名包；密码在打印命令与 ISCC 失败输出中脱敏（含 `$$` 转义形式）。`release.yml` 从 `WINDOWS_CERT_PFX_BASE64` secret 解码 PFX 到 `RUNNER_TEMP`、自动定位 signtool、用完删除，缺 secret 时记录并跳过。**macOS**：`make_dmg.sh` 改为由内到外 `codesign`（先嵌套 dylib/so/可执行文件 → `.framework` → `.app` 本体），移除 `--deep`；配置 `MACOS_SIGN_IDENTITY` 时用 `--options runtime --timestamp --entitlements packaging/macos/entitlements.plist`，失败硬退出；未配置时保持 ad-hoc 并提示；可选 notarization（`MACOS_NOTARY_KEYCHAIN_PROFILE` 或 `MACOS_NOTARY_APPLE_ID`/`MACOS_NOTARY_PASSWORD`/`MACOS_NOTARY_TEAM_ID` 齐全时 `notarytool submit --wait` + `stapler staple/validate`，失败非 0）；`release.yml` 在配置 P12 secret 时导入临时 keychain，签名/公证 secrets 仅注入对应步骤 env | `TestInstallerHardening`（签名参数/转义/脱敏/缺证书跳过/坏配置返回 2）、`TestPackagingScriptsReview`、`tests/test_pack_release.py` 新增 dmg 断言；**本地证据**：用本机 Inno Setup 7 对 `tmp` 副本编译 `gui-slim.iss` 成功（验证 `[UninstallDelete]`、BOM、`#ifdef`）；再用 `/DSIGNTOOL_NAME` + `/Smediaconverter=$q...$q` + 桩命令验证 ISCC 确实按 `$q` 引号调用签名工具（桩不产生真签名时 ISCC 报 “does not have a digital signature”，证明接线正确）。**真实证书签名无法本地验证** |
| 5 | `requirements*.txt` 只钉版本不钉哈希 | **已修复** | 新增 `scripts/gen_requirements_lock.py`（pip `--dry-run --report` 解析完整闭包 + PyPI JSON API 取每个版本**全部已发布文件**的 SHA256；`--prefer-installed` 对齐已验证 .venv、`--check` 校验、`--verify` 用 pip `--require-hashes --dry-run` 预演；为 `pefile`/`pywin32-ctypes` 加 `; sys_platform == "win32"`、为 `macholib` 加 `; sys_platform == "darwin"`）；生成 `requirements.lock`（22 包 / 106 条哈希，覆盖 Windows/Linux/macOS 全部 wheel + sdist）；`ci.yml`（3 处）与 `release.yml`（2 处）改为 `python -m pip install --require-hashes -r requirements.lock`，并把锁文件加入 setup-python 缓存键；`requirements.txt` / `requirements-dev.txt` 保持不变，本地开发流程不受影响 | `TestRequirementsLock`（结构、哈希格式、直接+传递依赖、平台标记、生成器纯函数/CLI）；**实测**：`--verify` 通过、`--check` 与仓库文件一致；在全新临时 venv 中 `pip install --require-hashes -r requirements.lock` 成功（exit 0）且 `import PyQt6/textual/rich/PyInstaller/ruff` 通过；逐包核对锁文件覆盖每包 100% 文件且均有 win/linux/macOS 可用 artifact |
| 6 | `main.py` 日志 handler 无保护、异常钩子在其后才装 | **已修复** | `main.py` 重排启动顺序：先 `install_exception_hooks()`（sys/threading excepthook + `qInstallMessageHandler`）→ 再 `configure_logging(history_dir())` → 最后 `QApplication`；`history_dir()` 异常与 `RotatingFileHandler` `OSError` 回退 `StreamHandler`（有 stderr）或 `NullHandler`（`--windowed` 无 stderr），不抛异常；自检分支在日志初始化之前直接返回 | `TestMainLogging`（钩子先于日志/QApplication 的静态顺序断言、文件 handler 失败回退 stderr / NullHandler、日志目录缺失回退）；真实运行 `main.py --self-test` 与 `MC_GUI_SMOKE=1` 均 exit 0 且 `history/converter.log` mtime 未变 |
| 7 | CI 失败上传 `history/*.json` / `*.log`（含本机路径） | **已修复** | `ci.yml`：删除 `上传失败时的运行日志` 步骤（不再上传原始 history），保留说明注释；诊断依赖 job 日志中的 `unittest -v` 输出 | `TestWorkflowHardening.test_ci_no_longer_uploads_history_artifacts`（无 `history/*.json`、`history/*.log`、`ci-logs-`） |
| 8 | root logger 生产固定 DEBUG | **已修复** | `main.py`：默认 `INFO`，仅 `MEDIACONVERTER_DEBUG=1`（精确值）时 `DEBUG`；`configure_logging()` 统一设置 root level | `TestMainLogging.test_root_level_defaults_to_info` / `test_configure_logging_info_hides_debug` / `..._debug_env_enables_debug`；仓库内仅剩 `tui/log_bridge.py` 仍强制 DEBUG（见「跨域仅报告」） |

### P2 — 构建 / 发布 / 仓库（12 条，跳过 #7/#11）

| # | 报告问题 | 状态 | 改动文件 | 测试 / 证据 |
|---|---|---|---|---|
| 1 | 发布版自检后门（`MC_GUI_SMOKE`/`--self-test`） | **已缓解（语义/退出码/安全说明登记）** | `main.py`：模块 docstring 明确登记两个开关语义（只创建 QApplication+ThemeManager、不开窗、不进事件循环、不读输入、不写用户数据、不联网；只认精确 `'1'` 或显式 `--self-test`；exit 0 通过 / 1 QSS 为空 / 异常向上抛出）；`gui_smoke_test()` docstring 同步；常量 `GUI_SMOKE_ENV` / `SELF_TEST_FLAG`。**外部驱动评估**：改为外部驱动需要新增仅测试用入口或改写冻结入口，收益低于保留已登记开关；现有 CI 冒烟未破坏，`tui.py` 侧由 TUI 域登记 | `TestGuiSmokeSemantics`（文档 token、`--self-test` / `MC_GUI_SMOKE=1` 短路且不装钩子/不写日志、非精确值不短路）；真实 `--self-test` / env 运行 exit 0 |
| 2 | root logger DEBUG | **已修复**（与 P1 #8 合并） | 同 P1 #8 | 同 P1 #8 |
| 3 | `build.py` 交互确认未捕 `EOFError` | **已修复** | `build.py`：`input()` 包 `try/except EOFError`，打印「未检测到交互输入（EOF），按 N 处理」并取消（返回 1），不再裸 traceback | `TestBuildInteractiveEOF.test_eof_is_treated_as_no` |
| 4 | `pack_release.py` `--dist` 任意路径 / 覆盖前 unlink / 异常裸 traceback | **已修复** | `pack_release.py`：`pack()` 断言 `dist.resolve()` 严格位于 `root` 内（拒绝项目外与项目根，抛 `ValueError`）；`make_zip`/`make_tar_gz` 改为先写同目录 `.<name>.partial` 再 `os.replace` 原子替换（失败保留旧归档、清理临时文件，不再先 `unlink()`）；`main()` 捕获 `ValueError` 与 `OSError` 并给中文提示；CLI/现有测试契约保持 | `TestPackReleaseHardening`（项目外/根目录拒绝、main 无 traceback、OSError 处理、zip/tar 写失败保留旧归档且无 `.partial`、成功后原子替换） |
| 5 | `build_installer.py` ISCC 无异常保护/超时 | **已修复** | `build_installer.py`：`subprocess.run(..., timeout=ISCC_TIMEOUT_SECONDS=1800)`；捕获 `TimeoutExpired` 与 `(OSError, SubprocessError)`，中文错误提示（含 --iscc/ISCC_PATH 检查建议） | `TestInstallerHardening`（timeout=1800 透传、OSError、TimeoutExpired） |
| 6 | Inno 卸载残留 / 文档一致 | **已修复** | `installer/common.iss`（保持 UTF-8 BOM + LF）：新增 `[UninstallDelete] Type: filesandordirs; Name: "{app}\tmp"`；注释说明 `history/` 有意保留；同步 `tests/test_build_installer.py` 与 `test_review_build.py` 断言 | BOM 测试仍通过；`test_common_iss_cleans_tmp_on_uninstall_and_has_optional_signtool`；本地 ISCC 编译验证语法。文档一致性诉求见下节 |
| 7 | 更新器 URL 主机白名单 | **跳过**（归 updater 域） | — | — |
| 8 | `scripts/probe_edit.py` 硬编码个人路径/字体/缺 mkdir | **已修复** | `scripts/probe_edit.py`：`argparse` 增加 `--video`（不再写死 `~/Videos/打印服务_converted.MKV`）；`--sprites` 必须同时给 `--video`（否则 exit 2）；字体改用 `QFontDatabase.families()` 按优先级探测（删除 `C:/Windows/Fonts/...` 与 `addApplicationFont`）；`CACHE`/截图目录 `mkdir(parents=True, exist_ok=True)`；ffmpeg/ffprobe 名走 `core.platform_compat`；时长优先用 `MediaProbe.get_duration` 探测 | `TestDevScriptsReview.test_probe_edit_is_parameterized_and_portable`；**实测**：offscreen 无 `--video` 运行 exit 0（生成 `tmp/inspect/edit_before_*.png`），`--sprites` 无 `--video` 返回 2 并提示 |
| 9 | `check_*` / `verify_features.py` 未隔离数据根 | **已修复** | 三个脚本 `main()` 开头 `paths.override_data_root(ROOT / 'tmp' / 'inspect' / 'data')`（在 QApplication / MainWindow 之前），避免写仓库 `history/`、`converter.log`、`tmp/updates`、`tmp/proxy` | `TestDevScriptsReview.test_gui_scripts_isolate_data_root`（静态顺序断言）；**实测** `scripts/check_convert.py` offscreen 运行 exit 0，仓库 `history/history.json` 未被改写，运行期数据落在 `tmp/inspect/data/` |
| 10 | `.gitignore` 未覆盖 `undefined/`、`.pi/` | **已修复** | `.gitignore` 追加 `undefined/` 与 `.pi/`（未删除用户文件） | `TestDevScriptsReview.test_gitignore_covers_tool_leftovers`；`git check-ignore -v undefined/.pi/agent/pi-tui-image-fix.log` → 命中 `.gitignore:65:undefined/` |
| 11 | `scripts/fetch_libmpv.py` 常量/解压校验 | **跳过**（归 updater 域） | — | — |
| 12 | 未钉版本工具安装（choco innosetup / `pip --upgrade pip`） | **已修复** | `release.yml`：`choco install innosetup --version=6.7.1 --no-progress -y`（6.7.1 为社区 Chocolatey 源当前已发布的 6.x 最新版，已查询确认）；`ci.yml` 3 处、`release.yml` 2 处删除 `python -m pip install --upgrade pip`，改为 `--require-hashes -r requirements.lock` | `TestWorkflowHardening.test_release_pins_innosetup_version` / `test_ci_installs_from_hash_lock_without_pip_upgrade` |
| 13 | 打包白名单过宽（任意 `.exe`/`.dll`/`libmpv*`、`rglob("*.dll")`） | **已修复** | `build.py`：`is_bundled_binary` 改显式白名单（Windows：`ffmpeg.exe`/`ffprobe.exe` + `^(av|sw)[a-z0-9]+-\d+\.dll$`；POSIX：`ffmpeg`/`ffprobe` + `lib(av|sw)*.so*/.dylib`）；`is_libmpv_binary` 只认 `libmpv-2.dll`/`libmpv.dll`/`opengl32sw.dll`（POSIX `libmpv.so*`/`libmpv.dylib`）；`download_ffmpeg` 移除 `rglob("*.dll")`，按白名单复制；新增 `is_unlisted_binary` 与告警：`collect_binaries`、`collect_libmpv_binaries`（verbose）、`download_ffmpeg`、dry-run 都会打印「未在打包白名单，已忽略: <name>」 | `TestBundlingWhitelist`（正/反向断言、告警、`rglob`/`startswith` 静态回归）、`TestZipSlip.test_download_ffmpeg_copies_only_whitelisted_files`（`evil.dll`/`ffplay.exe` 被忽略并告警） |
| 14 | `make_dmg.sh` / `build_appimage.sh` usage 残留 `APP_VERSION` 环境变量说明 | **已修复** | 两个脚本 usage 删除 `APP_VERSION` 环境变量说明，改为「版本号唯一来源是 core/constants.py，不支持环境变量覆盖」；`make_dmg.sh` 补充 `MACOS_SIGN_IDENTITY`/`MACOS_NOTARY_*` 说明，`build_appimage.sh` 补充 `APPIMAGETOOL_RUNTIME` 说明 | `tests/test_pack_release.py::test_usage_documents_version_source_not_env_override`、`test_review_build.py::test_usage_removes_app_version_env_override`；bash `-n` 通过 |

### P2 — GUI #13（归本域 handling）

| 问题 | 状态 | 改动 | 测试 |
|---|---|---|---|
| excepthook 对每个未捕获异常弹一次模态框 | **已修复** | `main.py`：`build_exception_hook()` + `_PopupThrottle`（同一异常 60s 内只弹一次；任意两次弹窗至少间隔 5s；被抑制的只写 `WARNING` 日志，每次异常仍完整写 `CRITICAL` traceback；工作线程异常只写日志不跨线程弹窗；`KeyboardInterrupt` 走默认钩子） | `TestExceptionHookThrottle`（同异常去重、不同异常限频、工作线程、KeyboardInterrupt、钩子安装） |

---

## 二、验证结果

### 本域测试（offscreen）

```
$env:QT_QPA_PLATFORM='offscreen'
.venv\Scripts\python -m unittest tests.test_build_ui tests.test_build_installer \
    tests.test_pack_release tests.test_e2e_smoke tests.test_review_build -v
```

- 最终结果：**Ran 190 tests — OK**（其中新增 `test_review_build.py` 79 个用例）
- 另跑：`tests.test_gui_platform`（导入 `main.py`）、`tests.test_imports`、`tests.test_agents_docs`、`tests.test_release_notes`、`tests.test_review_regressions` → 全部 OK
- `ruff check .` → **All checks passed!**
- `bash -n packaging/linux/build_appimage.sh packaging/macos/make_dmg.sh` → 均 exit 0

### 额外实测证据

| 项 | 命令 / 方式 | 结果 |
|---|---|---|
| 锁文件生成与校验 | `python scripts/gen_requirements_lock.py --prefer-installed --verify`；`--check` | 22 包 / 106 哈希；`--verify` 通过；`--check` 与已提交文件一致 |
| 全新环境按锁安装 | 临时 venv：`pip install --require-hashes -r requirements.lock` + import 冒烟 | exit 0；PyQt6/textual/rich/PyInstaller/ruff 均可导入（`python-mpv` 需 libmpv DLL，属预期） |
| appimagetool 固定版本 | `python packaging/linux/fetch_appimagetool.py --dest tmp/appimage-tools-real`（真实网络） | 下载 15,092,216 B / 944,632 B，SHA256 校验通过；与 GitHub Release API digest 一致 |
| Inno 语法（未签名） | 本机 Inno Setup 7 对 `tmp` 副本编译 `gui-slim.iss`（`/DAPP_VERSION=9.9.9`） | `Successful compile`，验证 BOM、`[UninstallDelete]`、`#ifdef SIGNTOOL_NAME` 不生效路径 |
| Inno SignTool 接线 | 同一副本加 `/DSIGNTOOL_NAME=mediaconverter` + `/Smediaconverter=$qC:\Windows\System32\cmd.exe$q /c rem $f` | ISCC 实际调用签名工具并校验签名（桩命令返回 0 但文件无签名 → ISCC 报 `does not have a digital signature`），证明 `$q` 引号与 `SignTool` 接线正确、`$f` 生效 |
| GUI 自检 | `main.py --self-test`、`MC_GUI_SMOKE=1 python main.py`（offscreen） | 均 exit 0；`history/converter.log` mtime 未变 |
| probe_edit | offscreen 无 `--video`；`--sprites` 无 `--video` | 前者 exit 0 生成截图；后者 exit 2 并提示 |
| check_convert 数据根隔离 | offscreen 运行 | exit 0；仓库 `history/history.json` 未改写；运行期数据在 `tmp/inspect/data/` |
| 工作流 YAML | PyYAML 解析 `ci.yml` / `release.yml` / `docs.yml` | 均解析成功；步骤 env / `if` / `permissions` 结构符合预期 |
| `.gitignore` | `git check-ignore -v undefined/.pi/agent/pi-tui-image-fix.log` | 命中 `.gitignore:65:undefined/` |

> 注：验证用的临时目录（`tmp/lock-verify-venv`、`tmp/appimage-tools-real`、`tmp/iscc-sandbox`、`tmp/req-lock`、`tmp/tools`）已清理；`tmp/inspect/` 下的脚本产物保留（已 gitignore）。

---

## 三、需 lead 更新文档的点（本域不改 docs）

1. **`docs/agent-guides/build-and-release.md`**
   - 依赖安装（现 L99-100）：`requirements-dev.txt` 仍用于本地开发；**CI 改为 `pip install --require-hashes -r requirements.lock`**，升级 `requirements*.txt` 后须用 `python scripts/gen_requirements_lock.py --prefer-installed` 重新生成并提交锁文件；不再 `pip install --upgrade pip`；锁文件含传递依赖与各平台全部文件哈希，Windows 专属依赖带 `sys_platform == "win32"` 标记。
   - CI 表（现 L78）：`失败上传 history/*.log` 已删除（隐私原因，改看 job 日志）；可补一句「不上传 history/ 原始日志/JSON」。
   - AppImage（现 L50）：appimagetool 固定 `1.9.1` + SHA256，type2-runtime 固定 `20251108` + SHA256；CI 用 `packaging/linux/fetch_appimagetool.py` 下载校验，`build_appimage.sh` 通过 `APPIMAGETOOL_RUNTIME` + `--runtime-file` 内嵌固定 runtime；升级需改常量并同步 `tests/test_review_build.py`。
   - Inno（现 L61-69）：choco 安装固定 `6.7.1`；新增 `[UninstallDelete]` 清理 `{app}\tmp`（`history/` 有意保留）；可选代码签名：`WINDOWS_CERT_PFX` / `WINDOWS_CERT_PASSWORD`（+ 可选 `WINDOWS_SIGNTOOL` / `WINDOWS_TIMESTAMP_URL`）环境变量 → `SignTool`；release secrets 为 `WINDOWS_CERT_PFX_BASE64` / `WINDOWS_CERT_PASSWORD` / 可选 `WINDOWS_SIGNTOOL`。未配置时跳过并打印提示。
   - dmg（现 L51 附近）：`make_dmg.sh` 由内到外逐项签名、不再用 `--deep`；`MACOS_SIGN_IDENTITY` 存在时 hardened runtime + `packaging/macos/entitlements.plist`；`MACOS_NOTARY_KEYCHAIN_PROFILE` 或 `MACOS_NOTARY_APPLE_ID`/`MACOS_NOTARY_PASSWORD`/`MACOS_NOTARY_TEAM_ID` 齐全时 notarytool + stapler；secrets 为 `MACOS_SIGN_IDENTITY` / `MACOS_CERT_P12_BASE64` / `MACOS_CERT_PASSWORD` / `MACOS_NOTARY_*`；无证书保持 ad-hoc。
   - build.py（现 L18/L20）：新增显式打包白名单（ffmpeg/ffprobe + `av*-*.dll`/`sw*-*.dll`、libmpv 三文件名），白名单外文件告警不打包；zip 解压逐成员校验路径（防 zip-slip）；交互 EOF 按 N 取消。
   - pack_release（现 L33-39）：`--dist` 必须在项目内；归档先写 `.partial` 再原子替换。
   - 自检开关登记（现 L79 只写 `MC_GUI_SMOKE`/`MC_TUI_SMOKE`）：补 `--self-test`（等价 `MC_GUI_SMOKE=1`）的语义/退出码/安全说明（`main.py` docstring 已写全，可直接引用）。
   - 发版/签名说明：明确「真实签名需仓库 secrets + 证书，无法在无证书环境自动验证」。
2. **`docs/agent-guides/testing.md`**
   - 「运行时数据隔离」（现 L122）：除 `e2e_smoke.py` 外，`scripts/check_convert.py`、`check_edit_export.py`、`verify_features.py` 也已 `override_data_root(tmp/inspect/data)`。
   - 「真实窗口截图 / UI 冒烟」表（现 L56-66）：`probe_edit.py` 改为 `--video <样片>` 参数（`--sprites` 必须同时给 `--video`），不再依赖个人目录；字体由 `QFontDatabase.families()` 探测。
   - 用例布局表（现 L29）：`test_review_build.py` 覆盖构建/发布/供应链回归。
3. **`docs/agent-guides/platform.md`**（如涉及）：日志级别默认 `INFO`、`MEDIACONVERTER_DEBUG=1` 才 `DEBUG`；`history/converter.log` 落盘内容不再默认含 DEBUG 噪声。

---

## 四、无法自动化验证项 / 残余风险

1. **真实代码签名无法本地验证**：
   - Windows：`signtool.exe` + 真实 PFX 才能签出可验证的 Authenticode 签名；本地只验证了 Inno `SignTool` 接线与 `$q` 引号（桩命令），未用真实证书签出 `setup.exe`；`release.yml` 的 `WINDOWS_CERT_PFX_BASE64` 解码/`signtool` 定位/清理逻辑未在 GitHub Windows runner 上真实执行。
   - macOS：`codesign`（Developer ID）、`notarytool`、`stapler` 仅在 macOS + 证书/Apple 凭据下可执行；本机为 Windows，无法运行 `make_dmg.sh`，仅做了静态契约与 `bash -n`。`codesign --verify --strict` 对 PyInstaller `.app` 的通过性、entitlements 是否足够、公证结果均需在 macOS CI / 发版机上首次实测确认。首次配置 secrets 时建议先手动 `workflow_dispatch` 跑一次并核对签名/公证输出。
2. **签名密码的命令行暴露**：`signtool /p` 与 Inno `/S` 命令要求密码出现在 ISCC / signtool 进程参数中（已从脚本日志与失败输出脱敏，但同机进程列表可见）。CI runner 为临时环境，风险可接受；更严格方案是导入 PFX 到证书存储后改用 `/sha1 <thumbprint>`，或接入云端签名服务（如 Azure Trusted Signing）。`WINDOWS_CERT_PFX_BASE64` 等 secrets 仅注入对应步骤 env，未做 job 级全局暴露。
3. **依赖哈希来源**：`requirements.lock` 的 SHA256 取自 PyPI JSON API（HTTPS），与 pip-tools `--generate-hashes` 同一信任模型（信任 PyPI 传输层）；未在本地重新下载全部 106 个文件逐一复算（仅核对每个包的文件列表 100% 被哈希覆盖，且首次 `pip install --require-hashes` 在全新 venv 成功）。锁文件在 Linux/macOS 的实际安装由 CI 的 ubuntu/macOS job 首次验证（已确认每个包都有对应平台 wheel 且哈希在锁内）。
4. **appimagetool/runtime 固定值**：已用真实网络下载并 SHA256 校验通过；`build_appimage.sh` 在 runner 上实际生成 AppImage（含 `--runtime-file`）无法在 Windows 本机验证，需 Linux CI 首次跑通；升级上游时须同步 `fetch_appimagetool.py` 常量与 `tests/test_review_build.py` 锁定值。
5. **Inno Setup 版本差异**：本地为 Inno Setup 7，CI 通过 Chocolatey 固定 6.7.1（已查询 choco 源确认 6.7.1 存在）；本地 Inno 7 编译 `ChineseSimplified.isl` 时出现若干「新消息未翻译，回退英文」警告（该 `.isl` 为仓库既有文件，非本次改动引入）；6.7.1 下应无这些新消息，但需首次 release 流水线确认。旧版本 6.4.3 已不在 choco 源（报告示例值），故选用 6.7.1。
6. **`fetch_appimagetool.py` 在非 x86_64/aarch64 架构**：显式拒绝（无已核验哈希），避免回退到未校验下载。
7. **`_copy_local_ffmpeg`**：`FFMPEG_PATH` 本地复制链路仍会把源目录所有 `.dll`/`.so*`/`.dylib` 拷入本地 `ffmpeg/` 缓存（兼容共享库版 FFmpeg），但进入发布包前统一由 `is_bundled_binary` 白名单过滤并告警；不会把非白名单文件打进发布包。
8. **`pack_release.py` 原子替换**：`os.replace` 在目标被占用（Windows 上文件被其他进程打开）时仍可能失败；此时保留旧归档、清理 `.partial` 并返回明确错误（已测）。
9. **probe_edit / check_edit_export / verify_features 真实素材运行**：`probe_edit` 与 `check_convert` 已 offscreen 实跑；`check_edit_export` / `verify_features` 依赖 `tmp/demo/` 样片与 libmpv，仅做静态契约 + `ruff`，未实跑。

---

## 五、跨域仅报告（未改）

- **TUI 日志级别（P1 #8 的 TUI 侧）**：`tui/log_bridge.py:193-195` 的 `install_tui_logging()` 仍无条件把 root logger 降到 `DEBUG`（`if root.level > logging.DEBUG: root.setLevel(logging.DEBUG)`），其文件 handler 未设级别，因此 TUI 运行期间 `DEBUG` 日志仍会写入 `history/converter.log`（控制台 handler 为 `INFO`，界面不受影响）。`tui/app.py` 多处 `logger.debug(...)`（如自动更新检查失败 `:895/:912`、主题保存失败 `:183`）依赖 root 为 DEBUG 才会落盘。建议 TUI 域后续也改为「默认 INFO，`MEDIACONVERTER_DEBUG=1` 才 DEBUG」，并把这些 debug 诊断归到 debug 开关或提升为 info；`tests/test_tui_log_bridge.py` 未断言 root 必须为 DEBUG，改默认级别预计不影响既有用例。本域未改动 `tui/**`。
- **`tui.py` 自检开关**：已由 TUI 域在 docstring 登记 `MC_TUI_SMOKE=1`；本域仅在 `main.py` 侧对齐语义。CI 的打包冒烟继续使用这两个开关，未改外部驱动。
- **P2 构建 #7/#11**：归 updater 域，本域未触碰 `scripts/fetch_libmpv.py`、`core/updater*`。
- **P0 保留**：`build.py` 的 `FFMPEG_URL`/`FFMPEG_SHA256`/`FFMPEG_REQUIRE_HASH` 默认 `true` 与 `release.yml` 的固定 URL/SHA256/`FFMPEG_REQUIRE_HASH: 'true'` 原样保留，并由 `test_release_keeps_p0_ffmpeg_pins_and_asset_gates`、`TestFfmpegHashGate` 锁定。
