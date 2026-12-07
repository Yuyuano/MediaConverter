# gui 层（PyQt6，WinUI 3 风格双主题）

GUI 与 `tui/` **互不 import**，只共享 `core/`。入口 `main.py`：建 `QApplication` → 平台适配 → `ThemeManager` 加载 QSS → `MainWindow`。

## 组成

| 路径 | 职责 |
|---|---|
| `main.py` | 入口：日志、`configure_application()`（Linux `desktopFileName`、非 Windows `Fusion` 风格、PNG/ico 图标）、主题与主窗口 |
| `main_window.py` | 薄壳：侧栏 + `QStackedWidget`；**每页独立 `MediaConverter` 实例**（互不阻塞）；状态栏（`_status_label` + GPU badge + 版本）；响应式断点；Ctrl+1..4 |
| `pages/convert_page.py` | 自包含转换页（实例化 3 次：视频/图片/音频）：`PageHeader` → `QSplitter`（左：源文件/格式/输出位置；右：参数）→ 底部动作条（进度 + 预览命令 + 开始转换） |
| `widgets/` | `sidebar` / `param_panel` / `form_helpers` / `progress_panel` / `file_drop` / `format_selector` / `history_table` / `card` / `responsive` |
| `dialogs/` | 批量 / 拼接 / 媒体信息 / 关于 / 更新提醒 |
| `workers/` | QThread 封装：转换、批量、GPU 检测、裁剪、信息、拼接、缩略图、安装 FFmpeg、更新 |
| `theme.py` + `styles/material.qss` | 双主题 token + QSS 模板（`{token}` 占位） |
| `design.py` | 布局数字唯一来源（间距 / 圆角 / 控件高度 / 断点 / 快捷键序列） |

## 主题与 QSS（硬规则）

- 颜色只能来自 token：`material.qss` 里全部是 `{token_name}`，由 `ThemeManager.load_theme()` 注入；Python 侧用 `theme_manager.tokens.get(key)`，**禁止内联硬编码颜色**。
- WinUI 资源是带 alpha 的分层填充，`_build_tokens()` 按 base → layer → card → control 预混合成实色（QSS 不能叠加背景层）；token 名与 WinUI 资源名对齐（`card` / `control` / `stroke` / `text_secondary` / `accent_fill` …）。
- 图标是每个主题渲染的 SVG（`history/.icons/<theme>/`），QSS 用 `{icons_dir}`；控件缓存图标后必须实现 `refresh_icons()` / `refresh_theme()`，主题切换后重新调用。
- 字体：QSS 注入 `{font_family}` / `{font_mono}`，Windows 族名（Segoe UI Variable / Microsoft YaHei UI）排在前，追加 PingFang SC / Noto Sans CJK SC 等 POSIX fallback。
- 控件高度：`design.apply_control_height(widget, base)` 在 Windows 仍 `setFixedHeight(base)`；非 Windows 改最小高度（字体行高 + padding），QSS 侧同源注入 `{minh_*}`，避免 CJK 裁字。
- `QWidget` 子类要画 QSS 背景必须 `WA_StyledBackground`（Sidebar / sidebarSep / centralWidget 已设）。

## 线程与 worker 生命周期

- 每个 `ConvertPage` 自己管 `_worker` / `_batch_worker` / `_crop_worker`；各页面 `MediaConverter` 独立。
- 重新开始转换：断开旧 `finished` → `converter.cleanup()` 杀 ffmpeg → `requestInterruption()` → `wait(10000)` → `self._worker = None`。
- **结束后必须把 worker 置 None**（`_on_convert_done` / `_on_cancel` / `cleanup`），别只依赖 `deleteLater`。
- **禁止 `QThread.terminate()`**；`_stop_worker(worker, wait_ms)` 超时后把 worker 放进 `_pending_workers` 并连 `finished → deleteLater`（不能删除运行中的 QThread）。
- 对话框 `closeEvent` 先断开 `log/progress/progress_pct/eta/finished` 再取消 worker，防止信号投递到已销毁对象。
- 无父控件的 `QWidget` 本身就是顶层窗口：构造期间先 `addWidget`/`setParent` 再 `setVisible`，否则 Windows 启动会连续闪窗（回归测试 `test_gui_no_flash_windows.py`）。

## 平台适配（GUI 侧）

- 打开输出目录 / 定位文件：统一 `pc.open_path()` / `pc.reveal_path()`（macOS 没有 `xdg-open`）。
- 非 Windows 默认 `Fusion` 风格；Linux 设置 `app.setDesktopFileName("mediaconverter")`；图标优先 `ico/MediaConverter.png`，缺省回退 `ico/Miku.ico`。
- 快捷键：`design.shortcut_sequences("Ctrl+O")` 在 macOS 额外注册 `Meta+O`。
- 文件对话框过滤器写 `所有文件 (*)`，不要 `*.*`（GTK/macOS 原生对话框看不到无扩展名文件）。
- 批量文件名清洗按平台：Windows 保留非法字符集 + 保留名（CON/PRN/AUX/NUL/COM1-9/LPT1-9）+ 结尾空格/点；POSIX 只禁 `/` 与 NUL。
- 命令预览：非 Windows 用 `pc.shell_join()`（zsh 下 `$`/反引号安全）。
- FFmpeg 缺失提示 / 更新动作按平台分支：Windows 保留 winget 自动安装与一键更新；macOS/Linux 只给安装命令、更新只跳 Release 页。

## 常用约定

- GPU 展示：`param_panel.set_gpu_status(status)` 接收 `GPUStatus`；不可用时禁用复选框并把原因写进 tooltip；`hardware_type` 支持 `nvidia/amd/intel/apple/vaapi`，编码器优先用 `status.encoder`。
- GPU 高级参数：`combo_rate_control`（由 `core.options.RATE_CONTROLS` 生成）与 `check_lookahead` + `spin_lookahead`（0-`MAX_LOOKAHEAD`）在「编码设置 → 硬件加速」分组内；`get_options()` 写入 `ConvertOptions.rate_control/lookahead`，`apply_options()` 负责回放。
- **格式默认参数基线**：`convert_page._get_options(sel)` 会用 `core.options_builder.merge_options()` 把 `converter.get_default_opts(fmt, media_type)` 合并进来（界面值等于 `ConvertOptions()` 默认值时采用基线）。**智能压缩路径必须传 `with_baseline=False`**——它按目标大小自行反推码率，注入基线里的 `quality` 会和 `-b:v` 打架。新增第三条转换路径时同样要接这个合并，否则会重现「单文件页与批量页结果不一致」。
- 参数预设：`param_panel` 顶部「参数预设」组（应用 / 保存 / 删除 / 导入 / 导出），走 `core.presets`；保存时带当前输出格式，应用后通过 `preset_applied` 信号让页面同步 `FormatSelector`。
- 批量队列：`BatchDialog` 的「上移 / 下移」只在开始前调整提交顺序；「暂停 / 恢复」在运行中调用 `BatchWorker.pause()/resume()`，只阻止未开始任务，正在转换的任务继续完成。
- 更新动作：安装版可见地拉起安装向导（脚本无 `/SILENT`），便携版拉起带进度窗口的更新器；对话框文案会在应用时说明「按向导操作」或「更新窗口显示进度」。
- `progress_panel` 用 `QTextEdit` + `insertHtml()`/`insertBlock()`（`appendHtml()` 已在 PyQt6 6.7 移除）；ffmpeg 原始行先 `html.escape`；日志默认折叠，warning/error 自动展开。
- 状态栏消息用动态属性 `level` 驱动 QSS，不写 inline stylesheet。
- 关于 / 更新设置：`about_dialog.py`；更新提醒：`update_dialog.py`；网络与版本比较全部在 `core/updater.py`。

## 测试入口

```bash
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest tests.test_param_panel tests.test_gui_platform tests.test_gui_no_flash_windows tests.test_gui_update_dialogs -v
```

新增平台相关行为请加到 `tests/test_gui_platform.py`，断言 Windows 行为时用 `tests/platform_fixtures.py` 的 `windows_platform()`（详见 `docs/agent-guides/testing.md`）。
