# MediaConverter 全面审查报告（架构 / 代码 / 测试 / 发布 / 安全）

> 后续修复记录见 [`2026-12-09-fix-log.md`](2026-12-09-fix-log.md)（含逐项状态与未完成项）。

- 审查日期：2026-12-09
- 审查对象：`D:\音视频转换`，`APP_VERSION = 5.6.6`，git HEAD `5be40ea`
- 规模：110 个 Python 文件 / 36,171 行（不含 `.venv`、生成物）；core 20 个模块、gui 33 个、tui 9 个、tests 42 个文件 / 1,197 个用例
- 环境：Windows 11 · Python 3.12.10 · PyQt6 6.12.1（Qt 6.12.0）· Textual 8.2.8 · 本机 FFmpeg 9.1
- 基线：`ruff check .` 通过；`unittest discover tests` 1,197 个用例全绿，本机 55.8s；真实 FFmpeg 端到端冒烟（`scripts/e2e_smoke.py`）16 项全通过
- 方法：通读 `core/` 全部模块 + GUI/TUI 关键路径 + 构建/发布/CI；对 8 个关键假设用真实 Qt 6.12 / FFmpeg 9.1 做了可执行验证（见文末「复现证据」）。**未修改任何源码**，只新增了本报告与 `tmp/review/` 下的验证脚本（`tmp/` 已被 gitignore）。

---

## 一、总体评价

**这是一份工程化程度明显高于同类个人/小团队项目的代码库。** 分层（core / gui / tui）、跨平台出口（`platform_compat`）、唯一版本源、失败诊断、更新包 fail-closed 校验、Agent 文档路由、静态契约测试，都是有意设计并落地的，不是"看起来像"。

但审查仍然发现 **1 个数据丢失级缺陷、10 个高优先级缺陷**，其中多数属于"测试全绿但用户会真实撞到"的类型：

| 优先级 | 数量 | 代表问题 |
|---|---|---|
| P0 | 1 | 视频拼接允许输出到输入文件 → `-y` 覆盖源视频，不可恢复（已实测） |
| P1 | 10 | GIF 输入 100% 转换失败；GUI 槽/线程异常导致进程静默 abort；替换音频音画错位；TUI 弹窗期间快捷键可叠任务；TUI 批量静默覆盖；批量对话框取消后 UI 卡死；Release 可静默缺 `setup.exe`；发布链供应链无锚点；打包产物零运行验证 |
| P2 | 20 | 更新器不在安装时复核哈希、版本容错会降级、历史记录坏元素导致转换永久失败、超时阈值误杀、取消残留半成品、侧栏折叠后无法自动展开、批量表格错行、历史回放参数残留、GUI 线程算 SHA256/跑 ffprobe、主题图标落 `%TEMP%`、TUI 退出漏清理、英文界面中文残留、文档/CI 契约失效等 |
| P3 | 16 | quality 无上界、extra_args 只在视频出口生效、GPU 重试启发式、旋转+裁剪切序、平台判断泄漏、硬编码颜色兜底、重复图标、文档数字过期、AppImage/dmg 细节、安装变体并存等 |

**分项评分（10 分制，主观）**：架构 8.0 / 代码质量 7.5 / 可靠性 6.5 / 安全 7.0 / 测试 7.0 / 发布工程 6.0 / 文档 8.0。

**一句话结论**：架构方向正确、工程骨架扎实；当前最该做的不是重构，而是**补 3 个用户可感知的硬缺陷（拼接覆盖、GIF 输入、异常静默崩溃）+ 修发布链的"绿灯但不完整"**，然后再做 core/TUI 的拆分与类型化。

---

## 二、架构评估

### 2.1 分层与依赖（实际形态）

```
main.py (GUI 入口)                     tui.py (TUI 入口)
   │                                      │
gui/ ──────────────┐          ┌────────── tui/
   │               │          │
   └────────────► core/ ◄─────┘
      (纯逻辑：转换引擎 / 探测 / 队列 / 历史 / 更新 / 路径 / 平台兼容)
                     │
        build.py / pack_release.py / build_installer.py / packaging/*（发布）
```

实测结论（与文档一致，且有自动化兜底）：

- `core/` **确实零 Qt / Textual 依赖**（`tests/test_imports.py`、`tests/test_tui_layers.py` 静态 + 动态双证）。
- `tui/worker.py` 零 textual 依赖；`tui/log_bridge.py` 能在 `import tui.app` 之前工作；入口顺序 `tui.py` 有测试兜底。
- GUI / TUI 互不 import，只共享 `core/`。
- 平台专有调用只有 0 处泄漏到 `platform_compat.py` 之外（见 §6 的 2 处例外：`os.name` 判断，不是平台 API）。
- 子进程 24 处 `Popen/run` 中，生产代码 **全部**带 `no_window_kwargs()`，无 `shell=True`、无 `eval/exec/pickle/os.system`。

### 2.2 设计上做得好的地方（建议保留，不要"重构掉"）

1. **唯一版本源 + 发布前硬闸门**：`core/constants.APP_VERSION` → `release.yml` 的 `version` job 在构建前硬校验 `tag == v<APP_VERSION>`，这是防"Release 挂 vX、资产是 vY"的正确做法。
2. **更新包校验 fail-closed**：下载先写 `.part`、SHA256 通过才 `os.replace`；缓存复用前重算哈希；拿不到校验值拒绝安装；zip-slip 双重校验。链路设计是完整的（缺口在"安装时刻"，见 P2-1）。
3. **取消的代际设计**（`_cancel_gen` + 入口快照 + `_process_lock`）消除了"取消后任务偷偷启动"的 TOCTOU；读取线程 + `Queue` + deadline 避免管道挂起死锁；读完管道显式 `wait()` 取返回码。
4. **跨平台契约单点化**：`no_window_kwargs()` / `open_path()` / `FFMPEG_EXE` / `path_sep()` / `shell_join()` / `decode_console_output()`，POSIX 上不会 `AttributeError`。
5. **可测试性设计**：`core/` 纯逻辑 + `tests/platform_fixtures.py` 真机复现三平台分支 + `tests/isolation.py` 隔离运行时数据 + `tests/fakes.py` 共享 TUI App 会话（把 TUI 用例从 275s 降到 ~19s）。这些是有效工程，不是摆设。
6. **文档即契约**：根 `AGENTS.md` 四段 ≤200 行、模块 `Agent.md`、`docs/agent-guides/*`，并有 `test_agents_docs.py` 校验行数/章节/链接。

### 2.3 结构性债务（不紧急，但会持续放大成本）

| 问题 | 证据 | 影响 |
|---|---|---|
| `MediaConverter` 是 862 行 God object | `core/converter.py:95-862`：路由 + 命令拼装决策 + 进程执行 + 进度 + 失败诊断 + GPU 重试 + 日志落盘 + 历史 + 格式基线；14 个纯转发方法（279-315） | 三条 UI 路径都从同一入口过；Graph 依赖深；单测大量 mock `_run_ffmpeg` 而非验证命令 |
| 格式基线住在执行引擎 | `core/converter.py:834-862` `get_default_opts()` | 正是 `options_builder` 文档中"三条路径各写一份"的根源位置，应移到 `core/format_baselines.py` |
| GUI `MainWindow` 7 类职责 / 943 行 | `gui/main_window.py`：导航 + 响应式 + GPU + FFmpeg 安装 + 托盘 + 关于 + 更新 + 退出清理 | 难单测；托盘/更新/安装应拆 controller |
| TUI `app.py` 2,075 行 / 96 方法，`worker.py` 1,776 行 | 实测行数（文档写的 1872/1458 是**非空行**，已过期） | 单次上下文难以安全 review；`app.py` 已混入预设/更新/历史业务与 UI 线程磁盘 I/O（`tui/app.py:48/1293-1420/1839-1843`） |
| 更新流程三段复制 | `gui/main_window.py:814-818`、`tui/modals_update.py:754-757`、`core/updater_script.py:525-534` 各写一遍"安装前复核 SHA256" | 任一处漏掉不会有测试发现，属"巧合一致"而非结构保证 |
| 媒体类型/唯一路径表 4 份 | `gui/main_window.py:69`、`gui/dialogs/batch_dialog.py:42`、`gui/widgets/history_table.py:32`（自带扩展名表）、`gui/pages/convert_page.py:55` + `batch_dialog.py:70`（`_unique_path` 逐字重复） | `core.constants` 加扩展名时三处会漂移 |
| 无类型检查 / 无覆盖率 / 无 pyproject | 仓库无 `pyproject.toml`、无 mypy/pyright、CI 无 coverage | 36k 行纯动态类型，重构风险只能靠测试兜底 |

**架构建议（按投入产出排序）**：
1. 把 `get_default_opts` 移出 `converter`；`converter` 只保留"执行编排"，转发方法改组合对象直接调用。
2. 新增 `core/update_service.py`（或 `core/update_apply.py`）：`check → select → download → verify → apply` 单一入口，GUI/TUI 只做展示与确认。
3. GUI 拆 `TrayController` / `UpdateController` / `FfmpegSetupController`；`MainWindow` 回到"导航 + 布局 + 生命周期"。
4. TUI 按 `actions_jobs.py` / `convert_form.py` / `results_history.py` / `presets_ui.py` / `update_flow.py` 拆，`app.py` 目标 <600 行；保留 `_theme_pref_*` 在 `app.py`（测试 patch 点）。
5. 增加 `pyproject.toml`：`[tool.ruff]` 收敛到 `core/` 的 `F401/I/UP/B`，`mypy core/ --check-untyped-defs`，CI 加 `coverage --fail-under`。

---

## 三、缺陷清单

> 标注「**实测**」= 本次用真实 Qt/FFmpeg 复现；「代码核实」= 逐行读过并确认路径；「推断」= 依赖外部行为，未在本机复现。

### P0（数据丢失）

#### P0-1 视频拼接允许输出 = 输入文件 → `-y` 覆盖源视频，不可恢复

- 位置：`core/converter.py:317-357`（`concat_videos` 全入口无冲突检查）、`gui/dialogs/concat_dialog.py:153-175`（`getSaveFileName` 不拦）、`tui` 拼接路径同样直接透传
- 证据（实测）：

```text
concat_videos([a.mp4, b.mp4], output=a.mp4) -> True
a.mp4 大小：72,040 B  ->  106,886 B（原文件内容被拼接结果替换）
```

- 为什么 FFmpeg 自带的"输入输出相同"保护没生效：`-i` 参数是 concat 清单 `.txt`，真实分片路径在清单里；FFmpeg 看不到"输出 == 某个输入"，`-y` 直接在原文件上创建/截断。
- 影响：源视频被静默替换/截断，属不可恢复数据丢失；TUI/批量的"同名重跑"也会二次覆盖。
- 建议：`concat_videos()` 入口用 `os.path.samefile` / `realpath + normcase` 拒绝与任一输入相同的输出；同时校验输出扩展名属于 `VIDEO_EXTS`；补一条回归用例。
- 置信度：**高（实测）**

### P1（高：功能失效 / 崩溃 / 发布链断裂 / 静默覆盖）

#### P1-1 `.gif` 输入被路由进"图片转视频"，`-loop 1` 对 gif demuxer 不存在 → GIF 转任何视频 100% 失败

- 位置：`core/converter.py:660-663, 689-702`、`core/command_builder.py:411-416`
- 证据（实测，FFmpeg 9.1）：

```text
$ ffmpeg -y -loop 1 -i out.gif -c:v libx264 -t 5 -pix_fmt yuv420p -map_metadata 0 out.mp4
Option loop not found.
Error opening input files: Option not found
```

- 原因：`.gif` 同时在 `VIDEO_EXTS` 与 `IMAGE_EXTS`（`core/constants.py:5-6`），`build_command` 先判 `is_image_input` 走图片分支；`-loop` 是 image2 demuxer 的选项，gif demuxer 只有 `ignore_loop`。
- 可达性：GUI 文件框/拖放、批量页、TUI 都把 `.gif` 当视频收（`gui/widgets/file_drop.py:197-209`、`gui/dialogs/batch_dialog.py:43`、`tui/worker.py:746`）。
- 影响：用户选 GIF 转 mp4 必失败，且错误文案落进"FFmpeg 未能完成转换"的兜底，排查成本高；GPU 路径还会再白跑一次 CPU 重试。
- 建议：`is_image_input = input_ext in IMAGE_EXTS and input_ext != '.gif'`；GIF 走普通视频分支（动画用 `-ignore_loop 0` 显式表达）；补 gif 输入用例。
- 置信度：**高（实测）**

#### P1-2 GUI 槽函数 / QThread `run()` 内未捕获异常 = 进程静默 abort，且没有 `sys.excepthook`

- 位置：`main.py:57-59`（只装文件日志，无 `sys.excepthook` / `qInstallMessageHandler`）、`gui/dialogs/batch_dialog.py:302-309`（槽内裸 `iterdir()`）、`gui/workers/update_worker.py:128`（下载只捕 4 类异常）
- 证据（实测，PyQt6 6.12.1 / Qt 6.12.0）：

```text
QTimer 槽内 raise RuntimeError        -> 进程退出码 -1073740791 (0xC0000409)，stderr 有 traceback
QThread.run 内 raise RuntimeError     -> 同样退出码 -1073740791
```

- 可达路径举例：
  - 批量页"添加文件夹"选中无权限目录（Windows `C:\System Volume Information`、OneDrive 占位目录），`iterdir()` 抛 `PermissionError` → 闪退；
  - 下载更新时网络 chunked 断流，`http.client.IncompleteRead` 不是 `OSError`（实测会从 `download_update` 原样穿出），`UpdateDownloadWorker.run` 没接住 → 闪退；
  - 历史 JSON 被改坏（`quality` 为字符串）→ `apply_options` 里 `QSpinBox.setValue` 抛 `TypeError` → 闪退。
- 为什么特别严重：GUI 用 `--windowed` 打包（`build.py:441-446`），安装版没有 stderr；用户只看到"窗口突然消失"，`converter.log` 也没有记录。
- 建议（必做）：`QApplication` 创建前安装 `sys.excepthook`（写 `converter.log` + `QMessageBox.critical`）；`qInstallMessageHandler` 收 Qt 告警；worker 的 `run()` 外层统一 `except Exception`（记录 + 发 failed 信号）；把槽内 IO（`iterdir`、`apply_options`、`QSpinBox.setValue`）加窄异常兜底。
- 置信度：**高（实测 abort + 代码路径核实）**

#### P1-3 替换音频模式下 `-ss/-t` 只作用于视频输入 → 新音轨从 0 开始，必然音画错位

- 位置：`core/converter.py:672-682`
- 证据（实测命令）：

```text
ffmpeg -y -ss 00:00:02 -t 2 -i av.mp4 -i newaudio.m4a -c:v copy -c:a copy \
       -map 0:v:0 -map 1:a:0 -map_metadata 0 -shortest replace.mp4
```

`-ss/-t` 是输入选项，只作用于紧跟的输入 0；输入 1（新音轨）没有 `-ss`。结果：视频从第 2 秒开始、音轨从第 0 秒开始，`-shortest` 只是让音轨被视频截断。

- 影响：所有"截取片段 + 替换音轨"的组合都是错的（差值为 `start_time`）；用户很难从成品发现。
- 建议：给音轨输入也加 `-ss`（或把 `-t` 移到输出侧），并为 replace_audio 分支补命令形状断言。
- 置信度：**高（FFmpeg 语义 + 实测命令）**

#### P1-4 TUI 模态窗打开时 App 级快捷键仍生效 → 可叠加弹窗、双任务并行、`_pending_request` 被覆盖

- 位置：`tui/app.py:207-222`（App `BINDINGS`）、`tui/modals_files.py:33/69/127/207`（Modal 只绑定 escape）、全库无 `check_action`；`tui/app.py:1018-1058`、`1085-1111`
- 证据（代码核实 + Textual 绑定语义）：

```python
# action_convert 有 _ensure_idle，但 _ensure_idle 只查 _busy / _installing_ffmpeg（无模态窗检查）
self._pending_request = request
if Path(target).exists():
    self.push_screen(OverwriteModal(target), self._on_overwrite_decided)  # 再按 c 会再 push 一个
```

`action_about` 反而显式写了 `if len(self.screen_stack) > 1: return`（`tui/app.py:1513`）——说明作者知道要防叠窗，但 convert/batch 没做。

- 影响：`OverwriteModal` 未关时按 `c`/`b` 可再叠一层；两个回调共享 `_pending_request`，先关的窗拿到后一次请求；`b` 与 `c` 组合可让批量与单文件共用同一 `MediaConverter`，`set_callbacks` / `reset_cancellation` 互相覆盖；`_on_convert_done` 提前把 `_busy=False`，界面误判空闲。
- 建议：实现 `check_action()`，模态栈 >1 时禁用除 quit/escape 外的 App 动作；把"开始任务"收敛到唯一入口 `_begin_job()`（内含 `_ensure_idle` + 置位）。
- 置信度：**高（代码 + Textual 绑定链；未做按键级 run_test 复现）**

#### P1-5 TUI 批量/拼接静默覆盖既有输出，且不校验输入媒体类型（与 GUI 明确分叉）

- 位置：`tui/worker.py:789-806`（`output_path` 只拼名）、`tui/worker.py:1317-1319`（`queue.add_task` 直接用）、`core/converter.py:666`（始终 `-y`）；对照 `gui/dialogs/batch_dialog.py:426-428, 449`（GUI 跳过类型不匹配 + `_unique_path`）
- 证据（代码核实）：

```python
# TUI：无 exists/unique 检查
queue.add_task(request.input_file, output_path(request), build_options(converter, request))
# GUI：类型不匹配直接跳过；输出永不覆盖
if media_type != _input_media_type(p.suffix.lower()): ... continue
output = _unique_path(output)
```

- 影响：批量重跑同一列表 = 二次覆盖且无提示；混合类型列表在 GUI 会被跳过并告警，在 TUI 会按当前媒体类型硬转，只在最后给 `x/y 成功`。
- 建议：`run_batch` 前统一存在性检查（与 GUI 对齐 `unique_path` 或一次性汇总弹 OverwriteModal）；`batch_requests_from_text` 复用 GUI 的媒体类型校验。
- 置信度：**高（代码核实）**

#### P1-6 批量对话框取消超时后永久卡死；`BatchWorker` 从不发 `finished`，`deleteLater` 是死连接

- 位置：`gui/dialogs/batch_dialog.py:564-574`、`476-478`、`526-537`、`576-594`；`gui/workers/convert_worker.py:48-70`（`BatchWorker.run` 无 `finished.emit`）；`gui/workers/base.py:14`（自定义 `finished` 覆盖 `QThread.finished`）
- 证据（代码核实）：

```python
# _cancel_batch：超时直接 return，但按钮在开始批量时已被全部禁用
self._is_running = False
if not self._worker.wait(10000):
    self.label_status.setText("正在停止后台任务，请稍候...")
    return
# _on_all_done：之后即使线程结束也会被 _is_running=False 丢弃
if not self._is_running: return
```

- 影响：批量里有 2 个并发 ffmpeg / 机械盘 / 大文件时，10s 超时很容易发生 → 开始/添加/移除/清空全禁用，`_on_all_done` 被吞，UI 永久卡住；`_set_idle()` 直接把 `_worker=None`，而 `run()` 里还在 `finally: reset_callbacks()`，存在"QThread 运行中被销毁"的崩溃窗口（实测该窗口 abort 可复现，只要 emit 后还有 1s 收尾）。
- 建议：`_cancel_batch` 超时保留"停止中"态并接 `QThread.finished → _set_idle`；`BatchWorker.run` 末尾 emit 自定义信号；`deleteLater` 只挂原生 `QThread.finished`；`_worker=None` 前确认 `not isRunning()`。
- 置信度：**高（代码核实 + QThread 窗口实测）**

#### P1-7 Release 找不到 Inno Setup 时静默 `exit 0`，安装版自动更新链断裂但 CI 全绿

- 位置：`.github/workflows/release.yml:203-229`、`:428-438`；`build_installer.py:184-187`
- 证据：

```pwsh
choco install innosetup --no-progress -y
...
if (-not $iscc) {
  Write-Warning '未找到 ISCC.exe（Inno Setup 不可用），跳过安装包编译；本次只产出便携版 zip'
  exit 0        # 步骤成功
}
```

```bash
# release-assets 只 warning，require() 不检查 setup.exe 数量
if [ "$has_setup" -eq 0 ]; then echo "::warning::..."; fi
```

- 影响：choco 网络/源失败、Inno 安装失败都会让该 Release 缺 `*-setup.exe`；`core/updater.py:893-907` 按名找资产，安装版客户端 fail-closed 直接"该版本未提供更新包"→ 该版本所有安装版用户收不到自动更新，而 CI 全绿。`require` 也只断言"每类至少 1 个"，不校验 Windows 四件套（4 zip + 4 setup）数量。
- 建议：找不到 ISCC 一律 `exit 1`；`choco install innosetup --version=<pin> -y`；`release-assets` 断言 4 zip / 4 setup / 1 AppImage / 1 dmg 与 SHA256SUMS 条数一致。
- 置信度：**高（代码核实）**

#### P1-8 Linux 与 macOS 的 `MediaConverter-v*-slim.tar.gz` 同名，重命名"先到先得"导致平台身份不确定

- 位置：`pack_release.py:43-48`（包名模板不含平台）、`release.yml:379-401`（遇到同名才加 `-linux/-macos` 后缀）
- 证据：Linux 产出 `MediaConverter-v5.6.6-slim.tar.gz`；macOS 产出同名的 `.app` 归档；`find` 顺序取决于解压目录项顺序。
- 影响：同一 tag 两次发版，无后缀文件可能是 Linux 也可能是 macOS；README/第三方按名下载会拿到 `.app` 给 Linux。客户端自动更新只在 Windows，影响面有限但是真实发布缺陷。
- 建议：包名强制带平台后缀（由 `pack_release.py --platform-tag` 直接产出），删除冲突改名逻辑。
- 置信度：**高（代码核实）**

#### P1-9 发布链无完整性锚点：FFmpeg 从 latest URL 下载且不校验、依赖未 hash-lock、Actions 未 pin SHA、产物无签名

- 位置：`build.py:53, 251-325`；`requirements.txt`/`requirements-dev.txt`；`.github/workflows/*.yml`（`actions/*@v7`）；`build.py:431-459`（无 `--version-file`）；`packaging/macos/make_dmg.sh:82-87`（无 `codesign`/`notarytool`）
- 影响：
  - 上游 gyan.dev 内容变化或被攻破 → 任意二进制被塞进 Full 版产物（GUI/TUI 两个 full zip + 两个 full setup.exe），而发布链只对"自己产出的文件"算 SHA256；
  - 同 tag 重跑必然拿到不同 FFmpeg（不可复现）；
  - Actions major tag 是可变引用，构建机被投毒的 action 可直接改产物；
  - macOS `.app` 未签名未 notarize，用户从浏览器下载后 Gatekeeper 可能报"已损坏"；Windows 主程序无版本资源、无签名，SmartScreen 劝退。
- 建议：固定 FFmpeg release URL + 期望 SHA256；`pip-compile --generate-hashes`；Actions 全部 `@<40位SHA>`；`build.py` 加 `--version-file`；有证书则 `signtool` / `codesign + notarytool`，无证书至少 ad-hoc 签名并在 README 写明 `xattr`。
- 置信度：**高（代码核实；macOS 拦截表现为推断）**

#### P1-10 打包产物从未被运行验证：CI 只检查目录/文件存在，`e2e_smoke.py` 明确"不进 CI"

- 位置：`scripts/e2e_smoke.py:3`；`.github/workflows/ci.yml:199-212, 276-293`
- 影响：onedir 漏 data 文件（`ico/`、`gui/styles/material.qss`）、AppRun 坏链、`.app` 启动即崩、缺 VC 运行库——CI 全绿，用户装完才炸。`e2e_smoke.py` 跑的是源码树（`import core`），不是产物。
- 建议：`package`/`build` job 末尾跑 `./MediaConverter-slim/MediaConverter-slim --version`（GUI 用 offscreen 启动 3s 退出）、`MediaConverterTUI-slim` 冒烟；AppImage 用 `--appimage-extract-and-run` 跑同一冒烟。
- 置信度：**高（代码核实）**

### P2（中：真实缺陷 / 安全纵深不足 / 可用性明显受损）

#### P2-1 更新器脚本不在"安装时刻"复核 SHA256；`.ps1` 固定路径、非原子写、`-ExecutionPolicy Bypass`

- 位置：`core/updater_script.py:525-534`（Python 侧只校验一次）、`:272`（脚本再打开同一文件不校验）、`:547-555`（`powershell.exe -File`）、`:537-542`（固定 `apply_update.ps1` + `write_text`）
- 影响：校验通过后、主程序退出前有最长 180s 窗口（`UPDATER_WAIT_TIMEOUT_SECONDS`），本机可写 `tmp/updates` 的进程可替换 `$Package` / `.ps1`；两个实例同时更新会截断同一脚本。`downloaded_sha256` 又取自本机可写的 `history/update.json`，只能证明"文件没变"，不能证明"来自 Release"。
- 建议：把期望哈希渲染进模板，脚本在 `OpenRead` / `Start-Process` 前用 `Get-FileHash` 复核；脚本改用 `mkstemp` 唯一名 + 独占写，或 `-EncodedCommand` 不落盘；安装前把 Release 权威 `digest` 作为锚点。
- 置信度：**高（代码核实）**

#### P2-2 `find_update_asset` 容错分支完全不看版本号 → 可能装回旧版本

- 位置：`core/updater.py:926-940`；测试把该行为固化：`tests/test_updater.py:480-487`（`5.7.1` 匹配 `5.7.0` 资产视为期望）
- 影响：同 Release 挂有旧版资产（重发/补传/误挂）时，精确匹配落空 → 容错分支返回第一个 `*-full.zip`，把用户"更新"成更旧版本；之后再提示更新，形成循环。
- 建议：解析资产名中的版本并要求 `== latest.version`（或多候选取最高并 `>= current`）；测试改成"旧版本包不被选中"。
- 置信度：**高（代码 + 测试核实）**

#### P2-3 更新下载未覆盖 `http.client.HTTPException`，`IncompleteRead` 原样穿出（与 P1-2 叠加为闪退）

- 位置：`core/updater.py:1021, 1046-1054`；`gui/workers/update_worker.py:121-130`
- 证据（实测）：伪造 response 的 `read()` 抛 `IncompleteRead`，`download_update` 抛出的异常类型为 `http.client.IncompleteRead`，`isinstance(OSError)=False`、`isinstance(UpdateError)=False`。
- 建议：`download_update` / `_fetch_text` 增加 `http.client.HTTPException`；worker 外层加 `except Exception`。
- 置信度：**高（实测）**

#### P2-4 `HistoryManager` 只校验容器不校验元素 → 坏历史文件让后续每次转换都"失败"

- 位置：`core/history.py:36-39, 74`；`core/converter.py:617` 会把 `AttributeError` 吞成"转换失败"
- 证据（实测）：`{"recent": ["x"]}` → `add_record` 抛 `AttributeError: 'str' object has no attribute 'get'`。
- 影响：`_run_ffmpeg` 成功路径调用 `add_record`，异常被 `except ... AttributeError` 捕获 → 返回 False，用户看到"转换失败"但文件其实已生成；且每次转换重复失败，直到手工删历史。
- 建议：`load_history` 过滤非 dict 元素；`add_record` 双保险；损坏文件改名备份并 warning。
- 置信度：**高（实测）**

#### P2-5 队列取消语义：被取消任务计为"失败"，未提交任务不发 `on_task_done`

- 位置：`core/queue.py:139-144, 160-163`
- 影响：用户点取消后 `on_all_done(failed, total)` 报"全部失败"；跳过提交的任务停在 `cancelled` 但 UI 收不到完成事件 → 计数/列表错位；`future.cancel()` 从未使用。
- 建议：结果三态（`True/False/None`），`on_all_done` 增加 `cancelled_count`，被跳过任务也发回调。
- 置信度：**高（代码核实）**

#### P2-6 转换超时 = 时长×10+120 一次性算死：慢而健康的转换会被误杀，真挂死又要等太久

- 位置：`core/converter.py:519-524`
- 影响：4K 10bit HEVC + libx265 slow 在弱 CPU 上可能低于 0.1× 实时，1 小时素材 10 小时后被强杀；且 `timed_out` 让 GPU→CPU 重试直接放弃；反向：2 小时视频挂死要等 20 小时。
- 建议：改为"无进度心跳超时"（连续 N 秒 `time=` 不前进才终止），绝对上限保留但放大；超时把最后进度写进日志。
- 置信度：**中高（阈值语义确定）**

#### P2-7 取消/失败不清理半成品输出，GUI 下次自动生成 `_1` 副本

- 位置：`core/converter.py:577-580, 613-616`；`gui/pages/convert_page.py:55-64`
- 证据（实测）：kill 正在写的 ffmpeg 后，目标路径留下 0 字节文件；`cleanup()` 用 `terminate()` 时通常留下非零半成品。
- 影响：用户目录出现"看起来像成品"的损坏 mp4；批量下会被下一次任务覆盖或被误用。
- 建议：全程写 `xxx.part`，成功后 `os.replace`；或失败/取消且 `produced` 为真时删除并提示。
- 置信度：**高（实测 + 代码核实）**

#### P2-8 `_info_cache` 无锁且不随文件变化失效；`OrderedDict` 并发 `move_to_end` 可抛 `KeyError`

- 位置：`core/probe.py:36-55`；`core/converter.py:476`（每个转换都走）
- 影响：`ConversionQueue` 默认 2 线程共享同一 `MediaConverter`，`get` 与 `move_to_end` 之间被另一线程 `popitem` 掉同一 key → `KeyError`；`_run_ffmpeg` 的 except 元组不含 `KeyError`，单文件 worker 会整体失败；同名文件被替换后 duration/分辨率永远返回旧值，影响 ETA、超时阈值与体积估算。
- 建议：加锁；key 改为 `(abspath, st_mtime_ns, st_size)`。
- 置信度：**高（代码事实；触发需 >200 个不同文件 + 并发）**

#### P2-9 侧栏自动折叠把自己写进 `_user_collapsed`，窗口拉宽后导航永久停在 rail

- 位置：`gui/widgets/sidebar.py:200-225`（`set_collapsed` 无条件 `emit`）、`gui/main_window.py:226-239`
- 影响：窗口缩到 <1040px 一次后，`_user_collapsed=True`，此后无论多宽都不自动展开；窄窗口里手动展开又会被下次 resize 覆盖。现有测试只覆盖"先手动折叠再变宽"。
- 建议：自动折叠用 `_apply_collapsed(collapsed, emit=False)`，或 `MainWindow` 加 `_auto_collapsing` 重入标志。
- 置信度：**高（代码核实）**

#### P2-10 批量对话框任务状态错行：被跳过的文件仍占表格行，`task_id-1` 整体上移

- 位置：`gui/dialogs/batch_dialog.py:426-428`（`continue`）、`449-451`（跳过的没进 tasks）、`501-513`（`row = task_id - 1`）
- 影响：只要有一行因类型不匹配被跳过，后续所有任务状态写错行，最后一行永远"等待中"，进度永远到不了 100%。
- 建议：任务携带原始行号；被跳过的行显式置"已跳过"并纳入计数。
- 置信度：**高（代码核实）**

#### P2-11 历史回放 `apply_options` 不复位 → 上一次的裁剪/分辨率/截取/智能压缩残留

- 位置：`gui/widgets/param_panel.py:1082-1147`（只在字段存在时覆盖，无 else 复位）、`:1083-1089`（分辨率）、`:1128-1147`（裁剪/截取）
- 影响：用户回放一条"无裁剪、无截取"的历史记录时，面板里上一次的裁剪尺寸、分辨率、帧率、`check_trim`（连同旧起止时间）仍然生效 → 文件被静默裁短/降分辨率；`check_compress` 从不复位。
- 建议：`apply_options` 先按媒体类型整体复位到 `ConvertOptions()` 的空值，再写入记录字段。
- 置信度：**高（代码核实）**

#### P2-12 打开更新提醒窗时在 GUI 线程重算更新包 SHA256（最高 150MB）

- 位置：`gui/dialogs/update_dialog.py:185-219`（`showEvent → QTimer.singleShot(0, _maybe_auto_download)`）、`core/updater.py:558-575`（`existing_download` 重算 `file_sha256`）
- 影响：`tmp/updates/` 有缓存包时，每次打开提醒窗都主线程整包哈希；机械盘/杀软下界面停顿数秒，进度条不动。
- 建议：缓存复核挪到后台 worker；UI 显示"正在校验已有更新包…"。
- 置信度：**中高（代码核实；耗时依赖包体/磁盘）**

#### P2-13 主题图标渲染失败时回落到系统 `%TEMP%`，违反 paths 契约（实际触发概率低）

- 位置：`gui/theme.py:481-483`（图标根 = `history_dir()/.icons`，已按 paths 回落）、`:514-521`（`render_icons` 抛 `OSError` 时退系统 `%TEMP%/mediaconverter-icons`）
- 影响：注释写的是"程序目录不可写"，但图标根其实在 `history/`（已自动回落用户目录），所以该分支只在 SVG 渲染/写入异常时触发；一旦触发，图标落到项目外的 `%TEMP%`，不受清理策略管、被系统清掉后图标空白。与 `AGENTS.md:38`（唯一例外是用户数据目录）和 `core/Agent.md:85` 不一致，且无测试。
- 建议：回落 `paths.user_data_dir()/icons`；补渲染失败用例。
- 置信度：**高（代码核实）；影响面偏低**

#### P2-14 TUI 退出/取消漏掉 probe/crop 清理；crop 的 ffmpeg 不在 `_active_processes`，非 daemon 线程池让进程可能残留

- 位置：`tui/app.py:1517-1527`（只拦 `_busy` / `_installing_ffmpeg`）、`tui/app.py:486-496`（UI 线程同步 `cleanup()`，内部 `wait(timeout=3)`）、`core/probe.py:199-217`（cropdetect 裸 `subprocess.run`）
- 影响：长视频黑边检测/探测进行中按 `q` 可退出，`cleanup()` 杀不掉 crop 的 ffmpeg → 孤儿进程继续占 CPU/文件；退出瞬间 UI 线程阻塞；`_installing_ffmpeg` 期间（winget 挂死）用户完全被困住。
- 建议：把 probe/crop 纳入运行中作业计数与退出守卫；crop 检测走 converter 的进程登记；`on_unmount` 非阻塞清理；给安装加"强制退出"路径。
- 置信度：**高（代码核实；孤儿进程存活行为为推断）**

#### P2-15 英文界面中文残留：core 运行时日志与 TUI 自身 45 处中文 `logger.*` 直接进日志面板

- 位置：`tui/app.py:558-586`（只过滤 GPU 文案与两处失败块）、`core/converter.py:559/578/590`（超时/取消/成功）、`tui/worker.py`（12 处中文 `logger.*`）
- 影响：`MEDIACONVERTER_LANG=en` 下仍然一半英文一半中文；`logger.error(..., exc_info=True)` 还会把 traceback 刷进面板。
- 建议：core→面板通道统一收敛到 `_apply_event('log')`（或加中文→英文查表，无表则丢弃并 debug）；TUI 自身日志改 `debug` + `t()`。
- 置信度：**高（代码核实，45 处已统计）**

#### P2-16 TUI 进度无节流 + 结果表每次全量重建（O(n²)）

- 位置：`core/converter.py:542-549`（每个进度行 3 个回调）、`tui/app.py:531`（`call_from_thread` 阻塞往返）、`tui/app.py:1856-1875`（`_append_result` → `_render_results` 全表重建）
- 影响：批量 200+ 时明显掉帧/进度滞后；慢终端更明显。
- 建议：进度事件 50–100ms 合并；结果表增量 `add_row`，仅过滤词变化时全量重绘。
- 置信度：**中高（机制确定，卡顿阈值为推断）**

#### P2-17 CI 的 `paths-ignore: **.md / docs/**` 让文档契约测试在最需要时缺席

- 位置：`.github/workflows/ci.yml:13-21`；而 `AGENTS.md:46` 声称 `tests/test_agents_docs.py` 会校验行数/章节/链接
- 影响：只改文档的 PR 完全跳过 CI，根文档膨胀、断链、路由缺失都不会被发现——正是该测试存在的理由。
- 建议：docs 变更也跑 `unittest tests.test_agents_docs tests.test_release_notes`，或把这两个测试拆成必跑 job。
- 置信度：**高（代码核实）**

#### P2-18 文档与代码失同步（3 处关键论断）

| 文档 | 论断 | 代码事实 |
|---|---|---|
| `README.md:125` | 自动检查"**每次启动程序都会查询一次**" | `core/updater.py:78` `AUTO_CHECK_INTERVAL=6h`，`:479-481` 不足 6 小时直接返回 False（文档自身 v5.6.6 已改口径） |
| `docs/agent-guides/testing.md:123` | 全量约 **32s（约 1100 个用例）**、>90s 视为回归 | 实测 1,197 用例 / 55.8s（本次本机）；CHANGELOG 自述 1197 |
| `docs/agent-guides/testing.md:17-28` | 用例布局表 35 个文件 | 实际 42 个，缺 `test_anim.py`、`test_winui_spec.py`、`test_gui_menu_style.py`、`test_app_settings.py`、`test_release_notes.py`、`test_gui_install_worker.py` |

- 影响：给后续维护者/Agent 的"权威数字"是错的，阈值失去参考价值。
- 建议：把耗时/用例数改为"约 60s / 1200"，并让 `test_agents_docs` 不校验数字（或从测试输出自动生成）。
- 置信度：**高（实测）**

#### P2-19 Release 说明找不到 CHANGELOG 段落时只 warning，不阻断

- 位置：`scripts/release_notes.py:129-131`；`release.yml:350-359`
- 影响：忘写 CHANGELOG（发版只需改 `APP_VERSION` + 打 tag）→ Release 正文变成"暂未写入"并已公开。
- 建议：`--strict` 默认开启，找不到即 `exit 1`；补测试。
- 置信度：**高（代码核实）**

#### P2-20 Inno Setup 脚本零真实覆盖：`.iss` 无任何内容断言，CI 从不编译安装包

- 位置：`tests/test_build_installer.py`（只测参数/名称/前置条件）；`ci.yml:198-212`（Windows 只打 slim，ci.yml 从不编译安装包；release.yml 会）
- 证据：`grep '\.iss' tests/` 无内容读取；5 个 `.iss`/`.isl` 当前 BOM 正确（实测 `EF BB BF`）、4 个 AppId 互异。
- 影响：BOM 被编辑器剥掉、AppId 复制粘贴撞 GUID、`users-modify` 丢失，都只在用户装不上时发现（叠加 P1-7 连发版都不会失败）。
- 建议：加静态契约测试（BOM/行尾/AppId 唯一/GUID 合法/`users-modify`/无 `compiler:Languages`），Windows CI 真编译一次。
- 置信度：**高（代码核实）**

### P3（低：边界/卫生/可维护性）

1. **quality 无上界**：`core/options.py:82-85` 只判负；`-crf 60` 实际被 x264 接受（实测 exit 0），所以不是崩溃，但语义错误、各硬件 `-cq/-qp` 取值范围未 clamp。建议 0-51 收敛。
2. **`extra_args` 只在视频重编码出口生效**：`core/command_builder.py:339` 是唯一追加点；GIF/音频/图片/流复制/图片转视频 5 个出口静默丢弃（实测音频出口无 `-movflags`）。且 GUI/TUI 均未暴露该输入，属"半死功能"。
3. **GPU→CPU 重试判据靠关键字黑名单**：`core/converter.py:79-84, 796-804`；`could not open` 会误判"与 GPU 无关"而漏重试；奇数尺寸/`Option not found` 等会白跑一遍 CPU。
4. **旋转 + 裁剪切序错误**：`core/command_builder.py:53-68` 先 `transpose` 后 `crop`，而裁剪值来自未旋转原文件；90°/270° 时裁错轴。建议 crop 移到 transpose 前。
5. **平台判断泄漏**：`core/constants.py:23`（`os.name == 'nt'`，文档允许的例外）、`tui/i18n.py:153`（自写 Win32 探测，与 `pc.user_language()` 语义不同）。
6. **`ffmpeg.exe` 字面量 3 处**：`core/ffmpeg.py:584`、`core/ffmpeg_setup.py:138, 530`；`scripts/e2e_smoke.py:66` 还缺 `no_window_kwargs()`（全仓唯一）。
7. **硬编码颜色兜底**：`gui/theme.py:265-268`（`LOG_COLORS` 三套调色板）、`:595`、`gui/widgets/progress_panel.py:205-206`。运行时主题管理器总会注入 token，这些是"无 theme_manager 时"的测试兜底；但违反"颜色只来自 token"的规则，且 `test_winui_spec` 只扫 QSS 不扫 Python。
8. **重复图标**：`icon.ico` 与 `ico/Miku.ico` SHA256 完全相同（269 KB ×2），可删根副本让 `build.py` 指向 `ico/Miku.ico`。
9. **`scripts/__pycache__` 残留**：4 个 `.pyc`（cpython-312/314），说明曾用不同 Python 直接执行脚本；已被 gitignore，但目录卫生差。
10. **`docs/TUI_PLAN.md`** 仍可被搜索命中（虽首屏有"归档"横幅），建议移入 `docs/archive/`。
11. **`build_appimage.sh` / `make_dmg.sh` 允许 `APP_VERSION` 环境变量覆盖并有 `unknown` 兜底**：CI 依赖"没人设 env"的隐式约定；建议只从 `core.constants` 读，读不到即失败。
12. **`pack_release.py` 的 `--version` 可任意覆盖**：本地误用会产出与 tag 不一致的资产名；建议仅测试可注入。
13. **AppImage/dmg 细节**：`sed -e "s|^Exec=.*|Exec=$APP_EXEC_NAME|"` 整行替换，模板本身没有 `%F/%U`，文件管理器拖放/关联打开不会传入文件；TUI 复用同一 `.desktop`（`Terminal=false`，若构建 TUI AppImage 会无终端）；dmg 缺 `/Applications` 软链。
14. **安装版变体并存无升级语义**：Full→Slim 会并装两份（各自 200MB+），卸载无 `[UninstallDelete]`，`history/`/`tmp/` 残留；建议 `InitializeSetup` 提示或提供迁移。
15. **GUI/TUI 重复实现**：`_unique_path` 两份、媒体类型表 4 份（见 §2.3）；`ConvertPage.is_converting` 重复定义（`630` 带 `RuntimeError` 保护，`702` 覆盖后失去保护）。
16. **TUI 窄终端**：`#sidebar { width: 50 }` 固定列宽，80 列终端右栏仅 ~28 列；布局用例只在 120×40 跑。

---

## 四、安全专项结论

| 面 | 结论 |
|---|---|
| 命令注入 | **未发现**：所有 FFmpeg/系统调用走列表参数，无 `shell=True`；extra_args 白名单 + 值拒绝 `;&|`$(){}<>=`。 |
| PowerShell 更新脚本注入 | **未发现**：`_ps_quote` 单引号加倍；模板占位符一次替换，插入值不会被二次替换；路径中的 `$`/反引号在单引号内是字面量。 |
| 下载完整性 | **下载期 fail-closed 成立**；**安装时刻缺复核**（P2-1）。 |
| zip-slip | 解压到 stage 有双重规范化校验；但"首个含 `/` 的 entry 猜顶层目录"对平面 zip 会错误剥前缀（`_internal/` 被剥掉）→ 官方渠道不会触发，非官方 zip 可能产生半损坏安装。建议要求所有 entry 共享同一首段才剥。 |
| 本地文件安全 | `validate_output_dir` 只拒绝输出目录中的 `..`，且**校验结果不参与最终写盘路径**（`converter.py:734-738` 只用真/假），调用方拼的 `output_file` 可绕开；`existing_download` 会对配置里的任意路径 `unlink`（`updater.py:558-574`）——建议限定在 `updates_dir()` 下。 |
| 凭据/隐私 | 无凭据存储；日志会写完整命令与本地路径（符合排障预期，但用户分享日志时需注意）。 |
| 供应链 | 见 P1-9：FFmpeg 无哈希、依赖无 hash-lock、Actions 未 pin SHA、无签名。 |
| 权限 | 安装包 `PrivilegesRequired=lowest` + `{autopf}` 为 per-user 安装，`history`/`tmp` 给 `users-modify`；系统级安装时更新需要 UAC（合理）。 |

---

## 五、跨平台与打包发布

**Windows / Linux / macOS 共同部分**：平台差异单点化做得正确；`path_sep()` / `APP_VERSION` / 图标 / 窗口模式 / TUI 控制台等都有测试或静态契约。

需要修的点：

1. **macOS**：`.app` 未签名未 notarize（P1-9）；dmg 缺 `/Applications` 软链；没有 arm64/Intel 双架构说明（`macos-latest` 当前为 arm64）。
2. **Linux**：AppImage 的 `AppRun` 是软链（若产物权限位丢失会 `Permission denied`），建议改 3 行 shell 脚本并显式 `chmod 755`；TUI AppImage 的 `.desktop` 仍是 `Terminal=false`。
3. **Windows**：主程序无版本资源（P1-9）；`ArchitecturesAllowed=x64compatible` 不接受原生 ARM64（如需支持要改）；Full 版 FFmpeg 自动下载无校验。
4. **打包自检**：CI 的 `package` job 只在 main push 跑，PR 不验证打包；且只验证"目录/文件存在"（P1-10）。

---

## 六、测试体系评估

**优点**：1,197 个用例覆盖 core 纯逻辑、GUI 装配、TUI 分层、打包脚本；平台夹具 + 数据隔离 + 共享 App 会话是有效降耗；静态契约（无 print / 文案成对 / 无硬编码 QSS 颜色 / 动效参数集中）能挡住真实回归。

**问题**：

1. **真实 QThread 从未被启动**：`tests/test_workers.py` 全部同线程调 `worker.run()`；`test_gui_convert_page.py` 把 `InfoWorker/ConvertWorker/CropWorker/BatchDialog/ConcatDialog` 全换成 `MagicMock`。P1-2、P1-6（线程销毁、批量对话框）恰好全落在这个盲区。
2. **PowerShell 更新器零运行时验证**：所有"安全断言"都是对脚本文本的 `assertIn`；zip-slip、回滚、`/DIR`、中文路径、`.ps1` 非原子写都无行为测试。
3. **打包产物零执行验证**（P1-10）。
4. **覆盖率盲区**：`gui/widgets/responsive.py`、`gui/workers/base.py` 无任何测试；`format_selector`、`progress_panel`、`concat_dialog`、`info_dialog`、`concat_worker`、`thumbnail_worker`、`info_worker` 仅导入冒烟；无 coverage 度量。
5. **mock 交互断言 341 处 vs 值断言 1,130 处**：worker/更新器边界大量"调用次数"断言，签名/语义漂移时仍绿。
6. **运行时数据隔离只覆盖 2 个模块**：`tests/isolation.py` 只被 `test_converter_core.py`、`test_imports.py` 使用；`scripts/e2e_smoke.py` 的 `concat_videos()` 默认 `add_to_history=True`，会写仓库 `history/history.json`（本次实测确认；见文末披露）。
7. **文档数字过期**（P2-18）。

---

## 七、横向合规扫描（本次全仓实测）

| 规则 | 结果 |
|---|---|
| 裸 `except:` | **0** |
| `except Exception` | 20（全部在 UI/worker/日志回调边界；12 处带 `# noqa: BLE001`，但 BLE 未启用） |
| `print()` in `tui/`、`core/` | **0**（其余 `print` 只在 `build.py` / 打包 / `scripts/` 等 CLI 脚本，允许） |
| `shell=True` / `eval` / `exec` / `pickle` / `yaml.load` / `os.system` | **0** |
| 子进程 `Popen/run` | 全仓 24 处；生产代码全部带 `no_window_kwargs()`，`scripts/e2e_smoke.py:66` 1 处例外 |
| `platform_compat` 之外的平台 API（`CREATE_NO_WINDOW`/`os.startfile`/`xdg-open`/`where`） | **0** |
| `platform_compat` 之外的平台判断（`os.name`/`sys.platform`） | 2 处：`core/constants.py:23`、`tui/i18n.py:153` |
| `ffmpeg.exe` 字面量（pc 之外） | 3 处：`core/ffmpeg.py:584`、`core/ffmpeg_setup.py:138/530` |
| 硬编码颜色（QSS） | **0**（`test_winui_spec` 锁定） |
| 硬编码颜色（Python） | `progress_panel.py:205-206`、`theme.py:595` 的 `#a6adc8` 兜底；另 `theme.py:265-268` 有三套旧调色板字面量（未纳入 token 表） |
| TODO/FIXME/XXX/HACK | **0** |
| 超长文件（>600 行） | 8 个：`tui/app.py` 2075、`tui/worker.py` 1776、`param_panel.py` 1284、`converter.py` 862（总行）、`updater.py` 1096、`main_window.py` 943、`modals_update.py` 805、`convert_page.py` 728（总行） |
| 依赖锁版本 | 顶层 4 个精确锁定；传递依赖未锁、无 hash |
| 版本一致性 | `APP_VERSION=5.6.6` = CHANGELOG 头 = README badge = CI tag 校验 ✓ |
| 仓库卫生 | 重复 `icon.ico`（269KB×2）、`scripts/__pycache__` 4 个 pyc、无 `pyproject.toml`/mypy/coverage |

---

## 八、建议的修复路线（按投入产出）

### 立即（下一补丁版本，1–2 天）
1. `concat_videos` 输出=输入检查（P0-1）。
2. GIF 输入路由修正（P1-1）。
3. GUI 装 `sys.excepthook` + `qInstallMessageHandler`；worker `run()` 统一兜底（P1-2 / P2-3）。
4. 替换音频 `-ss/-t` 修正（P1-3）。
5. `BatchWorker` emit finished / 原生 `finished` 接 deleteLater；`_cancel_batch` 超时恢复（P1-6）。
6. 历史记录元素过滤 + `add_record` 双保险（P2-4）。

### 本周期（1–2 周）
7. TUI `check_action` 模态闸门 + 唯一任务入口；批量输出存在性/类型校验（P1-4/5）。
8. Release：ISCC 缺失硬失败 + 资产数量断言（P1-7）；tar.gz 平台后缀（P1-8）。
9. 打包产物冒烟（P1-10）；Actions pin SHA + FFmpeg 固定 URL/哈希（P1-9 的第一阶段）。
10. 更新器脚本安装时 `Get-FileHash`；`.ps1` 唯一名/原子写（P2-1）。
11. 更新资产版本容错收紧（P2-2）；`IncompleteRead` 覆盖（P2-3）。
12. 侧栏折叠 / 批量行号 / `apply_options` 复位 / 更新窗哈希后台化（P2-9/10/11/12）。
13. 文档数字与 README 口径修正（P2-18）。

### 中期（1–2 个月）
14. `converter` 拆分 + `get_default_opts` 迁出 + 更新流程收口到 core（§2.3）。
15. TUI `app.py`/`worker.py` 拆分；GUI controller 化。
16. `pyproject.toml` + mypy（先 `core/`）+ coverage 门槛；真实 QThread 集成测试、PowerShell 行为测试、`.iss` 契约测试。
17. 签名/notarize 与可复现构建（`SOURCE_DATE_EPOCH`、`--require-hashes`、归档 mtime 归零）。

---

## 九、已确认无问题的点（避免误改）

- `main.py` / `tui.py` 入口顺序与 `log_bridge` 闸门正确；TUI 零 `print`；worker 零 textual 依赖。
- 关于/更新对话框缓存 + `_reopen_dialog` / `_discard_dialog` + `super().closeEvent()` 修复正确，有回归测试。
- `QMenu` QSS 完整、60 个 `{token}` 可解析、无裸花括号；主题切换后图标刷新链路完整。
- 下载 SHA256 fail-closed、缓存复核、非 Windows 不生成 `.ps1` 均有真实覆盖。
- `-y`/`no_window_kwargs`/`shell_join`/`concat` 转义/进度解析（微秒 `rjust`）实现正确。
- 版本唯一源、tag 硬校验、SHA256SUMS 先重命名后计算并逐条断言——这段发布逻辑是对的。
- 本地实测：真实 FFmpeg 端到端 16 项全通过（视频/音频/图片/GIF 输出/拼接/哈希校验）。

---

## 十、复现证据（本次实测）

```text
# 1. GIF 输入（FFmpeg 9.1）
$ ffmpeg -y -loop 1 -i tmp/e2e/out.gif -c:v libx264 -t 5 -pix_fmt yuv420p ... out.mp4
Option loop not found. / Error opening input files: Option not found

# 2. 拼接输出 = 输入
concat_videos([a.mp4,b.mp4], output=a.mp4) -> True；a.mp4 72,040 B -> 106,886 B（原内容被替换）

# 3. PyQt 异常行为（PyQt6 6.12.1 / Qt 6.12.0, offscreen）
QTimer 槽内 raise     -> exit -1073740791 (0xC0000409)
QThread.run 内 raise  -> exit -1073740791
自定义 finished + deleteLater（emit 后 sleep 1s） -> "QThread: Destroyed while thread is still running" + abort

# 4. 历史坏元素
{"recent": ["x"]} -> add_record -> AttributeError: 'str' object has no attribute 'get'

# 5. 更新下载断流
fake response.read() 抛 IncompleteRead -> download_update 抛 http.client.IncompleteRead（非 OSError / 非 UpdateError）

# 6. 换音轨命令（-ss/-t 只在第一个 -i 前）
ffmpeg -y -ss 00:00:02 -t 2 -i av.mp4 -i newaudio.m4a -c:v copy -c:a copy ... -> 输出 2.08s（音轨从 0 开始）

# 7. 取消残留
kill 正在写的 ffmpeg -> 目标文件存在，0 字节

# 8. 其他
crf 60 -> x264 接受（exit 0）；extra_args 在音频出口丢失；5 个 .iss 均 UTF-8 BOM；4 个 AppId 互异
```

**审查副作用披露**：为跑真实端到端冒烟，`scripts/e2e_smoke.py` 通过 `concat_videos()`（默认 `add_to_history=True`）改写了 `history/history.json`，并刷新了 `history/ffmpeg.sha256`；两者均在 `.gitignore` 内，不是源码改动。`git status` 无tracked 变更。验证脚本位于 `tmp/review/`，可整目录删除。
