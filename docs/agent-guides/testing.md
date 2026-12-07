# 测试指南

## 命令

```bash
# 全量（GUI 用例需要 offscreen）
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest discover tests -v

# 静态检查（CI 同一配置）
.venv\Scripts\ruff check .
```

改完代码必须跑「ruff + 全量测试」；**跨平台正确性以 CI 的 ubuntu / macos job 为唯一权威**（本机不再有 POSIX 模拟层，见文末说明）。

## 用例布局

| 文件 | 覆盖 |
|---|---|
| `test_converter_core.py` / `test_probe.py` / `test_command_builder.py` / `test_progress_parser.py` / `test_queue.py` / `test_options.py` / `test_validators.py` / `test_history.py` / `test_presets.py` / `test_target_size.py` | core 引擎与纯逻辑（含队列暂停 / 重排、GPU 码率控制、预设导入导出、智能压缩反推码率） |
| `test_ffmpeg.py` / `test_ffmpeg_setup.py` | 路径探测、GPU 检测（1 帧实测全部 mock）、安装提示与询问状态 |
| `test_updater.py` | 版本比较、资产选择、下载、**SHA256 校验（fail-closed / 缓存复核 / zip-slip）**、更新器脚本、非 Windows 降级 |
| `test_paths.py` / `test_platform_compat.py` | 只读安装回落、兼容层 API 与三平台分支 |
| `test_gui_platform.py` / `test_param_panel.py` / `test_form_helpers.py` / `test_options_builder.py` / `test_gui_no_flash_windows.py` / `test_gui_update_dialogs.py` / `test_workers.py` | GUI 控件、通用表单件、格式基线合并、平台行为、闪窗回归、更新对话框、worker |
| `test_tui_app.py` / `test_tui_worker.py` / `test_tui_layers.py` / `test_tui_i18n.py` / `test_tui_update.py` / `test_tui_log_bridge.py` | TUI 分层、线程约束、布局回归、双语文案、更新降级、日志闸门引用计数 |
| `test_build_ui.py` / `test_pack_release.py` / `test_build_installer.py` / `test_packaging_scripts.py` | 打包参数、归档命名、Inno 参数、shell 脚本静态契约 |
| `test_imports.py` | 全模块导入冒烟（结构改动的第一道闸） |
| `test_e2e_smoke.py` | `scripts/e2e_smoke.py` 的可导入性与"无 FFmpeg 时优雅退出"（真实转换不在 CI 跑） |

## 真实 FFmpeg 冒烟（可选，非 CI）

`scripts/e2e_smoke.py` 用真实 ffmpeg 跑通各条转换链路（视频→mp4/gif、音频、图片、拼接、SHA256 校验）。
CI 没有 ffmpeg，所以它不进流水线；发版前或换 FFmpeg 大版本后手动跑：

```bash
.venv\Scripts\python scripts\e2e_smoke.py
```

退出码 0 即全通过；产物在 `tmp/e2e/`。

## 平台夹具（tests/platform_fixtures.py）

产品代码在**运行期**读 `core.platform_compat`，所以测试 patch 模块属性即可在任意主机上复现三条分支：

```python
from platform_fixtures import windows_platform, posix_platform, WindowsBehaviorMixin

with windows_platform():          # path_sep ';'、FFMPEG_EXE 'ffmpeg.exe'、自动更新可用
    ...

with posix_platform(macos=True):  # path_sep ':'、无自动更新
    ...

class TestSomething(WindowsBehaviorMixin, unittest.TestCase):
    """断言 Windows 行为的用例：setUp 自动钉 Windows"""
```

规则：

- **断言 Windows 行为**（winget、`.exe`、PowerShell 更新器、`;` 分隔符、NVENC/AMF/QSV）的用例必须钉 Windows；
- **验证 POSIX 分支**的用例保持 `posix_platform()`；
- `path_sep()` 读的是本机真实 `os.pathsep`，夹具会一并 patch —— 只改 `IS_WINDOWS` 不够；
- `os.name == 'nt'` 的 `skipUnless` 在夹具里不会生效（夹具只 patch 常量，不改 `os.name`），别依赖它。

## 跨平台验证（已删除 POSIX 模拟层）

历史上 `scripts/sim_posix_tests.py` 在 Windows 上把 `core.platform_compat` 的常量钉成 Linux 跑全量。
它已**删除**，原因：

- 它只是近似（`Path` 仍是 Windows 语义、`os.pathsep` 仍是 `;`、`os.name` / `sys.platform` 不变、
  真实子进程与权限模型不变），**绿色不代表 POSIX 安全**；
- CI 的 ubuntu / macos job 已经在真机上跑同一套用例，覆盖严格更强；
- 平台分支的单元测试用 `tests/platform_fixtures.py`（见上）即可复现，比钉常量更完整（连 `path_sep` 都 patch）。

**替代做法**：跨平台改动推上去看 CI 的两条 POSIX job；确需本机预演时用 WSL 真跑 Linux
（注意 WSL 的 Python 版本需与 CI 的 3.12 对齐，否则结论不完全等价）。

## 容易踩的回归点

- **超时测试**：`test_run_ffmpeg_timeout_kills_hung_process` 用 `patch('queue.Queue.get', side_effect=Empty())` + 伪造 `time.monotonic` 模拟挂起。**不要**用无限 stdout 迭代器模拟（读取线程被喂饱，永远到不了截止分支，实测会死锁）。
- **GPU 缓存**：`test_ffmpeg.py` 的 `setUp` 必须 `clear_gpu_cache()`，否则模块级 `_GPU_DETECT_CACHE` 会跨用例泄漏。
- **路径断言归一化**：Windows runner 的 `%TEMP%` 是 8.3 短路径，与 `realpath` 展开结果不同；统一用 `_real()` = `os.path.normcase(os.path.realpath(...))`。
- **测试不得写项目外文件**：用 `tempfile.TemporaryDirectory()` 并在 `tearDown` 清理。
- **TUI 禁止 print** 与布局回归由 `test_tui_layers.py` / `test_tui_app.py` 静态与运行时兜底，改 TUI 必跑。
- **GUI 闪窗**：构造期间对无父控件调用 `setVisible/show` 会产生顶层窗口，`test_gui_no_flash_windows.py` 会抓。

## CI 失败排查

| 现象 | 常见原因 |
|---|---|
| ubuntu: `could not load the Qt platform plugin "offscreen"` | apt 依赖不全（补 `libxcb-*` / `libglib2.0-0t64`） |
| ubuntu/macos: 断言 Windows 字符串失败 | 用例没钉平台 → 用 `windows_platform()`，或改可移植断言 |
| macOS: `bash: VAR<?>: unbound variable` | 变量紧跟中文没写 `${VAR}`（bash 3.2） |
| Windows: 中文日志编码错误 | 缺 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8` |
| 打包 job: 缺产物 | `build.py` 参数变化、AppImage/dmg 脚本契约变化（跑 `test_packaging_scripts.py`） |
