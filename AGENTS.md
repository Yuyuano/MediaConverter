# AGENTS.md

## Run / Test / Build

```bash
# All commands use the venv python directly (no activate needed)
.venv\Scripts\python.exe main.py              # Run GUI
.venv\Scripts\python.exe tui.py               # Run TUI (Textual terminal UI)
.venv\Scripts\python.exe -m unittest discover tests -v  # Run all tests (465 tests across 20 files)
.venv\Scripts\python.exe -m unittest backup.test_converter -v  # Run legacy CLI tests (19 tests; total 484)
.venv\Scripts\python.exe build.py --ui gui --variant full   # GUI Full -> MediaConverter/ (bundled FFmpeg)
.venv\Scripts\python.exe build.py --ui gui --variant slim   # GUI Slim -> MediaConverter-slim/
.venv\Scripts\python.exe build.py --ui tui --variant full   # TUI Full -> MediaConverterTUI/ (console kept)
.venv\Scripts\python.exe build.py --ui tui --variant slim   # TUI Slim -> MediaConverterTUI-slim/
.venv\Scripts\python.exe build.py --ui both --variant both  # All four packages (release)
.venv\Scripts\python.exe build.py --ui tui --variant slim --dry-run  # Print PyInstaller args only
.venv\Scripts\python.exe pack_release.py   # 四个产物目录 -> dist-release/*.zip（与 CI 发版同一脚本）
```

Install deps: `.venv\Scripts\pip.exe install -r requirements.txt`
(colorama is now uncommented in requirements.txt for legacy backup tests)
TUI deps: `textual` 已包含在 requirements.txt（运行 `tui.py` 必需，GUI 不需要）
Build deps (optional): `.venv\Scripts\pip.exe install pyinstaller>=5.0`

Create venv (if missing): `python -m venv .venv`

The venv python path must be the full `.venv\Scripts\python.exe` — do not rely on `python` being on PATH.

**QSS theme uses solid MD3 surfaces + pre-blended state layers** — no rgba translucency. `gui/theme.py` `_derive_tokens()` pre-computes all derived tokens as opaque hex: container fills from `surface_container*` levels, and MD3 state layers (hover = content color @8%, pressed = @12%) pre-blended via `_blend()` since QSS cannot composite background layers. `material.qss` styles both `QPlainTextEdit` and `QTextEdit` (shared selector) since `ProgressPanel` and `BatchDialog` use `QTextEdit` for HTML-colored log output. **DO NOT add hardcoded color values inline in Python widgets** — use QSS ObjectName selectors or `theme_manager.tokens.get('key')` for dynamic colors. **Plain `QWidget` subclasses do NOT paint QSS backgrounds** — set `Qt.WidgetAttribute.WA_StyledBackground` (done for `Sidebar`, `sidebarSep`, main window `centralWidget`).

**PyQt6 6.7+ removed `QTextEdit.appendHtml()`** — replace with `textCursor().movePosition(End) + insertHtml()` + `insertBlock()`.

**Lint**: `ruff` 已配置（`ruff.toml`，只启用 E9/F63/F7/F82 —— 语法错误 + 未定义名称，不含风格规则，避免历史代码一次性大改）。运行 `.venv\Scripts\pip install ruff` 后 `.venv\Scripts\ruff check .`；CI 用同一配置，本地绿 = CI 绿。收紧规则时改 `ruff.toml` 的 `select` 并先本地跑通全量测试。

**MD3 Theme System**: Dual dark/light themes via `gui/theme.py` ThemeManager. QSS is a single template `gui/styles/material.qss` with `{token_name}` placeholders. At startup, `main.py` creates ThemeManager, calls `load_theme()`, which does `template.format(**tokens)` → `app.setStyleSheet()`. Theme toggle via status bar ☀/🌙 button. Preference saved to `history/.theme_pref`. Token dicts (`DARK_TOKENS` / `LIGHT_TOKENS`) defined in theme.py with derived solid tokens auto-computed by `_derive_tokens()` (state layers pre-blended by `_blend()`). DO NOT add hardcoded colors inline in Python — use QSS ObjectName selectors instead. Dynamic colors (like status bar messages) must use `theme_manager.tokens.get('key')`. FileDropWidget's drop label uses dynamic property `state` (`""`/`"drag"`/`"selected"`) + `style().unpolish()/polish()` for its three visual states — never inline styles.

## CI（GitHub Actions）

两条流水线，全部 `windows-latest`（项目仅支持 Windows：FFmpeg 子进程 / winget / PyQt6 窗口）：

- `.github/workflows/ci.yml` —— 推 `main`、任意 PR、手动触发。三个 job：`lint`（`ruff check .`）；`test`（`python -m unittest discover tests -v` + `python -m unittest backup.test_converter -v` + `build.py --ui both --variant both --dry-run`，失败时上传 `history/*.log`）；`package-slim`（仅 `main` push：`python build.py --ui both --variant slim` 验证 PyInstaller 链路，产物存 7 天）。
- `.github/workflows/release.yml` —— 推 `v*` 标签或手动触发。测试闸门 → `FFMPEG_AUTO_DOWNLOAD=true FFMPEG_SKIP_CONFIRM=true python build.py --ui both --variant both` → `python pack_release.py` 压成 `MediaConverter-v<ver>-full.zip` / `-slim.zip` / `MediaConverterTUI-v<ver>-full.zip` / `-slim.zip`（脚本同时供本地手工发版使用）→ 上传 14 天有效产物；tag 触发（或手动勾选 `make_release`）时用 `gh release create/upload` 建 Release（已存在则 `--clobber` 补传）。
- `.github/dependabot.yml` —— pip（周更）+ GitHub Actions（月更）自动升级 PR。
- **CI 环境硬约束**：Windows runner 控制台默认 cp1252，中文日志会编码报错，因此工作流全局设置 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`；GUI 测试需要 `QT_QPA_PLATFORM=offscreen`。
- **路径断言必须归一化**：Windows runner 的 `%TEMP%` 是 8.3 短路径（`C:\Users\RUNNER~1\...`），而 `validate_output_dir()` 会 `realpath` 展开成长名，直接比字符串会误判（`tests/test_tui_worker.py::test_custom_dir` 曾在 CI 挂过一次）。涉及临时目录的路径断言统一用 `_real()`：`os.path.normcase(os.path.realpath(...))`。
- **测试不需要本机 FFmpeg**：测试全部 mock（已验证删除 `ffmpeg/` 后 465 + 19 用例仍全绿）；只有 Full 版打包才需要 FFmpeg，由 `FFMPEG_AUTO_DOWNLOAD=true` 下载。
- 发版只需改 `core/constants.py` 的 `APP_VERSION` + 打 `v<版本>` 标签；tag 与 `APP_VERSION` 不一致时 release 流程只告警不失败。

## Architecture

Three-layer design: `core/` (pure logic, no Qt), `gui/` (PyQt6 widgets + workers), `gui/pages/` (page-level composition).

TUI 版本（`tui.py` + `tui/`）与 GUI 并列，复用同一套 `core/`，UI 层完全独立：`tui.py` 是入口（先关控制台日志闸门 → 装日志 → 定语言 → 再 import App）；`tui/app.py` 只做 UI（Textual App/ModalScreen/CSS/BINDINGS/`@work(thread=True)` 启动器/`call_from_thread` 落点）；`tui/worker.py` 只做业务（ffmpeg 初始化、探测、单文件与批量转换、命令预览、输出路径与选项构建，零 textual/PyQt 依赖）；`tui/log_bridge.py` 是控制台日志闸门 + logging→日志面板桥接（不依赖 textual，入口在 import App 之前就要能用）；`tui/i18n.py` 提供 `t('中文','English')` 成对文案与语言解析（环境变量 `MEDIACONVERTER_LANG` 或系统语言）。`gui/` 与 `tui/` 互不 import，只共享 `core/`；FFmpeg 检测/安装等共用逻辑放在 `core/ffmpeg_setup.py`，由 GUI 与 TUI 分别弹各自的询问 UI。**GPU 状态在 TUI 里必须中英成对**：`tui/worker.py` 的 `gpu_reason_pair()` / `gpu_status_message()` / `gpu_advice_pairs()` 把 `GPUStatus` 字典转成成对文案（core 的 `message/advice` 是中文单语，不进英文界面），`bootstrap()` 返回 `gpu_status`（`as_dict()`）与 `gpu_hint`；core `init()`/`convert()` 通过 `on_log`/logging 发出的中文 GPU 行由 `is_core_gpu_noise()` / `localize_core_gpu_log()` 丢弃或本地化，`_BootstrapLogFilter` 只在该段代理 `emit_log`（info 照旧、warning 丢弃），`tui/log_bridge.py` 的 `TUILogHandler(record_filter=...)` 同步过滤面板输出 —— **`history/converter.log` 永远保留完整原文**，不要连日志文件一起过滤。

- `pack_release.py` — 发布包打包：把 `build.py` 的四个产物目录压成 `dist-release/MediaConverter-v<ver>-full.zip` 等 4 个 zip（zip 内保留产物目录，结构与历史发布包一致）。`package_name()` / `normalize_version()` 可单测（`tests/test_pack_release.py`），CI `release.yml` 与本地手工发版共用，不要再各写一套命名逻辑。
- `main.py` — GUI entrypoint; `main()` function handles `sys.path` setup, logging config, QApplication creation, stylesheet loading, and MainWindow launch. No module-level side effects.
- `core/constants.py` — shared file extension sets (`VIDEO_EXTS`, `IMAGE_EXTS`, `AUDIO_EXTS`, `ALL_MEDIA_EXTS`) + `APP_VERSION` + `DEFAULT_CRF`, `DEFAULT_AUDIO_BITRATE`, `DEFAULT_IMAGE_QUALITY`, `MAX_HISTORY_RECORDS`, `FFMPEG_SUBPROCESS_TIMEOUT`
- `core/converter.py` — MediaConverter engine, **composes** `MediaProbe` + `CommandBuilder` + `ProgressParser`. Uses callbacks (`set_callbacks()` API) not print(). `convert()` validates `ffmpeg_path` before building command. Exposes `build_command(input, output, opts)` for preview. `_cancel_event` (threading.Event) checked inside `_process_lock` before Popen to prevent TOCTOU race. `_callback_lock` protects `set_callbacks()`. **`_run_ffmpeg()` reads stdout via a dedicated reader thread + `queue.Queue` with a deadline** (see Key gotchas) so timeout still fires when ffmpeg hangs with an open pipe. **读完管道后必须显式 `_wait_returncode()`**：读取线程在 EOF 先结束、`process.returncode` 仍是 `None`，旧实现据此误判"转换失败，返回码: None"（已修）。成功判定用 `_output_snapshot()`/`_output_produced()`（运行前后大小+mtime 比对）；失败走 `_explain_failure()` 归类中文原因（磁盘/权限/输入损坏/驱动/编码器…），并把**完整命令 + 返回码 + FFmpeg 输出尾部 20 行**写进 `history/converter.log`。GPU 路径失败时 `_retry_with_cpu()` 自动用 CPU 重试一次（磁盘/权限/输入损坏类失败不重试）。
- `core/paths.py` — runtime path helpers (frozen-aware): `program_dir()` / `history_dir()` / `tmp_dir()`. **All temp products (concat filelist, thumbnails) MUST use `tmp_dir()`** — never system `%TEMP%` (hard constraint: everything stays inside the project).
- `core/probe.py` — MediaProbe: ffprobe-based file probing (get_info/get_duration/get_file_summary/detect_crop/extract_thumbnail/export_file_info/estimate_output_size). `get_info()` uses **`-of json` + `json.loads`** (not fragile text parsing). Built-in `_info_cache` per filepath eliminates redundant ffprobe subprocess calls.
- `core/command_builder.py` — CommandBuilder: all FFmpeg command-building logic extracted from MediaConverter (build_video_opts/build_gif_opts/build_audio_opts/build_image_opts/build_filter/build_img_to_video_cmd/build_stream_copy_cmd/get_gpu_encoder/map_gpu_preset). Stateless — reads GPU state from shared FFmpegManager.
- `core/progress_parser.py` — ProgressParser: `parse_progress(line, total_duration)` and `compute_eta(line, total_duration)`. Microsecond parsing uses `rjust(6,'0')` (not the old buggy `ljust`). `parse_time_to_seconds()` for HH:MM:SS / MM:SS / plain seconds.
- `core/queue.py` — batch queue with ThreadPoolExecutor; `_tasks_lock` protects task list mutations; results returned in **submission order** via `results_map[task.id]`; catches `TypeError` in addition to `OSError/ValueError/RuntimeError/SubprocessError`
- `core/ffmpeg.py` — FFmpegManager (path finder + GPU detection + SHA256 fingerprint); `find_ffmpeg()` 现在复用 `core.ffmpeg_setup.candidate_paths()`，顺序为 **`FFMPEG_PATH` → 本机安装（PATH/WinGet/Scoop/Chocolatey/`C:\ffmpeg\bin`）→ 打包内置（程序目录 / `ffmpeg/` / `_MEIPASS`）**，并保留 `where ffmpeg` 兜底；`_find_ffprobe()` 先找同目录，再用 `shutil.which('ffprobe')` 回退；`_verify_ffmpeg_hash()` 写入 SHA256 指纹；读取 `FFMPEG_PATH` 环境变量。**GPU 检测的产出是 `GPUStatus`（frozen dataclass，`as_dict()` 供 TUI）**：`hardware_type/hardware_name/driver_version/required_version/encoder/hwaccel/usable/reason/message/advice/detail`，`reason` 取 `GPU_OK`/`GPU_NO_HARDWARE`/`GPU_ENCODER_MISSING`/`GPU_DRIVER_TOO_OLD`/`GPU_DRIVER_MISSING`/`GPU_RUNTIME_MISSING`/`GPU_VERIFY_FAILED`（`GPU_REASON_LABELS` 是中文短标签）。流程 = `ffmpeg -encoders` 找候选编码器 → 逐个 1 帧 lavfi 实测（`_verify_gpu_encoder_detail`）→ 失败时 `_probe_gpu_hardware()` 用 **nvidia-smi / WMI(`Get-CimInstance Win32_VideoController`) / `wmic` 兜底** 探测真实显卡（驱动过旧也能报出型号与驱动版本）→ `_classify_gpu_failure()` 按 FFmpeg 原文归类（并从 `minimum required Nvidia driver for nvenc is X` 提取 `required_version`）→ `_build_message/_build_advice` 生成一行结论与多行可执行建议。**"本机有卡但不可用"必须用 WARNING 级别记录并给出建议，不能只 DEBUG 后静默回退 CPU**（旧行为会让用户以为"没识别到显卡"）。`detect_gpu()` 的结果（含 `GPUStatus`）缓存在模块级 `_GPU_DETECT_CACHE`（键 = (ffmpeg path, mtime_ns, size)），`clear_gpu_cache()` 供测试使用；`gpu_type`/`hwaccel` 仅在 `usable=True` 时非空，`gpu_name` 文案（`NVIDIA (NVENC)` 等）保持不变。
- `core/ffmpeg_setup.py` — FFmpeg 来源探测 + winget 自动安装（纯业务、无 UI）：`candidate_paths()`（env → system → bundled）、`detect_ffmpeg()`、`winget_available()` / `winget_install_command()` / `install_ffmpeg_via_winget(on_log)`（流式输出、超时 kill）、`should_prompt_install()` / `mark_prompted(choice)`（状态存 `history/ffmpeg_setup.json`，**只询问一次**）、`reset_prompt_state()`。GUI 与 TUI 共用这一份逻辑，不要各自实现。
- `gui/workers/install_ffmpeg_worker.py` — QThread 包装 `install_ffmpeg_via_winget`：`log(str)` 实时输出、`done(bool)` 结果；`gui/main_window.py` 在 `_on_gpu_detected` 后调用 `_maybe_prompt_install_ffmpeg()`（QMessageBox 询问一次）→ `_start_install_ffmpeg()`，安装完成重新 `init()` 三个转换器。
- `core/history.py` — HistoryManager (conversion records in program dir `history/`); **frozen-aware** (uses `sys.executable.parent` when bundled); `add_record()` accepts optional `output_file` parameter to store output path; thread-safe via `_lock`; supports `delete_record(index)` and `clear_history()`; uses **atomic writes** (`tempfile.mkstemp` + `os.replace`) to prevent corruption on crash
- `core/options.py` — ConvertOptions dataclass (fields: width, height, **fps: Optional[float]**, quality, bitrate, audio_bitrate, audio_codec, codec, preset, extra_args, output_dir, start_time, trim_duration, use_gpu, **rotate: Optional[int]**, **flip_h: bool**, **flip_v: bool**). `crop_*` fields are `Optional[int] = None`. `__post_init__` validates: quality >= 0, fps > 0, codec in `_VALID_CODECS`, preset in `_VALID_PRESETS`, **audio_codec in `_VALID_AUDIO_CODECS`**, **bitrate/audio_bitrate regex**, **start_time/trim_duration regex**, **width/height/crop_* non-negative**.
- `core/validators.py` — extra_args whitelist (`SAFE_FFMPEG_FLAGS`) + value blacklist (`_EXTRA_ARG_DENY_RE` blocks `;&|`$(){}\n\r=<>`), output_dir validation (resolves symlinks via `os.path.realpath`), `SIZE_PRESETS` (4K/2K/1080p/720p/480p), precompiled `_SIZE_RE`, `parse_size` supports height-only (`x720`), **rejects zero dimensions**
- `gui/main_window.py` — main window with sidebar + QStackedWidget layout; thin shell (~150 lines); **creates independent MediaConverter per page** (3 instances, not shared) for callback/process isolation; status bar has a `_status_label` (colored by message type) and a permanent version label `_ver_label`; `_on_gpu_status(status)` 把 GPUStatus 落成状态栏文案（`GPU: <型号>（未启用：驱动过旧）`）+ tooltip（message + advice）+ 视频页日志面板的 warning 建议（`_gpu_warning_logged`/`_gpu_advice_shown` 保证只写一次）；`_on_replay` calls `page.param_panel.apply_options()` to restore parameters **and restores the output directory from `record['output']` (or `options.output_dir`)**; `closeEvent` uses `requestInterruption()` (not `quit()`) with 5000ms wait for `_detect_worker` before page cleanup, also cleans up `self._converters`
- `gui/pages/convert_page.py` — self-contained conversion page widget; instantiated 3× (video/image/audio), each with its own FileDropWidget, FormatSelector, ParamPanel, converters buttons, ProgressPanel, and worker management; completion popup uses `QMessageBox.information()` (not `self.window().alert()`); single `QApplication` import; `_get_output_path` validates output directory via `validate_output_dir()` to prevent path traversal; **`_run_compress()` floors the derived video bitrate at 64k** (short video + small target would otherwise yield 0k and fail silently) and emits a status message when clamped
- `gui/widgets/sidebar.py` — sidebar navigation widget with 4 items (▶ ◆ ♪ ☰); fixed 180px, gradient active indicator
- `gui/widgets/param_panel.py` — three collapsible sub-panels (video/image/audio), switched by `set_media_type()`. Output directory is handled by `convert_page.py`, NOT inside param_panel. Has `apply_options(dict)` method for restoring historical parameters:
  - **GPU 状态展示**：`set_gpu_available(...)` 向后兼容地接收 `hardware_name/reason/required_version/advice`；`set_gpu_status(status)` 接收 `core.ffmpeg.GPUStatus` 并把"识别到显卡但编码不可用（驱动过旧等）"的原因写进 GPU 复选框 tooltip（不可用时控件保持禁用、GPU 编码器不入下拉）。**硬件编码可用时 `set_gpu_available(True, ...)` 会默认勾选 GPU 加速**（用户仍可手动取消；不可用时强制取消勾选），`apply_options()` 按历史记录的 `use_gpu` 还原（GPU 不可用时保持未勾选）。**不要硬编码颜色 / 不新增 QSS。**
  - **Video**: resolution, fps, quality/CRF, bitrate, codec, preset, GPU, trim (checks `check_trim` when start/duration present), **stream_copy/remove_audio/replace_audio_file/rotate/flip** (v5.3 restored), audio codec+bitrate
  - **Image**: quality (1-100 unified scale), resize (width/height)
  - **Audio**: audio codec, audio bitrate — **audio page `get_options()` writes `opts.audio_codec` (NOT `opts.codec`)**; `apply_options` reads `audio_codec` with fallback to legacy `codec` key; bitrate goes to `combo_audio_only_bitrate` (not the video-panel `combo_audio_bitrate`)
- `gui/widgets/progress_panel.py` — progress bar + log panel; `append_progress` shows ffmpeg real-time lines (**html.escape'd before insertHtml**), `set_progress_pct` receives parsed percentage; uses `QPropertyAnimation` for smooth bar transitions (old anim is `deleteLater`'d before creating new one to prevent leak); `_animate_progress` guards `state()`/`stop()`/`deleteLater()` with `try/except RuntimeError` to survive C++ object deletion races; uses `QTextEdit.appendHtml()` for colored log output via `gui.theme.format_log_html()`
- `gui/widgets/format_selector.py` — format selection with optional `media_type` filter; chip-style buttons; `select_format(fmt)` for programmatic selection
- `gui/widgets/file_drop.py` — drag & drop file selector with media info display; `btn_file` ("+ 选择文件") is connected to `_select_file()` for browse dialog; has "信息" and "清除" buttons that appear after file selection; `clear()` emits `file_selected('')` to notify pages; `info_requested(str)` emitted for info dialog; `set_file_info()` displays codec, resolution, **FPS**, duration, and size; changes border color on dragEnter for visual feedback; `dropEvent` picks the **first media file** from the URL list (skips directories, v5.3)
- `gui/widgets/history_table.py` — conversion history table (4 columns: time, file, format, action); action column contains replay, **open-dir**, and delete buttons in a horizontal layout; "清空历史" button with confirmation dialog; column widths: 时间=ResizeToContents, 文件=Stretch, 格式=Fixed 56px, 操作=Fixed 220px
- `gui/dialogs/batch_dialog.py` — standalone batch conversion dialog (uses shared `BatchWorker`); has its own `QTextEdit` log panel with colored log levels (via `gui.theme.format_log_html()`); per-row format QComboBox **filtered by input type** (`_VIDEO_FORMATS`/`_IMAGE_FORMATS`/`_AUDIO_FORMATS` — no cross-type silent failures); filename template with quick-insert variable buttons; `_render_template` sanitizes the template literal first, then substitutes each variable with `_safe_name_part()` (illegal Windows chars + `..` → `_`), so `{原路径}` expands to a legal filename; `_start_batch` skips tasks whose output type mismatches input; `_append_log` uses `appendHtml()` for HTML-colored output; `closeEvent` cancels worker on dialog close; `_cancel_batch` calls `wait(3000)` before nullifying worker
- `gui/dialogs/concat_dialog.py` — video concatenation dialog with draggable file list, stream copy toggle, per-item file picker, and integrated ProgressPanel for real-time progress; uses shared `MediaConverter` from parent (not creating new one — prevents constructor arg type crash); has `_on_concat_done` callback and `closeEvent` override to cancel worker on dialog close
- `gui/dialogs/info_dialog.py` — media info dialog using QFormLayout; shows codec, resolution, fps, duration, bitrate, file size + thumbnail preview; supports exporting info as TXT/JSON; `closeEvent` **never calls `QThread.terminate()`** — disconnects signals, `requestInterruption()`, `wait(2000)`, then parks still-running workers (keeps reference + `finished → deleteLater`) until they finish naturally; `ThumbnailWorker` cleans up temp file on extraction failure to prevent file leak
- `gui/workers/` — QThread wrappers that bridge core callbacks to Qt signals
  - `ConvertWorker` — single file conversion; emits `progress`, `progress_pct`, `eta`, `log`, `finished`
  - `BatchWorker` — batch conversion (shared by main window and batch dialog); emits `task_done`, `all_done`, `log`, `progress`, `progress_pct`, `eta`; `cancel()` calls `_queue.cancel()` which invokes `converter.cleanup()`
  - `DetectWorker` — GPU detection on startup; emits `detected(gpu_type, gpu_name)` **and** `gpu_status(object)`（`core.ffmpeg.GPUStatus`，取不到时为 `None`，供 UI 展示"识别到显卡但编码不可用"的确切原因）；checks `isInterruptionRequested()` for clean shutdown
  - `CropWorker` — async crop detection; emits `crop_ready(dict)`; used by ConvertPage to avoid blocking main thread
  - `InfoWorker` — async file info loading (replaces sync `get_file_summary` in main thread); emits `info_ready(dict)`
  - `ConcatWorker` — video concatenation worker (moved from concat_dialog); emits `log`, `progress`, `progress_pct`, `eta`, `finished`
  - `ThumbnailWorker` — thumbnail extraction worker (moved from info_dialog); emits `thumb_ready(str)`; writes temp JPG to `tmp_dir()` (project-local, never %TEMP%) and unlinks it on failure or interruption
  - InstallFFmpegWorker — runs core.ffmpeg_setup.install_ffmpeg_via_winget on a QThread; emits log(str) per winget output line and done(bool); MainWindow re-init()s the converters on success
- `gui/styles/dark.qss` — legacy Catppuccin theme (unused; superseded by material.qss + ThemeManager)
- `gui/styles/material.qss` — **MD3 dual-theme template** (400+ lines). All colors are `{token_name}` placeholders rendered by `ThemeManager.render_qss()`. Covers: QMainWindow, QPushButton (base/checkable/convertBtn/formatChip/presetBtn), QLineEdit/SpinBox, QComboBox, QGroupBox, QCheckBox, QSlider, QProgressBar, QPlainTextEdit/TextEdit, QTableWidget, QListWidget, QStatusBar, QDialog, QMessageBox, sidebar (#sidebarBtn), labels (#dropLabel/#sectionLabel/#fileInfo), section toggle (#sectionToggle).
- `gui/theme.py` — **ThemeManager** (singleton, set by main.py). Dual-theme token system: `LIGHT_TOKENS` + `DARK_TOKENS` + derived rgba tokens. API: `load_theme(name)`, `toggle()`, `color(key)`, `log_colors`. Persists user preference to `history/.theme_pref`; `_load_pref()` defaults to **dark** on missing/corrupt/invalid preference (unified, v5.3). Also contains legacy `LOG_COLORS`/`format_log_html()` for backward compat, and `format_log_html_md3()` for new code.
- `ico/Miku.ico` — app icon, referenced by main.py
- `icon.ico` — app icon copy at project root; used by build.py to avoid Chinese path issues with PyInstaller

## Key gotchas

- `pip install` sometimes installs to a different venv at `D:\MediaConverter\.venv` instead of the project's `.venv`. If import fails after install, use `pip install --target .venv\Lib\site-packages`.
- PyQt6 is ~80MB. The venv at `.venv` is not committed (`.gitignore`).
- `build.py` reads FFmpeg path from env var `FFMPEG_PATH`. Set it before building, or place ffmpeg.exe/ffprobe.exe + DLLs in `ffmpeg/` dir. `--add-data=core;core` is **not** needed — PyInstaller auto-collects imported modules. Icon arg uses `['--icon', str(icon_path)]` list form for space-safe paths. PyInstaller raises `SystemExit(0)` on success with `--noconfirm`; `build.py` catches both `RuntimeError` and `SystemExit`.
- `core/converter.py` needs `subprocess.CREATE_NO_WINDOW` flag — Windows only, no Linux/macOS support.
- `core/converter.py` `convert()` validates `self.ffmpeg_path` is not `None` before building command to prevent `TypeError`. Also exposes `build_command(input, output, opts)` for command preview (UI "预览命令" button).
- `core/converter.py` `_run_ffmpeg()` wraps `subprocess.Popen` in `_process_lock` to prevent race with `cleanup()`. The process is added to `_active_processes` atomically after Popen under the same lock. **`_cancel_event` is checked inside the same lock before Popen** to prevent TOCTOU race where a new process escapes cancellation.
- `core/converter.py` `_run_ffmpeg()` `finally` block terminates orphaned subprocesses (if still running after exception) before discarding from `_active_processes`. **Timeout protection**: a dedicated daemon reader thread drains stdout into a `queue.Queue`; the main loop polls with `queue.get(timeout=0.1)` and checks `time.monotonic()` against `deadline = now + duration*10 + 120` (no hard 300s cap — long videos must not be killed). If ffmpeg hangs with the pipe open, `get()` times out → deadline fires → `process.kill()`. The reader thread makes timeout work where `for line in stdout` + `wait(timeout=...)` never would. stderr error lines (matched by `_FFMPEG_ERROR_RE`) are forwarded to `_on_log('error', ...)`; `getsize` failure only warns on success path; image inputs with unknown duration get a 5s estimate for progress. **每次运行都会 `logger.debug` 完整命令**（写进 `history/converter.log`）。
- **成功/失败判定（修复"转换完成却提示失败"）**：读完管道后必须 `_wait_returncode()` 显式 `wait()` —— 读取线程在管道 EOF 先结束，`process.returncode` 还是 `None`，旧实现直接拿它比较 0，于是每次正常运行都可能报 `转换失败，返回码: None`（v5.5 修复，回归测试 `test_wait_called_and_returncode_none_still_succeeds`）。`_output_snapshot()`/`_output_produced()` 用运行前后 (size, mtime_ns) 判断输出是否真的写出（有旧文件残留时不能只看"文件存在"）。返回码 `None` 但输出确实生成 → 判成功并 WARNING 说明；取消后的进程即使留下文件也绝不算成功（先查 `_cancel_event`/`gen`）。
- **失败日志要可排查**：失败走 `_report_failure()` → `_explain_failure()` 归类中文原因（磁盘/权限/输入损坏/编码器/驱动…）+ 日志面板前 5 行 + 日志文件里的**返回码、完整命令、输出文件大小、FFmpeg 输出尾部 20 行**。不要退回"只写一行 `转换失败，返回码: X`"。
- **GPU 失败自动 CPU 重试**：`convert()` 里 GPU 命令失败后调用 `_retry_with_cpu()`（`_cpu_fallback_opts()` 关闭 `use_gpu` 并清除 `h264_nvenc` 等硬件编码器），只重试一次；超时、已取消、`_NO_GPU_RETRY_RE`（磁盘/权限/输入损坏）不重试。现实案例：`-hwaccel qsv` 能通过 1 帧实测、却对具体视频解码失败，自动回退保证用户不会白等一场。
- `core/converter.py` `cleanup()` sets `_cancel_event`, then calls `proc.wait(timeout=2)` after `proc.kill()` to reap zombie processes.
- `core/converter.py` `set_callbacks()` is protected by `_callback_lock` to prevent mixed old/new callback states during concurrent conversions.
- `core/converter.py` `_build_stream_copy_cmd(opts)` handles `remove_audio` and generic `-c:v copy -c:a copy`; the `replace_audio_file` branch was dead code (handled in `convert()` before reaching stream_copy) and has been removed. `output_ext` parameter was unused and has been removed.
- `core/converter.py` `_build_img_to_video_cmd()` respects `preset` when GPU is enabled (maps via `_map_gpu_preset()`).
- `core/converter.py` `_parse_ffmpeg_progress()` and ETA calculation divide the fractional seconds part by 1000000 (FFmpeg outputs 6-digit microseconds, not centiseconds). ETA uses `divmod(remaining, 3600)` for hours (not 60).
- `core/converter.py` `get_audio_duration()` renamed to `get_duration()` — it uses ffprobe's `format.duration` which works for any media type.
- `core/converter.py` `get_default_opts()` has an `audio` branch now (returns sensible defaults for mp3/wav/aac/flac/ogg/m4a/wma).
- `core/converter.py` `codec_map` uses `'libx264'` for `.m2ts` (not `'h264'`, which is not a valid FFmpeg encoder name).
- `core/converter.py` `concat_videos()` escapes backslashes in file list (`f.replace("\\", "\\\\").replace("'", "'\\''").replace("\n", "_").replace("\r", "_")`) to prevent FFmpeg concat demuxer escape injection. The concat filelist is written to **`tmp_dir()`** (project-local, never system %TEMP%).
- `core/queue.py` uses `_tasks_lock` to protect `self.tasks` mutations (`add_task`/`reset`/`process`). `_do_convert` catches `TypeError` in addition to `OSError/ValueError/RuntimeError/SubprocessError`.
- Worker lifecycle: **always** set `self._worker = None` in `_on_convert_done`, `_on_cancel`, and `cleanup`. Never rely solely on `deleteLater` — it defers C++ deletion, leaving a dangling Python reference. When disconnecting old worker signals, catch both `TypeError` and `RuntimeError` to handle already-deleted C++ objects. **Use `requestInterruption()` + `wait(10000)` instead of `terminate()`** — `QThread.terminate()` can permanently hold locks and leak subprocesses. ConvertPage has `_stop_worker(worker, wait_ms)` helper: on wait timeout it parks the worker in `_pending_workers` and connects `finished → deleteLater` (never delete a running QThread); it returns the still-running worker so callers can abort their flow.
- Tests in `tests/` test `core/` modules (options, validators, ffmpeg, converter, history, queue, probe, command_builder, progress_parser), `gui/workers/` (convert_worker, crop_worker, detect_worker, batch_worker), plus `test_imports.py` smoke test, `test_param_panel.py` GUI widget test, the TUI suite (`test_tui_layers/i18n/worker/app.py`, `test_build_ui.py`), the FFmpeg setup suite (`test_ffmpeg_setup.py`), the GUI install worker test and the release packaging suite (`test_pack_release.py`) — 465 tests, 20 files. The `_run_ffmpeg` timeout regression test (`test_run_ffmpeg_timeout_kills_hung_process`) simulates a hung pipe with `patch('queue.Queue.get', side_effect=Empty())` + faked `time.monotonic` — do NOT simulate hangs with an infinite stdout iterator, it feeds the reader forever and the loop never reaches the deadline branch (real hang deadlock, seen in v5.3 dev). `test_ffmpeg.py` calls `clear_gpu_cache()` in `setUp` — the module-level GPU cache would otherwise leak results between tests sharing the same fake ffmpeg path.
- `tests/test_imports.py` verifies ALL modules (core + gui, including all 7 workers and gui.theme) can be imported without error. Any structural change that breaks imports will fail this test immediately.
- Tests in `backup/test_converter.py` test the legacy CLI module `backup/converter.py` — 19 tests. Both test suites should pass.
- `backup/cli-v2/` was removed (isolated dead code). `backup/__init__.py` exists — required for `python -m unittest backup.test_converter` discovery.
- `MediaConverter.spec` was deleted — build.py builds PyInstaller args inline and does NOT use a spec.
- `build.py` uses `['--icon', str(icon_path)]` (list form) for space-safe icon paths; `SystemExit` from PyInstaller is caught alongside `RuntimeError`. `FFMPEG_SKIP_CONFIRM=true` bypasses the interactive prompt for CI builds.
- `build.py` 变体：`--variant full`（默认，内置 FFmpeg，名字 `MediaConverter` / `MediaConverterTUI`）与 `--variant slim`（不内置，名字加 `-slim`）；Full 版需要 `ffmpeg/` 中有 ffmpeg.exe，可用 `FFMPEG_PATH` 或 `FFMPEG_AUTO_DOWNLOAD=true` 准备。**PyInstaller 6 onedir 会把 `--add-binary` 内的文件放进 `<app>/_internal/`**（不是 exe 同目录）；冻结运行时 `FFmpegManager.base_dir = sys._MEIPASS` 正指向该目录，所以内置 FFmpeg 能被 `core/ffmpeg_setup.bundled_candidates()` 识别，不要按“exe 同目录”去改探测逻辑。
- Cancellation is **one-way** in `MediaConverter`: `cleanup()`/`cancel()` sets `_cancel_event` and increments `_cancel_gen`; `convert()`/`_run_ffmpeg()` refuse to start new processes once cancelled (checked under `_process_lock`), so a `convert()` call must snapshot `gen` at entry and pass it to `_run_ffmpeg()`. `reset_cancellation()` (also increments gen + clears event) authorizes new tasks — called by `ConvertWorker`/`BatchWorker`/`ConcatWorker` at `run()` start. `queue.process()` no longer clears its cancel event (each BatchWorker builds a fresh queue).
- `core/ffmpeg.py` `detect_gpu()` checks for **all** GPU encoders: `h264_*`, `hevc_*`, `av1_*` per vendor (nvidia/amd/intel), then **verifies with a 1-frame lavfi encode** (`_verify_gpu_encoder`) so machines without the actual GPU fall back to CPU. `_find_ffprobe()` validates ffprobe with `-version` before accepting it, and falls back to PATH search if not co-located. `find_ffmpeg()` reads `FFMPEG_PATH` env var. `get_version()` uses compiled regex `_VERSION_RE` for reliable extraction. `_verify_ffmpeg_hash()` uses a `mtime_ns-size` fast fingerprint to skip full SHA256 on unchanged binaries. `detect_gpu()` results are cached in module-level `_GPU_DETECT_CACHE` keyed by (path, mtime_ns, size) — the three per-page converters share one detection.
- `core/validators.py` `validate_output_dir()` normalizes `/` to `\` on Windows before checking `..` traversal, resolves symlinks via `os.path.realpath`. `parse_size()` supports height-only (`x720`) and width-only modes, rejects zero dimensions. `SIZE_PRESETS` includes 4K(3840x2160), 2K(2560x1440), 1080p, 720p, 480p. `SAFE_FFMPEG_FLAGS` (value-taking flags) and `SAFE_FFMPEG_BOOL_FLAGS` (`-an`/`-sn`/`-dn`) are separate whitelists — bool flags must not consume a value arg.
- `core/history.py` deduplicates by **file + format** (not just file), so converting the same file to different formats keeps separate records. History stored in program directory `history/history.json`. Writes are **atomic** (temp file + `os.replace`). `load_history()` catches `AttributeError` in addition to `JSONDecodeError`/`OSError`/`KeyError` to handle corrupted JSON arrays.
- `core/options.py` `fps` is `Optional[float]` (supports `29.97`); `crop_w/h/x/y` are `Optional[int]` defaulting to `None`.
- `gui/widgets/param_panel.py` quality/preset buttons now **toggle off** on re-click (consistent with resolution/FPS/bitrate groups). All buttons are set to `setChecked(False)` on uncheck (not `setChecked(btn is clicked)` which kept the clicked button re-checked). FPS input supports float values (e.g. `29.97`). `CollapsibleSection` uses `_current_anim` to prevent animation re-entry races.
- `gui/widgets/file_drop.py` `dragEnterEvent` filters by `ALL_MEDIA_EXTS` before accepting. `btn_file` is connected to `_select_file()` for browse dialog.
- `gui/widgets/progress_panel.py` `append_progress` replaces last block text in-place instead of removing+appending, avoiding blank line accumulation. **ffmpeg 原始进度行在 insertHtml 前必须 `html.escape`**（文件名可能含 `<>&`）。`set_progress` and `set_progress_pct` share the same `_animate_progress` implementation. Old `QPropertyAnimation` objects are `deleteLater`'d before creating new ones to prevent memory leak. `state()`/`stop()`/`deleteLater()` are wrapped in `try/except RuntimeError` to handle edge case where C++ object was already deleted. `clear()` stops animation before resetting. `set_converting(True)` resets progress to 0.
- `gui/workers/convert_worker.py` and `detect_worker.py` wrap `run()` in try/except to ensure `finished`/`detected` signals are always emitted. `detect_worker.py` checks `isInterruptionRequested()` after `init()` for responsive shutdown.
- `gui/widgets/param_panel.py` `CollapsibleSection` uses `QPropertyAnimation` on `maximumHeight` for expand/collapse (not `QScrollArea` height — that would misbehave).
- `gui/widgets/progress_panel.py` uses `QTextEdit` with `insertHtml()` + `insertBlock()` for colored log output — `QPlainTextEdit` does not support HTML, and `appendHtml()` was removed in PyQt6 6.7+.
- `gui/dialogs/batch_dialog.py` uses `QTextEdit.insertHtml()` + `insertBlock()` for colored log output (not plain `append()`, and not the removed `appendHtml()`); `_cancel_batch` calls `wait(3000)` before nullifying worker to prevent dangling thread. Progress bar shows overall percentage (done/total) instead of conflicting per-file percentage.
- `gui/widgets/file_drop.py` uses `dragEnterEvent`/`dragLeaveEvent` to dynamically change `drop_label` border color and text for visual feedback. `os.path.getsize()` is wrapped in `try/except OSError` to prevent crash on missing file.
- `core/converter.py` `concat_videos()` computes total duration by summing `get_file_summary` durations, then passes it as `opts.trim_duration` for accurate ETA tracking. Escapes backslashes in file paths (`f.replace("\\", "\\\\")`) to prevent FFmpeg concat demuxer escape injection.
- `gui/widgets/progress_panel.py` has an `eta` QLabel (`label_eta`) that displays ETA in green text.
- `gui/dialogs/concat_dialog.py` runs its own `ConcatWorker` (separate from `ConvertWorker`) to avoid conflicts with active conversion; uses shared `MediaConverter` from parent page (not creating new one — constructor arg type crash fixed); `_cancel_concat` nullifies `self._worker` to prevent dangling reference; has `closeEvent` override to cancel worker on dialog close.
- `gui/styles/dark.qss` styles both `QPlainTextEdit` and `QTextEdit` with a shared selector to ensure log panels have themed backgrounds.

## Conventions

- **Hard constraints on side effects**:
  - **Never modify the system-wide environment**: do not set/delete environment variables, modify PATH, touch the registry, or install/uninstall global packages. `pip` is only allowed with `--target .venv\Lib\site-packages` to write into the project venv (see Key gotchas below).
  - **Never modify files outside the project directory** (`MediaConverter/`): do not write, delete, or create any file outside it (including `%LOCALAPPDATA%`, `%TEMP%`, `C:\`, etc.).
  - **All files produced by the project must stay inside the project directory**: logs, history, caches, and temp files must land inside the project (`history/` + `tmp/` via `core/paths.py`); tests must create their own temp dirs with `tempfile.TemporaryDirectory()` and clean up in `tearDown`. Note: importing `backup/converter.py` creates a log dir at `%LOCALAPPDATA%\FFmpegConverter` — since v5.3 the mkdir is guarded and falls back to the project `history/` dir when unwritable (legacy module, do not extend beyond its scope).
- Chinese UI text throughout (buttons, labels, messages). Keep it Chinese.
- All error handling must use specific exceptions (`OSError`, `ValueError`, `SubprocessError`), never bare `except:`.
- FFmpeg extra args are whitelisted in `core/validators.py` `SAFE_FFMPEG_FLAGS`. Add new flags there, not inline.
- Output files use `_converted`, `_compressed` suffixes before the extension (batch also uses `_converted` — `_batch` suffix is not used in current code).
- Use `from core.constants import APP_VERSION, VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS, ALL_MEDIA_EXTS` instead of defining constants inline.
- Codec selector in `param_panel.py` stores codec name in `combo_codec.itemData()`; GPU codecs (`h264_nvenc`/`h264_amf`/`h264_qsv`) are dynamically added/removed in `set_gpu_available()`.
- Version is defined once in `core/constants.py:5` (`APP_VERSION`). Reference it everywhere else.
- Never assign `converter._on_progress` / `converter._on_log` directly. Use `converter.set_callbacks(on_log=..., on_progress=..., on_progress_pct=...)` instead.
- **TUI 入口顺序（硬约束）**：`tui.py` 必须在 `from tui.app import ...` **之前**调用 `log_bridge.set_console_enabled(False)`；语言（`configure_language()`）也要先于导入 App —— `BINDINGS` 文案在类定义时生成，且启动空窗期产生的日志会覆盖终端界面。
- **TUI 线程模型（硬约束）**：所有耗时动作（bootstrap / probe / convert / batch / crop detect）必须 `@work(thread=True)`；后台线程更新 UI 只能经 `call_from_thread`（统一走 `App._post()` 投递），不得直接改控件。
- **TUI 禁止 `print`（硬约束）**：`tui/` 与 `tui.py` 零 `print`，输出一律走 `RichLog` / `notify` / `logging`（`tests/test_tui_layers.py` 静态扫描兜底）。
- **TUI 文案成对**：新增用户可见文案一律 `t('中文', 'English')`，不要硬编码单语；GUI 文案保持中文不变。
- **`build.py` 的 PyInstaller 必须延迟导入（硬约束）**：`import PyInstaller.__main__` 只能留在 `build_ui()` 内部，不要提到模块顶层 —— 否则未安装 PyInstaller 的环境无法 `import build`（`tests/test_build_ui.py` 依赖这一点）。
- **FFmpeg 获取顺序（硬约束）**：FFMPEG_PATH → 本机安装（PATH/WinGet/Scoop/Chocolatey）→ 打包内置；三者都无时才询问安装。检测/安装统一走 core/ffmpeg_setup.py，GUI（QMessageBox + InstallFFmpegWorker）与 TUI（InstallFFmpegModal）不得各自实现一套。
- **安装询问只提醒一次**：`core.ffmpeg_setup.mark_prompted(choice)` 在弹窗/对话框**显示前**就写入 `history/ffmpeg_setup.json`（用户直接关窗也不会重复打扰）；`reset_prompt_state()` 供测试与「重新询问」使用。
- **TUI 安装期间闸门**：`app._installing_ffmpeg=True` 时转换/批量/探测/退出都会被拦截提示；`install_ffmpeg()` 失败必须给出可复制的 `winget install --id Gyan.FFmpeg -e` 提示。
- **TUI 左栏布局（容易回归，改前先看测试）**：侧栏固定 50 列（`#sidebar { width: 50 }`），因此
  - 每个参数 `Select` 前面必须有 `Label(classes='info param-label')`（`#lbl-codec` / `#lbl-preset` / `#lbl-v-audio-codec` / `#lbl-v-audio-bitrate` / `#lbl-rotate` / `#lbl-a-audio-codec` / `#lbl-a-audio-bitrate`）—— 否则只显示「自动」/「默认」，用户分不清对应哪一项；
  - 操作按钮分**两行**（`#btn-row` 是 `Vertical`，内部两个 `.button-row`：开始转换/取消、批量/预览）。4 个按钮挤一行会超出侧栏右边界，**「批量」文字被裁切**；
  - 回归测试：`tests/test_tui_app.py::test_param_selects_have_labels`、`::test_action_buttons_not_clipped`（校验控件 `region.right <= sidebar.region.right`）。

## Batch conversion concurrency model

- `ConversionQueue.process()` ensures `converter.init()` has been called (callbacks are set by the caller, typically `BatchWorker.run()`). Qt signals are thread-safe for cross-thread emission.
- Worker threads in the pool call `converter.convert()` directly without overwriting callbacks.
- `MediaConverter` tracks all active subprocesses in `_active_processes` (thread-safe set). `cleanup()` terminates all of them.
- Cancellation uses `threading.Event` for reliable signaling across threads.
- Results are returned in **submission order**: collected via `results_map[task.id]` dict, then mapped back by task index.
- History writes are protected by `threading.Lock` to prevent concurrent `load→modify→save` races.

## MainWindow / ConvertPage thread safety

- **Each `ConvertPage` has its own independent `MediaConverter` instance** — callbacks and `_active_processes` are fully isolated between pages. Converting a video does not block image or audio pages.
- Each `ConvertPage` manages its own `_worker`, `_batch_worker`, and `_crop_worker` independently.
- When starting a new conversion while an old one is running: disconnect old `finished` signal, call `converter.cleanup()` to kill ffmpeg, `requestInterruption()`, `wait(10000)`, then set `self._worker = None`.
- After worker completes/cancels, ALWAYS set `self._worker = None` to prevent dangling C++ object crash (`RuntimeError: wrapped C/C++ object has been deleted`).
- `finished` signal is connected to `self._worker.deleteLater` for automatic cleanup, but this is deferred — relying on `self._worker = None` for immediate safety.
- Each page's `cleanup()` calls `converter.cleanup()` to terminate ffmpeg, `requestInterruption()`, `wait(10000)`, then nullifies `_worker`, `_crop_worker`, and `_batch_worker`.
- `_open_batch()` and `_open_concat()` check `is_converting()` before opening dialog to prevent overlapping conversions.
- Batch dialog disables `btn_add`/`btn_remove`/`btn_clear` during processing and checks `_is_running` flag.
- Dialog `closeEvent` handlers now disconnect all signals (`log`/`progress`/`progress_pct`/`eta`/`finished`) before canceling workers to prevent signal delivery to deleted objects.

## Converter methods reference

Core converter methods and their purposes:

| Method | Purpose |
|--------|---------|
| `convert()` | Main entry: validates `ffmpeg_path` first, then routes video/video, video/image, video/audio, image/image, image/video, audio/audio; adds `-y` and stream-copy flag unconditionally; supports `remove_audio` and `replace_audio_file` |
| `build_command()` | Public API to build FFmpeg command list without executing (used by UI "预览命令" button); returns `List[str]` or `None` on validation failure |
| `set_callbacks()` | Public API to set `_on_log`, `_on_progress`, `_on_progress_pct`, `_on_eta`; protected by `_callback_lock` |
| `get_file_summary()` | Returns file info dict (codec, format_name, width, height, **fps**, duration, size_mb, bitrate) parsed from ffprobe |
| `get_duration()` | Returns container duration via ffprobe `format.duration` (works for all media types; renamed from `get_audio_duration()`) |
| `estimate_output_size()` | Estimates output file size based on bitrate/quality |
| `detect_crop()` | Auto-detects crop area via ffmpeg cropdetect filter; returns `{'w','h','x','y'}` or None |
| `extract_thumbnail()` | Extracts a single frame as JPG at given time_sec |
| `export_file_info()` | Exports file info to TXT or JSON file |
| `concat_videos()` | Concatenates 2+ video files using `-f concat` demuxer; supports stream copy; escapes newlines in filenames |
| `_build_stream_copy_cmd()` | Builds stream-copy command (video+audio passthrough, only container change); takes only `opts` (unused `output_ext` param removed); `replace_audio_file` branch removed (dead code — handled in `convert()` before reaching stream_copy) |
| `_build_video_opts()` | Builds video encoding args (codec, quality, bitrate, preset, audio) |
| `_build_gif_opts()` | Builds GIF-specific filter chain (scale + fps + palettegen + paletteuse) |
| `_build_audio_opts()` | Builds audio encoding args per format (WebM→libopus, WMV→wmav2, MP3→libmp3lame, etc.); respects `opts.audio_codec` |
| `_build_image_opts()` | Builds image encoding args (JPG/PNG/WEBP quality, resize filter); quality is **1-100 unified scale** (higher=better) |
| `_build_filter()` | Builds scale/fps/crop/rotate/flip filter for non-GIF video |
| `_build_img_to_video_cmd()` | Builds image→video ffmpeg command; accepts `prefix` for shared flags (`-hwaccel`, `-ss`); respects `preset` when GPU is enabled |
| `_map_gpu_preset()` | Maps x264 preset names to GPU-native values (NVIDIA→p1-p7, AMD→speed/balanced/quality, Intel→veryfast/medium/slow) |
| `_parse_ffmpeg_progress()` | Parses `time=HH:MM:SS.µs` from ffmpeg stderr to compute progress percentage (divides microsecond part by 1000000, not 100); delegates to `ProgressParser.parse_progress()` |
| `_parse_time_to_seconds()` | Converts time string (`"00:01:30"` or `"90"`) to float seconds; delegates to `ProgressParser` |
| `_run_ffmpeg()` | Executes ffmpeg subprocess, tracks in `_active_processes`, uses trimmed duration for progress when `opts.trim_duration` is set; emits `_on_eta` with `ETA H:MM:SS`; has **timeout protection**; **`_wait_returncode()` 取真实返回码**；`_output_snapshot/_output_produced` 判定输出；失败走 `_report_failure`（面板 + 日志文件全量诊断）；`failure_sink` 供上层决定是否 CPU 重试 |
| `_wait_returncode()` | 管道 EOF 后显式 `wait()` 取返回码（超时 kill 后可能为 None）；修复 "返回码: None" 误报 |
| `_output_produced()` / `_output_snapshot()` | 运行前后 (size, mtime_ns) 比对，判断输出是否真的写出来（防旧文件残留误判） |
| `_explain_failure()` | 按 FFmpeg 输出关键字给出中文可读失败原因（磁盘/权限/输入损坏/编码器/驱动/轨道缺失…） |
| `_retry_with_cpu()` / `_cpu_fallback_opts()` | GPU 命令失败时自动生成 CPU 命令重试一次（超时/取消/磁盘权限类失败不重试） |
| `cleanup()` | Terminates all active ffmpeg subprocesses; sets `_cancel_event` before killing processes |
| `cleanup()` | Terminates all active ffmpeg subprocesses |





