# core 层（纯逻辑，零 Qt / Textual 依赖）

`core/` 是 GUI 与 TUI 共享的唯一业务层。**不允许** import PyQt6 / textual；**不允许** print()——日志走 `logging.getLogger('MediaConverter')`，UI 通过 `set_callbacks()` 接收进度与日志。

类型检查（mypy）覆盖 `core/` 与 `scripts/` 的 6 个纯脚本，由 CI 的 `python -m mypy` 执行；`gui/`、`tui/`、入口脚本与 `build.py` 存量尚未纳入。

## 模块地图

| 文件 | 职责 |
|---|---|
| `platform_compat.py` | 跨平台兼容层（子进程标志 / 文件管理器 / 包管理器 / 语言 / 字体 / 路径分隔符）。**所有平台判断只允许出现在这里**，详见 `docs/agent-guides/platform.md` |
| `paths.py` | `program_dir()` / `data_root()` / `history_dir()` / `tmp_dir()` / `user_data_dir()` / `override_data_root()` / `reset_cache()`；程序目录不可写时回落用户数据目录，再不可写才回落系统临时目录下**本进程独占的私有目录**（0700；旧固定目录先校验属主/权限/非链接才复用）。`extended_path()`（Windows 长路径 `\\?\`，仅底层数据文件 I/O）、`is_within_directory()`、`cleanup_stale_tmp()` |
| `atomic.py` | `atomic_write_text()`：同目录临时文件 + `fsync` + `os.replace`（失败清理含 `BaseException`；POSIX 保留目标原权限 / 新文件 0644）；`read_json_limited()`（4 MiB / 深度 32 / 拒 `NaN`/`Infinity`）；`file_lock()`（进程内线程锁 + OS 跨进程排他锁，`timeout` 为总等待预算，锁文件 `.<name>.lock` 与数据文件同目录）；历史 / 设置 / 预设 / 更新记录统一走这里 |
| `converter.py` | 转换引擎：组合 `MediaProbe` + `CommandBuilder` + `ProgressParser`，负责执行、进度、取消、失败诊断、CPU 回退 |
| `probe.py` | ffprobe 探测（`-of json`，含首个视频流摘要与 `audio_codec`）；`_info_cache` 键含文件指纹且加锁、`get_info()` 返回副本、`get_cached_info()` 只读缓存（命令构建判断音频复制用，不发子进程）；失败负缓存 30s；`_probe_raw()` / `get_duration()` 统一走 `_run_capture()`（Popen + 登记 converter + `stdin=DEVNULL` + 超时 kill/wait/关管道）；crop / 缩略图子进程登记到 converter |
| `command_builder.py` | FFmpeg 参数构建（视频/音频/图片/GIF/流复制/GPU），无状态。`build_transform_filters()` / `build_filter_chain()` 是模块级纯函数，导出与 mpv 预览共用同一份滤镜实现（裁剪 / 旋转 / 翻转 / 缩放 / 帧率），顺序与规则见 `docs/agent-guides/video-editing.md`；crop/scale/gif/image 尺寸向下取偶并钳制 `[2, 8192]`；`map_gpu_preset(preset, codec=None)` 按 `_gpu_family(codec)` 分派；`use_gpu=False` + 显式硬件编码器回退软件编码；`can_copy_audio()` 按容器白名单决定 `-c:a copy`，FLAC/PCM 不写 `-b:a`，GIF 带 `-an` |
| `edit.py` | 剪辑模型 `EditModel`：入 / 出点、画面参数与高级处理字段（含 `interpolate_mode`：`minterpolate` 默认 / `libplacebo`）；`__post_init__` 做类型/数值收敛（非法值不抛异常），`validate()` 返回问题列表；`to_options()` / `to_mpv_vf()` / `has_advanced_effects()`。详见 `docs/agent-guides/video-editing.md` |
| `export_plan.py` | 高级导出命令编排 `build_export_plan()`（滤镜 / 多输入 / `-map` / 元数据 / 封面 / `-f segment` 分段）；补帧默认 `minterpolate=...:scd=fdiff`，`interpolate_mode=libplacebo` 且 FFmpeg 有该滤镜时用 `libplacebo=fps=60:frame_mixer=linear`，否则自动回退并写 notes；无音频滤镜且源音频兼容时 `-c:a copy`；`ExportPlan` 含内嵌字幕抽取与临时文件清单；滤镜值用无引号两级转义（`_escape_filter_value()`），drawtext 固定 `expansion=none`；循环视频水印加 `shortest=1`，未知时长补 `-shortest`；输出==输入返回 `None`；`cleanup_stale()` 清理 `tmp/subs` 超龄残留 |
| `analysis.py` | 分析命令构建 + FFmpeg 日志解析（blackdetect/silencedetect/scdet/volumedetect/loudnorm）+ `suggest_trim_bounds()` + 中文报告；纯函数，无子进程；`parse_loudnorm` 只取最后一个含 loudnorm 字段的完整 JSON 并限制尾部 1 MiB |
| `preview_pipeline.py` | libmpv 预览封装：**懒加载** `python-mpv`（import 期加载 DLL，缺库抛 `OSError`），`PreviewPipeline` 负责打开/播放/精确 seek/逐帧/ab-loop/应用 vf/**应用画质档位（`apply_quality`）**；缺运行库抛 `PreviewUnavailable`（中文说明）；仅从程序目录 `libmpv/` 与受控 `MEDIACONVERTER_MPV_LIB` 加载（**不搜索 CWD**），`find_library` patch 在模块锁内串行且 `finally` 还原；`PreviewPipeline` 属性调用/`close()` 用 `RLock` 串行化 |
| `preview_quality.py` | 预览画质纯逻辑：`original/standard/smooth/smart` 四档、`normalize_quality()`、`smart_needs_proxy()`（>1080p / >20Mbps）、`preview_downscale_filter()`（720p 只缩不放）、`mpv_render_options()`（scale/dscale/vd-lavc-fast/framedrop 等）；**零 Qt / 零 mpv 依赖** |
| `proxy.py` | 720p 预览代理纯逻辑：`smart_needs_proxy()` / `target_size()` / `build_proxy_command()`（H.264 CRF28、veryfast、`-threads 2`、`-g 48`、`-progress pipe:1`、无音轨 `-an`；输出显式 `-f mp4`——worker 先写 `*.part` 临时名，缺省扩展名推断会报 “Unable to choose an output format”） |
| `proxy_cache.py` | 预览代理缓存：`tmp_dir()/proxy`（与 `tmp/updates` 同根，**不用系统 %TEMP%**）、`cache_key()`（路径 + mtime + size）、`proxy_path()`、`total_bytes()`、`touch()` / `remove()` / `clear()` / `prune_lru()`（2GB 上限，只删 proxy 目录内普通文件） |
| `sprites.py` | 时间轴雪碧图：默认**关键帧快路径**（`ffprobe -skip_frame nokey` + `plan_keyframe_samples` 抽稀 + `select` / `tile` + `-fps_mode passthrough`；`SpriteIndex.times` 记录每个 tile 实际时间、`tile_for_time` 用 bisect；关键帧 < 8 / 探测失败 / 无 ffprobe 回退 `fps+scale+tile`）；`SpriteGenerator` 单条命令（可取消、产物在 `tmp/sprites/`；异常/超时/cancel 竞态统一 kill+wait+关管道；`cleanup_sprites()` 只删 tmp 内普通文件/目录、跳过符号链接；`cleanup_stale()` 清超龄目录）、纯 Python JPEG 尺寸解析 |
| `sequence.py` | 多段序列模型：`SequenceClip`（源 / 入出点 / 源信息 / `span` / `out_point` / `as_dict` / `from_dict`）、`Sequence`（`add` / `remove` / `move` / `split` / `split_at` / `total_duration` / `clip_start` / `locate`——段边界归后一段、末尾返回最后一段 / `validate`；`MIN_CLIP_SPAN=0.01`）；纯逻辑，无 UI 依赖 |
| `sequence_export.py` | 多段导出编排 `build_sequence_plan()`：多输入 `-ss`/`-t` + 逐段 `scale/pad/setsar=1/setpts=PTS-STARTPTS/fps/format=yuv420p` + 音频重采样 + `concat=n=N:v=1:a=1`；无音轨段补 `anullsrc`；目标尺寸 / 帧率取 EditModel 或第一段；**多段不应用高级处理参数、不支持流复制**（`ExportPlan.notes` 提示），支持元数据 / 分段；构建前校验每段源 `os.path.isfile`、输出==输入拒绝、段数上限 `MAX_SEQUENCE_CLIPS=64`、命令行长度上限 `MAX_COMMAND_LINE_CHARS=30000`，失败返回 `None` |
| `progress_parser.py` | `time=` 解析与 ETA（微秒字段 `rjust(6,'0')`，小时用 `divmod(x, 3600)`） |
| `queue.py` | 批量队列（ThreadPoolExecutor），结果按提交顺序返回（`True/False/None` 三态）；支持暂停 / 恢复与任务重排 |
| `history.py` | 历史记录，按「文件 + 目标格式」去重，原子写 + 文件锁；`load_history()` 按 `max_history` 截断；文件上限 4 MiB / 1000 条（`MAX_HISTORY_FILE_RECORDS`）；`set_max_records(limit)` / `trim(limit)` 供设置页调整保留上限（默认 `MAX_HISTORY_RECORDS=20`，5–200 由 UI 收敛） |
| `app_settings.py` | GUI 界面偏好 `AppSettings`（`history/settings.json`，TUI 不读）：`close_to_tray` / `motion_mode` / `preview_quality` / `proxy_cache_mode` / `default_output_dir` / `history_limit` / `hardware_acceleration` / `background_enabled` / `background_image` / `background_opacity` / `background_blur` / `background_dim` / `background_fit`；损坏或非法值回退默认 / 越界收敛，原子写 + 文件锁，`save()` / setter 锁内重读磁盘合并；`default_output_dir` 走 `validate_output_dir`（拒绝 `..`/UNC/保留设备名），`background_image` 清理与存在性校验；`set_background()` 只提交传入字段 |
| `presets.py` | 参数预设方案：保存 / 覆盖 / 按媒体类型筛选 / 导入导出（`history/presets.json`）；`options_to_dict` 统一经 `core.options.sanitize_option_value` 做字段类型收敛（畸形 JSON 的字符串 / 浮点 / 非法布尔被丢弃或转成合法值，不透传给 UI）；读-改-写走 `file_lock()`；上限 500 条 / 4 MiB（`MAX_PRESETS`），导入超限计 `skipped` |
| `options.py` | `ConvertOptions` 校验（codec/preset/码率/时间/尺寸/码率控制/lookahead）；校验在 `__setattr__` 执行，构造后赋值/`merge_options` 同样收敛（非有限/非数字数值→`None`）。`sanitize_option_value(name, value)` 是给预设 / 回放复用的逐字段类型收敛入口（`codec` 兼容旧记录里的音频编码器）。**`RATE_CONTROLS` / `MAX_LOOKAHEAD` 是 GUI 与 TUI 选项的唯一来源**，界面层不要各写一份字面量 |
| `options_builder.py` | `merge_options(baseline, override)`：把 `get_default_opts()` 的格式基线合并到界面值上（界面值等于 `ConvertOptions()` 默认值时采用基线），并重新构造 `ConvertOptions(**values)` 以重新走校验。**目标约定**是 GUI 单文件页 / 批量 / TUI 三条路径都经过它，否则同一文件转出的结果会不一致；当前只有 GUI 单文件页与剪辑页导出接入，批量（`batch_dialog`）与 TUI（`worker`）仍直接改 `get_default_opts()` 返回值，属待补齐项 |
| `target_size.py` | 智能压缩：`target_size_to_bitrate()` 按目标大小反推视频码率（纯逻辑；当前仅 GUI 入口使用，TUI 入口待补） |
| `validators.py` | extra_args 白名单、输出目录穿越校验、`parse_size` |
| `constants.py` | 扩展名集合、`APP_VERSION`（唯一版本来源）、默认编码参数、超时 |
| `ffmpeg.py` / `ffmpeg_setup.py` | FFmpeg 探测 + GPU 检测 / 安装提示；`has_filter()` 解析并缓存 `ffmpeg -filters`（libplacebo 等可选滤镜可用性），见 `docs/agent-guides/ffmpeg-and-gpu.md` |
| `updater.py` | 更新检查 / 资产选择（版本严格匹配）/ 下载（大小与整体时限上限、可取消）/ **SHA256 校验编排（下载期 + 安装期，`SHA256SUMS` 优先并与 API digest 交叉核对）** / 设置持久化；URL 仅允许 `https://` + GitHub 域名且重定向逐跳校验；**非 Windows 只提示手动下载**（`manual_checksum_hint` 展示期望 SHA256） |
| `updater_script.py` | 更新器 PowerShell 模板 + 脚本生成 / 拉起（zip-slip + 重解析点防护 + 解压条目/体积上限；绝对路径 `powershell.exe` + 系统目录 cwd；`/DIR=` 盘符根引号修正；安装版用主程序 SHA256 变化判成功；PID 身份（StartTime）等待；等待/安装超时与窗口关闭取消）；由 `updater.py` re-export |

## probe.py / 子进程补充

- `_info_cache` 键是 `(abspath, mtime_ns, size)` 且读写都在 `_cache_lock` 内：`ConversionQueue` 的线程池会共享同一个 `MediaProbe`，无锁的 `OrderedDict` 组合操作会抛 `KeyError`；文件被替换后也必须重新探测。
- `detect_crop()` / `extract_thumbnail()` 用 `Popen` 并登记到 `MediaConverter._active_processes`（`process_start/process_end` 钩子），退出 / 取消时 `cleanup()` 能终止它们，不留孤儿进程。

## converter.py 关键机制（改前必看）

- `convert()` 先校验 `ffmpeg_path` 非空，再路由 video / image / audio 组合；`build_command()` 供 UI「预览命令」使用。
- **取消是单向的**：`cleanup()`/`cancel()` 置 `_cancel_event` 并递增 `_cancel_gen`；`convert()` 入口快照 `gen` 传给 `_run_ffmpeg()`，在 `_process_lock` 内检查后才 Popen（防 TOCTOU）。`reset_cancellation()` 是"开始新任务"的授权，**只能在 UI / 调用方线程、派发 worker 之前调用**；worker 线程里调用会 clear 掉启动窗口期用户按下的取消（TUI worker 已不再调用）。
- `_run_ffmpeg()` 用**独立读取线程 + `queue.Queue` + deadline** 消费 stdout：首次 deadline 为 `_initial_timeout(duration)` = `max(600, duration*10+120)`（未知时长 3600s；短任务至少 10 分钟，慢滤镜初始化不被误杀；保持历史线性放宽约定，如 2h 视频 72120s），**每收到一条进度行就按「无进度 180s」续期**，实际运行整体受绝对上限 `_MAX_TOTAL_TIMEOUT`（12h）钳制；`error_lines` 用 `deque(maxlen=80)` 有界。
- **读完管道后必须 `_wait_returncode()` 显式 wait**：读取线程先结束，`process.returncode` 此时仍是 `None`，旧实现因此误报「转换失败，返回码: None」。`returncode is None` **一律按失败处理**（不写历史）。
- **输出先写临时名，成功后再 `os.replace`**：`_run_ffmpeg()` 在 Popen 前把输出目标（普通文件 / 分段 pattern / 图片 / 流复制 / 替换音轨 / GPU 回退）统一改写到同目录唯一临时名（`.stem.mc-tmp-<hex>.ext`；分段 `.mc-tmp-<hex>_<prefix>NNN<suffix>`），成功后替换回调用方路径；失败 / 取消 / 超时 / 替换失败只清理临时文件，**既有输出原样保留**。`split_segments()` / `extract_subtitles()` 同样走临时名。成功判定用 `_output_state()` 三态（`missing` / `empty` / `ok`）：rc==0 但未生成任何临时输出（`missing`）、stderr 含 `Output file is empty` / `nothing was encoded`（只写容器头、未编码任何帧）或分段命令 rc==0 却没有临时分段文件，都必须判失败（走 `_report_failure` / 清理临时文件 / 不写历史 / 不覆盖旧成品）；`_output_snapshot()` / `_output_produced()` 仅保留给旧调用 / 测试。取消过的进程即使产出文件也不算成功。
- 输出 == 输入直接拒绝：FFmpeg 的 `-y` 会截断源文件，属于不可恢复的数据丢失（`_same_file()` 优先 `os.path.samefile()` 识别硬链接，再 realpath + normcase；`convert()` / `build_command()` / `run_command()` 入口均校验）。
- 输出路径约束：`build_command()` / `convert()` / `run_command()` 强制输出扩展名白名单、输入 `os.path.isfile()`、`validate_output_dir()` 返回的允许根与保留设备名 / UNC 校验；并发写同一输出路径用 `_inflight_outputs` 拒绝；`-i` 与输出 token 在 Popen 前规范化为绝对路径（以 `-` 开头的输出不会被当选项）。
- `run_command(cmd, ...)` 只允许 `cmd[0]` 与已解析的 `self.ffmpeg_path` 指向同一文件，且输出必须是 cmd 最后一个参数（`export_plan` / `sequence_export` 契约）；命令尾部输出与声明 `output_file` 不一致时**拒绝执行**（`_prepare_exec_command()` 返回 `None`，防绕过输出路径约束）；回调经 `_snapshot_callbacks()` 锁内快照后逐个隔离异常调用；进度 / 日志行经 `_sanitize_log_text()` 去除控制字符并限制长度。
- 流复制（`opts.stream_copy`）只允许 `_STREAM_COPY_SAFE_EXTS` 中的容器（`.gif` 一律拒绝）；`.webm` / `.flv` 再按 `_STREAM_COPY_CONTAINER_CODECS` 与缓存源编码（`codec_name` / `audio_codec`）校验，源编码未知时放行由 FFmpeg 判定；不得一刀切拒绝 WebM/FLV（合法编码的流复制必须可用）。
- `.gif` 是视频输入（`is_image_input` 排除 `.gif`）：GIF 不能走 image2 的 `-loop 1`，否则 FFmpeg 报 `Option loop not found`。
- 替换音轨：`-ss` 同时作用于视频与新音轨两条输入，`-t` 放在输出侧；`build_command()` 里是独立分支，不要复用普通的输入前缀。

- 失败走 `_report_failure()` → `_explain_failure()`（中文原因：磁盘 / 权限 / 输入损坏 / 编码器 / 驱动 / 轨道缺失…），并把手写日志写入 `history/converter.log` 的**完整命令 + 返回码 + 输出大小 + 尾部 20 行**；UI 面板只给前 5 行。
- **GPU 失败自动 CPU 重试一次**：`_retry_with_cpu()` 关闭 `use_gpu` 并清除硬件编码器；超时、已取消、`_NO_GPU_RETRY_RE`（磁盘/权限/输入损坏）不重试；**命令是否真的用到 GPU 由 `_command_uses_gpu()` 按参数 token 判定**（不要退回 `' '.join().lower()` 子串匹配：路径里含 `nvenc` / `-hwaccel` 字样会误判并白跑一次整片重转）。
- `cleanup()`：置 `_cancel_event`、递增 `_cancel_gen`，只对活跃进程 `terminate()` / `kill()` 并清空登记，**不 `wait()`**（回收交给持有线程 `_run_ffmpeg` / `_run_capture` / `split_segments` 的 finally，避免 UI 线程与读取线程并发等同一 Popen）；`cancel_owner(owner)` / `release_owner(owner)` 提供按队列 owner 的作用域取消（`ConversionQueue.cancel()` 使用，不再全局杀其它页面的子进程）；`set_callbacks()` 受 `_callback_lock` 保护（禁止直接赋值 `_on_log` 等字段）。
- `register_process()` / `unregister_process()` 是公开登记接口：探测、裁剪、雪碧图、关键帧等子进程都登记到 `_active_processes`，窗口退出时统一终止。

## Converter 方法参考

| 方法 | 用途 |
|---|---|
| `convert(..., owner=None)` | 主入口：校验（输出路径 / 扩展名 / 输入 `isfile` / 并发输出）→ 路由 → 加 `-y` / 流复制 / `remove_audio` / `replace_audio_file`；可带 `owner` 参与队列作用域取消 |
| `run_command(cmd, ..., owner=None, segments_out=None)` | 执行高级导出计划：校验 argv / 输出路径 / 同名保护，输出临时名 + 成功后替换，复用进度 / 取消 / 失败诊断；`segments_out` 可选输出参数仅填入本次真正改名产出的分段路径（入口清空，失败为空），调用方不得用目录 glob 推断本次产物（旧分段保留不删） |
| `build_command()` | 只构建不执行（UI 预览用），校验失败返回 `None` |
| `set_callbacks()` | 设置 `on_log` / `on_progress` / `on_progress_pct` / `on_eta` |
| `get_file_summary()` | ffprobe 文件信息（codec / 分辨率 / fps / 时长 / 大小 / 码率） |
| `get_keyframes()` | ffprobe `-skip_frame nokey` 取关键帧时间戳（时间轴吸附 / 流复制校验 / 雪碧图关键帧快路径 / 关键帧列表共用；缓存 50 条） |
| `get_duration()` | 容器时长（`format.duration`，对音频同样有效） |
| `estimate_output_size()` | 按码率 / 质量估算输出体积 |
| `detect_crop()` | cropdetect 检测黑边，返回 `{'w','h','x','y'}` |
| `extract_thumbnail()` | 指定时间点抽帧为 JPG（写入 `tmp_dir()`） |
| `export_file_info()` | 导出信息为 TXT / JSON |
| `_build_stream_copy_cmd()` | 无损改封装（`-c:v copy -c:a copy` / `-an`） |
| `_build_video_opts()` / `_build_gif_opts()` / `_build_audio_opts()` / `_build_image_opts()` | 委托给 `CommandBuilder` |
| `_build_filter()` | 缩放 / 裁剪 / 旋转 / 翻转滤镜（VAAPI 追加 `format=nv12,hwupload`） |
| `_build_img_to_video_cmd()` | 图片转视频（可带 `-ss` / `-hwaccel` 前缀） |
| `_parse_ffmpeg_progress()` / `_parse_time_to_seconds()` | 进度与时间解析（委托 `ProgressParser`） |
| `_wait_returncode()` / `_output_state()` / `_output_produced()` / `_output_snapshot()` | 返回码与产物判定（`_output_state()` 三态含空输出检测；后两者仅保留兼容旧调用 / 测试；配合 `_prepare_exec_command()` / `_promote_temp_output()` / `_promote_segments()` 的临时输出保护） |
| `_explain_failure()` / `_report_failure()` | 失败归类与日志落盘 |
| `_retry_with_cpu()` / `_cpu_fallback_opts()` | GPU 失败回退 |
| `cleanup()` | 终止全部活跃 ffmpeg 子进程（只 terminate/kill，不 wait；`cancel_owner(owner)` 只处理某队列的进程） |

## 队列并发（queue.py）

- `ConversionQueue.process()` 保证 `converter.init()` 已调用；回调由调用方（`BatchWorker.run()`）设置，池内线程直接 `converter.convert(..., owner=scope)`，**不得覆盖回调**。
- `_tasks_lock` 保护 `self.tasks`；id 用单调自增（`reset()` 后不复用）；按 `(normcase(abspath(input)), normcase(abspath(output)))` 去重；运行中 `add_task()` 返回 0、重复 `process()` 返回 `[]`、`reset()` 返回 `False`；回调经 `try/except Exception` 隔离，`future.result()` 同样捕获全异常。
- **结果三态**：成功 `True` / 失败 `False` / 被取消 `None`；被跳过的任务也会回调 `on_task_done(task, None)`，`cancelled_count` 记录取消数。UI 不应把取消计成失败。
- `_do_convert` 除 `OSError/ValueError/RuntimeError/SubprocessError` 外还要捕获 `TypeError`。
- 取消用 `threading.Event`（跨线程可靠）；`cancel()` 优先走 `converter.cancel_owner(scope)`（真实 `MediaConverter` 有 `supports_scoped_cancel=True`），替身 / `FakeConverter` 没有该能力时回退 `cleanup()`；队列尚未开始执行时不触碰 converter。
- **暂停 / 恢复**：`_resume_event` 置位 = 运行；`pause()` 只阻止**未开始**任务，正在转换的任务继续完成。`cancel()` 会同时置位 `_resume_event` 唤醒等待线程，避免取消后线程卡死。
- **重排**：`move_task(task_id, offset)` / `set_order(ids)` 只调整 `self.tasks` 顺序，必须在 `process()` 提交前调用；`process()` 内部已快照任务列表。

## history / options / validators

- `HistoryManager` 按**文件 + 目标格式**去重；历史在 `history/history.json`；写入用 `core.atomic.atomic_write_text`（同目录临时文件 + fsync + `os.replace`）；读-改-写全程持 `file_lock()`（锁文件 `.history.json.lock`）；损坏 JSON / 非法 UTF-8 / 非 dict 元素回退或过滤（捕获 `OSError/ValueError/TypeError/RecursionError`），坏文件会被下一次 `add_record` 原子覆盖修复。`_run_ffmpeg()` 先置 `keep_output=True` 再写历史，写历史失败只记 warning（`_record_history()`），绝不让成功转换被吞成失败并删成品。
- 三个 JSON 存储（history / settings / presets）统一经 `atomic.read_json_limited()`：单文件上限 4 MiB、嵌套深度 32、拒绝 `NaN`/`Infinity`/溢出浮点；history 文件上限 1000 条且 `load_history()` 按 `max_history` 截断；presets 上限 500 条且导入超限计 `skipped`；写入超限时丢最旧/末尾条目，保证落盘文件仍可读。
- `fps` 是 `Optional[float]`（支持 `29.97`）；`crop_*` 默认 `None`；`__post_init__` 校验质量、fps、codec、preset、音频编码、码率与时间格式、尺寸非负。
- `rate_control` 只接受 `vbr / cbr / cq / cqp`（`auto` / 空转 `None`）；`lookahead` 为 0-250 的整数，越界自动收敛。两者由 `CommandBuilder` 按硬件家族映射，未知厂商静默忽略。
- 视频质量在 `CommandBuilder` 里统一 clamp 到 **0-51**（x264/x265/NVENC/AMF 的合法域）；图片质量 1-100 是另一套语义，只在 `build_image_opts` 里处理。
- `command_builder` 的 6 条出口（视频 / GIF / 音频 / 图片 / 流复制 / 图片转视频）都要追加 `extra_args`（白名单校验后），不要把 `extra_args` 只留在视频重编码分支。
- 滤镜顺序的权威约束见 `docs/agent-guides/video-editing.md`（crop → transpose → flip → scale → fps，且 **crop 必须排在 transpose 之前**，裁剪值来自未旋转的原始帧）。
- `presets.py` 只保存 `ConvertOptions` 已知字段（空值 / `None` 不下发）；同名 + 同媒体类型覆盖，导入按同名覆盖合并；JSON 损坏回退空列表。
- `validate_output_dir(output_dir, allowed_root=None, *, allow_unc=False)`：Windows 上把 `/` 归一成 `os.sep` 再检查 `..`（POSIX 反斜杠是合法字符，不反向归一），随后 `os.path.realpath` 展开符号链接；默认拒绝 UNC 与 Windows 保留设备名（`CON`/`NUL`/`COM1` 等），并返回规范化后的允许根（`allowed_root` 用于约束输出必须位于其内）。`validate_output_path()` 校验完整输出路径；`validate_output_filename()` 校验单个文件名。
- `validate_extra_args()` 遇到带值标志的值非法时**连标志一起丢弃**（不能留下悬空标志吃掉下一个 token）；非 `str` 元素跳过，非 list/tuple 返回空。`parse_size()` 用 `fullmatch` 且尺寸上限 `MAX_SIZE_DIMENSION = 16384`。
- `SAFE_FFMPEG_FLAGS`（带值）与 `SAFE_FFMPEG_BOOL_FLAGS`（`-an`/`-sn`/`-dn`）必须分开 —— bool 标志不能吃掉下一个参数；新增参数先加到白名单。

## paths.py：产物与回落

- **默认一切落在程序目录**（`history/`、`tmp/`）；`data_root()` 用写探针检测，程序目录不可写（Linux `/usr`、macOS `/Applications`、AppImage 只读挂载）才回落 `user_data_dir()`；再不可写才回落系统临时目录下**本进程独占的私有目录**（旧固定目录 `<temp>/MediaConverter` 仅在「非链接/联接点、属主正确、组与他人不可写」时复用，否则 `mkdtemp` 0700；不安全的既有目录只告警、不删除）。`tmp_dir()` 最后兜底是私有临时根下的 `tmp/`，绝不直接返回共享 `/tmp` 根。
- 所有临时文件（雪碧图、缩略图、字幕抽取等）必须用 `tmp_dir()`，禁止系统 `%TEMP%`。
- 启动清理：UI 启动时调用 `export_plan.cleanup_stale()`（`tmp/subs`）与 `sprites.cleanup_stale()`（`tmp/sprites`）；`paths.cleanup_stale_tmp()` 是同一白名单语义的通用辅助（可注入 `tmp_root` / `now`），不被启动路径自动调用。两者都只删 tmp 内超龄普通文件/目录、跳过符号链接/联接点。
- Windows 长路径：`core/paths.extended_path()` 仅对长度 ≥ 230 的 Windows 绝对路径加 `\\?\` / `\\?\UNC\`，且**只用于底层数据文件 I/O**（`atomic_write_text` / `read_json_limited` / `file_lock` / `mkdir`）；不要把它加进 `tmp_dir()` / `history_dir()` 返回值、FFmpeg 参数或 UI 展示。
- 主题图标缓存 / `.theme_pref` / FFmpeg SHA256 指纹也走这里，保证只读安装不崩。

## updater.py 要点

- `check_for_update()` 把网络 / API / 解析错误统一转成 `UpdateCheckResult(ok=False)`，**不向 UI 抛异常**。
- `UpdateSettings`（`history/update.json`，原子写）：`should_auto_check()` 判「平台支持 + 开关 + **6 小时节流** + 限流退避」，即**每天第一次启动检查一次**（距 `last_attempt` 满 `AUTO_CHECK_INTERVAL` 才再检查；失败也记 `last_attempt`，`last_check` 只在成功时写、仅供「关于」展示）；`auto_update_supported()` 仅 Windows 为 True。
- **GitHub 限流降级**：未登录的 `api.github.com` 每个 IP 每小时仅 60 次请求，共享网络很容易触发 403 / 429。`check_for_update()` 在这两种状态码或 api 连不上时自动改用不消耗配额的 `releases.atom`（`parse_release_feed()`，能拿到版本号 / 发布时间 / 说明 / Release 页面，**没有 assets** → Windows 端退化为「打开下载页」手动下载）；Atom 输入先拒绝 `<!DOCTYPE`/`<!ENTITY` 并按 4 MiB 限长，防止实体膨胀 DoS。两条路都失败才返回 `rate_limited=True`，GUI / TUI 据此调 `UpdateSettings.defer_auto_check()` 暂停 30 分钟自动检查（手动检查不受影响，`mark_checked()` 成功时自动解除退避）。
- **非 Windows**：`should_auto_check()` 直接 False、资产匹配返回空、`build_update_script()` / `apply_update()` 抛 `UpdateError` 且**不产生 `.ps1`、不启动 PowerShell**；UI 只保留「检查更新 / 打开 Release 页面」；`manual_checksum_hint()` 给出期望 SHA256 供手动下载核对。
- Windows 更新器脚本用 `@@TOKEN@@` 模板（`_render_script` 一次扫描替换），PowerShell 的 `{0}` / `$var` / `{}` 不需要转义；`test_portable_script` / `test_installer_script` 锁定脚本形态。
- **显式安装**：安装版脚本**不带 `/SILENT`**，等待主进程退出后可见地拉起 Inno Setup 向导（`Get-InnoDirArgument` 生成 `/DIR=` 参数：`TrimEnd('\')` + 盘符根时双写反斜杠，避免 `\"` 吃引号），装完以前后两次 `Get-FileHash` 计算主程序 SHA256、**哈希变化**才校验「确实装到了本目录」（可复现构建 / 重发旧构建不再误判）；用户取消（Inno 返回 2）或安装失败一律 `throw`，由模板 catch 重新启动原版本，不会让用户面对「程序不见了」。更新器 WinForms 窗口**不置顶**，且拉起安装向导前先 `Hide()` 自己，避免挡住 Inno Setup 界面；失败时 catch 会重新显示窗口说明原因。
- **便携版暂存 + 回滚**：脚本先用 Windows Forms 可见窗口把 zip 解压到 `<AppDir>\tmp\updater-stage`（排除 `history/` 与 `tmp/`，带 zip-slip 防护 + 重解析点（junction/symlink）检查 + 条目数 `UPDATER_MAX_ENTRIES=20000` / 解压体积 `UPDATER_MAX_EXTRACT_BYTES=2GiB` 上限），校验暂存里存在主程序后，再逐文件「备份到 `tmp\updater-backup` → 换入」；任何一步失败按备份回滚，**绝不出现「新 DLL + 旧 exe」的半更新目录**。成功后清理暂存 / 备份并启动新版。更新窗口挂 `FormClosing`：更新中关闭会被拦截并置取消标志，等待/解压/换入循环检查后中止。
- **等待超时与进程身份**：更新器等待主进程退出的上限是 `UPDATER_WAIT_TIMEOUT_SECONDS`（180s），安装向导等待上限 `UPDATER_INSTALL_TIMEOUT_SECONDS`（1800s）；等待时记录主进程 `StartTime` 防 PID 复用，同名进程判断改用可执行文件完整路径（不再 `Get-Process -Name`）；`wait_pid` 必须为正整数（否则 `ValueError`/`UpdateError`）。超时/取消时只停止等待并报错，**不 kill 进程**。
- `apply_update()` 用 `platform_compat.updater_launch_kwargs()`（`CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`）拉起更新器，写脚本 + 启动成功后调用方才退出程序。**绝对路径启动 `powershell.exe`**（`%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe` 优先，其次 `Sysnative`；PATH 回退仅接受绝对路径，否则 fail-closed），`cwd` 为 PowerShell 系统目录（不再用可被低权限写入的 `tmp/updates`）。**禁用 `DETACHED_PROCESS`**：实测（PowerShell 5.1 / 7）带它的 `powershell.exe` 会在启动阶段以退出码 0 静默退出，脚本一行都不执行、不写日志也不弹窗，表现为「主程序关了却没更新」。`CREATE_NO_WINDOW` 只隐藏控制台，不影响脚本里的 WinForms 窗口。启动后有 0.8s 存活探测（`_updater_survived_startup`），起不来抛 `UpdateError`，UI 此时**不得**退出程序。
- **TUI 忙碌闸门**：转换 / 安装 FFmpeg 期间「立即更新」被 `UpdateModal._task_in_progress()` 拦截并提示，避免主进程被非 daemon 线程拖住、更新器空等。

## 验证与安全（更新包）

- **校验值来源**：**优先** Release 里的 `SHA256SUMS.txt` 资产（由 `release.yml` 生成，按文件名查表），并与 GitHub API 资产 `digest` 字段**交叉核对**（不一致直接 `UpdateError`）；仅当 `SHA256SUMS*` 不可读时才回退 `digest`；多份 `SHA256SUMS*` 时逐个尝试。残余风险：二者仍同属一个 Release，无代码签名/证书固定时防不住发布者账号或仓库被攻破（需外部签名基础设施才能根除）。
- **fail-closed**：下载后与安装前各校验一次 SHA256；下载写 `tempfile.mkstemp` 生成随机 `.part`（`O_EXCL`、0600）并边写边算哈希，目标/临时路径为符号链接直接拒绝，校验通过后 `os.replace`；**更新器脚本在解压/启动安装包前再用 `Get-FileHash` 复核一次**（`$ExpectedSha`，为空直接失败）；校验不通过或拿不到期望值时**拒绝安装**。GUI / TUI 在 UI 线程调用 `apply_update(..., verify_hash=False)` 跳过 Python 侧重复整包哈希（由更新器脚本在独立进程复核），但 `expected_sha256` 仍强制非空且格式合法；下载线程在后台算好 SHA256 随 `downloaded` 信号回传，`remember_download` 直接使用。
- **下载上限与时限**：`MAX_UPDATE_BYTES = 1 GiB`、`MAX_DOWNLOAD_SECONDS = 1800`；开流前检查 `asset.size`、读到 `Content-Length` 立即检查、流式累计超限/超时立即中止并清理 `.part`；`download_update(..., cancel=...)` 支持取消。元数据读取（JSON / SHA256SUMS / Atom）按 `MAX_META_BYTES`（2 MiB）/ `MAX_FEED_BYTES`（4 MiB）限长，畸形 `Content-Length` 不再抛 `ValueError` 出核心 API。
- **URL 白名单**：`is_trusted_update_url()` 只允许 `https://` + GitHub 域名（`github.com` / `api.github.com` / `*.githubusercontent.com` / `codeload.github.com`），拒绝 `http:`、`file:`、用户信息与第三方主机；`_TrustedRedirectHandler` 对**每一跳**重定向重新校验（禁止 https→http 降级）；`parse_release` 丢弃不受信任的附件 URL，页面 URL 不安全时回退 `APP_RELEASES_URL`；`open_url()` 同样走白名单。
- **缓存复用也要校验**：`UpdateSettings.existing_download()` 命中缓存后必须重算哈希，防止 `tmp/updates/` 被本地替换；哈希不符时只删除位于 `updates_dir()` 之内的文件（配置被篡改时不误删任意路径）。
- **版本容错必须严格**：`find_update_asset()` 的容错分支也要解析资产名并 `compare_versions(...) == 0`，不能把同 Release 里的旧版本资产当成更新包。
- **zip-slip / 重解析点防护**：便携版解压前逐条校验 entry 规范化后仍位于程序目录内，拒绝 `..` / 绝对路径 / 盘符 entry；清理/创建暂存/备份目录前检查 junction/symlink，解压条目数与体积超限即中止。
- **winget / 7z**：`install_ffmpeg_via_winget(..., cancel=None)` 用读线程 + `queue.get(timeout=)` 让超时真正生效，进程组/树统一收尸（`taskkill /T /F`），超时/取消/失败后 `finally` kill+wait；命令加 `--source winget` 并优先绝对路径 `winget.exe`；成功前 `detect_ffmpeg()` 复核。`scripts/fetch_libmpv.py` 优先 `ProgramFiles` 绝对路径 7z，解压前列条目校验（拒绝越界/符号链接），`--dest` 必须位于项目内，许可证先下到 0700 临时目录、重读校验后再 `os.replace`。
- 相关代码：脚本模板与执行在 `core/updater_script.py`，网络与校验编排在 `core/updater.py`。
