# MediaConverter TUI 版本实施方案

> 本文档为实施前的计划（先读模板 `D:\局域网扫描\src\tui\` → 出计划 → 再写码）。
> 模板只读复用其**分层与线程模型**，不修改模板仓库任何文件。
>
> **归档文档（不要再把它当现行计划阅读）**。状态：已实现（v5.6.0），此后又追加了 TUI 视频拼接、
> 主题切换、历史回放、参数预设、队列暂停/重排等能力，均**不在本文档范围内**。
> 当前 TUI 功能、截图与文档以根目录 [README](../README.md) 与 [`tui/Agent.md`](../tui/Agent.md) 为准；
> 本文仅保留当时的方案与验收记录。文中提到的用例数（270 / 19）与 `backup/` 模块均已过时。

## 1. 目标

在不改动 GUI 行为的前提下，为 MediaConverter 增加一个 Textual TUI 版本：

- GUI（`main.py` + `gui/`）原样保留，与 TUI 完全解耦；
- 新增 `tui/` 包，分层照搬模板：`app.py` 只做 UI、`worker.py` 只做业务、`log_bridge.py` 桥接日志；
- `build.py` 支持分别打包 GUI / TUI / 两者；
- 全部耗时任务走 Textual `@work(thread=True)`，UI 更新只经 `call_from_thread`；
- 入口在 `import App` 之前关闭控制台日志闸门；TUI 代码零 `print`；
- 文案统一 `t('中文', 'English')` 成对；
- 布局 = `Header` + 左栏配置 + 右栏（进度 + 日志/结果 `TabbedContent`）+ `Footer`。

## 2. 现状盘点（可复用点）

| 层 | 现状 | TUI 复用方式 |
| --- | --- | --- |
| `core/` | 纯逻辑、无 Qt/UI 依赖（converter / probe / ffmpeg / queue / history / validators / options） | 直接复用，一行不改 |
| 回调机制 | `MediaConverter.set_callbacks(on_log, on_progress, on_progress_pct, on_eta)` | worker 把回调转成「事件 → `call_from_thread`」 |
| 线程模型 | GUI 用 `QThread` + `pyqtSignal` | TUI 用 `@work(thread=True)` + `call_from_thread` |
| 日志 | `logging.getLogger('MediaConverter')`，GUI 入口挂 `RotatingFileHandler`(history/converter.log) | TUI 入口挂同样的文件 handler + 可闸门控制台 handler |
| 路径 | `core.paths.program_dir/history_dir/tmp_dir`（frozen-aware，产物全在程序目录内） | 直接复用 |
| 参数 | `ConvertOptions`（dataclass，自带校验与告警日志） | worker 负责「UI 原始值 → ConvertOptions」 |

GUI 的 `gui/` 与 TUI 的 `tui/` **互不 import**；二者只共享 `core/`。依赖方向：

```
main.py ──► gui/ ──┐
                   ├──► core/ ◄── tui/ ◄── tui.py
tui.py ───► tui/ ──┘
```

## 3. 文件清单与职责

```
tui.py                 # TUI 入口（PyInstaller 目标）：先关控制台闸门 → 装日志 → 定语言 → import App
tui/__init__.py        # 包说明，不做导入副作用
tui/app.py             # 【只做 UI】App / ModalScreen / CSS / BINDINGS / 控件事件 / @work 启动器 / call_from_thread 落点
tui/worker.py          # 【只做业务】ffmpeg 初始化、探测、单文件转换、批量、命令预览、输出路径、选项构建；零 Textual import
tui/log_bridge.py      # 【桥接】控制台日志闸门（ConsoleStream/set_console_enabled）+ logging → 日志面板 handler + 静音/恢复
tui/i18n.py            # t('中文','English') 成对文案 + 语言识别（环境变量 MEDIACONVERTER_LANG → 配置值 → 系统语言）
docs/TUI_PLAN.md       # 本计划
docs/TUI.md            # 使用说明（键位、参数、打包）
tests/test_tui_*.py    # 分层/线程约束/i18n/worker 纯逻辑/headless 布局 smoke
```

约束落点：

- `app.py` 不出现 ffmpeg 命令行、不出现文件系统业务判断（输出路径、扩展名映射全在 `worker.py`）；
- `worker.py` 不 import `textual`、不碰任何 widget、不调用 `call_from_thread`；
- `log_bridge.py` 既被入口（关闸门）也被 `app.py`（挂 handler）使用，是唯一知道「控制台 vs 面板」双通道的模块。

## 4. 硬性要求 → 实现方式

| 硬性要求 | 实现 |
| --- | --- |
| 耗时任务 `@work(thread=True)` | `_bootstrap()`（ffmpeg/GPU 初始化 + ffmpeg 版本）、`_probe_file()`、`_start_convert()`、`_start_batch()`、`_detect_crop()` 全部 `@work(thread=True, exclusive=True, exit_on_error=False)` |
| UI 更新只走 `call_from_thread` | worker 侧回调统一进 `App._post(kind, *args)`：工作线程 → `call_from_thread(self._apply_event, ...)`；已在 UI 线程（Textual 自身事件）才直调 |
| 禁止 `print` | TUI 全部模块零 `print`；输出走 `RichLog` / `notify` / `logging`（新增测试静态扫描强制） |
| 入口先关日志闸门 | `tui.py` 在 `from tui.app import MediaConverterTUI` **之前**调用 `log_bridge.set_console_enabled(False)`；`log_bridge.install_tui_logging()` 之后配置的 handler 也受同一闸门控制 |
| 文案 `t('中文','English')` | `tui/i18n.py` 的 `t(zh, en, **kwargs)`；所有面向用户文案（含按钮/占位符/表头/通知）成对出现；语言由 `MEDIACONVERTER_LANG`/系统语言决定 |
| 布局 | `Header` + `Horizontal`（左 `VerticalScroll#sidebar` 配置栏 / 右 `Vertical#main`：状态 + `ProgressBar` + `TabbedContent(日志 RichLog / 结果 DataTable)`）+ `Footer` |

## 5. 交互设计

左栏（配置）：

1. 媒体类型 `Select`（视频 / 图片 / 音频）——切换显隐对应参数组；
2. 输入文件 `Input`（可直接粘贴路径）+ 「读取信息 (i)」；
3. 输出格式 `Select`（视频 mp4/avi/mkv/mov/webm/gif；图片 jpg/png/webp/bmp；音频 mp3/wav/aac/flac/ogg/wma/m4a）；
4. 参数组：
   - 视频：分辨率（原尺寸/4K/1080p/720p/480p/自定义）、质量 CRF、码率、编码器、预设、GPU 加速、开始时间、时长、音频编码、音频码率、流复制、移除音频、旋转、水平/垂直翻转、裁剪 w/h/x/y（支持「检测黑边 (d)」自动填充）；
   - 图片：质量、宽、高；
   - 音频：音频编码、音频码率；
5. 输出目录 `Input`（留空 = 与源文件同目录，带 `..` 校验）；
6. 按钮：开始转换 / 取消 / 批量 / 预览命令。

右栏：状态文案（阶段/当前文件）→ `ProgressBar` + ETA → `TabbedContent`：📋 日志（`RichLog`，桥接 logging）／📊 结果（`DataTable`，含本次结果与历史记录，`f` 聚焦过滤，回车查看命令/详情）。

键位：`c` 转换、`x` 取消、`b` 批量、`p` 预览命令、`i` 读取信息、`d` 检测黑边、`f` 过滤、`r` 刷新历史、`q` 退出。

批量：`BatchModal` 多行粘贴文件路径（每行一个）→ 同一格式/参数批量转换（`ConversionQueue`，并发 2），进度按「已完成/总数」推进，日志逐条落面板。

## 6. 打包方案（build.py）

- `python build.py --ui gui` → `dist/MediaConverter` → 复制为 `MediaConverter/`（与原行为一致）；
- `python build.py --ui tui` → `dist/MediaConverterTUI` → 复制为 `MediaConverterTUI/`（**保留控制台窗口**，不加 `--windowed`）；
- `python build.py --ui both` → 依次两套；
- `--dry-run` 只打印 PyInstaller 参数不执行（测试用）；
- `--ui` 缺省 `gui`（向后兼容），也可用环境变量 `MC_UI`；
- TUI 额外参数：`--collect-all=textual --collect-all=rich`（Textual 的 tcss/资源需要随包收集）；
- 两者的 FFmpeg 二进制收集逻辑复用（`prepare_ffmpeg` / `collect_binaries` 不变）；
- `PyInstaller` 改为**延迟导入**，使 `build.py` 可被测试 import 并校验参数。

## 7. 测试与验收

1. 基线：`python -m unittest discover tests`（270）+ `backup.test_converter`（19）保持通过；
2. 新增 `tests/test_tui_layers.py`：分层静态断言（app/worker/log_bridge 职责边界、无 `print`、worker 不 import textual/PyQt6、app 不含业务路径拼接）；
3. 新增 `tests/test_tui_i18n.py`：中英切换、成对文案、格式化占位符；
4. 新增 `tests/test_tui_worker.py`：`build_options` 映射/校验、输出路径（`_converted` 后缀、唯一化）、媒体类型识别、命令预览（mock converter）；
5. 新增 `tests/test_tui_app.py`：Textual headless（`App.run_test()`）验证布局层级、控件存在、切换媒体类型、过滤、取消状态、日志桥接落面板；
6. 新增 `tests/test_build_ui.py`：`pyinstaller_args('gui')` / `('tui')` 参数断言（入口、窗口模式、collect-all）；
7. 实机验证：headless 截图（`App.export_screenshot()` 存 `docs/screenshots/`）；若本机有 ffmpeg，跑一次真实转换 e2e（产物落项目 `tmp/`、`history/`，测试后清理）；
8. GUI 回归：`tests/test_imports.py`、`tests/test_param_panel.py` 照常通过，`main.py` 未改动。

## 8. 风险与取舍

- **Textual 版本 API**：本机 8.2.8，`ProgressBar.update` / `Select` / `TabbedContent` 用法以实际版本为准，headless 测试兜底；
- **PyInstaller 收集 Textual**：无官方 hook，用 `--collect-all`；若体积偏大，可改为显式 `--add-data` 关键 tcss/data 文件（留文档说明）；
- **功能范围**：TUI 覆盖单文件转换、批量、信息探测、黑边检测、命令预览、历史；视频拼接（concat）与主题切换保持 GUI 专属，文档注明；
- **语言**：TUI 支持中英；GUI 仍为中文（不改 GUI 文案，避免破坏既有测试）；
- **解耦**：`core/` 一行不改；GUI 侧除 `build.py`/文档外零改动。
