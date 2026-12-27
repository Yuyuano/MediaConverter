# tui 层（Textual，中英双语）

TUI 与 `gui/` **互不 import**，只共享 `core/`。入口 `tui.py` 的顺序是硬约束。

## 分层

| 文件 | 职责 |
|---|---|
| `tui.py` | 入口：`MC_TUI_SMOKE=1` 自检分流必须在装日志 / 启动清理之前（自检不安装日志、不清理 tmp、不写用户数据）；正常路径：关控制台日志闸门 → 装日志 → 定语言 → **再** `import tui.app`；`_prepare_stdio()` 三平台统一 UTF-8 重配置；`_cleanup_stale_runtime()` 在正常 `main()` 启动 App 前调用 `core.export_plan.cleanup_stale()` + `core.sprites.cleanup_stale()`；`MC_TUI_SMOKE=1` 为无头自检（精确值 `'1'`，不交互、不联网，退出码 0/非 0/130） |
| `tui/app.py` | 只做 UI：`MediaConverterTUI`（CSS / `BINDINGS` / `compose` / `@work(thread=True)` 启动器 / `call_from_thread` 落点 / 主题偏好）。弹窗与辅助函数已拆分到下面几行，并在本文件 re-export |
| `tui/modals_files.py` | 文件相关弹窗：`OverwriteModal` / `TextPromptModal` / `BatchModal` / `CommandModal` |
| `tui/modals_install.py` | `InstallFFmpegModal`（winget 自动安装询问 / 手动命令提示） |
| `tui/modals_update.py` | `AboutModal` + `UpdateModal`（检查 / 下载 / 应用更新的全部交互） |
| `tui/ui_helpers.py` | 模块级辅助：ASCII 符号开关、日志级别前缀、选项表、构建类型文案。**不得 import `tui.app`** |
| `tui/worker.py` | 只做业务：初始化、探测、单文件与批量转换、命令预览、输出路径与选项构建；**零 textual 依赖** |
| `tui/log_bridge.py` | 控制台日志闸门 + logging → 日志面板桥接；不依赖 textual，入口在 import App 之前就要能用 |
| `tui/i18n.py` | `t('中文','English')` 成对文案、语言解析（`MEDIACONVERTER_LANG` → 系统语言 → `en`） |

> 拆分注意：`_theme_pref_path` / `_load_theme_pref` / `_save_theme_pref` **故意留在 `app.py`**——
> 测试用 `patch('tui.app._theme_pref_path')` 注入临时路径，函数搬到别的模块会让 patch 失效。
> 新增模块会被 `tests/test_tui_layers.py` 的 `TUI_MODULES` glob 自动纳入「零 print / 不 import gui / 文案成对」检查。

## 硬约束

- **入口顺序**：`MC_TUI_SMOKE=1` 自检在任何日志 / 启动清理 / 用户数据初始化之前分流；正常路径 `log_bridge.set_console_enabled(False)` 必须先于 `from tui.app import ...`；`configure_language()` 也要先，因为 `BINDINGS` 文案在类定义时生成，且启动空窗期的日志会糊掉终端界面。自检模式传入 `MediaConverterTUI(smoke=True)`：不创建转换器、不读主题/更新偏好、不启动历史/预设后台加载与 FFmpeg 初始化、不挂文件日志。
- **线程模型**：bootstrap / probe / convert / batch / crop detect 全部 `@work(thread=True)`；后台线程只能经 `call_from_thread`（统一走 `App._post()`）改 UI。
- **模态互斥**：启动任务的 `action_*`（convert / batch / preview / probe / detect_crop）先查 `_reject_when_modal()`；`_on_overwrite_decided` / `_on_batch_text` 回调里再查一次 `_ensure_idle()`。Textual 的按键会冒泡到 App，不拦就会在覆盖确认窗上再叠一层。`check_action` 对 `q` / `r` / `ctrl+r` / `t` / `z` / `f` 在弹窗打开时也拦截；`on_button_pressed` 遇到弹窗按钮冒泡 `event.stop()`。
- **远程/用户文本不可走 markup**：Release notes、FFmpeg stderr、文件路径、水印文字等进入 `Static` / 弹窗时必须 `markup=False` 或转义；否则 `[FIX]`、`[#123]`、`[hevc @ 0x…]` 会触发 `MarkupError`。日志面板同样 `markup=False`。
- **Select 回放要容错**：`_set_select_value()` 捕获 Textual `InvalidSelectValueError`（不是 `ValueError` 子类），历史/预设里未知 `format`/`codec` 回退默认值而不是抛未捕获异常。
- **取消授权在 UI 线程**：`_start_convert` / `_on_batch_text` 在派发 worker **之前**调用 `converter.reset_cancellation()`，`tui/worker.py` 里禁止再调用（后台线程 clear 取消标志会吞掉用户在这段窗口期按的 `x`）；`_set_batch_queue` 回填队列时若 `_cancel_requested` 已置位，必须补 `queue.cancel()`。
- **批量不覆盖**：`run_batch()` 对每个输出先 `unique_path()`（与 GUI 批量一致）；`batch_requests_from_text()` 会校验输入媒体类型，混入的图片 / 音频进 `invalid` 而不是硬转。
- **英文界面日志**：`localize_core_log()` 翻译高频 core 中文日志（成功 / 失败 / 取消 / 超时 / 错误…），无法翻译的中文在英文界面丢弃（`history/converter.log` 保留原文）。
- **进度节流**：`_post()` 对 `progress/pct/eta` **按 kind 分别**做 100ms 节流（100% 放行；共用时间戳会让 pct/eta 被 progress 同窗口丢弃），节流时间戳加锁、**尾包暂存并在任务结束/定时补发**、每次任务开始重置；结果表 `_rows` 上限 500 行，输入过滤 150ms 去抖；Textual 8.2.8 的 `DataTable.add_row` 没有 `index` 参数，代码在 `TypeError` 时回退全表重绘（上限 500 行约束成本），升级 Textual 后自动走 `index=0` 增量路径。

- **强制退出 / 取消**：`_deliver()` 兜住 `asyncio.CancelledError` 与其它异常，避免 `_busy` 永久为 True 锁死用户；`action_quit` 在忙碌时两段式确认（3 秒内再按一次 `q` 强制退出）；强制退出/`on_unmount` 的 `converter.cleanup()` 已是非阻塞（只 terminate/kill，不 wait）。`action_cancel` 用 `_cancelling` 去重；退出后 `_shutting_down`（**不要叫 `_closing`**，Textual `MessagePump` 自己用该属性控制消息循环）丢弃 `_pending_events`。
- **后台线程与文件 I/O**：`on_mount` 的历史加载、`action_refresh_history`、预设刷新、`should_prompt_install()` 等不再阻塞事件循环（移后台/缓存）；探测与黑边任务补 try/except 并复位阶段，黑边结果带路径陈旧守卫；`action_probe`/`action_detect_crop` 走 `_ensure_idle()`，`_probe_job` 不重跑 `converter.init()`。

- **禁止 `print`**：`tui/` 与 `tui.py` 零 print，输出走 `RichLog` / `notify` / `logging`（`tests/test_tui_layers.py` 静态扫描）。
- **文案成对**：所有用户可见文案 `t('中文', 'English')`，不要硬编码单语。
- 缺字终端可用 `MEDIACONVERTER_ASCII=1` 把日志前缀 `✖/⚠` 切为 `x/!`（默认行为不变）。

## 与 GUI 对齐的进阶功能

- **主题切换**（`t` / `#btn-theme`）：在 Textual 内置 `textual-dark` / `textual-light` 间切换，偏好写 `history/.tui_theme_pref`；CSS 全部使用 `$panel` / `$accent` 等主题变量，不要新增硬编码颜色。
- **历史回放**（`ctrl+r` / `#btn-replay`）：结果表选中行 → `_apply_record()` 还原输入文件、媒体类型、格式、输出目录与全部参数；`_visible_records` 必须与过滤后的表格行一一对应。
- **参数预设**：左栏「参数预设」组（应用 / 保存 / 导入 / 导出）走 `core.presets`；保存用 `build_options()` 生成 `ConvertOptions`，应用同样经 `_apply_record()`；导入/导出去除任意路径静默覆盖（存在时确认、默认导出到 `history/presets.json`）；`presets_for(..., presets=列表)` 使用缓存列表避免重复读盘，切换媒体类型只刷新一次。
- **批量队列**（`z` / `#btn-pause`）：`run_batch(..., on_queue=...)` 回填 `ConversionQueue`，暂停只阻止未开始任务；`BatchModal` 的「上移行 / 下移行」在开始前重排任务，行序即提交顺序；批量保留 `max_workers=2` 与 GUI 对齐，但批量期间抑制 `#ffmpeg-line` / `#eta` 进度互窜，取消走 `ConversionQueue` 的 owner 作用域（只终止本队列子进程）；批量文本把未知扩展名也归入 `invalid`、`seen` 用 `normcase` 去重；路径输入不 `.strip()`。
- **GPU 高级参数**：`#rate-control` 与 `#lookahead` 由 `_collect_options()` 传给 `build_options()`；`lookahead` 空值表示自动。

## 布局（易回归，改前先看测试）

侧栏默认 50 列（`#sidebar { width: 50 }`）；终端宽度 < 90 列时由 `on_resize` 加 `.narrow` 类收窄到 34 列（`#sidebar.narrow { width: 34 }`），把宽度让给右侧主区：

- 每个参数 `Select` 前必须有 `Label(classes='info param-label')`（`#lbl-codec` / `#lbl-preset` / `#lbl-v-audio-codec` / `#lbl-v-audio-bitrate` / `#lbl-rotate` / `#lbl-a-audio-codec` / `#lbl-a-audio-bitrate`），否则用户分不清「自动 / 默认」对应哪项；
- 操作按钮分两行（`#btn-row` 是 `Vertical`，内部两个 `.button-row`）：开始转换/取消、批量/预览；四个按钮挤一行会超出右边界、「批量」被裁切；
- 回归测试：`tests/test_tui_app.py::test_param_selects_have_labels`、`::test_action_buttons_not_clipped`（断言控件 `region.right <= sidebar.region.right`）。

## GPU 文案必须成对

`tui/worker.py` 的 `gpu_reason_pair()` / `gpu_status_message()` / `gpu_advice_pairs()` / `gpu_display_label()` 把 `GPUStatus` 字典转成中英成对文案（core 的 `message/advice` 是中文单语，不能直接进英文界面）。要求：

- `reason` 字符串集合与 core 一致（`ok` / `no_hardware` / `encoder_missing` / `driver_too_old` / `driver_missing` / `runtime_missing` / `verify_failed`），未知值有兜底文案；
- `hardware_type` 支持 `nvidia / amd / intel / apple / vaapi`，未知厂商兜底 `GPU`；展示名优先 `status.encoder`；
- macOS / Linux 的建议文案走系统升级、libva 驱动栈，不要照搬 Windows 驱动话术。

## 日志闸门与本地化

- `bootstrap()` 返回 `gpu_status`（`as_dict()`）与 `gpu_hint`；core 在 `init()`/`convert()` 里发出的中文 GPU 行由 `is_core_gpu_noise()` / `localize_core_gpu_log()` 丢弃或本地化。
- `_BootstrapLogFilter` 只在该段代理 `emit_log`（info 照旧、warning 丢弃），`TUILogHandler(record_filter=...)` 同步过滤面板输出。
- **`history/converter.log` 永远保留完整原文**，不要连日志文件一起过滤。
- **日志级别**：`install_tui_logging()` 默认 root `INFO`，仅 `MEDIACONVERTER_DEBUG=1`（精确值）时 `DEBUG`（与 `main.py` 一致）；文件 handler `NOTSET` 跟随 root，控制台 handler 级别由 `level=` 参数控制（默认 `INFO`）。

## FFmpeg 安装 / 更新降级

- 安装期间闸门：`app._installing_ffmpeg=True` 时转换 / 批量 / 探测 / 退出都要拦截提示。
- Windows：`InstallFFmpegModal` 保留「自动安装 (winget)」按钮，失败给出可复制的 `winget install --id Gyan.FFmpeg -e`。
  - winget 安装把 `cancel` 事件传给 `ffmpeg_setup.install_ffmpeg_via_winget(on_log=..., cancel=...)`；安装中按 `x` 取消（取消载荷 `cancelled=True`，提示「已取消」而非安装失败），退出/卸载时同样取消并收尸。
  > 该弹窗现在住在 `tui/modals_install.py`，测试要 patch **使用点**：`patch('tui.modals_install.auto_install_supported')`；
  > patch `tui.app.auto_install_supported` 只影响 app 自己的流程，不会再影响弹窗。
- Linux / macOS：不显示自动安装按钮，改展示 `pc.ffmpeg_install_hint()` 的可复制命令（brew / apt / dnf / pacman）+ `FFMPEG_PATH` 说明；阶段文案用「正在安装 FFmpeg…」。
- 更新：`_apply_now()` 在 `pc.auto_update_supported()` 为 False 时**不调** `updater.apply_update()`，只打开 Release 页面并提示手动下载；应用时传 `verify_hash=False`（`expected_sha256` 仍强制非空合法，由更新器脚本 `Get-FileHash` 复核）避免 UI 线程整包哈希。更新包缓存复核与下载后 SHA256 都在后台线程计算（不卡事件循环）；下载传 `cancel` 事件，Esc / Later / Never / 关窗 / 卸载都会取消并停止写 `tmp/updates`；「下次再说」在下载中变为「取消下载」；手动下载路径展示成对的安全锚点（资产 SHA256 或 `SHA256SUMS` 位置，基于 `updater.normalize_sha256` / `find_sums_asset` 用 `t()` 成对文案，不直接使用中文单语的 `manual_checksum_hint()`）。
- 日志：`tui/log_bridge.py::install_tui_logging()` 默认 root `INFO`，仅 `MEDIACONVERTER_DEBUG=1` 时 `DEBUG`（与 GUI `main.py` 一致）；控制台 handler 级别参数保持不变。

## 测试入口

```bash
.venv\Scripts\python -m unittest tests.test_tui_app tests.test_tui_worker tests.test_tui_layers tests.test_tui_i18n tests.test_tui_update -v
```

平台分支用例用 `tests/platform_fixtures.py` 的 `windows_platform()` / `posix_platform()`；布局与 `print` 约束由 `test_tui_layers.py` 静态兜底。

`test_tui_app.py` / `test_tui_update.py` 走 `tests/fakes.py` 的**共享 App 会话**（`AppHost` + `TuiAppCase`）：
新用例继承 `_TuiCase` / `_UpdateCase`，不要自己 `run_test()`；等待用 `wait_until` / `settle`，不要固定 `pilot.pause(0.2)`。
细节与回退预案见 [`docs/agent-guides/testing.md`](../docs/agent-guides/testing.md) 的「共享假件与共享 App 会话」。
