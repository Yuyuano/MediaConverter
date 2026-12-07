# core 层（纯逻辑，零 Qt / Textual 依赖）

`core/` 是 GUI 与 TUI 共享的唯一业务层。**不允许** import PyQt6 / textual；**不允许** print()——日志走 `logging.getLogger('MediaConverter')`，UI 通过 `set_callbacks()` 接收进度与日志。

## 模块地图

| 文件 | 职责 |
|---|---|
| `platform_compat.py` | 跨平台兼容层（子进程标志 / 文件管理器 / 包管理器 / 语言 / 字体 / 路径分隔符）。**所有平台判断只允许出现在这里**，详见 `docs/agent-guides/platform.md` |
| `paths.py` | `program_dir()` / `data_root()` / `history_dir()` / `tmp_dir()` / `user_data_dir()` / `reset_cache()`；程序目录不可写时回落用户数据目录 |
| `converter.py` | 转换引擎：组合 `MediaProbe` + `CommandBuilder` + `ProgressParser`，负责执行、进度、取消、失败诊断、CPU 回退 |
| `probe.py` | ffprobe 探测（`-of json`），`_info_cache` 去重 |
| `command_builder.py` | FFmpeg 参数构建（视频/音频/图片/GIF/流复制/GPU），无状态 |
| `progress_parser.py` | `time=` 解析与 ETA（微秒字段 `rjust(6,'0')`，小时用 `divmod(x, 3600)`） |
| `queue.py` | 批量队列（ThreadPoolExecutor），结果按提交顺序返回 |
| `history.py` | 历史记录，按「文件 + 目标格式」去重，原子写 |
| `options.py` | `ConvertOptions` 校验（codec/preset/码率/时间/尺寸） |
| `validators.py` | extra_args 白名单、输出目录穿越校验、`parse_size` |
| `constants.py` | 扩展名集合、`APP_VERSION`（唯一版本来源）、默认编码参数、超时 |
| `ffmpeg.py` / `ffmpeg_setup.py` | FFmpeg 探测 + GPU 检测 / 安装提示，见 `docs/agent-guides/ffmpeg-and-gpu.md` |
| `updater.py` | 更新检查 / 下载 / 更新器脚本；**非 Windows 只提示手动下载** |

## converter.py 关键机制（改前必看）

- `convert()` 先校验 `ffmpeg_path` 非空，再路由 video / image / audio 组合；`build_command()` 供 UI「预览命令」使用。
- **取消是单向的**：`cleanup()`/`cancel()` 置 `_cancel_event` 并递增 `_cancel_gen`；`convert()` 入口快照 `gen` 传给 `_run_ffmpeg()`，在 `_process_lock` 内检查后才 Popen（防 TOCTOU）。`reset_cancellation()` 供 worker 在 `run()` 开始时重新授权。
- `_run_ffmpeg()` 用**独立读取线程 + `queue.Queue` + deadline** 消费 stdout：ffmpeg 挂起且管道不关时，`get(timeout=0.1)` 超时后按 `now + duration*10 + 120` 秒终止（不要加 300s 硬上限）。
- **读完管道后必须 `_wait_returncode()` 显式 wait**：读取线程先结束，`process.returncode` 此时仍是 `None`，旧实现因此误报「转换失败，返回码: None」。
- 成功判定用 `_output_snapshot()` / `_output_produced()`（运行前后 size + mtime_ns 比对，防旧文件残留）；取消过的进程即使产出文件也不算成功。
- 失败走 `_report_failure()` → `_explain_failure()`（中文原因：磁盘 / 权限 / 输入损坏 / 编码器 / 驱动 / 轨道缺失…），并把手写日志写入 `history/converter.log` 的**完整命令 + 返回码 + 输出大小 + 尾部 20 行**；UI 面板只给前 5 行。
- **GPU 失败自动 CPU 重试一次**：`_retry_with_cpu()` 关闭 `use_gpu` 并清除硬件编码器；超时、已取消、`_NO_GPU_RETRY_RE`（磁盘/权限/输入损坏）不重试。
- `cleanup()`：置 `_cancel_event` → `kill()` → `wait(timeout=2)` 收尸；`set_callbacks()` 受 `_callback_lock` 保护（禁止直接赋值 `_on_log` 等字段）。

## Converter 方法参考

| 方法 | 用途 |
|---|---|
| `convert()` | 主入口：校验 → 路由 → 加 `-y` / 流复制 / `remove_audio` / `replace_audio_file` |
| `build_command()` | 只构建不执行（UI 预览用），校验失败返回 `None` |
| `set_callbacks()` | 设置 `on_log` / `on_progress` / `on_progress_pct` / `on_eta` |
| `get_file_summary()` | ffprobe 文件信息（codec / 分辨率 / fps / 时长 / 大小 / 码率） |
| `get_duration()` | 容器时长（`format.duration`，对音频同样有效） |
| `estimate_output_size()` | 按码率 / 质量估算输出体积 |
| `detect_crop()` | cropdetect 检测黑边，返回 `{'w','h','x','y'}` |
| `extract_thumbnail()` | 指定时间点抽帧为 JPG（写入 `tmp_dir()`） |
| `export_file_info()` | 导出信息为 TXT / JSON |
| `concat_videos()` | `-f concat` 拼接，支持 `-c copy`；清单写 `tmp_dir()`，路径转义走 `pc.escape_concat_path()` |
| `_build_stream_copy_cmd()` | 无损改封装（`-c:v copy -c:a copy` / `-an`） |
| `_build_video_opts()` / `_build_gif_opts()` / `_build_audio_opts()` / `_build_image_opts()` | 委托给 `CommandBuilder` |
| `_build_filter()` | 缩放 / 裁剪 / 旋转 / 翻转滤镜（VAAPI 追加 `format=nv12,hwupload`） |
| `_build_img_to_video_cmd()` | 图片转视频（可带 `-ss` / `-hwaccel` 前缀） |
| `_parse_ffmpeg_progress()` / `_parse_time_to_seconds()` | 进度与时间解析（委托 `ProgressParser`） |
| `_wait_returncode()` / `_output_produced()` / `_output_snapshot()` | 返回码与产物判定 |
| `_explain_failure()` / `_report_failure()` | 失败归类与日志落盘 |
| `_retry_with_cpu()` / `_cpu_fallback_opts()` | GPU 失败回退 |
| `cleanup()` | 终止全部活跃 ffmpeg 子进程 |

## 队列并发（queue.py）

- `ConversionQueue.process()` 保证 `converter.init()` 已调用；回调由调用方（`BatchWorker.run()`）设置，池内线程直接 `converter.convert()`，**不得覆盖回调**。
- `_tasks_lock` 保护 `self.tasks` 增删；结果经 `results_map[task.id]` 按提交顺序返回。
- `_do_convert` 除 `OSError/ValueError/RuntimeError/SubprocessError` 外还要捕获 `TypeError`。
- 取消用 `threading.Event`（跨线程可靠），`cancel()` 会调用 `converter.cleanup()`。

## history / options / validators

- `HistoryManager` 按**文件 + 目标格式**去重；历史在 `history/history.json`；写入用 `tempfile.mkstemp` + `os.replace` 原子替换；损坏 JSON 回退空列表（捕获 `JSONDecodeError/OSError/KeyError/AttributeError`）。
- `fps` 是 `Optional[float]`（支持 `29.97`）；`crop_*` 默认 `None`；`__post_init__` 校验质量、fps、codec、preset、音频编码、码率与时间格式、尺寸非负。
- `validate_output_dir()`：Windows 上把 `/` 归一成 `os.sep` 再检查 `..`（POSIX 反斜杠是合法字符，不反向归一），随后 `os.path.realpath` 展开符号链接。
- `SAFE_FFMPEG_FLAGS`（带值）与 `SAFE_FFMPEG_BOOL_FLAGS`（`-an`/`-sn`/`-dn`）必须分开 —— bool 标志不能吃掉下一个参数；新增参数先加到白名单。

## paths.py：产物与回落

- **默认一切落在程序目录**（`history/`、`tmp/`）；`data_root()` 用写探针检测，程序目录不可写（Linux `/usr`、macOS `/Applications`、AppImage 只读挂载）才回落 `user_data_dir()`，最后退系统临时目录。
- 所有临时文件（concat 清单、缩略图）必须用 `tmp_dir()`，禁止系统 `%TEMP%`。
- 主题图标缓存 / `.theme_pref` / FFmpeg SHA256 指纹也走这里，保证只读安装不崩。

## updater.py 要点

- `check_for_update()` 把网络 / API / 解析错误统一转成 `UpdateCheckResult(ok=False)`，**不向 UI 抛异常**。
- `UpdateSettings`（`history/update.json`，原子写）：`should_auto_check()` 做 24h 节流；`auto_update_supported()` 仅 Windows 为 True。
- **非 Windows**：`should_auto_check()` 直接 False、资产匹配返回空、`build_update_script()` / `apply_update()` 抛 `UpdateError` 且**不产生 `.ps1`、不启动 PowerShell**；UI 只保留「检查更新 / 打开 Release 页面」。
- Windows 更新器脚本由 f-string 生成：PowerShell 的 `{0}` / `{1}` 必须写成 `{{0}}` / `{{1}}`（回归测试 `test_portable_script`）；便携版覆盖时**必须排除 `history/` 与 `tmp/`**；`apply_update()` 启动分离进程后调用方要退出程序。

## backup/（legacy，冻结勿扩展）

`backup/converter.py` 是旧 CLI（含 19 个测试）。只做兼容性修补：日志目录在非 Windows 落项目内 `history/FFmpegConverter`，`CREATE_NO_WINDOW` 用 `getattr(..., 0)` 兜底。**不要在此新增功能**。
