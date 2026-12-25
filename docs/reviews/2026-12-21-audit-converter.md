# converter 域审查修复覆盖表（task-2）

范围：`core/converter.py`、`core/probe.py`、`core/ffmpeg.py`、`core/queue.py`、`core/validators.py`、`core/progress_parser.py` 及对应测试；`command_builder.py` / `export_plan.py` / `sequence_export.py` / `options.py` / `edit.py` 归 editor 域，未改。

验证命令与结果（本机 Windows）：
- `python -m unittest tests.test_review_converter tests.test_converter_core tests.test_probe tests.test_queue tests.test_validators tests.test_progress_parser tests.test_ffmpeg` → **311 passed**
- `python -m unittest tests.test_edit_workers_extra tests.test_review_regressions tests.test_edit_model tests.test_workers tests.test_tui_worker tests.test_imports tests.test_history tests.test_paths` → **192 passed（2 skipped）**
- `QT_QPA_PLATFORM=offscreen python -m unittest tests.test_tui_app tests.test_gui_convert_page tests.test_gui_main_window tests.test_gui_edit_page` → **381 passed**
- `ruff check` 本域 6 个 core 文件 + 7 个测试文件 → **All checks passed**
- 真实 `ffmpeg/ffmpeg.exe` + `ffprobe/ffprobe.exe` 最小实测（临时目录，不落项目文件）：
  - 正常转换：旧 `out.mp4`（`OLD-CONTENT`）被新成品替换（5101 字节、可播放 mp4 头），输出目录无 `.mc-tmp*` 残留；
  - 损坏输入失败：返回 `False`，旧 `out.mp4` 内容保持 `OLD-CONTENT`，无 `.mc-tmp*` 残留，无历史写入，UI 日志出现「转换失败」；
  - 分段 `run_command`：`seg_part_000.mp4` 经临时 pattern 写完后正确改名为最终分段，无临时残留。

---

## 一、P1 — core 正确性（本域 10 条）

| 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|
| P1 #2 `validate_output_dir()` 返回值被丢弃 | 已修复 | `core/validators.py`：`validate_output_dir(output_dir, allowed_root=None, allow_unc=False)`（保留旧调用兼容）、新增 `validate_output_path()`；`core/converter.py`：`_validate_output_target()` / `_resolve_io_paths()`，`build_command()` / `convert()` / `run_command()` 用校验后的允许根真正约束输出路径（输出必须在 `opts.output_dir` 内、扩展名白名单、非法文件名拒绝）。 | `tests/test_review_converter.py::TestOutputDirConstraint`（7 个）；`tests/test_validators.py::TestValidateOutputDir` 新增 3 个；既有 `test_build_command_invalid_output_dir` / `test_convert_invalid_output_dir` 保留 |
| P1 #3a 导出路径 `output == input`（`run_command`） | 已修复 | `core/converter.py`：`run_command()` 校验 `input_file` 与输出、并逐个检查命令里的 `-i` 参数；`build_command()` 也加同名守卫；`_same_file()` 复用 `samefile` 防硬链接别名。 | `TestRunCommandValidation.test_rejects_output_equal_to_input` / `test_rejects_cmd_input_equal_to_output` / `test_hardlink_alias_rejected` |
| P1 #4 `-y` 先截断既有输出，失败/取消后旧内容不可恢复 | 已修复 | `core/converter.py`：`_run_ffmpeg()` 统一把命令输出目标改写到**同目录唯一临时名**（`_prepare_exec_command()` / `_unique_temp_output()`），成功输出后 `_promote_temp_output()` → `os.replace`；分段 pattern 走 `_temp_segment_info()` / `_promote_segments()`（临时前缀 `.mc-tmp-<token>_<prefix>NNN<suffix>`，成功后改名）；失败 / 取消 / 超时 / 替换失败只清理临时文件，旧输出原样保留。`split_segments()` / `extract_subtitles()` 同样改临时名后替换。覆盖：流复制、图片输出、替换音轨、图片转视频、音频、GPU 回退、分段导出。 | `TestAtomicOutputReplacement`（13 个：失败/取消/超时保留旧文件、成功替换、流复制、替换音轨、图片、GPU 回退、分段失败保留旧分段/成功改名、split 失败/成功、字幕失败/成功、replace 失败保留旧文件） |
| P1 #5 硬链接别名绕过同名自毁检查 | 已修复 | `core/converter.py::_same_file()`：两路径都存在时优先 `os.path.samefile()`（文件 ID 判定，识别硬链接）；任一不存在退回 realpath+normcase。 | `TestRunCommandValidation.test_hardlink_alias_rejected` |
| P1 #6 `validate_extra_args` 留下悬空标志 | 已修复 | `core/validators.py::validate_extra_args()`：带值标志必须紧跟合法值（非空、不以 `-` 开头、过 deny 正则），否则**标志与值一起丢弃**；非 `str` 元素跳过；非 list/tuple 安全返回 `[]`；布尔标志不消费下一参数。 | `TestExtraArgsValidation`（5 个）；`tests/test_validators.py` 旧的悬空/注入期望已同步更新 |
| P1 #7 `parse_progress` 超长小数抛 `ValueError` / 比例错误 | 已修复 | `core/progress_parser.py`：时间数字位宽限制 + `_fraction_seconds()` 取前 6 位小数（`frac[:6].ljust(6,'0')`），超长小数不再触发 `int(str)` 4300 位限制；`parse_time_to_seconds()` 改正则白名单（拒绝 `1e5`/`nan`/`inf`/负数/多段畸形）；`compute_eta()` 校验 speed/remaining 有限。 | `TestProgressHardening`（4 个）；既有 `test_progress_parser` 15 个全过 |
| P1 #8 无绝对运行时间上限 | 已修复 | `core/converter.py`：新增 `_MAX_TOTAL_TIMEOUT = 12h`、`_MAX_INITIAL_TIMEOUT = 3600s`；`_initial_timeout()` 上限钳制；`_run_ffmpeg()` 维护 `absolute_deadline`，进度行续期 `min(..., absolute_deadline)`，超时分支区分「无进度」与「超过最长运行时间上限」；`split_segments()` 超时同样钳制。 | `TestAbsoluteTimeoutCap.test_initial_timeout_capped` / `test_progress_cannot_extend_past_absolute_cap` |
| P1 #9 ffmpeg 子进程继承父进程 stdin | 已修复 | `core/converter.py`：`_run_ffmpeg()` / `split_segments()` / `extract_subtitles()` 的 `Popen` 统一 `stdin=subprocess.DEVNULL`；`core/probe.py::_run_capture()` 同样 `stdin=DEVNULL`；`core/ffmpeg.py` 所有 `subprocess.run`（版本/编码器/GPU 实测/硬件探测/PS/WMIC）统一 `stdin=DEVNULL`。 | `TestSubprocessHardening.test_ffmpeg_popen_uses_devnull_stdin` / `test_probe_run_capture_uses_devnull_stdin_and_registers` |
| P1 #10 `error_lines` 无界累积 | 已修复 | `core/converter.py::_run_ffmpeg()`：`error_lines = deque(maxlen=_MAX_ERROR_LINES=80)`，`tail_lines` 仍 80；`failure_sink['lines']` 最多 160 行，`_FAILURE_HINTS` 正则输入有界；`_report_failure()` 只处理有界列表。 | `TestSubprocessHardening.test_error_lines_bounded` |
| P1 #16 `parse_size` 用 `match` 且无上界 | 已修复 | `core/validators.py`：`_SIZE_RE.fullmatch()`；`MAX_SIZE_DIMENSION = 16384`，`_parse_dimension()` 拒绝 0/负数/超上限/超长数字；单边尺寸与预设同样受限。 | `TestParseSizeHardening`（fullmatch/末尾空格/0/超上限/边界 16384）；既有 `test_validators` 12 个全过 |

> 注：P1 其余条目（presets 锁、ffmpeg_setup 信任 PATH、preview_pipeline、EditModel、ConvertOptions、atomic、history 等）不属于本域，未改。

---

## 二、P2 — FFmpeg 命令构建与子进程（本域 #1-#11、#15-#26；#12-#14 归 command_builder/editor）

| 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|
| #1 探测子进程未登记，取消/退出无法中断 | 已修复 | `core/probe.py`：`_probe_raw()` / `get_duration()` 改走 `_run_capture()`（登记到 converter 活跃进程表）。 | `TestSubprocessHardening.test_probe_raw_and_duration_go_through_registered_capture`；`test_probe.py` 的 `subprocess.run` mock 全部改为 `_run_capture` |
| #2 `_run_capture` 超时后 kill + 无超时 communicate；登记在 try 外 | 已修复 | `core/probe.py::_run_capture()`：登记/注销、`process_start` 全部纳入 `try/finally`；超时 → `_kill_and_reap()`（kill + wait(5)）→ `communicate(timeout=5)`；孙进程占管道再超时 → 关管道 + wait(2)；`process_start` 抛错也会 kill/wait/unregister。 | `test_probe_run_capture_process_start_failure_kills_and_unregisters` / `test_probe_run_capture_timeout_kills_reaps_and_closes_pipes` / `test_probe_cancel_active_reaps_or_does_not_hang` |
| #3 `cancel_active()` 只 kill 不 wait | 已修复 | `core/probe.py::cancel_active()`：`kill()` 后 `wait(timeout=1)`，异常吞掉继续处理下一个。 | `TestSubprocessHardening.test_probe_cancel_active_waits_after_kill` |
| #4 `split_segments` / `extract_subtitles` 超时路径不收尸/不关管道 | 已修复 | `core/converter.py`：两方法超时/异常分支记录 `need_reap`，`finally` 关 stdout/stderr/stdin（`_close_process_pipes`）+ `wait(timeout=5)`；stdin DEVNULL；临时输出清理。 | `test_split_segments_timeout_reaps_and_closes` / `test_extract_subtitles_timeout_reaps_and_closes`；既有 `TestSubprocessTimeoutKills` 2 个 |
| #5 `_run_ffmpeg` finally 中 kill 后无 wait | 已修复 | `core/converter.py::_run_ffmpeg()` finally：仍存活则 `terminate()` → `wait(3)` → 超时 `kill()` → `wait(5)`；同时注销进程与 owner 映射。 | `test_run_ffmpeg_finally_waits_for_killed_process`；既有 `test_run_ffmpeg_timeout_kills_hung_process` |
| #6 `get_info()` 直接返回缓存对象 | 已修复 | `core/probe.py::get_info()` 访问 / 回填均返回 `dict(...)` 副本；`get_keyframes()` 返回 `list(...)` 副本。 | `test_get_info_returns_copy_not_cache_object` |
| #7 回调读取无锁、回调异常未隔离 | 已修复 | `core/converter.py`：新增 `_snapshot_callbacks()`（锁内快照）、`_emit_log/_emit_progress/_emit_progress_pct/_emit_eta`、`_invoke_callback()`（`Exception` 隔离只记日志）；`_run_ffmpeg()` 入口快照并全程使用局部 emit；`_report_failure(..., on_log=)` 使用同一快照；`convert/init/run_command` 改走 `_emit_*`。 | `TestCallbacksAndSanitizing.test_callback_exceptions_isolated_from_conversion`；既有 `TestCallbackOwnership`、`test_reset_callbacks_restores_defaults` |
| #8 `run_command()` 执行调用方任意 argv | 已修复 | `core/converter.py::run_command()`：校验 `cmd` 为非空字符串列表；`cmd[0]` 必须与 `self.ffmpeg_path` 指向同一文件（`_same_file`）；输出扩展名白名单；`input==output` / 命令内 `-i==output` 拒绝；沿用在途输出/取消/能力校验。 | `TestRunCommandValidation`（6 个） |
| #9 `returncode is None and produced` 判成功并写历史 | 已修复 | `core/converter.py::_run_ffmpeg()`：删除成功分支，`returncode is None` 一律走 `_report_failure`（返回码: 未知）并清理临时文件；旧输出保留、不写历史。 | `TestReturncodeNoneFailure`；`test_converter_core.py::test_unknown_returncode_with_output_file_is_failure`（旧用例按报告改为失败语义） |
| #10 `validate_extra_args` 不做类型校验 | 已修复 | 见 P1 #6：非 `str` 跳过、非列表安全返回。 | `TestExtraArgsValidation.test_non_string_elements_skipped` |
| #11 `parse_size` 无上界/fullmatch | 已修复 | 见 P1 #16。 | `TestParseSizeHardening` |
| #12/#13/#14 滤镜偶偶/上界、`map_gpu_preset` 家族、`use_gpu=False` 硬件参数 | 非本域 | 属 `command_builder.py`（editor 域），未改。 | — |
| #15 `extra_args` 被尾部 `-map_metadata 0` 覆盖 | 已修复 | `core/converter.py::build_command()`：`_strip_extra_args()` 移除 builder / 各分支已追加的 extra_args，统一在 `-map_metadata 0` 之后、输出路径之前追加一次；覆盖替换音轨、流复制、图片转视频、视频/GIF、图片、音频全部分支。 | `TestExtraArgsPlacement`（6 个：视频/音频/流复制/替换音轨/图片转视频顺序与不重复）；lead 的 `test_extra_args_applied_to_audio_output` 通过 |
| #16 进度/日志未清洗即转发 | 已修复 | `core/converter.py`：新增模块级 `_sanitize_log_text()`（去 ANSI CSI/OSC、C0/C1 控制字符、CR/LF/Tab 折空格、超长截断）；`_run_ffmpeg()` 收行即清洗后再进 tail/error/回调/日志；`_report_failure()` 命令/输出路径/尾行清洗；`split_segments`/`extract_subtitles` stderr 清洗；`_emit_*` 再兜底一次；成功/失败/取消日志路径与命令都清洗。 | `test_progress_and_log_lines_sanitized` / `test_failure_log_does_not_inject_newline_from_path` / `test_sanitize_helper_folds_newlines` |
| #17 进度解析小数/时间格式 | 已修复 | 见 P1 #7。 | `TestProgressHardening` |
| #18 `estimate_output_size` `OverflowError` / NaN / 负体积 | 已修复 | `core/probe.py::estimate_output_size()`：duration/bitrate/audio_bitrate 必须有限且非负；quality 强制有限并钳制 0-51 后再算 `2**factor`；结果 `isfinite` 且 >=0 才返回；捕获 `OverflowError`/`ArithmeticError`。 | `test_estimate_output_size_finite_guards` |
| #19 `_flatten_info` 假定 JSON 形状 | 已修复 | `core/probe.py`：`_flatten_info()` 对非 dict / streams 非 list / 元素非 dict / format 非 dict 全部容错；`_probe_raw()` except 扩到 `TypeError/AttributeError`；`parse_streams`/`parse_keyframe_times` 既有守卫保留。 | `test_flatten_info_tolerates_bad_shapes` / `test_probe_raw_tolerates_bad_json_shape` |
| #20 `_GPU_DETECT_CACHE` 无锁 + `_gpu_warned` 无同步 | 已修复 | `core/ffmpeg.py`：新增 `_GPU_CACHE_LOCK`，`detect_gpu()` 在锁内「查缓存 → 检测 → 回填」，`clear_gpu_cache()` 加锁；`core/converter.py`：新增 `_gpu_warn_lock` / `_warn_gpu_unusable_once()`，`init()` 复位也加锁。 | `test_gpu_cache_lock_prevents_duplicate_detection` / `test_gpu_warning_emitted_once_under_concurrency` |
| #21 WMI 非 JSON 兜底按逗号切分错位 | 已修复 | `core/ffmpeg.py`：新增 `_parse_wmic_csv()`（`csv.reader` + 表头定位 `Name`/`DriverVersion`，兼容引号内逗号；无表头退回最后两列）；`_probe_wmi_adapters()` JSON 分支直接返回，非 JSON 走 CSV 解析；另修 `_probe_nvidia_smi()` 型号含逗号时按最后一列取驱动。 | `test_wmic_csv_with_comma_in_model` / `test_probe_wmi_adapters_uses_csv_fallback` |
| #22 `find_ffmpeg()` 指纹不符只 `logger.warning`、UI 不可见 | 已缓解（按任务要求改为明确告警） | `core/ffmpeg.py`：新增 `FFmpegManager.ffmpeg_hash_warning`，`_verify_ffmpeg_hash()` 发现 SHA256 指纹变化时写入完整中文告警（文件/历史/当前 SHA256/来源提示）并 `logger.warning`，指纹一致/首次记录清空；`core/converter.py::init()` 在 `find_ffmpeg()` 后把告警逐行 `_emit_log('warning', ...)` 进入 UI 日志面板。**保持非阻断**（不拒绝运行），保留原指纹缓存机制。 | `test_hash_mismatch_sets_warning_and_init_surfaces_it`；既有 `TestFfmpegHashLocation` 2 个通过 |
| #23 输出扩展名未校验 / 输入用 `exists` | 已修复 | `core/converter.py`：`_ALLOWED_OUTPUT_EXTS`（`ALL_MEDIA_EXTS`）白名单，`build_command`/`convert`/`run_command` 拒绝未知输出后缀；输入改 `os.path.isfile()`（目录被拒）；`replace_audio_file` 同样 isfile + 绝对路径。 | `TestInputOutputWhitelist`（4 个）；`test_directory_as_input_rejected` / `test_unknown_output_ext_rejected` |
| #24 并发写同一输出路径无保护 | 已修复 | `core/converter.py`：`_inflight_outputs` + `_reserve_output()` / `_release_output()`（规范化路径键）；`convert()` / `run_command()` 在运行前占用、`finally` 释放，GPU 重试期间保持占用。 | `test_concurrent_convert_same_output_rejected` / `test_concurrent_run_command_same_output_rejected`（含完成后可再次使用） |
| #25 输入/输出路径未规范化 | 已修复 | `core/converter.py`：`build_command()` 把 input/output/replace_audio 规范化为绝对路径；`_normalize_command_paths()` 在真正 Popen 前把命令里 `-i` 文件参数与输出 token 规范化为绝对路径（跳过 lavfi/`-`/`=` 形式），`-` 开头输出路径不再被当选项；保持 `run_command()` 对 `_run_ffmpeg` 的调用参数不变（兼容既有测试/调用方）。 | `test_paths_normalized_to_absolute` / `test_dash_prefixed_output_not_treated_as_option` / `test_relative_output_without_output_dir_still_allowed` |
| #26 失败探测不缓存，批处理坏文件反复等超时 | 已修复 | `core/probe.py`：新增 `_failed_cache`（`OrderedDict`，TTL `_FAILED_CACHE_TTL=30s`，上限 200，锁内读写）；`get_info()` 命中负缓存直接 `{}`；仅在 `ffprobe_path` 可用时的失败才入负缓存（初始化前不缓存，避免 ffprobe 就绪后仍拿不到）；成功探测清负缓存。 | `test_failed_probe_negative_cache_and_ttl` / `test_no_negative_cache_when_ffprobe_not_ready` |

---

## 三、P2 — core 数据层（queue 相关 + validators 侧 #15）

| 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|
| core #6 队列 id 生成、去重、重入与回调健壮性 | 已修复 | `core/queue.py`：`Generation`：`_next_task_id` 单调自增（`reset()` 后不复用）；`_task_keys` 按 `(normcase(abspath(input)), normcase(abspath(output)))` 去重（重复返回已有 id）；`_running` + `_tasks_lock`：运行中 `add_task()` 返回 0、`reset()` 返回 False、重复 `process()` 返回 `[]`；`reset()` 清空任务/去重表；`_notify_task_done` / `_notify_all_done` / `_invoke_callback` 隔离 `Exception`；`as_completed` 中 `future.result()` 捕获 `Exception`；`_handle_convert_exception()` 统一取消/失败归类；新增 `process()` 最终 `release_owner`。 | `TestQueueHardening`（7 个：id 跨 reset 唯一、去重、运行中 add/reset/重入拒绝、回调异常隔离 ×2、跳过任务回调异常） |
| core #7 `queue.cancel()` 调 `converter.cleanup()` 全局杀进程 | 已修复 | `core/converter.py`：新增取消作用域 API —— 类属性 `supports_scoped_cancel = True`、`_cancelled_owners` / `_process_owners`、`cancel_owner(owner)`（只终止 owner 匹配的子进程并拒绝该 owner 后继任务，不置位全局取消、不递增全局代际）、`release_owner(owner)`、`_cancellation_requested(gen, owner)`、`convert(..., owner=None)` / `run_command(..., owner=None)` / `_run_ffmpeg(..., owner=None)`、`register_process(process, owner=None)`；`core/queue.py`：类级能力探测 `_supports_scoped_cancel()`（真 converter 走 `convert(..., owner=scope)` + `cancel_owner(scope)`，结束时 `release_owner(scope)`；MagicMock/FakeConverter 自动回退 3 参数 `convert` + `cleanup()`，保持 TUI/GUI 既有替身与测试兼容）；`cancel()` 在队列未开始执行时不触碰 converter，仅置位队列取消标志。 | `TestConcurrencyAndCleanup.test_cancel_owner_only_affects_scope` / `test_scoped_cancel_does_not_touch_unowned_processes` / `test_convert_rejects_cancelled_owner_before_popen`；`TestQueueScopedCancel`（3 个：真 converter 走 scope 不 cleanup、process 前 cancel 不全局杀、旧替身回退 cleanup）；既有 `test_queue` 17 个全过；TUI/GUI 381 个用例通过 |
| core #15（validators 侧）保留设备名 / 根约束 / UNC | 已修复（`paths.py` 侧归 data 域） | `core/validators.py`：`_WINDOWS_RESERVED_NAMES`（CON/PRN/AUX/NUL/CLOCK$/COM1-9/LPT1-9）、`_has_reserved_segment()`（忽略扩展名/尾部点空格）、`_is_unc_path()`（默认拒绝 UNC）、`validate_output_filename()`；`validate_output_dir(..., allowed_root=None, allow_unc=False)` 增加根约束/保留名/UNC 校验；`validate_output_path(..., allowed_root=None, allow_unc=False)` 输出路径校验；converter 用 `validate_output_dir` 的返回根约束输出路径。 | `TestOutputDirConstraint.test_validate_output_path_rejects_reserved_and_traversal` / `test_validate_output_dir_rejects_reserved_and_unc`；`test_validators.py` 新增 3 个；`tests/test_paths.py` 通过（未改 paths.py） |
| core #15（`paths.py` 长路径/临时目录回落等） | 非本域 | 归 data 域，未改。 | — |

---

## 四、P2 — GUI #7

| 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|
| GUI #7 `core/converter.py cleanup()` 在 GUI 线程对同一 `Popen` 调 `wait` | 已修复 | `core/converter.py::cleanup()`：置 `_cancel_event`、递增 `_cancel_gen`、清空活跃进程与 owner 映射，然后只对仍存活进程 `terminate()` + `kill()`（不 `wait`）；回收交给持有线程的 `finally`：`_run_ffmpeg()` 的 terminate→wait(3)→kill→wait(5)、`probe._run_capture()` 的 wait、`split_segments`/`extract_subtitles` 的 wait。`cancel_owner()` 同样只 kill 不 wait。已核对依赖收尸的路径：GUI `EditPage.converter_cleanup_for_new_task`/`cleanup` 在 cleanup 后 `_stop_worker(wait_ms)` 等持有线程（线程内 finally wait）；`MainWindow.closeEvent` cleanup 后各页 cleanup 等 worker；TUI `on_unmount` cleanup 后持有线程在 `_run_ffmpeg` finally wait；`probe.cancel_active()` 按报告 P2 #3 保留 `wait(timeout=1)`。 | `TestConcurrencyAndCleanup.test_cleanup_does_not_wait_and_increments_generation` / `test_cleanup_skips_finished_processes`；`test_converter_core.py::test_cleanup_handles_wait_timeout` 更新为断言不 wait；既有 cleanup 用例通过 |

---

## 五、新增/变更公共 API（供 tui / gui / editor 对齐）

**core/converter.py**
- 新属性/方法（向后兼容）：
  - `MediaConverter.supports_scoped_cancel = True`（类属性，队列据此判断是否支持作用域取消）
  - `cancel_owner(owner)` / `release_owner(owner)`：按 owner 取消（只终止该 owner 的已登记子进程并拒绝该 owner 的后续任务）
  - `convert(input, output, opts=None, add_to_history=True, owner=None)`、`run_command(..., progress_duration=None, owner=None)`：新增可选 `owner`（默认 None，行为不变）
  - `register_process(process, owner=None)`：新增可选 `owner`
  - 行为变更：`cleanup()` 不再 `wait`（只 terminate/kill；回收由持有线程 finally 完成）；`convert()`/`build_command()`/`run_command()` 强制输出扩展名白名单、输入 `isfile`、输出路径校验（`opts.output_dir` 必须在允许根内、保留设备名/UNC 拒绝）、并发写同一输出拒绝；`_run_ffmpeg()` 输出先写同目录临时名（`.stem.mc-tmp-<hex>.ext`，分段 `.mc-tmp-<hex>_<prefix>NNN<suffix>`）成功后 `os.replace`；`returncode=None` 一律失败（旧语义为「有输出即成功」）。
  - 内部辅助（可测试/复用）：`_prepare_exec_command()`、`_unique_temp_output()`、`_temp_segment_info()`、`_promote_segments()`、`_temp_segment_files()`、`_remove_temp_segments()`、`_remove_file()`、`_close_process_pipes()`、`_promote_temp_output()`、`_normalize_command_paths()`、`_strip_extra_args()`、`_sanitize_log_text()`、`_initial_timeout()` 等。
- **调用方约束**：`run_command(cmd, ...)` 要求 `cmd[0]` 与已解析的 `self.ffmpeg_path` 指向同一文件；`cmd` 最后一个参数必须是输出文件（或 `..._part_%03d.mp4` 分段 pattern），否则无法启用临时输出保护（会退回旧直接写行为）；`export_plan.build_export_plan()` 当前两条路径均满足。

**core/validators.py**
- `validate_output_dir(output_dir, allowed_root=None, *, allow_unc=False)`：新增可选参数（旧签名调用不变）。
- 新增 `validate_output_path(output_file, allowed_root=None, *, allow_unc=False)`、`validate_output_filename(filename)`、`MAX_SIZE_DIMENSION = 16384`、`_WINDOWS_RESERVED_NAMES`。
- 行为变更：默认拒绝 UNC 路径、Windows 保留设备名（跨平台一致）、根约束；`validate_extra_args()` 丢弃悬空标志、跳过非字符串元素；`parse_size()` 改 `fullmatch` + 16384 上限。

**core/queue.py**
- `add_task()`：运行中返回 0 拒绝追加；`(input, output)` 重复返回已有任务 id；id 单调自增不复用。
- `process()`：运行中重复调用返回 `[]`（不重复执行）；结束时自动 `release_owner()`。
- `reset()`：返回 `bool`；队列运行中返回 `False` 拒绝清空。
- `cancel()`：真 `MediaConverter` 走 `cancel_owner(scope)`；替身/FakeConverter 回退 `cleanup()`；队列尚未开始执行时只置位队列取消标志。

**core/probe.py**
- `get_info()` 返回副本；`_probe_raw()` / `get_duration()` 改走 `_run_capture()`（Popen，登记到 converter）；`_failed_cache` 负缓存 TTL 30s；`_run_capture()` 超时/异常 kill+wait+关管道；`cancel_active()` kill 后 wait(timeout=1)。`MediaProbe.__init__` 签名不变。

**core/ffmpeg.py**
- 新增 `FFmpegManager.ffmpeg_hash_warning`（指纹不一致时的完整告警文本；`MediaConverter.init()` 会转发为 UI warning）；`_GPU_DETECT_CACHE` 加锁；`_parse_wmic_csv()` 模块级函数；所有子进程 `stdin=DEVNULL`。

**core/progress_parser.py**
- 无 API 变更；解析行为强化（>6 位小数截断、时间串白名单、非有限值防护）。

---

## 六、残余风险 / 建议 lead 更新文档的点

1. **临时输出残留**：正常失败/取消/超时/替换失败都会清理临时文件，但若进程被强杀/断电，输出目录可能残留 `.stem.mc-tmp-<hex>.<ext>`（分段为 `.mc-tmp-<hex>_<prefix>NNN<suffix>`）。本批未加启动期清理（输出目录在项目目录外，不宜自动扫）；可在文档/后续任务中评估是否记录临时名清单或改用同目录 `tmp/` 不可行（跨盘）。
2. **旧分段残留**：分段导出成功时只替换本次产生的分段文件；若本次段数少于上次，旧的多余 `_part_NNN` 文件仍会保留（`EditExportWorker` 的 glob 会包含它们）。为不误删用户文件，本次未自动删除旧分段，建议 editor/lead 评估在 UI 层或 `EditExportWorker` 侧处理。
3. **`cleanup()` 不再 wait**：TUI `_cancel_job` 注释/文档仍写「cleanup 会 wait，不能放 UI 线程」；实际已非阻塞。`core/Agent.md` 的 `cleanup()` 描述（wait(timeout=2)）、`_run_ffmpeg()` 超时/成功判定（returncode None 成功、旧输出不删）与 `-y` 行为、`validate_output_dir` 描述、`queue.cancel()` 描述、`validate_extra_args` 悬空标志/`parse_size` 上界、`mediaprobe` 子进程登记等都需要 lead 更新 `core/Agent.md` / `docs/agent-guides/ffmpeg-and-gpu.md`（本任务禁止改 docs 与 Agent.md）。
4. **指纹不符只告警不阻断**：按任务「core 层写可被 UI 展示的 warning 日志/状态，不静默」实现；若希望 fail-closed 拒绝运行，需要在 `find_ffmpeg()` / 配置层再决策（保持现有指纹缓存机制）。
5. **`validate_output_dir` 拒绝 UNC/保留名**：`app_settings` 若调用 `validate_output_dir(default_output_dir)`，用户配置的网络共享输出目录会被判定无效并回落；GUI/TUI 输出目录选择器目前也走 `validate_output_dir`，网络盘会被回退源目录。这是报告 P2 core #15 期望的安全收敛，但属于用户可见行为变化，需 lead 与 data/GUI/TUI 域确认是否接受或提供 `allow_unc=True` 显式入口。
6. **`validate_extra_args` 丢弃悬空标志**：`['-map_metadata','-1']` 这类「负值」也会连同标志丢弃（旧实现同样不认负值，只是留下悬空标志更危险）；如确需支持 `-1`/`-2` 等，需要按白名单标志单独放行负数值。
7. **`_MAX_TOTAL_TIMEOUT = 12h` / `_MAX_INITIAL_TIMEOUT = 1h`**：极端长视频（如 >12h CPU 慢速转码）会在绝对上限被终止；阈值集中在 `core/converter.py` 顶部，便于按需调整并写入文档。
8. **`run_command` 输出必须位于命令末尾**：当前 `export_plan` 满足；若 editor 域后续调整 `export_plan`/`sequence_export` 把选项追加到输出路径之后，临时输出保护会安全退回旧直接写行为（功能仍正确，但失去失败保护）。建议 editor 保持「输出路径是 cmd 最后一个参数（或 `%03d` 分段 pattern）」的契约。
9. **`get_info` 返回副本**：若任何 UI 代码依赖「改返回 dict 即改缓存」（不应有），需同步调整；现有测试通过。
10. **测试改动**：按报告修正了旧测试语义 —— `test_unknown_returncode_with_output_file_counts_as_success` → `..._is_failure`（P2 #9）、`test_cleanup_handles_wait_timeout` 改为断言不 wait（GUI #7）、`test_build_command_success` 输出路径改绝对路径断言（P2 #25）、`test_validators` 悬空/注入期望改 `[]`（P1 #6）、`test_probe.py` mock 从 `subprocess.run` 改 `_run_capture`（P2 #1）。新增回归测试集中在 `tests/test_review_converter.py`。
