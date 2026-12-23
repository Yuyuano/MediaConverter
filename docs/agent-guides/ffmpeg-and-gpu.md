# FFmpeg 探测与 GPU 硬件编码

## 获取顺序（GUI / TUI 共用 core/ffmpeg_setup.py）

1. 环境变量 `FFMPEG_PATH`（目录或可执行文件均可）；
2. 本机安装：`shutil.which('ffmpeg')` + 各平台常见目录（`pc.system_ffmpeg_dirs()`）：
   - Windows：WinGet Links / WinGet Packages、Scoop shims、Chocolatey bin、`C:\ffmpeg\bin`、`C:\Program Files\ffmpeg\bin`
   - macOS：`/opt/homebrew/bin`、`/usr/local/bin`、`/opt/local/bin`（MacPorts）、`~/.local/bin`
   - Linux：`/usr/bin`、`/usr/local/bin`、`/bin`、`/snap/bin`、`~/.local/bin`
3. 打包内置：程序目录、`ffmpeg/` 子目录、PyInstaller `_MEIPASS`（PyInstaller 6 onedir 实际在 `<app>/_internal/`，`base_dir` 已指向它，不要按「exe 同目录」改探测）。
4. 都没有 → **只提示一次**：Windows 询问 winget 自动安装（`Gyan.FFmpeg`）；Linux/macOS 只给命令。

- 询问状态存 `history/ffmpeg_setup.json`，`mark_prompted()` 在弹窗**显示前**写入（关窗也不重复打扰），`reset_prompt_state()` 供测试/重新询问。
- `detect_ffmpeg()` 返回 `path / source(env|system|bundled|None) / ffprobe / winget / install_hint`。
- `find_ffmpeg()` 兜底用 `shutil.which`，**不要用 `where`**；`_find_ffprobe()` 先找同目录 `FFPROBE_EXE`，再 PATH。
- SHA256 指纹写 `history_dir()/ffmpeg.sha256`（不写程序目录，只读安装会失败）。
- 指纹变化时 `_verify_ffmpeg_hash()` 写入 `FFmpegManager.ffmpeg_hash_warning`（完整中文告警：文件 / 历史 / 当前 SHA256 / 来源提示）并 `logger.warning`；`MediaConverter.init()` 把它转发成 UI 可读的 warning 日志（**非阻断**，不拒绝运行）。
- 所有探测 / GPU 实测 / 硬件信息子进程统一 `stdin=subprocess.DEVNULL`；`ffprobe` 探测经 `MediaProbe._run_capture()` 登记到 `MediaConverter`，`cancel_active()` 会 `kill()` 后 `wait(timeout=1)` 收尸。

## GPU 检测流程（core/ffmpeg.py）

1. 候选表按平台（`_gpu_candidates()`）：

| 平台 | 编码器候选 | hwaccel | hardware_type |
|---|---|---|---|
| Windows | `h264/hevc/av1_nvenc`、`*_amf`、`*_qsv` | `cuda` / `d3d11va` / `qsv` | `nvidia` / `amd` / `intel` |
| macOS | `h264_videotoolbox`、`hevc_videotoolbox` | `videotoolbox` | 恒为 `apple` |
| Linux | `*_nvenc`、`h264/hevc/av1_vaapi`、`*_qsv` | `cuda` / `vaapi` / `qsv` | `nvidia` / `vaapi` / `intel` |

2. `ffmpeg -encoders` 只用于筛选候选；**每个候选都跑 1 帧 lavfi 实测**（`_verify_gpu_encoder_detail`）才可能 `usable=True`。
3. VAAPI 额外要求真实渲染节点（`vaapi_devices()` 扫 `/dev/dri/renderD*`）并用 `-vaapi_device <dev> -vf format=nv12,hwupload` 实测；没有节点直接判不可用。
4. 失败时探测真实硬件（驱动过旧也能报型号）：Windows `Get-CimInstance Win32_VideoController` + `wmic` 兜底（非 JSON 输出用 `csv.reader` 按表头解析 `_parse_wmic_csv()`，不要按逗号 split）；Linux `nvidia-smi`（兜底 `/usr/bin/nvidia-smi`）+ `lspci -nn`；macOS `system_profiler SPDisplaysDataType -json`。所有探测 timeout ≤ 15s、异常吞掉返回空结构。
5. `_classify_gpu_failure()` 按 FFmpeg 原文归类（NVIDIA 驱动过旧 / nvcuda / amfrt64 / mfx / libva / cannot load libva / VideoToolbox / VTCompressionSession）。

## GPUStatus 契约

`frozen dataclass`，`as_dict()` 供 TUI：

```
hardware_type / hardware_name / driver_version / required_version / encoder / hwaccel
usable / reason / message / advice / detail
reason ∈ ok | no_hardware | encoder_missing | driver_too_old | driver_missing | runtime_missing | verify_failed
```

- `GPU_REASON_LABELS` 是中文短标签；`gpu_type` / `hwaccel` **仅在 `usable=True` 时非空**。
- 「本机有卡但不可用」必须 WARNING 级别记录并给出建议，不能静默回退 CPU。
- 检测结果缓存 `_GPU_DETECT_CACHE`（键 = ffmpeg path + mtime_ns + size），读写 / 回填在 `_GPU_CACHE_LOCK` 内；`clear_gpu_cache()` 同样加锁，供测试与重复 `init()` 使用。`converter._gpu_warned` 也加锁，避免并发 `init()` 重复告警。

## 命令构建（core/command_builder.py）

- `get_gpu_encoder()` 优先返回 `gpu_status.encoder`（真实检测到的编码器），检测结论不可用时才回退厂商映射。
- `map_gpu_preset()` 返回 `Optional[str]`：`apple` / `vaapi` 没有 x264 preset 语义 → 返回 `None`，调用方**不要**追加 `-preset`。
- 质量：NVIDIA `-cq`（`rate_control=cqp` 时改用 `-qp`）、AMD `-qp_i/-qp_p`（`cq` 时用 `-qvbr_quality_level`）、Intel `-global_quality`、VideoToolbox `-q:v`（1-100）、VAAPI `-qp`（`cq/vbr/cbr` 时用 `-global_quality`）。
- 码率控制（`ConvertOptions.rate_control`）：厂商无关值 `vbr/cbr/cq/cqp`，映射为 NVIDIA/AMD `-rc`、VAAPI `-rc_mode`；`cbr/vbr` 且设置 `bitrate` 时优先 `-b:v`，不再追加质量参数；Intel 保持 `-global_quality`（无独立 `-rc` 映射）。
- lookahead（`ConvertOptions.lookahead`，0-250）：NVIDIA `-rc-lookahead`、Intel `-look_ahead 1 -look_ahead_depth N`、AMD `-preanalysis true -preanalysis_depth N`；VideoToolbox / VAAPI 忽略；软件 `libx264/libx265` 使用 `-rc-lookahead`。
- 硬件家族判定：优先按编码器后缀（`_nvenc/_amf/_qsv/_videotoolbox/_vaapi`），显式选择硬件编码器时不会误当成软件 x264。
- **VAAPI**：`build_video_opts` / `build_img_to_video_cmd` 在滤镜链末尾追加 `format=nv12,hwupload`，图片转视频时不写死 `-pix_fmt yuv420p`；`core/converter.py` 在 `-i` 之前注入 `-vaapi_device`。`export_plan` / `sequence_export` 的 `hwupload` 必须放在**所有 CPU 滤镜 / overlay / concat 之后**（先上传会让后续 CPU 滤镜拿到显存帧失败）。
- **Intel QSV 解码**：FFmpeg 9+ 的 `-hwaccel qsv` 默认输出 qsv 显存帧，出现任何 CPU 滤镜（crop / scale / fps / 降噪 / 补帧…）或输出不是 `*_qsv` 编码器时会报 `Impossible to convert between the formats`；`MediaConverter._qsv_output_format()` 因此显式追加 `-hwaccel_output_format nv12`（需要下载到系统内存）或 `qsv`（无滤镜且 QSV 编码的零拷贝）。其它硬件家族默认输出软件帧，不追加该参数。
- **音频流复制**：`can_copy_audio(source_codec, output_ext)` 按目标容器白名单判断能否 `-c:a copy`；`build_video_opts(..., source_audio_codec=...)` 在未显式指定音频编码/码率且源音频兼容时直接复制（如 MP4 + AAC），FLAC/PCM 不追加无意义的 `-b:a`。
- **补帧后端**：`EditModel.interpolate_mode` 默认 `minterpolate`（CPU 运动补偿）；`libplacebo` 是 GPU 时间帧混合（`frame_mixer=linear`，非运动补偿、可能有重影），需要 FFmpeg 含 `libplacebo` 滤镜与可用 Vulkan。`FFmpegManager.has_filter()` 解析并缓存 `ffmpeg -filters`；`build_export_plan()` 在滤镜缺失时回退 `minterpolate` 并在 notes 说明。

## 失败回退

- GPU 路径失败 → `_retry_with_cpu()` 用 CPU 重试一次（清 `use_gpu` 与硬件编码器）；`use_gpu=False` 但显式指定硬件编码器时按 CPU 回退处理（忽略硬件编码器、走容器软件默认编码器并告警，避免 VAAPI 缺 `-vaapi_device`/`hwupload` 必然失败）。
- 超时、已取消、磁盘/权限/输入损坏类失败**不重试**（`_NO_GPU_RETRY_RE`）。
- 失败日志必须包含完整命令、返回码、输出文件大小、FFmpeg 输出尾部 20 行。

## 相关测试

```bash
.venv\Scripts\python -m unittest tests.test_ffmpeg tests.test_ffmpeg_setup tests.test_command_builder tests.test_options -v
```

GPU 用例断言的是 NVENC/AMF/QSV 语义，跨平台跑时用 `windows_platform()`/`posix_platform()` 夹具钉住平台；`test_ffmpeg.py` 的 `setUp` 会 `clear_gpu_cache()`（模块级缓存会跨用例泄漏）。

`TestGpuRateControlAndLookahead` 覆盖 NVENC / AMF / VAAPI / 软件 x265 的码率控制与 lookahead 参数；`test_options` 覆盖取值校验与 0-250 收敛。
