# tui 层（Textual，中英双语）

TUI 与 `gui/` **互不 import**，只共享 `core/`。入口 `tui.py` 的顺序是硬约束。

## 分层

| 文件 | 职责 |
|---|---|
| `tui.py` | 入口：关控制台日志闸门 → 装日志 → 定语言 → **再** `import tui.app`；`_prepare_stdio()` 三平台统一 UTF-8 重配置 |
| `tui/app.py` | 只做 UI：`MediaConverterTUI`（CSS / `BINDINGS` / `compose` / `@work(thread=True)` 启动器 / `call_from_thread` 落点 / 主题偏好）。弹窗与辅助函数已拆分到下面几行，并在本文件 re-export |
| `tui/modals_files.py` | 文件相关弹窗：`OverwriteModal` / `TextPromptModal` / `ConcatModal` / `BatchModal` / `CommandModal` |
| `tui/modals_install.py` | `InstallFFmpegModal`（winget 自动安装询问 / 手动命令提示） |
| `tui/modals_update.py` | `AboutModal` + `UpdateModal`（检查 / 下载 / 应用更新的全部交互） |
| `tui/ui_helpers.py` | 模块级辅助：ASCII 符号开关、日志级别前缀、选项表、构建类型文案。**不得 import `tui.app`** |
| `tui/worker.py` | 只做业务：初始化、探测、单文件与批量转换、拼接、命令预览、输出路径与选项构建；**零 textual 依赖** |
| `tui/log_bridge.py` | 控制台日志闸门 + logging → 日志面板桥接；不依赖 textual，入口在 import App 之前就要能用 |
| `tui/i18n.py` | `t('中文','English')` 成对文案、语言解析（`MEDIACONVERTER_LANG` → 系统语言 → `en`） |

> 拆分注意：`_theme_pref_path` / `_load_theme_pref` / `_save_theme_pref` **故意留在 `app.py`**——
> 测试用 `patch('tui.app._theme_pref_path')` 注入临时路径，函数搬到别的模块会让 patch 失效。
> 新增模块会被 `tests/test_tui_layers.py` 的 `TUI_MODULES` glob 自动纳入「零 print / 不 import gui / 文案成对」检查。

## 硬约束

- **入口顺序**：`log_bridge.set_console_enabled(False)` 必须先于 `from tui.app import ...`；`configure_language()` 也要先，因为 `BINDINGS` 文案在类定义时生成，且启动空窗期的日志会糊掉终端界面。
- **线程模型**：bootstrap / probe / convert / batch / crop detect 全部 `@work(thread=True)`；后台线程只能经 `call_from_thread`（统一走 `App._post()`）改 UI。
- **模态互斥**：启动任务的 `action_*`（convert / batch / concat / preview / probe / detect_crop）先查 `_reject_when_modal()`；`_on_overwrite_decided` / `_on_batch_text` 回调里再查一次 `_ensure_idle()`。Textual 的按键会冒泡到 App，不拦就会在覆盖确认窗上再叠一层。
- **批量不覆盖**：`run_batch()` 对每个输出先 `unique_path()`（与 GUI 批量一致）；`batch_requests_from_text()` 会校验输入媒体类型，混入的图片 / 音频进 `invalid` 而不是硬转。
- **英文界面日志**：`localize_core_log()` 翻译高频 core 中文日志（成功 / 失败 / 取消 / 超时 / 错误…），无法翻译的中文在英文界面丢弃（`history/converter.log` 保留原文）。
- **进度节流**：`_post()` 对 `progress/pct/eta` 做 100ms 节流（100% 放行）；结果表插入走 `DataTable.add_row(index=0)`，不要每行全表重绘。

- **禁止 `print`**：`tui/` 与 `tui.py` 零 print，输出走 `RichLog` / `notify` / `logging`（`tests/test_tui_layers.py` 静态扫描）。
- **文案成对**：所有用户可见文案 `t('中文', 'English')`，不要硬编码单语。
- 缺字终端可用 `MEDIACONVERTER_ASCII=1` 把日志前缀 `✖/⚠` 切为 `x/!`（默认行为不变）。

## 与 GUI 对齐的进阶功能

- **主题切换**（`t` / `#btn-theme`）：在 Textual 内置 `textual-dark` / `textual-light` 间切换，偏好写 `history/.tui_theme_pref`；CSS 全部使用 `$panel` / `$accent` 等主题变量，不要新增硬编码颜色。
- **视频拼接**（`j` / `#btn-concat`）：`ConcatModal` 收集多行路径 + 输出路径 + 流复制开关，`tui.worker.concat_videos()` 调 `converter.concat_videos`，进度沿用主进度条与日志面板。
- **历史回放**（`ctrl+r` / `#btn-replay`）：结果表选中行 → `_apply_record()` 还原输入文件、媒体类型、格式、输出目录与全部参数；`_visible_records` 必须与过滤后的表格行一一对应。
- **参数预设**：左栏「参数预设」组（应用 / 保存 / 导入 / 导出）走 `core.presets`；保存用 `build_options()` 生成 `ConvertOptions`，应用同样经 `_apply_record()`。
- **批量队列**（`z` / `#btn-pause`）：`run_batch(..., on_queue=...)` 回填 `ConversionQueue`，暂停只阻止未开始任务；`BatchModal` 的「上移行 / 下移行」在开始前重排任务，行序即提交顺序。
- **GPU 高级参数**：`#rate-control` 与 `#lookahead` 由 `_collect_options()` 传给 `build_options()`；`lookahead` 空值表示自动。

## 布局（易回归，改前先看测试）

侧栏固定 50 列（`#sidebar { width: 50 }`）：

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

## FFmpeg 安装 / 更新降级

- 安装期间闸门：`app._installing_ffmpeg=True` 时转换 / 批量 / 探测 / 退出都要拦截提示。
- Windows：`InstallFFmpegModal` 保留「自动安装 (winget)」按钮，失败给出可复制的 `winget install --id Gyan.FFmpeg -e`。
  > 该弹窗现在住在 `tui/modals_install.py`，测试要 patch **使用点**：`patch('tui.modals_install.auto_install_supported')`；
  > patch `tui.app.auto_install_supported` 只影响 app 自己的流程，不会再影响弹窗。
- Linux / macOS：不显示自动安装按钮，改展示 `pc.ffmpeg_install_hint()` 的可复制命令（brew / apt / dnf / pacman）+ `FFMPEG_PATH` 说明；阶段文案用「正在安装 FFmpeg…」。
- 更新：`_apply_now()` 在 `pc.auto_update_supported()` 为 False 时**不调** `updater.apply_update()`，只打开 Release 页面并提示手动下载。

## 测试入口

```bash
.venv\Scripts\python -m unittest tests.test_tui_app tests.test_tui_worker tests.test_tui_layers tests.test_tui_i18n tests.test_tui_update -v
```

平台分支用例用 `tests/platform_fixtures.py` 的 `windows_platform()` / `posix_platform()`；布局与 `print` 约束由 `test_tui_layers.py` 静态兜底。

`test_tui_app.py` / `test_tui_update.py` 走 `tests/fakes.py` 的**共享 App 会话**（`AppHost` + `TuiAppCase`）：
新用例继承 `_TuiCase` / `_UpdateCase`，不要自己 `run_test()`；等待用 `wait_until` / `settle`，不要固定 `pilot.pause(0.2)`。
细节与回退预案见 [`docs/agent-guides/testing.md`](../docs/agent-guides/testing.md) 的「共享假件与共享 App 会话」。
