# 测试指南

## 命令

```bash
# 全量（GUI 用例需要 offscreen）
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest discover tests -v

# 静态检查（ruff 全仓含未使用导入/变量；mypy 检查 core + scripts 纯脚本）
.venv\Scripts\ruff check .
.venv\Scripts\python -m mypy
```

改完代码必须跑「ruff + mypy + 全量测试」；**跨平台正确性以 CI 的 ubuntu / macos job 为唯一权威**（本机不再有 POSIX 模拟层，见文末说明）。

`ruff.toml` 的 `select = ["E9","F63","F7","F82","F401","F841"]` 在本地与 CI 全仓生效（含 `tests/`）；`pyproject.toml` 的 `[tool.mypy]` 覆盖 `core/` 与 `scripts/` 的 6 个纯脚本（`gen_requirements_lock.py` / `release_notes.py` / `fetch_libmpv.py` / `mpv_smoke.py` / `verify_release.py` / `e2e_smoke.py`），由 CI 的 `lint` job 与 `release.yml` 的测试闸门执行；`gui/`、`tui/`、入口脚本与 `build.py` 存量尚未纳入。

## 用例布局

| 文件 | 覆盖 |
|---|---|
| `test_converter_core.py` / `test_probe.py` / `test_command_builder.py` / `test_progress_parser.py` / `test_queue.py` / `test_options.py` / `test_validators.py` / `test_history.py` / `test_presets.py` / `test_target_size.py` | core 引擎与纯逻辑（含队列暂停 / 重排、GPU 码率控制、预设导入导出、智能压缩反推码率） |
| `test_ffmpeg.py` / `test_ffmpeg_setup.py` | 路径探测、GPU 检测（1 帧实测全部 mock）、安装提示与询问状态 |
| `test_updater.py` | 版本比较、资产选择、下载、**SHA256 校验（fail-closed / 缓存复核 / zip-slip）**、更新器脚本、非 Windows 降级 |
| `test_paths.py` / `test_platform_compat.py` | 只读安装回落、兼容层 API 与三平台分支 |
| `test_gui_platform.py` / `test_param_panel.py` / `test_form_helpers.py` / `test_options_builder.py` / `test_gui_no_flash_windows.py` / `test_gui_update_dialogs.py` / `test_workers.py` / `test_anim.py` / `test_winui_spec.py` / `test_gui_menu_style.py` / `test_app_settings.py` / `test_gui_install_worker.py` | GUI 控件、通用表单件、格式基线合并、平台行为、闪窗回归、更新对话框、worker、动效规范、菜单样式、托盘偏好 |
| `test_gui_main_window.py` / `test_gui_convert_page.py` | 主窗口装配（折叠 / 响应式 / GPU 徽章 / 更新与安装流程 / 快捷键 / 回放 / 关闭清理与退出确认 / 启动清理 / 设置页入口与偏好应用）与转换页行为（格式联动 / 参数合并 / 预览 / 开始与取消 / 批量入口 / 默认输出目录 / 压缩异步续跑），全部 offscreen + 替身化外部依赖 |
| `test_gui_edit_page.py` / `test_edit_model.py` / `test_export_plan.py` / `test_analysis.py` / `test_preview_pipeline.py` / `test_preview_quality.py` / `test_preview_stage.py` / `test_proxy.py` / `test_sprites.py` / `test_timeline.py` / `test_edit_workers_extra.py` / `test_responsive.py` / `test_settings_page.py` | 视频剪辑：EditModel / 高级导出编排 / 分析解析 / libmpv 降级 + 画质档位 / 预览舞台比例（黑边回归）/ 720p 代理命令与缓存 + `ProxyWorker` / 雪碧图（关键帧采样 `TestKeyframeSampling`、`SpriteIndex.times`）/ 时间轴 Filmstrip（`TestTimelineFilmstrip` / `TestTimelineSequence`）/ 响应式布局（`TestResponsiveLayout`）/ 多段页面行为（`TestMultiClip`）/ 智能代理选择与裁剪坐标换算（`TestPreviewQualityProxy`）；预览与 libmpv 全部 mock 或走降级，不需要真实运行库。**注意**：`edit_page` 的 5 个控制器在 `gui/pages/edit_controllers*.py`，页面级 patch 目标（`QMessageBox` / builder / worker / `QFileDialog` / `pc`）仍保留在 `edit_page` 经 `_page_module()` 命中；`settings_page` 背景滑条需先 `_flush_background_change()` 再断言落盘；`test_gui_main_window` 的批量和运行态用例需在结束前复位运行态（避免 tearDown 关窗弹出确认） |
| `test_media_pool.py` / `test_sequence.py` / `test_sequence_export.py` | 视频池（去重 / 两行条目 / MIME 拖拽 / 空状态 / 宽度约束）、多段序列模型（`locate` 段边界归后一段、增删移、校验）、多段导出命令形状（逐段 `-ss`/`-t`、`concat`、无音轨补 `anullsrc`、元数据 / 分段、高级参数忽略、VAAPI 上传） |
| `test_mpv_smoke_script.py` / `test_review_2026_12_12.py` | `scripts/mpv_smoke.py` 的「无运行库 → SKIP 返回 0」契约；2026-12-12 剪辑实测回归（帧精确导出、滤镜同源等） |
| `test_tui_app.py` / `test_tui_worker.py` / `test_tui_layers.py` / `test_tui_i18n.py` / `test_tui_update.py` / `test_tui_log_bridge.py` | TUI 分层、线程约束、布局回归、双语文案、更新降级、日志闸门引用计数；`test_tui_log_bridge.py::TestLogLevel` 锁定默认 INFO / `MEDIACONVERTER_DEBUG=1`，`test_tui_update.py::TestManualChecksumHint` 锁定手动下载 SHA256 锚点；`FakeConverter.reset_callbacks(owner=)` 等共享会话约定见下 |
| `test_build_ui.py` / `test_fetch_libmpv.py` / `test_pack_release.py` / `test_build_installer.py` | 打包参数（GUI Slim/Full 都内置 libmpv、TUI 不内置、许可证随包）、libmpv 下载脚本（固定 URL/SHA256、7z 解压、失败清理，不联网）、归档命名、Inno 参数、shell 脚本静态契约（AppImage / dmg 的 shebang、`set -euo pipefail`、LF、`${VAR}`、版本号来源）、`.iss`/`.isl` 的 BOM / AppId / 权限 / 语言文件契约 |
| `test_review_converter.py` / `test_review_data.py` / `test_review_editor.py` / `test_review_updater.py` / `test_review_gui.py` / `test_review_tui.py` / `test_review_build.py` | 2026-12-21 审查报告修复回归（按域拆分，替代把一次性用例塞进既有大文件）：转换执行/探测/队列、数据层/路径、编辑/导出/滤镜转义、更新器/代理/抓取、GUI（55 项）、TUI、构建发布。新增审查修复优先追加到对应 `test_review_<域>.py` |
| `test_imports.py` | 全模块导入冒烟（结构改动的第一道闸） |
| `test_e2e_smoke.py` | `scripts/e2e_smoke.py` 的可导入性与"无 FFmpeg 时优雅退出"（真实转换不在 CI 跑） |
| `test_agents_docs.py` / `test_release_notes.py` | 根 AGENTS.md 行数/章节/链接、Release 说明生成规则（由 `.github/workflows/docs.yml` 在文档变更时必跑） |

## 真实 FFmpeg 冒烟（可选，非 CI）

`scripts/e2e_smoke.py` 用真实 ffmpeg 跑通各条转换链路（视频→mp4/gif、音频、图片、SHA256 校验）。
CI 没有 ffmpeg，所以它不进流水线；发版前或换 FFmpeg 大版本后手动跑：

```bash
.venv\Scripts\python scripts\e2e_smoke.py
```

退出码 0 即全通过；运行期数据钉在 `tmp/e2e-data/`（产物在其 `tmp/e2e/` 子目录）。

## libmpv 冒烟（可选，非 CI）

剪辑页实时预览依赖 libmpv，但单测与冒烟脚本都按「没有运行库 → 降级」设计，**不需要真实 DLL**：

```bash
.venv\Scripts\python scripts\mpv_smoke.py --check          # 只检查运行库是否可用，缺失时 SKIP 返回 0
.venv\Scripts\python scripts\mpv_smoke.py --lib-dir libmpv # 有运行库时跑真实播放冒烟
```

`tests/test_mpv_smoke_script.py` 只覆盖参数解析与降级契约；真实 libmpv 只在开发机手动跑。Windows GUI 发布包由 `scripts/fetch_libmpv.py` 在 release workflow 内置运行库（见 `docs/agent-guides/video-editing.md` / `build-and-release.md`）。

## 真实窗口截图 / UI 冒烟（开发机，非 CI）

需要桌面会话和 `tmp/demo/` 下的样片；输出都在 `tmp/inspect/`，不要提交：

| 脚本 | 用途 |
|---|---|
| `python scripts/capture_screenshot.py` | 重新生成 README 的 `docs/screenshots/gui-edit.png`；抓**窗口客户区**（不含标题栏 / 边框 / 阴影），避免 Win11 圆角窗口左侧黑边 |
| `python scripts/verify_features.py` | 设置页截图、2.39:1 预览比例、智能代理「播放中立即切源」真实窗口验证；数据根隔离到 `tmp/inspect/data` |
| `python scripts/check_flash.py` | 启动闪窗审计：构造 `MainWindow` 时 hook `QWidget.show/setVisible`，列出无父控件被显示的次数（应为 0） |
| `python scripts/check_convert.py` / `python scripts/check_edit_export.py` | 转换页「编码细节」/ 剪辑页导出设置（码率控制 / lookahead）UI 截图检查；入口把数据根隔离到 `tmp/inspect/data`，不污染仓库 `history/`、`tmp/` |
| `python scripts/probe_edit.py --video <样片>` / `python scripts/probe_pool_layout.py` | 参数栏最小宽度 / 视频池省略号布局探针（offscreen）；`probe_edit.py` 用 `--video` 指定素材、字体经 `QFontDatabase.families()` 探测、输出目录自动创建 |
| `python scripts/capture_background.py [--wallpaper 壁纸] [--out docs/screenshots]` | 重新生成 README 的 `docs/screenshots/gui-background.png`（自定义背景玻璃效果）。缺 `--wallpaper` 时用 lavfi 生成渐变兜底图；数据根隔离到 `tmp/inspect/data`，默认产物落 `tmp/inspect/background/` |

## 真实 FFmpeg 端到端冒烟（开发机，非 CI）

单元测试全部 mock FFmpeg；这两个脚本用**真实 FFmpeg** 验证「装出来的软件真能转」：

| 脚本 | 覆盖 |
|---|---|
| `python scripts/e2e_smoke.py` | 单文件格式转换链路：视频→mp4/gif、音频→mp3、图片、SHA256 校验、替换音频。产物落 `tmp/e2e-data/tmp/e2e/` |
| `python scripts/e2e_sequence_smoke.py [--sweep] [--info-worker] [--video 样片] [--cut 秒]` | **序列 / 拆分 / 分段导出**：用 lavfi 生成「6 段色条 + 6 段音阶 + 非关键帧切点」判据素材，按颜色带顺序 / 过零率估频 / 帧数 / 时长核验切点前后是否真的对。`--sweep` 扫 9 个非帧对齐切点；`--info-worker` 走真实导入路径（InfoWorker → get_file_summary + get_streams）回归 has_audio。产物落 `tmp/e2e-data/tmp/e2e-sequence/` |

## 发版后校验（需要网络）

| 脚本 | 用途 |
|---|---|
| `python scripts/release_notes.py` | 从 CHANGELOG 生成 Release 正文（发版流水线调用） |
| `python scripts/verify_release.py [--tag v<版本>] [--previous <上一版本>]` | 推完 tag 后回头确认线上结果：Release 状态、资产齐全且体积非 0、说明正文、最近 Actions 结论、`check_for_update(上一版本)` 能看到新版本。只读 GitHub 公开 API，无需 token |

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

## 运行时数据隔离（tests/isolation.py）

`MediaConverter()` 内部持有真实 `HistoryManager`，默认落盘到程序目录的 `history/`。
用例只要让 `_run_ffmpeg` 走成功路径（哪怕 `subprocess.Popen` 是 mock 的），
`add_record` 就会写进开发者本机真实的历史文件——**曾经每跑一次
`tests.test_converter_core` 都会改写 `history/history.json` 的时间戳**。

`tests/isolation.py` 把 `core.paths.data_root()` 钉到临时目录（`history/`、`tmp/`、
`presets.json`、FFmpeg 指纹缓存全部跟着走），两种用法：

```python
from isolation import DataRootIsolation, temp_data_root

# 1) 整个模块（会实例化 MediaConverter 的模块推荐这样写）
_ISOLATION = DataRootIsolation()

def setUpModule():
    _ISOLATION.start()

def tearDownModule():
    _ISOLATION.stop()

# 2) 单个用例
with temp_data_root() as root:
    ...
```

规则：

- 新增用例只要可能走到 `convert()` / `_run_ffmpeg()` / `HistoryManager` 落盘，就套上面的隔离；
- `scripts/e2e_smoke.py` 也在入口调用 `paths.override_data_root(tmp/e2e-data)`，避免冒烟跑一次就往仓库 `history/` 写真实记录；
- **不要**给 `tests/test_paths.py` 套：它专门验证 `data_root()` 的回落逻辑，patch 掉会失去意义；
- 验收方式：跑完用例后 `git status` 里 `history/` 的 mtime 不应变化（该目录本身被 gitignore，看时间戳）。

## 共享假件与共享 App 会话（tests/fakes.py）

TUI 侧（`test_tui_app.py` / `test_tui_update.py`）的公共测试基础设施都在 `tests/fakes.py`：

- **`FakeConverter`**：两个文件原先各有一份、接口已经漂移的假 converter 合并为唯一实现（取并集）。
  新用例直接 `from tests.fakes import FakeConverter`，不要再复制一份。
- **`AppHost` + `TuiAppCase`**：headless App 会话**常驻复用**，而不是每个用例 `run_test()` 新建。
  原因：`App.run_test()` 每次挂载都要解析并应用整棵界面的 CSS（约 90 个控件，单次 ≈0.7s），
  Textual 首次挂载某个 `Screen` 子类还会 `stylesheet.reparse()` + 全树重应用（≈0.4s）。
  逐个用例新建 App 会把这两笔成本乘以用例数——这是 TUI 用例原先 275s 的主因；复用后两文件合计约 19s。
- **`wait_until` / `settle`**：事件驱动等待（`sleep(0)` 转圈 → 1ms~20ms 退避，10s 有界），
  用来替代 `pilot.pause(0.2/0.3)` 这类固定睡眠；普通状态断言用 `settle` 即可。
- **`_reset_shared_app()` / `_reset_update_app()`**：用例之间复位控件值、内部标志与结果表。

写 TUI 用例的规则：

- 继承 `_TuiCase`（`test_tui_app.py`）或 `_UpdateCase`（`test_tui_update.py`），**不要**自己 `run_test()`；
  确实需要「全新启动语义」（例如启动那一刻的自动更新检查）才用文件里的 `_fresh_app()`。
- 断言前用 `wait_until(条件)` 而不是睡固定时间；等 worker 线程时先 `not thread.is_alive()` 再 `join`，
  别在会话协程里阻塞 `join`（会卡住会话事件循环）。
- 弹窗按钮动作用 `Button.press()`，别连点触发 0.2s 点击动画。
- 依赖了 Textual 私有 API（`textual.widgets._select`），**升级 textual 后必须重跑 TUI 用例**。
- 回退预案：若 CI 上出现 flake，最小回退是保留 `FakeConverter` + `wait_until`/`settle`，
  把 `_app()` 改回逐用例 `run_test()`（回到约 2.4s/用例），不需要改任何断言。

**耗时预算**：全量 `unittest discover tests` 当前 **2576 个用例**，Windows 本机约 1.5–3 分钟（GUI offscreen 用例占大头）；明显超过此范围先看是不是有人又在 TUI 用例里逐用例新建 App、加固定睡眠，或 GUI 用例没 mock 掉真实子进程 / 线程。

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
- **测试不得写项目目录**：临时文件用 `tempfile.TemporaryDirectory()`，运行时数据目录用 `tests/isolation.py` 隔离（见上），别让用例在仓库里造 `history/`、`tmp/` 或改写真实历史记录。
- **TUI 禁止 print** 与布局回归由 `test_tui_layers.py` / `test_tui_app.py` 静态与运行时兜底，改 TUI 必跑。
- **GUI 闪窗**：构造期间对无父控件调用 `setVisible/show` 会产生顶层窗口，`test_gui_no_flash_windows.py` 会抓。

## CI 失败排查

| 现象 | 常见原因 |
|---|---|
| ubuntu: `could not load the Qt platform plugin "offscreen"` | apt 依赖不全（补 `libxcb-*` / `libglib2.0-0t64`） |
| ubuntu/macos: 断言 Windows 字符串失败 | 用例没钉平台 → 用 `windows_platform()`，或改可移植断言 |
| macOS: `bash: VAR<?>: unbound variable` | 变量紧跟中文没写 `${VAR}`（bash 3.2） |
| Windows: 中文日志编码错误 | 缺 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8` |
| 打包 job: 缺产物 | `build.py` 参数变化、AppImage/dmg 脚本契约变化（跑 `test_pack_release.py` 的 `TestPackagingScripts`） |
