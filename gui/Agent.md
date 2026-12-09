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
| `anim.py` | 动效唯一来源：WinUI 时长档位、cubic-bezier 缓动、页面刷新过渡、系统动画开关 |

## 主题与 QSS（硬规则）

- 颜色只能来自 token：`material.qss` 里全部是 `{token_name}`，由 `ThemeManager.load_theme()` 注入；Python 侧用 `theme_manager.tokens.get(key)`，**禁止内联硬编码颜色**。
- WinUI 资源是带 alpha 的分层填充，`_build_tokens()` 按 base → layer → card → control 预混合成实色（QSS 不能叠加背景层）；token 名与 WinUI 资源名对齐（`card` / `control` / `stroke` / `text_secondary` / `accent_fill` …）。
- 图标是每个主题渲染的 SVG（`history/.icons/<theme>/`），QSS 用 `{icons_dir}`；控件缓存图标后必须实现 `refresh_icons()` / `refresh_theme()`，主题切换后重新调用。
- 字体：QSS 注入 `{font_family}` / `{font_mono}`，Windows 族名（Segoe UI Variable / Microsoft YaHei UI）排在前，追加 PingFang SC / Noto Sans CJK SC 等 POSIX fallback。
- 控件高度：`design.apply_control_height(widget, base)` 在 Windows 仍 `setFixedHeight(base)`；非 Windows 改最小高度（字体行高 + padding），QSS 侧同源注入 `{minh_*}`，避免 CJK 裁字。
- `QWidget` 子类要画 QSS 背景必须 `WA_StyledBackground`（Sidebar / sidebarSep / centralWidget 已设）。

## 线程与 worker 生命周期

- 每个 `ConvertPage` 自己管 `_worker` / `_batch_worker` / `_crop_worker`；各页面 `MediaConverter` 独立。
- **业务完成信号叫 `done`，不要覆盖 `QThread.finished`**（`MediaWorker` 已定义 `done(bool, str)`）：覆盖同名信号会把 `deleteLater` 挂到 `run()` 返回前发出的业务信号上，实测触发 `QThread: Destroyed while thread is still running` 并 abort。线程生命周期只用原生 `finished`。
- 重新开始转换：断开旧 `done` → `converter.cleanup()` 杀 ffmpeg → `requestInterruption()` → `wait(10000)` → `self._worker = None`。
- **结束后必须把 worker 置 None**（`_on_convert_done` / `_on_cancel` / `cleanup`），别只依赖 `deleteLater`；但处置顺序是先挂到 `_pending_workers`、等原生 `finished` 再 `deleteLater`。

- **禁止 `QThread.terminate()`**；`_stop_worker(worker, wait_ms)` 超时后把 worker 放进 `_pending_workers` 并连 `finished → deleteLater`（不能删除运行中的 QThread）。
- 对话框 `closeEvent` 先断开 `log/progress/progress_pct/eta/done` 再取消 worker，防止信号投递到已销毁对象。
- 对话框 `closeEvent` 清理完必须调 `super().closeEvent(event)`：`QDialog` 的默认实现内部 `reject()` 才会发 `finished`，只 `event.accept()` 会跳过它，主窗口缓存的对话框永不清理 → 表现为「关于 / 更新窗口只能打开一次」。主窗口复用缓存实例前用 `MainWindow._reopen_dialog()` 判 `isVisible()`，隐藏未销毁的旧实例走 `_discard_dialog()` 后重建（`raise_()` 对不可见窗口是空操作）。
- 批量对话框：取消后 `wait(10000)` 超时**不能**把 `_is_running` 置 False（否则随后到达的 `all_done` 被丢弃，按钮永久禁用）；`BatchWorker` 必须在 `finally` 里 emit `done`，线程释放只由原生 `finished` 驱动。
- `main.py` 安装 `sys.excepthook` / `threading.excepthook` / `qInstallMessageHandler`：PyQt6 对槽与 `QThread.run` 中逃出的异常默认 `qFatal`，GUI 是 `--windowed` 打包，不接管就会「窗口突然消失且无日志」。
- 历史回放 `ParamPanel.apply_options()` 必须先 `_reset_controls()` 再写字段，否则没有裁剪 / 截取的记录会沿用上一条记录的参数。
- 更新包缓存的 SHA256 复核走 `UpdateCacheWorker`（后台线程），不要在 `showEvent` 的 GUI 线程里哈希整包。

- 无父控件的 `QWidget` 本身就是顶层窗口：构造期间先 `addWidget`/`setParent` 再 `setVisible`，否则 Windows 启动会连续闪窗（回归测试 `test_gui_no_flash_windows.py`）。

## 动效规范（WinUI 3 / Fluent）

**唯一来源是 `gui/anim.py`**：控件里禁止 `setDuration(160)`、`QEasingCurve.Type.OutCubic` 这类自写参数（`tests/test_winui_spec.py` 用 AST 扫描兜底，新增违规会直接失败）。

| 用途 | 参数 | WinUI 依据 |
|---|---|---|
| 时长档位 | `DURATION_FASTER 83` / `DURATION_FAST 167` / `DURATION_NORMAL 250` / `DURATION_SLOW 333` | `ControlFaster/Fast/NormalAnimationDuration`（333ms 是 Flyout 等大面板的字面量） |
| 进场缓动 | `EASE_ENTER` = `cubic-bezier(0, 0, 0, 1)`（Fast Out, Slow In） | Timing and easing |
| 退场缓动 | `EASE_EXIT` = `cubic-bezier(1, 0, 1, 1)`（Slow Out, Fast In） | 同上 |
| 既有元素点到点 | `EASE_MOVE` = `cubic-bezier(0.55, 0.55, 0, 1)` | Motion in Windows 用途表 |
| 纯透明度 | `EASE_FADE` = Linear，83ms | 同上「Bare Minimum」 |
| 页面切换 | `page_enter()`：上滑 24epx / 400ms（`EASE_ENTER`）+ 淡入 200ms | `NavigationThemeTransition` / 页面刷新（`EntranceNavigationTransitionInfo`） |

- 切页一律 `anim.page_enter(page)`；内容出现/消失用 `fade_in` / `fade_out`；折叠展开、侧栏折叠、进度条取值用 `animate_height` / `animate_fixed_width` / `EASE_MOVE`。
- 位移必须走布局（`contentsMargins`），**不能**直接改 widget 几何——后者会被布局在下一帧覆盖；`page_enter` 结束（或被中断）时恢复原始边距。
- **必须尊重系统动画开关**：`anim.motion_enabled()` 的优先级是「代码覆盖 > `MEDIACONVERTER_REDUCE_MOTION=1` > Windows『设置 → 辅助功能 → 动画效果』（`pc.animations_enabled()`，读 `SPI_GETCLIENTAREAANIMATION`）」。关闭时不播动画、直接落终态并同步调用 `on_finished`，绝不把控件留在半透明 / 半高状态。
- Qt 限制：QSS 没有 transition，也没有 focus-visible（鼠标点击同样触发 `:focus`），因此焦点视觉仍是 1px 强调色描边，不做 WinUI 的 2px 外置焦点矩形——写进规范前先确认不会让鼠标用户看到“键盘焦点”。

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

## 系统托盘（关闭到托盘）

- **点窗口 × 时收进托盘**（**不是**最小化——最小化仍是普通最小化，`changeEvent` 不再拦截）；偏好存 `history/settings.json`（`core.app_settings.AppSettings`：`close_to_tray` 默认开、`close_tray_asked` 记录是否问过），「关于」→「窗口」卡片的「关闭窗口时缩小到系统托盘」可关闭，切换后立即生效（`MainWindow._set_close_to_tray()`），不需要重启。
- **首次关闭询问**：`_resolve_close_action()` 在 `closeEvent` 里决定 `'tray' / 'quit' / 'cancel'`；未询问过时弹「缩小到托盘 / 直接关闭 / 取消」+「记住我的选择」，勾选则写回 `close_to_tray` 并标记 `close_tray_asked`；不勾选则下次关闭继续问；取消 = `event.ignore()`，什么都不改。
- **必须能真正退出**：托盘菜单「退出」、自动更新重启会先置 `_force_quit = True` 再 `close()`，绕过「关闭到托盘」；`_teardown_tray()` 只在真正退出（或用户在「关于」里关掉开关）时调用。
- `MainWindow._setup_tray()` 只在 `close_to_tray` 为真 **且** `QSystemTrayIcon.isSystemTrayAvailable()` 为真时创建托盘图标。GNOME 未装 AppIndicator 扩展等场景没有托盘，此时 `close_to_tray` 不生效、关闭窗口直接退出——否则窗口会被藏进不存在的地方。
- 托盘菜单「显示主窗口 / 打开输出目录 / 关于 / 分隔 / 退出」，全部带 Fluent 线性图标（`theme.icon_path()` 的 `window` / `folder` / `info` / `power`，主题切换后 `_apply_tray_icons()` 重取）；`aboutToShow` 时 `_refresh_tray_menu()` 按「当前页 → 任意页最近一次输出」把「打开输出目录」置灰/启用。
- 托盘「退出」前若任一页 `is_converting()` 为真，先弹确认（默认「否」）；取消时把窗口还给用户，避免误点打断转换。
- 双击图标恢复（`showNormal()` + `raise_()` + `activateWindow()`）；首次收进托盘弹一次气泡提示。
- **菜单样式**：`material.qss` 里有完整的 `QMenu` 规则（`popup` 底板 + `flyout_stroke` 描边 + 8px 圆角 + 32epx 项 + `control_secondary` 悬停 + `divider` 分隔线）。缺了它菜单会**整块变黑**——顶层 `QWidget { background-color: transparent }` 会命中 `QMenu`，弹出层没有底板就透出黑色；托盘菜单还要 `WA_TranslucentBackground` 才能显示圆角。回归测试见 `tests/test_gui_menu_style.py`。
- 测试见 `tests/test_gui_main_window.py::TestTray`：`QSystemTrayIcon` 整体替身，`_ask_close_action` 默认返回「直接关闭」，需要弹窗语义的用例自己覆盖；`tests/test_app_settings.py` 覆盖默认值、落盘、「记住 / 不记住」以及 `minimize_to_tray` 旧键迁移。

## 测试入口

```bash
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest tests.test_param_panel tests.test_gui_platform tests.test_gui_no_flash_windows tests.test_gui_update_dialogs -v
```

新增平台相关行为请加到 `tests/test_gui_platform.py`，断言 Windows 行为时用 `tests/platform_fixtures.py` 的 `windows_platform()`（详见 `docs/agent-guides/testing.md`）。
