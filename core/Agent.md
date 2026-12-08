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
| `queue.py` | 批量队列（ThreadPoolExecutor），结果按提交顺序返回；支持暂停 / 恢复与任务重排 |
| `history.py` | 历史记录，按「文件 + 目标格式」去重，原子写 |
| `presets.py` | 参数预设方案：保存 / 覆盖 / 按媒体类型筛选 / 导入导出（`history/presets.json`） |
| `options.py` | `ConvertOptions` 校验（codec/preset/码率/时间/尺寸/码率控制/lookahead）。**`RATE_CONTROLS` / `MAX_LOOKAHEAD` 是 GUI 与 TUI 选项的唯一来源**，界面层不要各写一份字面量 |
| `options_builder.py` | `merge_options(baseline, override)`：把 `get_default_opts()` 的格式基线合并到界面值上（界面值等于 `ConvertOptions()` 默认值时采用基线）。GUI 单文件页 / 批量 / TUI 三条路径**必须**都经过它，否则同一文件转出的结果会不一致 |
| `target_size.py` | 智能压缩：`target_size_to_bitrate()` 按目标大小反推视频码率（纯逻辑，GUI / TUI 共用） |
| `validators.py` | extra_args 白名单、输出目录穿越校验、`parse_size` |
| `constants.py` | 扩展名集合、`APP_VERSION`（唯一版本来源）、默认编码参数、超时 |
| `ffmpeg.py` / `ffmpeg_setup.py` | FFmpeg 探测 + GPU 检测 / 安装提示，见 `docs/agent-guides/ffmpeg-and-gpu.md` |
| `updater.py` | 更新检查 / 资产选择 / 下载 / **SHA256 校验编排** / 设置持久化；**非 Windows 只提示手动下载** |
| `app_settings.py` | 界面偏好（`history/settings.json`）：目前只有「最小化到托盘」，**默认开启**，`AppSettings.load()/save()` 原子写；GUI 专用，TUI 不读 |
| `updater_script.py` | 更新器 PowerShell 模板 + 脚本生成 / 拉起（含 zip-slip 防护）；由 `updater.py` re-export |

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
- **暂停 / 恢复**：`_resume_event` 置位 = 运行；`pause()` 只阻止**未开始**任务，正在转换的任务继续完成。`cancel()` 会同时置位 `_resume_event` 唤醒等待线程，避免取消后线程卡死。
- **重排**：`move_task(task_id, offset)` / `set_order(ids)` 只调整 `self.tasks` 顺序，必须在 `process()` 提交前调用；`process()` 内部已快照任务列表。

## history / options / validators

- `HistoryManager` 按**文件 + 目标格式**去重；历史在 `history/history.json`；写入用 `tempfile.mkstemp` + `os.replace` 原子替换；损坏 JSON 回退空列表（捕获 `JSONDecodeError/OSError/KeyError/AttributeError`）。
- `fps` 是 `Optional[float]`（支持 `29.97`）；`crop_*` 默认 `None`；`__post_init__` 校验质量、fps、codec、preset、音频编码、码率与时间格式、尺寸非负。
- `rate_control` 只接受 `vbr / cbr / cq / cqp`（`auto` / 空转 `None`）；`lookahead` 为 0-250 的整数，越界自动收敛。两者由 `CommandBuilder` 按硬件家族映射，未知厂商静默忽略。
- `presets.py` 只保存 `ConvertOptions` 已知字段（空值 / `None` 不下发）；同名 + 同媒体类型覆盖，导入按同名覆盖合并；JSON 损坏回退空列表。
- `validate_output_dir()`：Windows 上把 `/` 归一成 `os.sep` 再检查 `..`（POSIX 反斜杠是合法字符，不反向归一），随后 `os.path.realpath` 展开符号链接。
- `SAFE_FFMPEG_FLAGS`（带值）与 `SAFE_FFMPEG_BOOL_FLAGS`（`-an`/`-sn`/`-dn`）必须分开 —— bool 标志不能吃掉下一个参数；新增参数先加到白名单。

## paths.py：产物与回落

- **默认一切落在程序目录**（`history/`、`tmp/`）；`data_root()` 用写探针检测，程序目录不可写（Linux `/usr`、macOS `/Applications`、AppImage 只读挂载）才回落 `user_data_dir()`，最后退系统临时目录。
- 所有临时文件（concat 清单、缩略图）必须用 `tmp_dir()`，禁止系统 `%TEMP%`。
- 主题图标缓存 / `.theme_pref` / FFmpeg SHA256 指纹也走这里，保证只读安装不崩。

## updater.py 要点

- `check_for_update()` 把网络 / API / 解析错误统一转成 `UpdateCheckResult(ok=False)`，**不向 UI 抛异常**。
- `UpdateSettings`（`history/update.json`，原子写）：`should_auto_check()` 判「平台支持 + 开关 + **6 小时节流** + 限流退避」，即**每天第一次启动检查一次**（距 `last_attempt` 满 `AUTO_CHECK_INTERVAL` 才再检查；失败也记 `last_attempt`，`last_check` 只在成功时写、仅供「关于」展示）；`auto_update_supported()` 仅 Windows 为 True。
- **GitHub 限流降级**：未登录的 `api.github.com` 每个 IP 每小时仅 60 次请求，共享网络很容易触发 403 / 429。`check_for_update()` 在这两种状态码或 api 连不上时自动改用不消耗配额的 `releases.atom`（`parse_release_feed()`，能拿到版本号 / 发布时间 / 说明 / Release 页面，**没有 assets** → Windows 端退化为「打开下载页」手动下载）；两条路都失败才返回 `rate_limited=True`，GUI / TUI 据此调 `UpdateSettings.defer_auto_check()` 暂停 30 分钟自动检查（手动检查不受影响，`mark_checked()` 成功时自动解除退避）。
- **非 Windows**：`should_auto_check()` 直接 False、资产匹配返回空、`build_update_script()` / `apply_update()` 抛 `UpdateError` 且**不产生 `.ps1`、不启动 PowerShell**；UI 只保留「检查更新 / 打开 Release 页面」。
- Windows 更新器脚本用 `@@TOKEN@@` 模板（`_render_script` 一次扫描替换），PowerShell 的 `{0}` / `$var` / `{}` 不需要转义；`test_portable_script` / `test_installer_script` 锁定脚本形态。
- **显式安装**：安装版脚本**不带 `/SILENT`**，等待主进程退出后可见地拉起 Inno Setup 向导（带 `/DIR="<AppDir>"` 钉住当前目录），装完以主程序 `LastWriteTimeUtc` 是否前进校验「确实装到了本目录」；用户取消（Inno 返回 2）或安装失败一律 `throw`，由模板 catch 重新启动原版本，不会让用户面对「程序不见了」。
- **便携版暂存 + 回滚**：脚本先用 Windows Forms 可见窗口把 zip 解压到 `<AppDir>\tmp\updater-stage`（排除 `history/` 与 `tmp/`，带 zip-slip 防护），校验暂存里存在主程序后，再逐文件「备份到 `tmp\updater-backup` → 换入」；任何一步失败按备份回滚，**绝不出现「新 DLL + 旧 exe」的半更新目录**。成功后清理暂存 / 备份并启动新版。
- **等待超时**：更新器等待主程序退出的上限是 `UPDATER_WAIT_TIMEOUT_SECONDS`（180s），超时就取消更新并关窗，不会永久停在「等待主程序退出…」。
- `apply_update()` 用 `platform_compat.updater_launch_kwargs()`（`CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`）拉起更新器，写脚本 + 启动成功后调用方才退出程序。**禁用 `DETACHED_PROCESS`**：实测（PowerShell 5.1 / 7）带它的 `powershell.exe` 会在启动阶段以退出码 0 静默退出，脚本一行都不执行、不写日志也不弹窗，表现为「主程序关了却没更新」。`CREATE_NO_WINDOW` 只隐藏控制台，不影响脚本里的 WinForms 窗口。启动后有 0.8s 存活探测（`_updater_survived_startup`），起不来抛 `UpdateError`，UI 此时**不得**退出程序。
- **TUI 忙碌闸门**：转换 / 拼接 / 安装 FFmpeg 期间「立即更新」被 `UpdateModal._task_in_progress()` 拦截并提示，避免主进程被非 daemon 线程拖住、更新器空等。

## 验证与安全（更新包）

- **校验值来源**：Release 里的 `SHA256SUMS.txt` 资产（由 `release.yml` 生成，按文件名查表）+ GitHub API 资产 `digest` 字段，二者取其一。
- **fail-closed**：下载后与安装前各校验一次 SHA256；校验不通过或拿不到期望值时**拒绝安装**，不做"没有哈希就放行"。
- **缓存复用也要校验**：`UpdateSettings.existing_download()` 命中缓存后必须重算哈希，防止 `tmp/updates/` 被本地替换。
- **zip-slip 防护**：便携版解压前逐条校验 entry 规范化后仍位于程序目录内，拒绝 `..` / 绝对路径 / 盘符 entry。
- 相关代码：脚本模板与执行在 `core/updater_script.py`，网络与校验编排在 `core/updater.py`。
