# MediaConverter 全面体检审计报告（窗口 1 · 只读）

- 审计日期：2026-12-27（Asia/Shanghai）
- 工作目录：`D:\音视频转换`（Git Bash：`/d/音视频转换`）
- 平台 / 解释器：Windows 10.0.26300 x64；Git Bash；`.venv/Scripts/python.exe`
- 角色：独立只读审计者；未修改源码、配置、测试、文档，未安装/升级依赖，未 commit/push/tag。
- 结论摘要：**未发现 P0**；发现 **P1 2 条、P2 4 条、P3 6 条**（共 12 条）。本地可运行门禁（ruff / mypy / unittest / docs tests / build dry-run / GUI 自检）均返回 0，但门禁存在规则集与 CI 盲区，且自检开关存在真实用户数据副作用。

---

## 1. 基线冻结

### 1.1 Git 基线

| 项 | 实测值 |
|---|---|
| `git rev-parse HEAD`（全局 base SHA） | `911e4a9f2060e9c36d6f544e91a50e09ab077995` |
| `git branch --show-current` | `main` |
| `git log -1` | `911e4a9 2026-12-26 13:03:31 +0800 chore: checkpoint existing review fixes before audit` |
| `git status --short`（开工时） | 空输出（工作区 clean，与任务给定基线一致） |
| 最近提交 | `075814e ci: 暂时停用 macOS 发版 job`、`ac40c56 fix: 回滚 Windows 保留名平台门控`、`ef8d4f7 fix: 全面审查修复（v5.7.8）` 等 |
| 仓库跟踪文件数 | 248 |

工作区无未提交受控改动，无需因污染暂停审查。

### 1.2 依赖 / 锁文件

| 文件 | 行数 | SHA256 | 现状 |
|---|---:|---|---|
| `requirements.txt` | 7 | `46b39ce1ca61449b15adb370f8552a6d312f540aa0796697bf715a7bb1e3cb36` | 直接运行依赖精确版本：`PyQt6==6.12.1`、`textual==8.2.8`、`python-mpv==1.0.8` |
| `requirements-dev.txt` | 13 | `2e77030249e6535f53c49c56a4b18168c4d5dcfc745d4705c2f5a0237279c046` | `-r requirements.txt` + `pyinstaller==6.22.3` + `ruff==0.17.6` |
| `requirements.lock` | 160 | `81df344f403af0990de7fe05aa2f42a1c389e83bc77ae9c27c6a40fb59179c13` | 22 个包、106 条 `--hash=sha256`；直接依赖版本与上两文件一致；包含 win32/darwin 环境标记 |

补充基线 SHA256：`pyproject.toml` = `d843edec76a8d3b39be065285d40ab9a3fcca78fc0e8e43dc8fa8e6c2c1114f3`，`ruff.toml` = `66a374ed4cc2c91b656fd43932845b71d6ffb12e468994a491901fa8643a8700`，`AGENTS.md` = `c75816ebd479930311e0b24d564a70c61696303798d6a3469fbaca77e92c8156`。`pip check` → `No broken requirements found.`

### 1.3 最终排除清单（未做源码逐行审查）

- 仓库内部件：`.git/`、`.venv/`、`__pycache__/`、`.mypy_cache/`、`.ruff_cache/`、`node_modules/`、`dist/`、`dist-release/`、`build/`、`MediaConverter*/`、`ffmpeg/`、`libmpv/`（二进制/运行库；仅检查脚本与打包引用）、`history/`、`tmp/`、`undefined/`（`.gitignore` 忽略）、`*.log`、其他大体积二进制/媒体文件。
- 根目录被忽略且非源码：`ffmpeg-20261219-201412.log`、`undefined/`、`tmp/`、`history/`。
- `tests/` 在范围内；`docs/`（含 `docs/reviews/`、截图）在范围内；`packaging/`、`installer/`、`.github/` 脚本/文本在范围内。

---

## 2. 项目地图

### 2.1 入口与装配关系

- **GUI 入口 `main.py`**：先看 `MC_GUI_SMOKE=1` / `--self-test` 直接走 `gui_smoke_test()`（不建窗口）；正常路径先 `install_exception_hooks()`（`sys.excepthook` / `threading.excepthook` / `qInstallMessageHandler`）→ `configure_logging(history_dir())` → `QApplication` → `configure_application()`（Linux desktopFileName、非 Windows Fusion、图标）→ `ThemeManager` 加载 QSS → `MainWindow`。只 import `core` + `gui`。
- **TUI 入口 `tui.py`**：`_prepare_stdio()` UTF-8 → 在 import App 前 `set_console_enabled(False)` + `install_tui_logging()` → `configure_language()` → `_cleanup_stale_runtime()` → 若 `MC_TUI_SMOKE=1` 做无头 `App.run_test()` → 否则 `MediaConverterTUI().run()`。只 import `core` + `tui`。
- **分层边界（静态核对）**：`core/` 无 Qt / Textual / gui / tui 顶层 import；`gui/` 与 `tui/` 互不 import；`gui/` 只通过 `core/` 共享业务；`tests/` 横跨全部层。
- **共享契约**：
  - `core/paths.py`：`data_root()` 三级回落（程序目录 → 用户数据目录 → 进程独占私有临时目录 0700）；所有历史/日志/临时文件必须经 `history_dir()` / `tmp_dir()`；`extended_path()` 仅底层 I/O 使用。
  - `core/platform_compat.py`：平台标志、`no_window_kwargs()` / `detached_kwargs()` / `updater_launch_kwargs()` / `open_path()` / `shell_join()` / `path_sep()` / 字体栈 / 系统语言 / 包管理器 / libmpv 文件名；业务代码不得散落平台判断。
  - `core/atomic.py`：`atomic_write_text()`、`read_json_limited()`（4 MiB/深度 32/拒 NaN/Infinity）、`file_lock()`（线程锁 + OS 跨进程锁，总等待预算）。
  - `core/options.py::ConvertOptions`：dataclass 字段赋值统一 sanitizer 收敛（尺寸/质量/码率/编码器/时间）；`options_builder.merge_options()` 与 `EditModel` 共存。
  - GUI 主题：`ThemeManager` / `gui/styles/material.qss` 的 `{token}` 占位符；`gui/design.py` 间距/高度/断点；`gui/theme.py` 负责 QSS/图标缓存与 `.theme_pref`。
  - TUI i18n：`t('中文', 'English')` 成对文案；`tui/log_bridge.py` 控制台闸门；`Events` → `App._post()` → `call_from_thread`。
  - 线程/并发契约：GUI `MediaWorker` 业务完成信号叫 `done`，生命周期只用原生 `finished`；`WorkerRegistry` 统一 `stop/retire/park/release/wait_pending`；`ConversionQueue` 线程池（批量和 GUI 默认 2）+ `owner` 作用域取消；同一 `MediaConverter` 上用 `_process_lock` / `_reserve_output` / `reset_cancellation()` 代际；TUI 后台任务全部 `@work(thread=True)`，UI 更新只能经 `_post/call_from_thread`；`_post` 按 kind 100ms 节流并持锁。

### 2.2 模块地图（含风险备注）

| 模块路径 | 职责 | 入口 | 依赖方向 | 共享契约 | 风险备注 |
|---|---|---|---|---|---|
| `core/`（31 个 .py） | 纯业务层：转换引擎 `converter.py`、探测 `probe.py`/`ffmpeg.py`、命令构建 `command_builder.py`/`options*.py`、队列 `queue.py`、编辑/导出 `edit.py`/`export_plan.py`/`sequence*.py`、更新 `updater.py`/`updater_script.py`、数据 `atomic.py`/`paths.py`/`history.py`/`app_settings.py`/`presets.py`、平台 `platform_compat.py`、工具 `analysis.py`/`sprites.py`/`proxy*.py`/`preview_*`/`validators.py` 等 | 由 `main.py`/`tui.py`/GUI/TUI 导入；无 CLI 入口 | 仅 stdlib；不依赖 PyQt6/textual/gui/tui | `MediaConverter` API、`ConvertOptions`、`ExportPlan`、`Sequence`、`GPUStatus`、`set_callbacks/reset_callbacks(owner)`、`paths`/`atomic`/`platform_compat` | 大文件热点：`converter.py` 1970 行、`updater.py` 1359、`ffmpeg.py` 1168、`export_plan.py` 697、`probe.py` 642；并发/取消/临时输出是核心风险面；F-001/F-003/F-004/F-009 均落此层 |
| `gui/`（55 个 .py） | PyQt6 GUI：主窗口、转换页（3 个媒体类型实例）、剪辑页（5 个控制器）、批量页、设置页、历史页、弹窗、控件、QThread worker、主题/设计/动效 | `main.py` → `gui.main_window.MainWindow`；页面通过 `gui/` 内部信号路由 | 依赖 `core/` + PyQt6；不依赖 `tui/` | `MediaWorker.done`/`finished`、`WorkerRegistry`、`ThemeManager` token/QSS、`AppSettings`、`Sidebar.route_changed`、`ParamPanel.apply_options/get_options`、`escape_rich_text` | 大文件热点：`edit_page.py` 2317、`param_panel.py` 1432、`main_window.py` 1272、`convert_page.py` 1227、`timeline.py` 1184；GUI 变更频繁；F-002/F-003/F-004/F-005/F-011/F-012 |
| `tui/`（9 个 .py） | Textual 终端界面：`app.py`（布局/快捷键/线程投递）、`worker.py`（初始化/探测/转换/批量/命令预览/选项）、`log_bridge.py`（日志闸门）、`modals_*`、`i18n.py`、`ui_helpers.py` | `tui.py` → `tui.app.MediaConverterTUI` | 依赖 `core/` + textual；不依赖 `gui/`/PyQt6 | `t('中文','English')`、`Events`、`ConvertRequest`/`build_options`、`@work(thread=True)` + `call_from_thread`、控制台闸门 | 大文件热点：`app.py` 2558、`worker.py` 1863；历史审查 README 记录「TUI app/worker 未拆分」仍成立；F-002 的 TUI 自检副作用 |
| `scripts/`（16 个脚本） | 开发/打包/发版/验证/截图/真实 FFmpeg 冒烟：`gen_requirements_lock.py`、`fetch_libmpv.py`、`e2e_smoke.py`、`e2e_sequence_smoke.py`、`release_notes.py`、`verify_release.py`、`check_*`/`capture_*`/`probe_*`/`mpv_smoke.py` | 各脚本 `python scripts/xxx.py` | 多数 stdlib + 少量 `core`（constants/paths/updater）；不被应用 import | 数据根隔离约定（`override_data_root`）、锁文件生成、固定 SHA256、冒烟返回码 | `e2e_*`/`mpv_smoke` 需真实 FFmpeg/libmpv，不进 CI；`gen_requirements_lock --check` 未接入 CI（F-006）；无 TODO/FIXME |
| `packaging/`（6 个文件） | 跨平台打包辅助：`gen_icon.py`（PNG/icns）、`linux/build_appimage.sh`、`linux/fetch_appimagetool.py`（固定版本+SHA256）、`linux/mediaconverter.desktop`、`macos/make_dmg.sh`、`macos/entitlements.plist` | `build.py`/`.github/workflows` 调用 | 依赖 Python/PyQt6（仅 gen_icon）、bash/平台工具；不依赖应用运行时 | 版本号唯一来源 `core/constants.py`、固定下载哈希、`set -euo pipefail`、LF/BOM | 脚本平台工具需实机验证；构建脚本逻辑通过静态契约测试 |
| `installer/`（6 个文件） | Windows Inno Setup 脚本：`common.iss` + `gui/tui-full/slim.iss` + 中文语言文件 | `build_installer.py`（ISCC） | Windows/Inno Setup；不被应用 import | `common.iss` UTF-8 BOM、4 个独立 AppId、`{app}\tmp` 卸载清理、`SignTool` 可选 | 本机未编译 ISCC（只读约束）；静态 BOM/编码测试覆盖 |
| `.github/`（4 个文件） | `ci.yml`（windows/ubuntu/macos 测试、打包自检）、`docs.yml`（md 变更跑文档/仓库卫生测试）、`release.yml`（tag/手动发版、资产校验、签名/公证 secrets）、`dependabot.yml` | GitHub Actions | 只读仓库 + 可选 secrets；不参与应用运行 | 最小 permissions、action 40 位 SHA 钉版、`requirements.lock --require-hashes`、`MC_GUI_SMOKE`/`MC_TUI_SMOKE`、release 资产断言 | F-006（Dependabot 与 lock 脱节）、F-007/F-008（CI 规则集与 mypy 缺口）、F-002（打包冒烟写产品目录） |
| 根入口：`main.py` / `tui.py` / `build.py` / `pack_release.py` / `build_installer.py` | GUI/TUI 启动入口；PyInstaller 参数与二进制白名单；发布归档；Inno 安装包 | 命令行 / PyInstaller `--name` | `main.py` → core+gui；`tui.py` → core+tui；构建脚本 → stdlib+core.constants/platform_compat | 自检开关、异常钩子、版本唯一来源、zip/tar `arcname` 用 `/`、`--dist` 限制项目内、原子 `.partial` 归档 | `main.py` 自检写用户数据（F-002）；构建脚本较大（`build.py` 41 KB）且有版本资源写入副作用（见 §5） |
| `tests/`（77 个跟踪文件，73 个 `test_*.py`） | unittest 全量回归：core / GUI / TUI / 打包 / 构建 / 文档契约 / 审查回归；`fakes.py`、`isolation.py`、`platform_fixtures.py` | `python -m unittest discover tests` | 测试代码可 import 全部层；产品代码不依赖 tests | `temp_data_root()` 隔离 `history/`/`tmp/`、`windows_platform()/posix_platform()` 平台夹具、共享 TUI `AppHost` 会话、OSS 静态分层断言 | 2533 用例/20 skipped；F-011 测试缺口；自检只 mock 未验证真实无副作用 |
| `docs/`（23 个跟踪文件） | 用户文档 `README.md`/`CHANGELOG.md`/`docs/CONTRIBUTING.md`；Agent 路由文档 `AGENTS.md`、`core/gui/tui/Agent.md`、`docs/agent-guides/*.md`；历史审查 `docs/reviews/2026-12-21-audit*.md`；截图 | 人 / AI 按 `Context Routing` 读取 | 文档引用代码符号与测试；`test_agents_docs` 校验根文档 4 段 ≤200 行及链接存在 | AGENTS 根 ≤200 行；模块知识落 `Agent.md`/guides；测试文件名、平台夹具、运行时数据边界 | 根 `AGENTS.md` 61 行（通过）；`build-and-release.md:65` 与当前 release.yml 资产断言不一致（F-010）；历史审查文档是上下文，不作为现行结论 |

### 2.3 高风险热点证据

- **大文件**（`wc -l`）：`tui/app.py` 2558、`gui/pages/edit_page.py` 2317、`core/converter.py` 1970、`tui/worker.py` 1863、`gui/widgets/param_panel.py` 1432、`core/updater.py` 1359、`gui/main_window.py` 1272、`gui/pages/convert_page.py` 1227、`gui/widgets/timeline.py` 1184、`core/ffmpeg.py` 1168、`tui/modals_update.py` 964。
- **高频改动**（最近 30 个提交的 production 路径 churn）：`core/constants.py` 22（多为版本号）、`gui/main_window.py` 17、`gui/pages/convert_page.py` 15、`tui/app.py` 14、`gui/widgets/param_panel.py` 12、`gui/widgets/sidebar.py` 10、`core/converter.py` 10、`core/command_builder.py` 10、`tui/worker.py` 9、`gui/theme.py` 9、`gui/styles/material.qss` 9、`gui/dialogs/batch_dialog.py` 9、`core/probe.py` 9、`core/ffmpeg.py` 9。
- **TODO/FIXME/HACK**：源码/文档扫描 0 条（排除 `mktemp` 模板 `XXXXXX` 的误命中）；未发现待办标记密集区。
- **异常处理**：无裸 `except:`；`core/gui/tui` 共 42 处 `noqa: BLE001` 宽泛捕获，均带注释且集中在回调隔离、QThread/子进程边界、子进程/JSON 容错；未扫描到无注释的裸 `except Exception`。这降低 UI 崩溃但需注意不要吞掉真实失败（如 F-001 的失败判定被兼容分支放宽）。
- **测试与隔离**：全量测试 2533 项通过（20 skipped 均为 Windows 无符号链接权限/POSIX 权限语义）；测试隔离夹具有效——运行后 `history/history.json` 等 mtime 未变；但 `main.py --self-test` 本身改写了 `history/.theme_pref`（F-002）。

---

## 3. 门禁现状

### 3.1 项目约定（区分强制执行与文档声称）

| # | 约定 | 强制来源 | 说明 |
|---|---|---|---|
| 1 | `ruff check .` 通过；规则集 `select = ["E9","F63","F7","F82"]` | **CI / 工具强制**（`ci.yml` lint job，Windows+Ubuntu；锁版本 `ruff==0.17.6`） | 仅语法/未定义名/作用域错误类；不检查 F401/F841 等（见 F-007） |
| 2 | 全量 `python -m unittest discover tests` 通过 | **CI / 工具强制**（`ci.yml` test job 三平台；`release.yml` test job Windows+Ubuntu） | 本地必须 `QT_QPA_PLATFORM=offscreen`；跨平台以 ubuntu/macOS job 为准（发版测试矩阵暂不含 macOS） |
| 3 | `python build.py --ui both --variant both --dry-run` | **CI 强制**（`ci.yml` test/package；`release.yml` test） | 只打印 PyInstaller 参数；本次发现会在 `build/` 写版本资源文件（ignored） |
| 4 | `pip install --require-hashes -r requirements.lock` | **CI 强制**（`ci.yml` / `release.yml` 所有安装步骤） | 锁文件 22 包 106 哈希；`requirements*.txt` 升级后需重新生成 lock；`gen_requirements_lock.py --check` **未接入 CI**（F-006） |
| 5 | 文档契约（AGENTS ≤200 行、4 段顺序、链接、Release notes） | **CI 部分强制**（`docs.yml` 仅 md/.gitignore 变更触发） | 跑 `test_agents_docs`、`test_release_notes`、`test_review_build`；普通代码 PR 由 `ci.yml` 全量测试覆盖 |
| 6 | `mypy` 类型检查（`pyproject.toml` 配 `files=["core"]`、`check_untyped_defs` 等） | **仅文档 / 本地配置，CI 未运行** | `AGENTS.md` Essential Commands 只列 ruff + unittest；CI `ci.yml`/`release.yml`/`docs.yml` 均无 mypy 步骤（F-008） |
| 7 | 发版 tag 必须等于 `v<APP_VERSION>`；Release 资产断言（4 zip / 4 setup / 2 tar.gz / 1 AppImage；macOS 暂停时无 dmg） | **CI 强制**（`release.yml` `version` job / `release-assets` job） | 文档 `build-and-release.md:65` 仍写旧断言（F-010） |
| 8 | 平台专有调用统一走 `core/platform_compat.py` | **文档约定 + 部分静态测试**（`test_tui_layers`、平台夹具；无全局 AST 门禁） | `core/ffmpeg_setup.py:485-492` 直接构造 `creationflags`（F-009）；未发现业务层 `.startfile`/`xdg-open`/`where`/`ffmpeg.exe` 裸用 |
| 9 | TUI 分层 / 零 `print` / 文案成对 / 控制台闸门顺序 | **CI / 工具强制**（`test_tui_layers.py` 在 unittest 全量中） | 通过；TUI `worker.py`/`app.py` 模块边界和入口顺序有 AST 断言 |
| 10 | 不硬编码颜色、异常具体类型、不写项目外文件、文档同步 | **文档约定 + 部分测试/人工复核** | `material.qss` 全部 `{token}`（已 grep 无硬编码 #hex）；无裸 `except:`；但自检/脚本存在绕过（F-002 等） |

### 3.2 实际门禁命令与结果

| 检查 | 实际命令（环境） | 结果 | 归类 |
|---|---|---|---|
| 基线核对 | `git rev-parse HEAD`；`git branch --show-current`；`git status --short`；`git diff --check` | HEAD=`911e4a9f…`、`main`、status 空、diff-check 无输出（exit 0） | 通过 |
| 静态检查 | `.venv/Scripts/python.exe -m ruff check . --no-cache` | `All checks passed!`（exit 0） | 通过 |
| 类型检查（仅 core） | `PYTHONDONTWRITEBYTECODE=1 .venv/Scripts/python.exe -B -m mypy --no-incremental --cache-dir=tmp/.mypy_audit` | `Success: no issues found in 31 source files`（exit 0）；mypy 配置只含 `core` | 通过（非 CI 门禁） |
| 全量测试 | `PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PYTHONIOENCODING=utf-8 QT_QPA_PLATFORM=offscreen MEDIACONVERTER_NO_UPDATE_CHECK=1 .venv/Scripts/python.exe -B -m unittest discover tests -v > tmp/audit_unittest.log 2>&1` | `Ran 2533 tests in 99.847s` / `OK (skipped=20)`（exit 0；失败/错误 0；20 项为符号链接权限 16 项 + POSIX 权限语义 4 项） | 通过 |
| 文档契约 | `.venv/Scripts/python.exe -m unittest tests.test_agents_docs tests.test_release_notes -v` | `Ran 18 tests in 0.040s` / `OK`（exit 0） | 通过 |
| 打包参数自检 | `PYTHONDONTWRITEBYTECODE=1 .venv/Scripts/python.exe -B build.py --ui both --variant both --dry-run` | exit 0；打印 4 组 PyInstaller 参数；副作用：写入 ignored `build/MediaConverter*-version.txt`（4 个） | 通过（有 ignored 副作用） |
| GUI 自检开关 | `PYTHONDONTWRITEBYTECODE=1 QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -B main.py --self-test` | exit 0；副作用：`history/.theme_pref` mtime 更新为 2026-12-27 12:30:13（F-002） | 通过（有用户数据副作用） |
| 依赖一致性 | `.venv/Scripts/pip check` | `No broken requirements found.` | 通过 |
| 扩展 ruff 盲区扫描（非门禁） | `.venv/Scripts/python.exe -m ruff check core gui tui scripts packaging main.py tui.py build.py pack_release.py build_installer.py --select F401,F841,F811,F821,F822,F823 --no-cache --output-format concise` | 生产代码 **18 errors**（全部 F401/F841，见 F-007）；含 tests 时 56 errors | 失败（门禁外规则） |
| 未运行 | `scripts/e2e_smoke.py`、`scripts/e2e_sequence_smoke.py --sweep`、`scripts/mpv_smoke.py --lib-dir libmpv`、真实 ISCC/AppImage/dmg、远端 GitHub Actions | 未运行：需要真实 FFmpeg/libmpv/打包工具或网络，并会生成 ignored 运行时数据；超出本轮只读抽样范围 | 未覆盖 |

### 3.3 门禁可信度判断

- **CI 能拦住的**：语法错误、未定义名称（ruff E9/F7/F82 等）、全量单测失败（三平台，排除仅文档变更时）、`build.py` dry-run 参数崩溃、依赖安装哈希错误、`docs.yml` 覆盖的文档/发布说明契约、发版 tag 与 `APP_VERSION` 不一致、发版资产数量不符/SHA256SUMS 缺失。
- **只有文档约定 / 根本没拦的**：
  - ruff 不启用 F401/F841/F811/F821 之外的风格与死代码规则；生产代码已有 18 处未使用导入/变量（F-007）。
  - mypy 配置存在且本地通过，但 CI 不执行，且只检查 `core`（F-008）。
  - Dependabot 升级 `requirements*.txt` 不会自动改 `requirements.lock`，CI 仍按旧 lock 安装且不跑 `--check`，依赖升级可在「CI 绿」下实际未测试/未生效（F-006）。
  - 自检开关的「不写用户数据」只是 docstring 与 mock 测试断言；真实自检会写 `.theme_pref`/日志/清理 tmp（F-002），CI 打包冒烟反而依赖它。
  - 平台兼容护栏无全局 AST 检查，`ffmpeg_setup.py` 直接构造 Windows 子进程标志（F-009）。
  - 畸形预设 / GUI 更新包 UI 线程哈希 / 旧分段 glob / 富文本转义等边界无回归门禁（F-003/F-004/F-005/F-012）。
- **特别说明**：`ci.yml` 的 `paths-ignore` 让仅改 `**.md`/`docs/**`/`.gitignore` 的 PR 不跑主 CI，改由 `docs.yml` 只跑 3 个测试模块；这是有意设计（避免文档 PR 跑全量），但意味着文档/配置型回归覆盖窄于全量 unittest。

---

## 4. 发现表初稿

表头固定如下；`证据` 列标注「已证实 / 疑似 / 需人工确认」。级别：P0 阻断/高概率数据损坏或安全；P1 明确缺陷或高风险违规；P2 中等/可维护性/测试缺口；P3 观察项/待确认。初始状态均为“待处理”，当前状态见各行与 §8 修复与复核记录。

| ID | 级别(P0-P3) | 类别 | 位置 | 证据 | 影响 | 最小修复目标 | 置信度 | 需人工确认 | 状态 |
|---|---|---|---|---|---|---|---|---|---|
| F-001 | P1 | 错误处理 | `core/converter.py:1534-1537`、`core/converter.py:1551-1565` | 已证实：`_run_ffmpeg` 对 `returncode==0` 且 `state=='missing'` 的临时输出（`temp_path` 不存在）走 `else` 分支只删临时文件后继续；随后 `os.path.getsize(output_file)` 失败仅 warning，仍打印“转换成功”、`keep_output=True`、`_record_history(...)` 并返回 `True`。`tests/test_converter_core.py:281-292` 用不写文件的 mock 进程把该行为固定为成功。 | FFmpeg 以 rc=0 异常退出/未生成任何输出（如异常构建、空命令、被替换的 ffmpeg 包装器）时，UI/历史/上层队列记为成功且指向不存在的文件，违背“空输出必须失败”的保护目标；用户可能以为已得到成品。 | 把 `state != 'ok'`（至少 `missing`）视为失败并走 `_report_failure`/清理/不写历史；测试桩改为真实写入临时输出（或显式让 `on_wait` 写 `cmd[-1]`），补 rc=0 无产物的失败回归。 | 高 | 否 — 代码与测试锁定已证实 | 已关闭（批次 1 · 窗口 3 复核通过） |
| F-002 | P1 | 安全/配置（自检副作用） | `main.py:277-294`、`gui/theme.py:525-532,572-581,608-615`、`tui.py:100-112`、`tui/log_bridge.py:221-238` | 已证实（GUI 实测 + TUI 代码路径）：`main.py:281,291-292` 自检 `gui_smoke_test()` 创建 `ThemeManager` 并 `load_theme()` → `_ensure_icons()` 写 `history/.icons/<theme>`、`_save_pref()` 写 `history/.theme_pref`；本次 `main.py --self-test` 后 `history/.theme_pref` mtime 变为 12:30:13。TUI 自检在 `if MC_TUI_SMOKE`（`tui.py:117`）之前已执行 `install_tui_logging()`（打开/创建 `history/converter.log`）与 `_cleanup_stale_runtime()`（删除超龄 `tmp/subs`、`tmp/sprites`）。`docs/agent-guides/build-and-release.md:90` 与 `main.py:15-17,280` 明文声称“不写用户数据”。 | 自检/打包冒烟在用户目录或打包产物内创建/修改 `history/.theme_pref`、`.icons`、`converter.log`，并可能删除用户超龄临时文件；`ci.yml` package job 在 `MediaConverter-slim/` 内运行冒烟后上传整个目录，会把运行时 `history/` 带进 artifact；违反自检契约与最小副作用原则。 | 自检分支在任何用户数据/日志初始化之前执行（TUI 把自检判断提升到 install logging/cleanup 之前，或在 smoke 模式下跳过落盘/清理），并给 `ThemeManager` 提供不落盘/内存渲染模式；为 GUI/TUI 自检补“运行后数据根无新增/变更/删除”的真实测试。 | 高 | 否 — GUI 已实测；TUI 为确定代码路径 | 已关闭（批次 1 · 窗口 3 复核通过） |
| F-003 | P2 | 错误处理 | `gui/widgets/param_panel.py:1217-1219,1257-1268`；`core/presets.py:56-87,90-105` | 已证实：`_normalize_preset` 只用 `options_to_dict` 过滤未知键/空值，不校验 known 字段类型；`ParamPanel.apply_options` 直接 `spin_quality.setValue(q)`、`spin_crop_w.setValue(cw)` 等。本地 offscreen 实测 `ParamPanel.apply_options({'quality':'high'})` / `{'crop_w':'abc'}` / `{'quality':23.5}` 全部抛 `TypeError: setValue(self, val: int, ...)`；导入一个 options 含非数值类型的预设文件即可触发。 | 导入损坏/恶意 JSON 预设后点击“应用”会在 Qt 槽抛出未捕获异常（有全局钩子时写日志并弹框；否则可能终止进程），预设无法应用，属于非法输入验证缺口。 | `_normalize_preset`/`_clean_preset_options` 对 `ConvertOptions` 字段做类型收敛（可复用 `core.options` 的 sanitizer 或逐字段 `int/float/str/bool` 白名单），`apply_options` 侧再防御性忽略非法值；补畸形预设导入+应用回归测试。 | 高 | 否 — 本地复现 | 已关闭（批次 2 · 窗口 3 复核通过） |
| F-004 | P2 | 错误处理 / 数据一致性 | `gui/workers/edit_export_worker.py:52-67`；`core/converter.py:804-836` | 已证实（且历史审查 `docs/reviews/2026-12-21-audit-converter.md:123` 已记录为残余风险）：`_promote_segments` 只把本次临时分段改名到 `final_prefixNNN`，不删除上次多余的 `_part_NNN`；`EditExportWorker` 成功后仍用 `directory.glob(f'{prefix}*{suffix}')` 收集结果，因此旧分段会被计入本次 `segments_ready`/`last_segments` 与界面“已分段导出 N 段”。 | 再次导出到同一目录且分段数减少时，旧分段混入结果，UI/调用方误以为本次生成了更多文件；旧片段文件可能被误当成本次输出打开或继续处理。 | 由 `run_command`/`_promote_segments` 返回“本次真正改名”的路径列表并沿 `EditExportWorker` 传递；不要用 glob 推断本次产物。是否清理旧分段应作为显式策略（提示/确认或仅清单展示），不要误删用户既有文件。 | 高 | 否 — 代码与历史文档已证实 | 已关闭（批次 2 · 窗口 3 复核通过） |
| F-005 | P2 | 性能 | `gui/dialogs/update_dialog.py:292-307`；`core/updater.py:544-555`；`core/updater_script.py:771-780`；对照 `tui/modals_update.py:694-701` | 已证实（代码）：GUI 下载完成槽 `_on_downloaded` 在 UI 线程调 `_use_package(..., already_saved=False)` → `UpdateSettings.remember_download(version, path)`，`sha256` 为空时在 `core/updater.py:551-556` 同步 `file_sha256()` 整包哈希；TUI 已在后台下载线程算好 `sha256`（`tui/modals_update.py:695-701`）再回传。另有 GUI/TUI 的 `_apply_now` 都同步 `apply_update`（`updater_script.py:771-780` 再次整包哈希）后才启动更新器。 | 更新包通常 80–110 MB，GUI 在下载完成/点击立即更新时整文件 SHA256 阻塞主线程，界面短暂无响应（慢盘/网络盘更明显）；与 TUI 已修复的 P1 #4 行为不一致。 | 下载 worker 在后台计算 SHA256 并随 `downloaded` 信号回传，GUI `remember_download` 直接使用；apply 前重复哈希也移到后台/由更新器脚本完成或仅在必要时做（保持 fail-closed），避免 UI 线程整包读盘。 | 高 | 否 — 代码路径确认 | 已关闭（批次 2 · 窗口 3 复核通过） |
| F-006 | P2 | 依赖 / CI | `.github/dependabot.yml:1-19`；`.github/workflows/ci.yml:71-77,120-130,190-200`；`scripts/gen_requirements_lock.py:27-38`；`docs/agent-guides/build-and-release.md:87` | 已证实：Dependabot 只更新 `requirements.txt` / `requirements-dev.txt`（注释也承认“升级 PR 会改动这里，合并前请本地跑测试”），CI 所有安装只执行 `pip install --require-hashes -r requirements.lock`，workflow 中无 `gen_requirements_lock.py --check` 或 lock 与 txt 一致性校验。 | Dependabot 升级 PR 可能改了直接依赖声明但 CI 仍装旧 lock、显示绿色；实际生产/发版用旧版本，或 lock 与 requirements 长期漂移；传递依赖升级无自动视野。风险为“门禁看似绿但测试的不是提交的依赖声明”。 | 在 CI 增加锁文件新鲜度/一致性检查（离线解析/比较 `requirements*.txt` 与 lock 或运行 `scripts/gen_requirements_lock.py --check`，网络不允许时至少比较直接 pin 与 lock 版本），或在 Dependabot 流程中强制重新生成 lock 并在 PR 校验；同步更新文档。 | 高 | 否 — 配置与命令已证实 | 已关闭（批次 2 · 窗口 3 复核通过） |
| F-007 | P3 | CI / 可维护性（重复/死代码） | `ruff.toml:30-31`；`core/converter.py:2,1331`；`gui/workers/edit_export_worker.py:11`；`gui/widgets/timeline.py:350`；`gui/dialogs/batch_dialog.py:12-15`；`gui/main_window.py:16,18`；`gui/widgets/param_panel.py:22,27` 等 | 已证实：`ruff.toml` 仅选 E9/F63/F7/F82；执行 `ruff check core gui tui scripts packaging main.py tui.py build.py pack_release.py build_installer.py --select F401,F841,F811,F821,F822,F823 --no-cache` 报 18 errors（生产：`core/converter.py:2` 未使用 `json`、`:1331` 未使用 `snapshot`、`gui/workers/edit_export_worker.py:11` 未使用 `os`、`gui/widgets/timeline.py:350` 未使用 `clip`，以及多处未使用导入）；包含 tests 时 56 errors。 | 未使用导入/变量长期累积，掩盖死代码和拆分后遗留（如 `converter.py` 的 `snapshot` 是旧清理逻辑残留），降低可读性；CI 对这类回归完全无感。 | 清理 18 处生产死导入/死变量（同时核对 `# noqa: F401` 是否确为 patch 目标），逐步把 F401/F841 纳入 CI 或至少对新增文件启用；对应更新测试。 | 高 | 否 — ruff 实测 | 已关闭（批次 3 · 窗口 3 复核通过） |
| F-008 | P3 | CI / 可维护性 | `pyproject.toml:1-8`；`.github/workflows/ci.yml:47-80`；`.github/workflows/release.yml`（无 mypy）；`AGENTS.md:13-32`；`docs/CONTRIBUTING.md:50` | 已证实：`pyproject.toml` 配置 mypy（`python_version=3.12`、`files=["core"]`、`check_untyped_defs/no_implicit_optional/warn_unused_ignores`），本地 `mypy --no-incremental` 通过（31 files）；workflow 全文 grep 无 `mypy`，AGENTS Essential Commands 也未要求，且配置只检查 core，gui/tui/scripts 不在范围。 | 类型契约只靠本地自觉，CI 不会拦类型回归；文档让使用者以为 mypy 是项目门禁，实际并非强制；核心之外 0 类型检查。 | 决策并落地：要么在 CI 增加 `mypy`（可先保持 files=["core"]，逐步扩展），要么在文档明确“仅本地可选、非门禁”并移除误导；若保留门禁，补 AGENTS 命令。 | 高 | 否 — 配置/CI grep 已证实 | 已关闭（批次 3 · 窗口 3 复核通过） |
| F-009 | P3 | 分层边界（平台兼容护栏） | `core/ffmpeg_setup.py:485-492`；`AGENTS.md:39`；`docs/agent-guides/platform.md:3,11-13` | 已证实：`_winget_launch_kwargs()` 在业务模块里直接 `int(getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))` 并拼 `creationflags`，而不是调用 `platform_compat` 提供的启动参数构造器（当前 `platform_compat` 只提供 `no_window_kwargs`、`detached_kwargs`、`updater_launch_kwargs`，没有“新进程组 + no window”通用 helper）。 | 违反“平台专有调用只能走 core/platform_compat.py”的硬约束；未来 Windows 常量/策略调整需要在业务模块同步，容易出现平台差异散落（POSIX 分支已由 `pc.IS_WINDOWS` 包住，当前行为正确、风险较低）。 | 在 `platform_compat.py` 增加明确的 helper（如 `no_window_new_process_group_kwargs()` 或复用参数化 `updater_launch_kwargs`），`ffmpeg_setup` 只组合兼容层返回值；补对应平台夹具测试。 | 高 | 否 — 代码静态核对 | 已关闭（批次 3 · 窗口 3 复核通过） |
| F-010 | P3 | 文档与 AI 上下文 | `docs/agent-guides/build-and-release.md:65` 对照 `:104-106`；`.github/workflows/release.yml:530-535` | 已证实：文档第 65 行仍写 release 资产断言“4 个 zip / 4 个 setup / 1 个 AppImage / 1 个 dmg / 3 个 tar.gz”；同一文档第 104-106 行说明当前为 4 zip / 4 setup / 2 tar.gz / 1 AppImage 且 macOS 发版暂停；`release.yml:530-535` 实际 `require_count` 是 zip 4 / setup 4 / tar.gz 2 / AppImage 1（无 dmg 断言）。 | 维护者按第 65 行恢复/修改发布流程时可能把资产数量断言改错（例如恢复 3 tar.gz / 1 dmg 而 macOS job 仍停用，导致发版失败）；AI 上下文出现互相矛盾指令。 | 统一第 65 行为当前生效断言（或删掉具体数字改为“见 `release.yml` 断言”），并在恢复 macOS 时同步三处（文档 65、104-106、README 平台说明）。 | 高 | 否 — 原文对照 | 已关闭（批次 3 · 窗口 3 复核通过） |
| F-011 | P3 | 测试 | `tests/test_converter_core.py:281-292`；`tests/test_param_panel.py:16-35`；`tests/test_gui_update_dialogs.py:226-239`；`tests/test_review_build.py:1116-1143`；`tests/test_review_tui.py:1225-1233` | 已证实（测试内容静态核对 + 全量运行）：①`test_run_ffmpeg_success` 用不写文件的 mock 进程断言 `True`，把 F-001 固定为期望行为；②`test_param_panel` 只喂合法值，无畸形预设 values 用例；③GUI 更新测试 `test_download_progress_and_success` 仅 3 字节假包、未断言 SHA256 计算线程；④`TestGuiSmokeSemantics` 只断言 docstring 含“不写用户数据”并 mock 掉 `gui_smoke_test`，未验证真实自检无副作用；`test_review_tui` 明确要求 `_cleanup_stale_runtime()` 在 smoke gate 之前（实际把副作用合法化）。 | 关键缺陷被测试反向固定或没有回归，未来修复 F-001/F-002/F-003/F-004/F-005 会缺少防线，且 CI 绿色不能代表边界行为正确。 | 更新上述测试期望并新增：rc=0 无产物失败、畸形预设导入/应用、分段复用旧文件不混入、GUI 更新包哈希在非 UI 线程、自检前后数据根无变化（可重定向 `data_root` 到临时目录断言无文件写入/删除）等回归。 | 高 | 否 — 测试文件内容已证实 | 已关闭（批次 3 · 窗口 3 复核通过） |
| F-012 | P3 | 安全（UI 富文本） | `gui/widgets/param_panel.py:783,785`；`gui/widgets/history_table.py:180` | 疑似：`param_panel.py:783` `QMessageBox.warning(..., f"无法导出预设：{exc}")` 与 `:785` `QMessageBox.information(..., f"已导出到：\n{target}")` 未调用 `escape_rich_text` / 未设 PlainText；Qt 静态 `QMessageBox` 默认 AutoText 会解析 `<...>`。`history_table.py:180` `item.setToolTip(rec.get('file',''))` 也未转义（历史文件路径是用户可控）。同项目其余多处已用 `escape_rich_text` / `PlainText`；POSIX 文件名可含 `<`、`>`，Windows 非法字符限制降低触发面。 | 在 Linux/macOS 上含 HTML 标签的路径/错误消息可能被 Qt 当富文本渲染（UI 文本欺骗/显示异常，非脚本执行）；与项目“用户文本一律 PlainText/转义”约定不一致。 | 对两处 `QMessageBox` 使用 `escape_rich_text(...)`（或显式 PlainText 对话框），tooltip 先 `escape_rich_text(path)`；补含 `<b>`/`<img>` 路径的 GUI 测试（POSIX 路径可模拟）。 | 中 | 是 — 需在 Linux/macOS 确认 Qt AutoText 实际解析表现与影响范围 | 已关闭（批次 3 · 窗口 3 复核通过；Linux/macOS 实机目视仍为残余确认项） |

### 4.1 维度覆盖与 N/A 说明

- **分层边界**：F-009；静态 import 检查确认 `core` 不 import Qt/Textual/gui/tui、`gui`/`tui` 互不 import；无其它越层发现。
- **重复/死代码**：F-007（生产 18 处 F401/F841，包括 `converter.py:1331` 遗留 `snapshot`）；TODO/FIXME/HACK 0 条；历史审查提到 `core/paths.py::cleanup_stale_tmp` 仍无生产调用（见 §6）。
- **错误处理**：F-001、F-003、F-004；无裸 `except:`，42 处宽泛捕获均注明边界。未发现其它系统性吞错。
- **测试**：F-011；全量 2533 tests OK，20 skipped（符号链接/POSIX 权限）；测试隔离夹具正常（未污染 `history/history.json` 等；自检例外见 F-002）。
- **配置秘密**：**N/A（未发现问题）**。`git ls-files` 中 `.env*` / `*.pem` / `*.key` / `*.p12` / `*.pfx` / `*secret*` / `*credential*` / `*token*` 文件名命中 0；关键字扫描只输出位置并检查 release/CI secrets 使用（`${{ secrets.* }}` 仅注入 env，无明文），未读取/回显任何凭据。`.github/workflows/release.yml` 中的证书处理为可选 secrets，缺失时跳过并提示（历史残余风险）；未发现明文秘密。
- **依赖**：F-006；直接/锁文件 pin 一致、`pip check` 通过；无新增依赖缺失。
- **安全**：F-012（UI 富文本，疑似）；抽样核对 updater 信任域/重定向/SHA256SUMS fail-closed/zip-slip/PowerShell 引号、validators 路径穿越/保留名、`platform_compat` 子进程无窗口、proxy 缓存符号链接防护、atomic 写入/文件锁，未发现新的高/中危安全缺陷；秘密扫描无命中（N/A）。
- **性能**：F-005（GUI 更新包整包哈希阻塞 UI）；其它主要路径已有防抖/后台化（测试/代码核对：设置背景 160ms 防抖、代理可取消/缓存 LRU、剪辑分析/雪碧图/关键帧后台线程、TUI 进度节流）；未发现新的无界循环/无界缓存。
- **文档与 AI 上下文**：F-010；根 `AGENTS.md` 61 行 ≤200、4 段顺序/路由链接由 `test_agents_docs` 通过；`docs/agent-guides/testing.md` 引用的测试模块存在；历史审查文档是合法上下文。
- **CI**：F-006、F-007、F-008、F-010（以及 F-002 的打包冒烟副作用）；`ci.yml`/`docs.yml`/`release.yml` 的最小权限、SHA 钉版、lock 哈希安装、tag/版本校验、资产断言/校验和均在位。
- **可维护性**：F-007、F-008；大文件/历史未拆分（见 §2.3/§6），但不在本轮新开结构拆分工单；未发现 TODO/FIXME 债务。

---

## 5. 实际抽样范围、未覆盖范围与副作用

### 5.1 已读 / 已核对范围（抽样）

- 入口与构建：`main.py`、`tui.py`、`build.py`（关键段与白名单/zip-slip/download）、`pack_release.py`、`build_installer.py`、`pyproject.toml`、`ruff.toml`、`requirements*.txt`、`requirements.lock`。
- `core/`：完整或关键段阅读 `converter.py`、`atomic.py`、`paths.py`、`platform_compat.py`、`updater.py`、`updater_script.py`（PowerShell 模板与校验）、`options.py`、`options_builder.py`、`command_builder.py`、`probe.py`、`ffmpeg.py`、`ffmpeg_setup.py`、`queue.py`、`history.py`、`app_settings.py`、`presets.py`、`validators.py`、`edit.py`、`export_plan.py`、`sequence.py`、`sequence_export.py`、`analysis.py`、`sprites.py`、`proxy.py`、`proxy_cache.py`、`preview_pipeline.py`、`preview_quality.py`、`target_size.py`、`progress_parser.py`、`constants.py`。
- `gui/`：`main_window.py`、`pages/convert_page.py`、`pages/edit_page.py`、`pages/edit_controllers*.py`、`pages/settings_page.py`、`pages/batch_page.py`、`widgets/param_panel.py`、`widgets/timeline.py`、`widgets/media_pool.py`、`widgets/history_table.py`、`widgets/background.py`、`widgets/sidebar.py`、`widgets/crop_overlay.py`、`widgets/progress_panel.py`、`dialogs/update_dialog.py`、`dialogs/about_dialog.py`、`dialogs/batch_dialog.py`、`dialogs/crop_dialog.py`、`dialogs/info_dialog.py`、`workers/base.py`、`convert_worker.py`、`update_worker.py`、`edit_workers.py`、`edit_export_worker.py`、`proxy_worker.py`、`analysis_worker.py`、`info_worker.py`、`thumbnail_worker.py`、`install_ffmpeg_worker.py`、`crop_worker.py`、`detect_worker.py`、`theme.py`、`design.py`、`anim.py`、`helpers.py`、`worker_registry.py`、`labels.py`、`styles/material.qss`（抽查 token/颜色规则）。
- `tui/`：`app.py`（初始化/线程投递/关键动作/退出/预设回放/状态机）、`worker.py`（bootstrap/probe/build_options/run_conversion/run_batch/batch parser/精确路径）、`log_bridge.py`、`i18n.py`、`modals_files.py`、`modals_install.py`、`modals_update.py`、`ui_helpers.py`。
- `scripts/`：`release_notes.py`、`verify_release.py`、`gen_requirements_lock.py`、`fetch_libmpv.py`、`e2e_smoke.py`（前半）、`e2e_sequence_smoke.py`（抽查）、`check_flash.py`、`check_convert.py`、`check_edit_export.py`、`mpv_smoke.py`（关键段）、`probe_*`/`capture_*` 文件名/入口抽查。
- `packaging/`：`gen_icon.py`、`linux/build_appimage.sh`、`linux/fetch_appimagetool.py`（测试/常量段）、`macos/make_dmg.sh`、`macos/entitlements.plist`、`linux/mediaconverter.desktop`；`installer/` 文件名/脚本结构及 `common.iss` 通过测试/注释核对，未逐行读语言文件。
- `.github/`：`ci.yml`、`docs.yml`、`release.yml`（主要 job/资产/签名/校验段）、`dependabot.yml`。
- `tests/`：阅读/检索 `isolation.py`、`platform_fixtures.py`、`test_agents_docs.py`、`test_tui_layers.py`、`test_param_panel.py`、`test_converter_core.py`、`test_review_converter.py`、`test_review_2026_12_24.py`、`test_gui_update_dialogs.py`、`test_review_build.py`、`test_review_tui.py`、`test_imports.py`、`test_e2e_smoke.py` 等指定片段；其余测试文件以运行与目录扫描覆盖。
- 文档：`AGENTS.md`、`README.md`（关键段）、`core/gui/tui/Agent.md`（模块地图/约束段）、`docs/agent-guides/*.md`（重点 `testing.md`、`platform.md`、`build-and-release.md`、`ffmpeg-and-gpu.md`、`video-editing.md` 抽样）、`docs/reviews/2026-12-21-audit-README.md` 与分域报告关键残余段、`CHANGELOG.md` 相关段、`docs/CONTRIBUTING.md` 部分。

### 5.2 实际运行的命令（摘要）

- 基线：`git rev-parse HEAD`、`git branch --show-current`、`git status --short`、`git log`、`git diff --check`、`git diff --stat`、`sha256sum requirements*.txt requirements.lock pyproject.toml ruff.toml AGENTS.md`、`git ls-files` 统计/文件名过滤。
- 门禁：`ruff check . --no-cache`；扩展规则 `ruff check ... --select F401,F841,F811,F821,F822,F823 --no-cache`；`mypy --no-incremental --cache-dir=tmp/.mypy_audit`；`unittest discover tests -v`；`unittest tests.test_agents_docs tests.test_release_notes -v`；`build.py --ui both --variant both --dry-run`；`main.py --self-test`；`pip check`。
- 代码静态/动态证据：Python `ast` 扫描 `subprocess.run` timeout 是否齐全（全部有 timeout）；`ParamPanel.apply_options` 畸形值 offscreen 小探针（确认 TypeError）；`history/.theme_pref`/构建文件/`tmp` 文件 mtime 统计；`grep` 平台调用/裸异常/硬编码颜色/print/秘密关键字；`wc -l` 大文件；`git log` churn 统计。
- 未运行：真实 FFmpeg `scripts/e2e_smoke.py` / `e2e_sequence_smoke.py`、真实 libmpv 播放、ISCC 编译安装包、AppImage/dmg 构建、远端 GitHub Actions/网络请求（避免写入额外运行时数据/联网；均非本地只读门禁必需）。

### 5.3 未覆盖模块及原因

- 二进制与运行时目录：`.venv/`、`ffmpeg/`（`ffmpeg.exe`/`ffprobe.exe` 仅运行 `-version`/少量真实探测）、`libmpv/*.dll`、`ico/`、`docs/screenshots/`、`build/`、`dist*`、`MediaConverter*`、`history/`、`tmp/`、`undefined/`、根 `ffmpeg-20261219-201412.log`（按归约排除）。
- GUI/TUI 超长文件未逐行穷读：`tui/app.py`（2558 行）、`gui/pages/edit_page.py`（2317）、`gui/widgets/param_panel.py`（1432）、`gui/widgets/timeline.py`（1184）、`gui/main_window.py`（1272）只按高风险入口/线程/IO/状态/异常点抽样；其余同类大文件仅静态扫描/测试覆盖。
- 未做运行时交互验证：真实 Windows 托盘/窗口模态行为、真实 mpv 预览画面、真实 FFmpeg 编解码/GPU 硬件、Linux/macOS 实机行为（仅静态/GUI 单元测试，当前主机为 Windows；跨平台结论以 CI 配置与夹具为准，未联网验证远端 CI 运行结果）。
- 未审查秘密凭据内容：`git ls-files` 无 `.env*`/`pem`/`key` 等文件；release secrets 仅按 YAML 表达式引用核对，未访问 GitHub secrets/值。
- 未执行破坏性/修改性命令（如 ISCC 编译、安装包写入、升级依赖、清理真实 `history/`/`tmp/`）；未修改任何源码/配置/测试。

### 5.4 工具/测试产生的 ignored 运行时数据（按只读约束说明）

- 全量测试日志：`tmp/audit_unittest.log`（ignored；未改动 `history/history.json`、`settings.json`、`update.json`、`converter.log`、`ffmpeg.sha256` 的 mtime）。
- mypy 缓存：`tmp/.mypy_audit/`（ignored；通过 `--cache-dir=tmp/.mypy_audit` + `--no-incremental`）。
- `build.py --dry-run` 生成的版本资源：`build/MediaConverter-version.txt`、`build/MediaConverter-slim-version.txt`、`build/MediaConverterTUI-version.txt`、`build/MediaConverterTUI-slim-version.txt`（均 ignored；`build.py` 既有行为）。
- **`main.py --self-test` 产生的副作用**：`history/.theme_pref` mtime 更新为 `2026-12-27 12:30:13`（ignored；此即 F-002 证据；未新建 `history/.icons` 文件因为已有同内容缓存）。
- 未清理这些 ignored 文件（只读约束下未额外执行删除；如需干净环境可由用户自行清理 `tmp/audit_*` / `tmp/.mypy_audit` / `build/*-version.txt`，不影响受控文件）。

---

## 6. 历史审查文档核对（抽样）

核对对象：`docs/reviews/2026-12-21-audit-README.md` 及分域报告（`2026-12-21-audit.md`、`audit-converter/data/editor/gui/tui/build/updater.md`）中的残余项与代表性修复声明；未照搬旧 ID，也不重审整份旧报告。

### 6.1 仍存在 / 仍开放的遗留项（与本轮相关）

1. **旧分段残留与 `EditExportWorker` glob**（`docs/reviews/2026-12-21-audit-converter.md:123`）：仍存在，本轮升级为 **F-004**（当前代码 `gui/workers/edit_export_worker.py:56-62` 仍 glob，`core/converter.py:804-836` 仍只返回本次临时文件改名列表给内部使用但 worker 未使用）。
2. **TUI 结构未拆分**（`docs/reviews/2026-12-21-audit-README.md:70`）：仍成立；`tui/app.py` 2558 行、`tui/worker.py` 1863 行（`wc -l`，HEAD 实测）；不另列问题（结构性改进项）。
3. **`core/paths.py::cleanup_stale_tmp` 可选未接入**（`audit-data.md:35`）：仍存在定义且无生产调用（`grep` 只在 `core/paths.py:385` 定义，测试引用；启动实际用 `export_plan.cleanup_stale` / `sprites.cleanup_stale`）。
4. **代码签名 / 期望哈希同源残余**（audit README 残余 #1/#5）：仍如文档所述，`release.yml` 证书 secrets 缺失时跳过签名并提示，仓库无证书文件；Windows/macOS 真实签名与 notarization 仍需外部 secrets。
5. **自检开关“不写用户数据”**（`audit-tui.md` / `audit-build` P2 构建 #1 后新增/保留；当前 `docs/agent-guides/build-and-release.md:90` 仍声明）：新发现 **F-002**，旧文档的声明与当前实现不一致，应予修复或更正文案。
6. **`cleanup_stale_tmp`/`is_within_directory` 等历史标注的兼容项**：无新增行为缺陷；`is_within_directory` 已被 `edit_controllers.py` 等使用（属于历史设计保留）。

### 6.2 抽样核对已修复 / 仍生效的项

- P0 空输出覆盖保护：`_EMPTY_OUTPUT_MARKERS` + `_output_state` 仍存在（`core/converter.py:1099-1125`），`_run_ffmpeg` 的 `state=='empty'` 分支仍拒绝覆盖旧成品；但 `state=='missing'` 仍有 F-001 边界漏洞。
- P1 #4 临时输出保护：`_prepare_exec_command` / `_promote_temp_output` / `_promote_segments` 仍在位（`core/converter.py:1269-1313`），`run_command` 输出路径不一致仍拒绝（`core/converter.py:661-735` 关键段）；未发现回归。
- P2 数据层：`core/atomic.py::read_json_limited`（4 MiB/深度 32/拒绝 NaN/Infinity）与 `history/settings/presets` 的接入仍存在；`test_review_data` 等通过。
- GUI #18 拆分：`gui/pages/edit_controllers.py`、`edit_controllers_{export,playback,sequence}.py` 与 `edit_page.py` 转发层存在；`test_gui_edit_page` / `test_gui_main_window` 通过。
- TUI P1 #4 后台哈希：`tests/test_tui_update.py` 中后台线程哈希断言通过；GUI 同名缺口为 F-005（不是旧修复回归，属域间不一致）。
- 更新链安全：`core/updater.py` 的受信任主机、HTTPS/重定向逐跳校验、`_read_limited`、SHA256SUMS 交叉核对/失败关闭、临时文件原子发布仍存在；`test_updater` / `test_review_updater` 通过。

---

## 7. 终检（写入本报告后）

- `git status --short` 预期仅出现新增 `audit-report.md`；实际输出见下（写入后再次执行）：

```text
?? audit-report.md
```

- 受控源码/配置/测试/文档：无其它改动（`git diff --check` exit 0）；ignored 运行时数据副作用见 §5.4（`tmp/audit_*`、`tmp/.mypy_audit/`、`build/*-version.txt`、`history/.theme_pref`）。

---

## 8. 修复与复核记录

### 批次 1（P1 止血：F-001、F-002）

- 修复基线：`911e4a9f2060e9c36d6f544e91a50e09ab077995`
- 修改范围：`core/converter.py`、`core/Agent.md`、`gui/theme.py`、`gui/Agent.md`、`main.py`、`tui.py`、`tui/app.py`、`tui/Agent.md`、`tests/test_converter_core.py`、`tests/test_review_converter.py`、`tests/test_review_regressions.py`、`tests/test_review_build.py`、`tests/test_review_tui.py`、`audit-report.md`
- 窗口 3 复核结论：**可提交** —— F-001、F-002 均判定“已关闭”；`ruff check . --no-cache` 通过；定向 332 tests 与全量 2539 tests（skipped=20）通过；真实 `main.py --self-test` / `MC_TUI_SMOKE=1 tui.py` 运行前后 `history/`、`tmp/subs`、`tmp/sprites` 目录树快照无变化；未发现新增抑制注释、弱化断言、吞异常、误删引用、分层越界或新 P0/P1；未运行冻结产物冒烟。
- 状态更新：F-001 → 已关闭；F-002 → 已关闭
- 备注：F-011 中直接相关的测试桩/断言已随本批更新（rc=0 无产物失败、自检无副作用），但 F-011 其余测试缺口当时仍待处理（后续已在批次 3 关闭）。
- 建议提交信息：`fix: 自检零副作用并拒绝 rc=0 空输出（F-001/F-002）`

### 批次 2（P2 缺陷修复：F-003、F-004、F-005、F-006）

- 修复基线：`07ab632fc6068a81a499b7cb855160c898a9e51b`
- 修改范围：`core/options.py`、`core/presets.py`、`core/converter.py`、`core/updater_script.py`、`core/Agent.md`、`gui/widgets/param_panel.py`、`gui/workers/edit_export_worker.py`、`gui/workers/update_worker.py`、`gui/dialogs/update_dialog.py`、`gui/main_window.py`、`gui/Agent.md`、`tui/modals_update.py`、`tui/Agent.md`、`scripts/gen_requirements_lock.py`、`.github/dependabot.yml`、`.github/workflows/ci.yml`、`docs/agent-guides/build-and-release.md`、`tests/test_presets.py`、`tests/test_param_panel.py`、`tests/test_review_converter.py`、`tests/test_edit_workers_extra.py`、`tests/test_gui_update_dialogs.py`、`tests/test_gui_main_window.py`、`tests/test_review_updater.py`、`tests/test_tui_update.py`、`tests/test_review_build.py`、`audit-report.md`
- 窗口 3 复核结论：**可提交** —— F-003、F-004、F-005、F-006 均判定“已关闭”；`ruff check . --no-cache` 通过；定向 486 tests（skipped=4）与全量 2560 tests（skipped=20）通过；`gen_requirements_lock.py --check-direct` 当前仓库通过（22 包 / 106 哈希），临时副本篡改直接 pin 返回 exit 1（仅删除直接依赖的局限已记录）；确认 GUI 更新哈希在后台线程完成、`apply_update` 仍 fail-closed（期望值非空校验 + 更新器脚本 Get-FileHash）；未发现新增假修复/弱化断言/吞异常/误删引用/分层越界/新 P0/P1；未运行联网 `--check`/`--verify`、真实 PowerShell 更新、真实 CI。
- 状态更新：F-003 → 已关闭；F-004 → 已关闭；F-005 → 已关闭；F-006 → 已关闭
- 备注：F-011 中直接相关的测试缺口已随本批补齐（畸形预设、复用目录分段不混入旧文件、GUI 更新包后台哈希、依赖锁一致性），其余自检/其它测试项在批次 3 核对关闭。
- 复核非阻断建议（留待后续清理，不阻断本批）：① `options_to_dict` 对空串字段行为与旧实现略有差异，建议对齐文档/过滤空串；② `segments_out` 在极罕见 `getsize` 失败时可能非空，建议移到成功返回前或失败清空；③ `tests/test_review_build.py` 硬编码 `PyQt6==6.12.1` / `ruff==0.17.6`，下次 Dependabot 升级时需同步或改为动态读取；④ `--check-direct` 未覆盖“删除直接依赖但未改 lock”场景，可后续增强集合一致性检查；⑤ `core/options.py` 与 `core/edit.py` 旋转角度常量重复。
- 建议提交信息：`fix: 预设值类型收敛、分段结果传递、更新包后台哈希与依赖锁离线门禁（F-003/F-004/F-005/F-006）`

### 批次 3（P3 清洁 + 文档同步与门禁固化：F-007、F-008、F-009、F-010、F-011、F-012）

- 修复基线：`9927885f3273aa358ba5b26d71b5045908a55383`
- 修改范围：`.github/workflows/ci.yml`、`AGENTS.md`、`core/converter.py`、`core/ffmpeg_setup.py`、`core/platform_compat.py`、`docs/CONTRIBUTING.md`、`docs/agent-guides/build-and-release.md`、`docs/agent-guides/platform.md`、`docs/agent-guides/testing.md`、`gui/dialogs/batch_dialog.py`、`gui/dialogs/update_dialog.py`、`gui/main_window.py`、`gui/pages/convert_page.py`、`gui/pages/settings_page.py`、`gui/widgets/history_table.py`、`gui/widgets/param_panel.py`、`gui/widgets/timeline.py`、`gui/workers/edit_export_worker.py`、`packaging/gen_icon.py`、`tests/test_ffmpeg_setup.py`、`tests/test_param_panel.py`、`tests/test_platform_compat.py`、`tests/test_review_build.py`、`tests/test_review_gui.py`、`audit-report.md`
- 窗口 3 复核结论：**可提交** —— F-007～F-012 均判定“已关闭”；清理后的生产路径 `ruff check ... --select F401,F841 --no-cache` 与 `ruff check . --no-cache` 通过；`tests.test_agents_docs`、`test_release_notes` 通过；定向 604 tests 与全量 2567 tests（skipped=20）通过；`--check-direct` 仍通过；基线 18 处死代码用 `git show` + stdin ruff 复现，清理无测试 patch/动态引用误删；F-009 Windows/POSIX helper 测试与 winget 集成用例通过；F-010 文档数字与 `release.yml` `require_count` 一致；F-011 五子项均逐项核验已有有效回归（本批未改其测试）；F-012 转义单测有效且无双重转义；未发现新增抑制/弱化断言/吞异常/误删引用/分层越界/新 P0/P1；未运行真实 GitHub Actions、Linux/macOS Qt 实机渲染与真实打包流程。
- 状态更新：F-007 → 已关闭；F-008 → 已关闭；F-009 → 已关闭；F-010 → 已关闭；F-011 → 已关闭；F-012 → 已关闭（Linux/macOS 实机目视作为非阻断残余确认项）
- 复核非阻断建议（留待后续清理，不阻断本批）：① F-009 的 `test_install_launch_flags_come_from_platform_compat` 可进一步断言 helper 被调用；② F-012 可在 Linux/macOS 实机抽查一次 tooltip/QMessageBox 显示；③ `tests/` 仍有 34 条历史 F401/F841（有意暂不纳入 CI 生产路径门禁），可后续单独清理并扩大门禁范围；④ F-008 的 mypy 仍为本地可选，若纳入 CI 需另行加入开发依赖/lock 并扩展 `files` 范围。
- 建议提交信息：`fix: 清理生产死代码并固化 lint 门禁、同步平台与发布文档及富文本回归（F-007~F-012）`

---

## 9. 批准 backlog 修复记录（批次 4 · 用户批准第 1、5、6 项；第 4 项未批准）

- 修复基线：`7a96ededb41528e216c533af0ec353b3e2cfab7b`
- 授权范围：批准 backlog 第 1 项（mypy 纳入 CI）、第 5 项（`tests/` F401/F841 清理 + lint 门禁扩围）、第 6 项（a~g 残余收敛）；第 4 项（macOS 发版恢复）**未批准、未触碰**；第 2、3 项（F-012 实机目视、真实链路验证）留待后续验证步骤。
- 修改范围：`.github/workflows/ci.yml`、`.github/workflows/release.yml`、`AGENTS.md`、`audit-report.md`、`core/Agent.md`、`core/converter.py`、`core/edit.py`、`core/options.py`、`core/presets.py`、`docs/CONTRIBUTING.md`、`docs/agent-guides/build-and-release.md`、`docs/agent-guides/testing.md`、`pyproject.toml`、`requirements-dev.txt`、`requirements.lock`、`ruff.toml`、`scripts/e2e_smoke.py`、`scripts/gen_requirements_lock.py`、`scripts/verify_release.py`、`tests/` 下 21 个测试文件
- 窗口 3 复核结论：**可提交** —— 第 1 / 5 / 6a~6g 均判定“已关闭”；第 4 项确认未触碰（`release.yml` 仅新增 mypy 步骤，macOS 暂停矩阵/资产断言未变）；`mypy` 通过（37 source files：31 core + 6 scripts）；`requirements.lock` 27 包 / 342 哈希（仅新增 mypy 及其依赖，既有包版本/哈希零变化）；`ruff check . --no-cache` 全仓通过（`ruff.toml` select 含 F401/F841，删除 CI 生产路径专项步骤）；`gen_requirements_lock.py --check-direct` 通过且删除直接依赖漂移被拒；全量 2576 tests（skipped=20）通过；`audit-report.md` 仅编辑性修正（F-001～F-012 发现行内容完全未变）；未发现新增抑制注释/弱化断言/吞异常/误删引用/分层越界/新 P0/P1；未运行联网 `--check`/`--verify`、全新 venv 安装、真实 GitHub Actions 与真实 FFmpeg/打包流程。
- 状态更新：backlog 第 1 项 → 已关闭；第 5 项 → 已关闭；第 6 项（6a~6g）→ 已关闭；第 4 项 → 未批准/不执行；第 2、3 项 → 见 §10 验证结果。
- 复核非阻断观察：① `tests/test_review_build.py` 对传递依赖由硬编码精确版本改为“存在 + 版本格式”断言（直接 pin 覆盖加强为全量）；② lock 中 `librt` 未带 PyPy 平台标记（生成器仅推导 `sys_platform` 的既有行为，CI CPython 3.12 满足依赖）；③ `_run_ffmpeg` docstring 写“分段成功后只填入”，实际为“整体成功返回前填入”，可后续对齐措辞（行为已符合失败为空契约）。
- 建议提交信息：`ci: 纳入 mypy 与全仓 F401/F841 门禁，收敛批次 4 残余项`

---

## 10. 批准 backlog 验证记录（第 2、3 项）

- 验证基线：`d4b236ad103c89ac2cc8c4b618430402d9aec374`（批次 4 提交后；`git status --short` clean）
- 第 2 项（F-012 渲染核验，Windows Qt offscreen）：
  - `QMessageBox` 转义文本渲染为字面 `<b>bad</b> <img src=x>.json`（不解析富文本/不加载图片）；未转义原文出现加粗与破图占位 `tmp/f012_raw.png`；`QToolTip` 同理（转义版显示字面标签，原文版加粗 + 破图）。截图：`tmp/f012_escaped.png` / `tmp/f012_raw.png` / `tmp/f012_tip_escaped.png` / `tmp/f012_tip_raw.png`（均 ignored）。
  - 结论：防御性转义在本机 Qt6 文本引擎下有效；**Linux/macOS 实机桌面目视仍为残余人工确认项**（当前主机为 Windows，无实体 Linux/macOS 桌面）。
- 第 3 项（真实链路验证，Windows 本机）：
  - `scripts/e2e_smoke.py`：exit 0（复跑无警告），全部通过 —— 视频→mp4、视频→gif（480 宽/15fps 基线）、音频→mp3、图片→jpg、智能压缩反推码率、SHA256SUMS 解析/篡改检测、命令构建；使用系统 FFmpeg 9.1。
  - `scripts/e2e_sequence_smoke.py --sweep`：exit 0，11 个场景全部通过（帧数 90 / 时长 3.000s / 色带顺序 / 音阶顺序 / 保留音轨）。
  - `scripts/mpv_smoke.py --lib-dir libmpv`：exit 0，`PASS: libmpv 播放/滤镜/seek/逐帧/ab-loop 全通过（时长 3.00s，seek 后 1.50s）`。
  - `build.py --ui both --variant slim`：exit 0，生成 `MediaConverter-slim`（207.2 MB）与 `MediaConverterTUI-slim`（27.7 MB）；冻结产物 `MC_GUI_SMOKE=1 ./MediaConverter-slim/MediaConverter-slim.exe` 与 `MC_TUI_SMOKE=1 ./MediaConverterTUI-slim/MediaConverterTUI-slim.exe` 均 exit 0；运行前后两产物目录均未创建 `history/` / `tmp/`（零副作用）；结束后 `git status --short` 为空。
  - 未完成 / 环境受限：Inno Setup 安装包真实构建（本机 `which ISCC` 无命中，`Program Files (x86)/Inno Setup 6|7/ISCC.exe` 均不存在；按护栏未安装全局工具）；AppImage / dmg（需 Linux / macOS 主机）；远端 GitHub Actions 三平台 job（需 push 到 `origin/main`，本次未执行 push，需用户明确授权）；`full` 变体打包与真实安装/回滚未运行。
- 收尾状态：本报告随验证记录提交后，工作区 clean；第 4 项（macOS 发版恢复）按用户决定保持不执行。
