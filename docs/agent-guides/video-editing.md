# 视频预览、视频池与多段剪辑（libmpv 嵌入）

![视频剪辑页](../screenshots/gui-edit.png)

「视频剪辑」页 = 左侧**视频池**（`MediaPool`）+ 下半区**多段时间轴**（每段胶片条 / 游标 / 入出点）
+ libmpv 预览 + 参数实时预览 + 帧精确导出。设计目标是**单一事实来源**：
`core/edit.EditModel` 是画面参数状态、`core/sequence.Sequence` 是序列状态，预览与导出都从它们生成。

## 模块地图

| 模块 | 职责 |
|---|---|
| `core/edit.py` | `EditModel`：入/出点、裁剪、旋转、翻转、缩放、帧率 + 高级处理字段（变速 / 降噪 / 补帧 / 响度 / 静音切除 / 字幕 / 水印 / 音轨 / 元数据 / 封面 / 分段）；`to_options()` → `ConvertOptions`（普通导出）、`to_mpv_vf()` → mpv 滤镜串（预览）、`has_advanced_effects()` |
| `core/export_plan.py` | 高级导出命令编排：`build_export_plan()` 把 EditModel 编成完整 FFmpeg 命令（滤镜 / 多输入 / map / 元数据 / `-f segment`），`ExportPlan` 含分段模式、内嵌字幕抽取与临时文件清单；`atempo_chain()` 处理 0.5–2.0 之外的变速；滤镜文件/文本用无引号两级转义（`_escape_filter_value()`），drawtext 固定 `expansion=none`；循环视频水印加 `shortest=1` + 输出侧 `-t`（未知时长补 `-shortest`）；输出==输入返回 `None`；`cleanup_stale()` 清 `tmp/subs` 超龄残留 |
| `core/sequence.py` | 多段序列模型：`SequenceClip`（`source` / `start` / `end` / 源 `width` / `height` / `fps` / `has_audio` / `audio_codec`，属性 `out_point` / `span` / `trimmed`，`as_dict()` / `from_dict()`）、`Sequence`（`total_duration` / `clip_start` / `locate`（段边界归后一段、末尾返回最后一段）/ `add` / `remove` / `move` / `split` / `split_at` / `validate`；`MIN_CLIP_SPAN = 0.01` 为裁断后每段最短时长） |
| `core/sequence_export.py` | 多段导出编排 `build_sequence_plan(converter, clips, output_file, model, *, quality=None, use_gpu=False)`：多输入 `-ss`/`-t` + 逐段 `scale=W:H:force_original_aspect_ratio=decrease` / `pad` / `setsar=1` / `setpts=PTS-STARTPTS` / `fps` / `format=yuv420p` + 音频 `aformat` → `aresample` + `concat=n=N:v=1:a=1`；无音轨段补 `anullsrc`；目标尺寸 / 帧率取 `model` 或第一段；支持元数据与 `-f segment`；**多段不应用高级处理、不支持流复制**；VAAPI 链尾 `format=nv12,hwupload`；构建前校验每段源 `os.path.isfile`、输出==输入拒绝，段数上限 `MAX_SEQUENCE_CLIPS=64`、命令行长度上限 `MAX_COMMAND_LINE_CHARS=30000`，失败返回 `None` |
| `core/analysis.py` | 分析命令 + FFmpeg 日志解析（blackdetect / silencedetect / scdet / volumedetect / loudnorm JSON）+ `suggest_trim_bounds()` 自动修剪建议 + 中文报告 `summarize()`（纯逻辑，零子进程）；`parse_loudnorm` 只取最后一个含 loudnorm 字段的完整 JSON 对象并限制尾部 1 MiB |
| `core/preview_pipeline.py` | `python-mpv` 懒加载 + `PreviewPipeline`：打开 / 播放暂停 / 精确 seek / 逐帧 / `ab-loop` 入出点循环 / 应用 vf / **应用画质档位（`apply_quality`）** / 读取 `time_pos`；`open(path, start=...)` 用 mpv `loadfile` 的 per-file `start` 选项把「异步加载 + 定位」合成一次（加载期间单独 `seek` 可能被丢弃）；缺 libmpv 抛 `PreviewUnavailable`（带中文说明）。运行库只从程序目录 `libmpv/` 与受控 `MEDIACONVERTER_MPV_LIB` 加载（**不搜索 CWD**）；`find_library` patch 在模块锁内串行、`finally` 还原；`PreviewPipeline` 属性调用与 `close()` 用 `RLock` 串行化 |
| `core/preview_quality.py` | 预览画质纯逻辑：`QUALITY_ORIGINAL/STANDARD/SMOOTH/SMART`、`normalize_quality()`、`smart_needs_proxy()`（>1080p / >20Mbps）、`preview_downscale_filter()`（mpv vf 720p 只缩不放）、`mpv_render_options()`（各档 scale/dscale/vd-lavc-fast/framedrop 等） |
| `core/proxy.py` | 720p 预览代理：`smart_needs_proxy()` / `target_size()` / `build_proxy_command()`（H.264 CRF28、veryfast、`-threads 2`、`-g 48`、`-progress pipe:1`、无音轨 `-an`） |
| `core/proxy_cache.py` | 代理缓存：`tmp_dir()/proxy`（与 `tmp/updates` 同根，**不走系统 %TEMP%**）、`cache_key()`（路径+mtime+size）、`proxy_path()`、`total_bytes()`、`touch()`、`remove()`、`clear()`、`prune_lru()`（上限 2GB，只删 proxy 目录内普通文件） |
| `gui/widgets/preview_stage.py` | 预览舞台 `PreviewStage`：按「源尺寸 → 裁剪 → 旋转 → 输出尺寸」计算显示比例，把 mpv 视频层摆成该比例并居中；外层用卡片背景托底，**消除预览框黑边**；视频层尺寸变化发 `video_resized` 供页面重建 vf |
| `gui/workers/proxy_worker.py` | `ProxyWorker(QThread)`：后台生成 720p 代理，`progress(int)` / `ready(source, proxy)` / `failed(source, 中文原因)`；低优先级限线程、取消/失败删除半成品、登记 converter 活跃进程 |
| `gui/pages/settings_page.py` | 独立设置页：外观（主题/动画）、窗口（关闭到托盘）、预览（画质档位 / 代理缓存策略 / libmpv 状态 / 清理缓存）、文件与历史（默认输出目录 / 历史保留上限 / 清空历史）；只读写 `AppSettings` 并发信号，实际应用由 MainWindow 完成 |
| `core/sprites.py` | 时间轴雪碧图：默认**关键帧快路径**（`ffprobe -skip_frame nokey` + `plan_keyframe_samples()` 抽稀 + `select` / `tile` + `-fps_mode passthrough`；`SpriteIndex.times` 记录每个 tile 实际时间、bisect 查询；关键帧 < 8 / 探测失败回退 `fps+scale+tile`）；`SpriteGenerator` 单条命令（可取消与临时目录清理；异常/超时/cancel 竞态统一 kill+wait+关管道）；`cleanup_sprites()` 只删 tmp 内普通文件/目录并跳过符号链接；`cleanup_stale()` 清超龄目录；`image_size()` 纯 Python JPEG 解析 |
| `core/probe.py` | `get_keyframes()`：ffprobe `-skip_frame nokey` 拿 I 帧时间戳（缓存 50 条，与雪碧图 / 关键帧列表共用）；`get_streams()`：音轨 / 字幕轨列表（多轨选择） |
| `gui/widgets/media_pool.py` | 视频池 `MediaPool`：添加 / 移除 / 清空、两行条目（文件名 + `时长 · 分辨率 · 状态`）、空状态提示、双击 `clip_activated(str)`、`files_added(list[str])`、`selection_changed(str)`；条目两行都用 `ElidedLabel`（文件名**中间省略**保留扩展名、信息行右省略），完整文件名 / 绝对路径 / 完整信息行在悬停提示里；拖拽输出 `application/x-mediaconverter-clip`（JSON：`source` / `duration`? / `width`? / `height`? / `fps`? / `has_audio`?）+ `text/uri-list`；`add_paths` / `set_clip_info` / `remove_selected` / `clear` / `paths` / `count` / `selected_path` |
| `gui/widgets/timeline.py` | `QGraphicsView` 多段时间轴：每段胶片条 + 2px 段间分隔、刻度、播放游标、选中段描边 / 入出点手柄 / 段名 chip、滚轮缩放、Shift 吸附关键帧；拖放视频池条目按鼠标 x 计算插入序号；**按住素材块水平拖动超 `TIMELINE_REORDER_PX` 换位**（`clip_moved(from, insert)`，插入指示线 + 被拖段遮罩；点击定位 / 刻度尺 scrub 不受影响）；右键素材块弹出「删除片段」菜单（`clip_delete_requested(index)`）；**中键按下按鼠标 x 发出 `clip_split_requested(序列时间)`**（不改选中 / 游标、不触发 scrub，空轨道或旧单段模式不发）；`_clip_at()` 按**真实段区间**命中（边界归后一段，不能按段中点判断）；总时长 = Σ 段 `span`，最小缩放 0.2px/s；`set_sequence()` 总时长不变时保留缩放（换位不跳 zoom）；底部缩放滑条通过 `zoom_changed` / `fit_to_width()` 同步 |
| `gui/widgets/crop_overlay.py` | 交互式框选裁剪覆盖层：源画面定格帧（`FrameGrabWorker` 截帧，只落 `tmp/crop/`）+ 新建框 / 整体移动 / 8 手柄缩放 + 框外暗化 + 比例锁定 + 实时 X/Y/W/H + 回车应用 / Esc 取消；只发 `crop_changed` / `applied` / `cancelled`，`set_crop()` 程序化回填不发信号；坐标在**源像素**系（crop 先于 rotate）。提示语用 `ElidedLabel` 独占一行、控制条用 `ResponsiveRow` 自适应换行，画布最小高 120（不再是 240）——防止小窗下提示折 5 行把画布顶出 `QStackedWidget` 后下半截被裁、裁剪框比例失真；回归 `TestCropBox.test_narrow_window_crop_canvas_is_not_clipped` |
| `gui/workers/edit_workers.py` | `SpriteWorker` / `KeyframeWorker`（共用 `converter.get_keyframes()` 缓存）/ `FrameGrabWorker`（QThread，可取消；截帧 20s 超时 kill，失败发空路径由页面降级退出框选；唯一临时文件名 + `set_output_dir()`，失败/超时/取消清理半成品） |
| `gui/widgets/edit_advanced.py` | 高级处理面板：速度/降噪/补帧/响度/静音、分析按钮、关键帧列表、音轨/字幕轨、烧录字幕、文字/图片/视频水印与画中画、元数据/封面/分段；只收集界面值并发信号 |
| `gui/pages/edit_page.py` | 剪辑页：预览卡 + 参数栏 + 下半区「视频池 + 时间轴」双窗口 + 动作条；导入只进池，双击 / 拖入才上轨；时间轴卡「裁剪」按钮 / `Ctrl+K` 从游标位置裁成两段，时间轴中键在鼠标位置裁断（共用 `_split_sequence_at()`）；单段导出走 `ConvertWorker` / `build_export_plan`，多段走 `build_sequence_plan` + `EditExportWorker`。预览代理 / 框选裁剪 / 导出 / 播放 / 序列 5 类职责拆到 `gui/pages/edit_controllers.py`、`edit_controllers_export.py`、`edit_controllers_playback.py`、`edit_controllers_sequence.py`（`_proxy_ctrl` / `_crop_ctrl` / `_export_ctrl` / `_play_ctrl` / `_seq_ctrl`；页面保留同名 property 与转发方法，约 2260 行） |
| `gui/workers/analysis_worker.py` | `AnalysisWorker`：顺序执行分析命令并解析报告，支持 `auto_trim`（黑场+静音 → 片头/片尾修剪）；`StreamsWorker`：读取音轨 / 字幕轨列表 |
| `gui/workers/edit_export_worker.py` | `EditExportWorker`：执行 `ExportPlan`（先抽取内嵌字幕、再跑命令、收集分段文件、清理临时文件） |
| `scripts/mpv_smoke.py` | 真实 libmpv 冒烟（无运行库时 SKIP 返回 0）；`--check` 只探测可用性，`--lib-dir` / `MC_MPV_LIB_DIR` 指定运行库目录；CI 未接入 |

## 视频池与多段序列

- **导入只进池**：`导入视频`（Ctrl+O，可多选）或把文件拖进视频池 → `MediaPool.add_paths()`（`normcase` 去重、过滤 `VIDEO_EXTS`），只探测信息（`InfoWorker`），**不自动上轨**。
- **条目显示**：两行分别显示文件名与 `时长 mm:ss.mmm · 1920×1080 · 就绪`（分辨率未知时不写）。默认分栏 `design.POOL_DEFAULT_W = 340`（最小 `POOL_MIN_W = 260`）；空间不足时文件名**中间省略**（开头与 `.mkv` 等扩展名保留）、信息行右省略，悬停条目可看完整文件名 / 绝对路径 / 完整信息，不再把文字硬裁成半个字。
- **条目高度 / 垂直裁切（易踩坑）**：条目是 `setItemWidget` 的两行控件，QSS `QListWidget::item` 的 `padding` 会直接吃掉控件上下各 8px，导致两行文字上下被裁；`material.qss` 因此对 `#mediaPoolList::item` 显式 `padding: 0`，内边距 / 行距由 `_ClipItemWidget` 控制。行高 `sizeHint` 还要加 1px 给 QSS `border-bottom`（内容区 = 行高 − 1px）。回归测试 `tests/test_media_pool.py::TestItemVerticalLayout`。
- **上轨**：双击池条目（`clip_activated` → 追加到序列末尾）或把条目拖到时间轴（`clip_dropped(source, index)`，按鼠标 x 计算插入序号）。`open_file()` 外部入口（主窗口 / 历史回放）仍直接加一段，保持兼容。
- **序列状态**：`EditPage._sequence`（`core.sequence.Sequence`）是唯一序列事实来源；`locate(seconds)` 把时间轴时间映射为「第几段 + 段内时间」，**段边界归后一段**、超出末尾返回最后一段；总时长 = Σ `span`。
- **分析陈旧守卫**：`AnalysisWorker` 返回时校验被分析源仍是当前选中段（切段会 `_stop_analysis()`）；旧结果不得写进新段入/出点。`InfoWorker` 已带 `streams` 时不再起 `StreamsWorker`；`_keyframe_workers` / `_streams_workers` / `_sprite_workers` 按源路径存字典（不再单槽覆盖），`_info_workers` + `_info_queue` 并发上限 4。
- **编辑**：入 / 出点按「当前选中段」的源内时间；`Delete` /「移除片段」删除当前段；右键时间轴素材块弹出「删除片段」菜单（`clip_delete_requested` → `EditPage._remove_clip_at()`，删除前自动暂停播放并按删除位置修正选中段）；从视频池拖入可插入到任意段之间；**已有段可拖拽换位**：`clip_moved(from, insert)` → `EditPage._on_clip_moved()` 把插入序号换算成 `Sequence.move()` 的最终下标（右移减 1），换位后选中被移动段、保留缩放；空轨道提示「从左侧视频池把视频拖到这里」。
- **裁剪（把片段裁成两段）**：两个入口共用 `EditPage._split_sequence_at(seconds)`——时间轴上**中键点击**（`clip_split_requested(seconds)`，`x_to_time` 换算鼠标位置）与时间轴卡底部**「裁剪」按钮 / `Ctrl+K`**（取 `timeline.playhead` 游标位置）。先 `Sequence.locate(seconds)` 得所在段与段内偏移，再 `source_time = clip.start + local` 调 `Sequence.split(index, source_time)`；成功后选中**后一段**、游标 / 预览停到新段起点（同一素材不重新 `loadfile`，直接精确 seek + `ab-loop`），两段紧邻、总时长与导出内容不变。边界 / 距片段两端不足 `MIN_CLIP_SPAN`（0.01s）/ 空轨道 / 越界一律拒绝并中文提示，序列保持原样。**浮点陷阱**：裁断后用 `_position_playhead_at_clip_start(new_index)` 直接按 `_clip_offset(new_index)` 定位，不能在段边界上再走 `Sequence.locate()`（`_clip_offset` 的 `sum()` 与 `locate` 的累加可能差 1 ulp，偶发落到前一段）。裁成两段后即进入多段模式（与手动拖入两段一致）：导出走 `build_sequence_plan` concat，流复制 / 高级处理按多段规则禁用并提示。**音轨元数据**：`InfoWorker` 先 `get_file_summary()` 再合并 `get_streams()` 的 `streams` / `audio_codec`（真实导入路径）；`_on_streams_ready` 返回时还会回填已在序列中的片段，避免 `has_audio=False` 使多段导出用 `anullsrc` 静音。回归测试：`tests/test_sequence.py::TestSequenceSplit`、`tests/test_timeline.py::TestMiddleClickSplit`、`tests/test_gui_edit_page.py::TestSplitClip`。
- **预览**：跨段播放时自动切换 mpv 源（当前段结束 → 选中下一段继续）。段尾判定基于源内出点 `clip.out_point - _PLAY_END_GUARD`（0.12s；60ms 轮询必须留提前量，旧实现用 0.02s，`ab-loop` 在轮询采到段尾前就回绕，表现为第一段播完直接重播开头）；轮询错过时用 `time_pos` 明显倒退（`_PLAY_WRAP_GUARD`）兜底；切源后 `_play_armed=False`，等新素材 `time_pos` 落回段内再做段尾判定，避免旧源残留时间连续跳段。点击其它段走 `loadfile(start=...)` 一次完成「切源 + 定位」（页面 `_select_sequence_clip(index, position=...)`），异步加载期间单独 `seek` 会丢，表现为点击后画面停在片段开头。
- **导出**：
  - 单段：走原 `ConvertWorker` / `core/export_plan.build_export_plan()`，支持高级处理与流复制（关键帧校验）；「码率控制 / lookahead」从剪辑页导出设置透传到 `ConvertOptions`。
  - 多段：`core/sequence_export.build_sequence_plan()` → `EditExportWorker`。每段一个输入（输入侧 `-ss`/`-t`），逐段统一画面（`scale` 等比 + `pad` 补边 + `setsar=1` + **`setpts=PTS-STARTPTS`** + `fps` + `format=yuv420p`）与音频（有音轨取 `[k:a]`，无音轨补 `anullsrc`，`aformat` + `aresample`），末尾 `concat=n=N:v=1:a=1`；目标尺寸 / 帧率取 `EditModel`，缺失时取第一段；支持元数据与 `-f segment` 分段；GPU 编码沿用 `use_gpu`（NVENC / AMF / QSV，VAAPI 链尾 `format=nv12,hwupload`）；码率控制 / lookahead 同样透传。**每段必须在 `fps` 前归零 PTS**：非帧对齐切点（如 0.813s@30fps）经输入侧 `-ss` 后首帧 PTS 略大于 0，不归零会被 `fps` 丢掉并在段尾多停一帧（+33ms）；**输出侧 `-t` 封顶到 Σ 段时长**，裁掉 AAC 尾帧填充（否则容器 / 音频仍多约 20ms）。回归测试 `tests/test_sequence_export.py::TestCommandShape::test_each_video_branch_resets_timestamps_before_fps`、`tests/test_split_review.py::TestAudioMetadataSplitExportChain`。
- **多段限制**（页面会提前拦截并提示）：不支持流复制（必须重编码）、不支持高级处理（变速 / 降噪 / 补帧 / 响度 / 静音切除 / 字幕 / 水印 / 封面 / 音轨选择）；每段按各自源分辨率应用裁剪参数，跨分辨率裁剪坐标不做换算。
- **导出前校验**：多段导出前每段源必须 `os.path.isfile`；设置了 crop/rotate/flip 时提示「画面参数会套用到所有段」；`build_sequence_plan` 返回 `None`（缺源 / 超 64 段 / 命令行超长 / 输出==输入）时中文提示且不崩溃。`_output_dir()` 只解析不建目录，真正导出前才 `_ensure_output_dir()`。
- 回归测试：`tests/test_media_pool.py` / `tests/test_sequence.py` / `tests/test_sequence_export.py`、`tests/test_timeline.py::TestTimelineSequence`、`tests/test_gui_edit_page.py::TestMultiClip` / `TestSplitClip`。

## 预览画质与 720p 代理

设置页「预览」卡提供四档，写入 `AppSettings.preview_quality`：

| 档位 | 实现 |
|---|---|
| 原画 `original` | 源解码 + 高质量渲染（lanczos / mitchell），不降采样 |
| 标准 `standard` | GPU 缩放降为 bicubic/bilinear + 允许 framedrop，不降分辨率 |
| 流畅 `smooth` | 源解码 + mpv vf **实时降到 720p**（`preview_downscale_filter()`，只缩不放）+ `vd-lavc-fast` / skip-loopfilter / framedrop |
| 智能代理 `smart`（默认） | ≤1080p 走流畅；>1080p 或 >20Mbps 后台生成 720p 代理，代理就绪前用流畅兜底 |

- **黑边**：`PreviewStage` 按显示比例摆放 `preview_surface`（mpv native 窗口），比例 = 源尺寸 → 裁剪 → 旋转（90/270 交换）→ 输出宽高（两者都填时取输出比例）；外层卡片背景托底，不再出现被塞在矩形预览框里的黑边。`PreviewStage.video_resized` 触发 150ms 防抖的 vf 重建。
- **代理只服务预览**：`SequenceClip.source` 永远是原片，导出仍走 `build_export_plan()` / `build_sequence_plan()` 从原片重链；代理路径仅存在 `PreviewProxyController`（`EditPage._proxy_paths` 等为兼容 property）/ `_pipeline_source`。
- **代理坐标系**：裁剪参数按源像素保存；预览代理是 720p，`_preview_model_for_source()` 按 `proxy_size / source_size` 换算 crop 坐标后再交给 mpv，避免裁错位置。
- **切源时机**：代理就绪后**立即异步切源**（播放中也不等暂停）：保留当前 `time-pos` 与播放状态，重新 `loadfile` 代理并继续播放；代理时长/文件异常时回退原片。完整顺序固定为「mpv 硬解 + vf 实时降 720p 直接播 → 后台静默生成 720p 代理 → 就绪后切到代理」，**导出始终用原片**。
- **缓存**：`core.proxy_cache` 只写 `<数据根>/tmp/proxy`（与更新缓存 `tmp/updates` 同根；程序目录不可写时随 `paths` 回落用户数据目录），key 含路径 + mtime + size；默认 LRU 上限 2GB，设置页可切换「不缓存」并一键清理。**不要用 `tempfile.gettempdir()` 存代理**。
- **进度 / 失败**：预览卡底部细进度条 + 中文状态；代理失败只提示并回退流畅档，不影响编辑/导出。回归测试：`tests/test_preview_quality.py` / `tests/test_preview_pipeline.py` / `tests/test_proxy.py` / `tests/test_preview_stage.py` / `tests/test_gui_edit_page.py::TestPreviewQualityProxy`。

## 设置页（GUI）

![设置页](../screenshots/gui-settings.png)

左下角「设置」（`Ctrl+,`）打开独立 `SettingsPage`（stack 索引 5，不属于导航项）：

- 外观：主题（与左下角快捷按钮双向同步）、动画效果（跟随系统 / 始终开启 / 始终关闭，映射到 `gui.anim.set_motion_enabled`）；
- 窗口：关闭到系统托盘（`AppSettings.close_to_tray`）；
- 性能：**GPU 硬件加速总开关**（`AppSettings.hardware_acceleration`），统一控制转换页、批量转换、剪辑导出的 GPU 编码；关闭后全部使用 CPU，检测不到可用 GPU 时自动回退。GPU 型号 / 不可用原因也在这里展示；**码率控制 / lookahead 等编码器细节仍留在转换页、剪辑页导出设置与批量对话框**。
- 预览：画质档位、代理缓存策略（LRU / 不缓存）、libmpv 运行库状态、清理预览缓存；
- 文件与历史：默认输出目录（只作默认值，转换页/剪辑导出仍可单次修改）、历史保留上限（`HistoryManager.set_max_records`，5–200）与清空历史。

`SettingsPage` 只读写 `AppSettings` 并发信号；`MainWindow._apply_startup_settings()` 统一把偏好应用到转换页 / 剪辑页 / 历史管理器 / `anim`。「关于」窗口只保留更新设置，不再重复提供「关闭到托盘」。新增偏好字段时同步更新 `tests/test_app_settings.py` 与 `tests/test_settings_page.py`。

## 时间轴渲染（Filmstrip）

- **多段序列**：每段一条等比分格胶片条，段与段之间画 2px 分隔线，不再每帧套边框 / 细条；选中段有强调描边、入 / 出点手柄与段名 chip。
- 每帧显示宽度 = 轨道高度 × 源宽高比（`TimelineView.frame_width()` / `_clip_frame_width()`，下限 `gui.design.TIMELINE_MIN_FRAME_W`）；相邻帧首尾相接，右边缘多画 1px 由下一帧覆盖，**不画边框 / 分隔线**；刻度线只画在刻度尺内，不穿过缩略图；空轨道显示引导文案。
- **边界裁剪（clipping 语义）**：被段尾 / 片尾截断的格子按可见宽度等比裁剪源矩形（`_scaled_source_rect()`），宽高比恒等于源比例，绝不把整格挤进剩余宽度（旧实现会让尾部缩略图横向压缩，拖入/出点时实时变形）；取样用**完整格中心**，拖动入/出点时格子身份稳定、只改变可见区域，与 Resolve / Premiere 胶片条一致。
- **坐标系唯一**：片段矩形 = 保留 span（左缘入点 / 右缘出点），`selection` / `_hit_test` / 手柄 / 选区高亮全部用这套坐标，与胶片条严格对齐（旧实现手柄用 `offset+源内时间`，入点 > 0 时与胶片条错位）。入/出点拖拽 = 相对按下锚点（`_trim_anchor`，无锚点时相对当前手柄）的**位移**改源内入出点；`_apply_drag()` 对 start/end 走 `_trim_drag_time()` 原始时间（不钳序列总时长、允许负位移），上限按手柄钳制（入点 ≤ 出点-0.01、出点 ≤ 源时长）——拖短后仍能拉回原长度。Shift 吸附经 `snap_time(max_time=…)` 放宽到选段源时长；播放游标仍钳制总时长。序列模式只发 `clip_trim_changed`（`range_changed` 仅单段模式），页面单处理器写模型，避免双写。
- **交互式框选裁剪**：画面卡「框选裁剪」（Ctrl+Shift+C）进入模式：暂停播放 → `FrameGrabWorker` 从**原片**截当前帧 → 覆盖层替换预览（缺 libmpv 的降级环境同样可用）；空白拖拽新建框（全幅框时框内拖拽也视为新建）、框内移动、8 手柄缩放、「锁定比例」保持启用瞬间宽高比；`crop_changed` → 数值框（blockSignals 防回环）→ `_on_picture_changed()` 统一更新模型；数值框改动经 `_push_crop_to_overlay()` 回填；回车 / 应用保留数值，Esc / 取消恢复进入时快照；切段 / 清空序列自动按取消退出；`cleanup()` 清理 `tmp/crop/`。**小窗约束**：覆盖层控制条必须可换行（`ResponsiveRow`）、提示语不可在窄栏里折成多行（`ElidedLabel`），画布最小高度 120；`QStackedWidget` 不会自动裁掉超出子控件，`_CropCanvas._geom()` 用满宽高计算会导致「画面只显示半截且比例不对」。回归测试 `tests/test_crop_overlay.py` / `tests/test_gui_edit_page.py::TestCropBox`（含 `test_narrow_window_crop_canvas_is_not_clipped`）。
- **取消 / 退出防崩**：`FrameGrabWorker` finished 后 `_forget_crop_worker()` 清引用，退出路径对已 deleteLater 的 worker `cancel()` 包 `RuntimeError`（否则「wrapped C/C++ object has been deleted」弹窗）；`_stop_preview_workers()` 联动 `converter.cancel_probes()` 终止探测 ffprobe（`MediaProbe.cancel_active()`），避免退出时雪碧图 / 关键帧线程卡在 `communicate` 导致 access violation。

![框选裁剪覆盖层](../screenshots/gui-crop-overlay.png)

示例图抓取：`scripts/capture_crop_screenshot.py`（桌面会话 + 真实字体，隐藏控件 grab，不抢焦点；素材 `tmp/demo/MIKU_EXPO_10th.mp4` 85s 帧）。
- 取样时间为格子中心 → 帧数随缩放变化（同 DaVinci Resolve Filmstrip 语义）。总时长 = Σ 段 `span`；最小缩放 `design.TIMELINE_MIN_PX_PER_SEC = 0.2`（长序列「适应」也能整段可见），最大 `TIMELINE_MAX_PX_PER_SEC = 400`。
- 缩略图渲染：时间轴时间 →（`Sequence.locate`）段内时间 → `SpriteIndex.tile_for_time()` 取雪碧图格子。
- 回归测试：`tests/test_timeline.py::TestTrimRestore`（拖短后拉回 / 上限 / Shift 吸附）、`TestFilmstripPartialAspect`（截断格灰块宽高比 ≈ 1 的像素级测量）。
- 时间轴只发信号（`seek_requested` / `range_changed` / `clip_selected` / `clip_trim_changed` / `clip_dropped` / `clip_delete_requested` / `clip_moved` / `clip_split_requested` / `scrub_started/finished` / `zoom_changed`），页面负责写 `Sequence` / `EditModel`；点击素材块时**不单独发 `clip_selected`**，由 `seek_requested` 的接收方统一做「选中 + 切源 + 定位」（否则会先无定位地切一次源，第二次 seek 被异步加载吞掉）。回归测试 `tests/test_timeline.py::TestTimelineFilmstrip` / `TestTimelineSequence` / `TestReorder` / `TestMiddleClickSplit` / `tests/test_gui_edit_page.py::TestPlaybackSequence` / `TestMultiClip`（换位） / `TestSplitClip`。

### 缩略图生成（关键帧快路径）

- 默认走关键帧快路径：`ffprobe -skip_frame nokey` 取 I 帧时间戳 → `plan_keyframe_samples()` 均匀抽稀到 `MAX_TILES`（300）以内 → 一条 `-skip_frame nokey -vf "select='not(mod(n,STEP))',scale=160:-1:flags=lanczos,tile=5x5" -fps_mode passthrough` 生成雪碧图（`-fps_mode passthrough` 防止按源帧率做 CFR 复制帧）。
- `SpriteIndex.times` 保存每个 tile 的实际时间，`tile_for_time()` 用 `bisect` 查找（非均匀采样）；`times=()` 表示走回退路径（按 `fps` 均匀采样）。
- 回退：关键帧探测失败 / 关键帧少于 `MIN_KEYFRAMES`（8）/ 没有 ffprobe / 旧版 FFmpeg 不认 `-fps_mode` 时，自动清掉快路径半成品并回退 `fps+scale+tile`。
- `SpriteWorker` 与 `KeyframeWorker` 共用 `converter.get_keyframes()` 的 LRU 缓存（50 条），避免同一素材重复 ffprobe。
- 实测（2026-12-12，真实 694s 样片）：旧 `fps+scale+tile` 47.6s → 关键帧快路径 8.1s（约 5.9×）。
- 回归测试：`tests/test_sprites.py`（`TestKeyframeSampling` / `TestSpriteIndexWithTimes`）。

## 参数面板响应式（简述）

右侧参数栏用 `gui/widgets/responsive.py` 的 `FieldRow` / `ResponsiveRow` /
`ResponsiveGrid`：窄容器下标签移到控件上方、整行堆叠、按钮折行；右栏最小宽度
`design.EDIT_PARAMS_MIN_W = 320`、紧凑输入 `design.INPUT_MIN_W = 68`，水平滚动条
恒定关闭。剪辑页下半区：视频池默认宽度 `design.POOL_DEFAULT_W = 340`、
最小 `design.POOL_MIN_W = 260`，时间轴 `design.TIMELINE_MIN_W = 260`，水平
`QSplitter` 中池固定、时间轴拉伸；时间轴最小缩放 `design.TIMELINE_MIN_PX_PER_SEC = 0.2`。
完整契约见 `gui/Agent.md` 「参数面板响应式」；回归测试
`tests/test_gui_edit_page.py::TestResponsiveLayout`、
`tests/test_responsive.py`、`tests/test_media_pool.py::TestItemTextDisplay`。

## 高级处理（导出时生效）

`core/export_plan.build_export_plan()` 负责把以下功能编成一条 FFmpeg 命令；普通
剪切仍走 `MediaConverter.build_command()` / `convert()`。界面入口在剪辑页
「高级处理」卡（`gui/widgets/edit_advanced.py`）。

> **多段序列不应用本表参数**：多段导出走 `core/sequence_export.build_sequence_plan()`，
> 只支持画面参数与元数据 / 分段；高级处理由页面提前拦截并提示。

| 功能 | 实现 | 要点 |
|---|---|---|
| 变速不变调 | 视频 `setpts=PTS/speed` + 音频 `atempo`（>2 或 <0.5 自动串联） | 输出时长 = 选区 / speed |
| 降噪 | `hqdn3d`（快）/ `nlmeans`（质量好、慢） | 预览只应用 hqdn3d；nlmeans 仅导出生效 |
| 补帧 60fps | 默认 `minterpolate=fps=60:mi_mode=mci:mc_mode=aobmc:scd=fdiff`；可选 `libplacebo=fps=60:frame_mixer=linear` | `minterpolate` 是 CPU 运动补偿插帧（实验性、慢、可能产生伪影；显式 `scd=fdiff` 在转场处切换）；`libplacebo` 是 GPU 时间帧混合（快，但运动画面可能有重影，需 FFmpeg 含 libplacebo 且 Vulkan 可用；缺失时自动回退 `minterpolate` 并写 notes）；无音频滤镜且源音频与容器兼容时 `-c:a copy`（如 MP4 + AAC） |
| 响度归一化 | `loudnorm=I=-16:TP=-1.5:LRA=11`；分析用 `-af loudnorm:print_format=json` | 单遍处理；分析报告在日志面板 |
| 静音切除 | `silenceremove=start_periods=1:start_threshold=-40dB:stop_periods=-1:...` | 仅音频链 |
| 去黑场/静音自动修剪 | `blackdetect` + `silencedetect` 分析 → `suggest_trim_bounds()` → 改入/出点 | 只裁片头/片尾，不改中间内容 |
| 关键帧列表 | `get_keyframes()` → 面板列表，双击跳转 | 流复制切割必须落在关键帧 |
| 内嵌字幕提取 / 烧录 | `-map 0:s:N -c:s srt` 抽取到 `tmp/subs/` → `subtitles=filename=...` 烧录 | 外部字幕文件优先；临时文件导出后删除；`filename=` 用无引号两级转义（单引号/分号/逗号/冒号/方括号/反斜杠/`%` 安全） |
| 多音轨 / 字幕轨选择 | `-map 0:a:N`；字幕轨用于抽取/烧录 | 轨道列表由 `get_streams()` 填充 |
| 文字水印 | `drawtext`（自动找 `msyh.ttc` / arial 等字体，避免 fontconfig 缺配置）+ 固定 `expansion=none` | 位置 5 档；文本/字体路径用无引号两级转义，`%` 与 `%{n}` 按字面渲染（`50% 完成` / `it's` 与 `textfile=` 基准一致） |
| 图片 / 视频水印 · 画中画 | 第二输入 + `-filter_complex` + `overlay`；视频水印 `-stream_loop -1` + `overlay=...:shortest=1`，输出侧显式 `-t`（选区 span / 变速倍率），源时长未知时补 `-shortest` | 宽度可配，位置 5 档；不会无限写盘；图片水印不受影响 |
| 元数据 | `-metadata title=... / artist=...`（在 `-map_metadata 0` 之后覆盖） | 留空不改 |
| 嵌入封面 | 音频输出加 `-i cover.jpg -map 1:v:0 -c:v mjpeg -disposition:v attached_pic` | 仅 mp3/m4a 等音频容器 |
| 分段导出 | 单次编码直接 `-f segment -segment_time N -force_key_frames expr:gte(t,n_forced*N)` | 不再二次转码；输出 `*_part_%03d.*`，一次导出只产生分段文件 |

> 校验顺序：`EditModel.validate()`（含文件存在性、速度/分段范围）→ 流复制关键帧
> 校验 → `build_export_plan()`。高级参数与流复制互斥（流复制优先并提示忽略）。

## 关键契约（改前必看）

1. **滤镜同源**：`core.command_builder.build_transform_filters()` /
   `build_filter_chain()` 是模块级纯函数，`CommandBuilder._filter_args()`
   与 `EditModel.to_mpv_vf()` 都调用它。顺序固定：**crop → transpose → hflip →
   vflip → scale → fps**。不要在页面或时间轴里另写裁剪/旋转逻辑。
2. **导出不改 `-ss` 位置**：入点/出点仍用输入侧 `-ss` / `-t`。FFmpeg 转码时
   输入侧 `-ss` 默认 `-accurate_seek`，**首帧帧精确**（真实 FFmpeg 实测：输出首帧与
   参考帧 MD5 一致、导出时长精确到毫秒）。改成输出侧会从 0 解码到入点，长视频
   显著变慢。回归测试：`tests/test_review_2026_12_12.py` / `tests/test_edit_model.py`。
3. **流复制只能切关键帧**：页面用 `converter.get_keyframes()` 校验入/出点；
   不在关键帧上且图可用时弹「剪切点不在关键帧」并拒绝导出，同时时间轴手柄
   按 Shift 可吸附。
4. **预览可缺席**：`python-mpv` / libmpv 缺失时剪辑页显示中文原因，参数编辑与
   导出照常可用（降级语义；官方 CI 包当前即走此路径）。`core/` 顶层 import 不得
   触发 `import mpv`（它在 import 期加载 DLL，缺库直接抛 `OSError`）。
5. **离屏环境不建播放器**：`QT_QPA_PLATFORM=offscreen` 时 `winId()` 返回 1，
   不是 HWND。`EditPage._ensure_preview()` 会先判断 `QApplication.platformName()`
   与 `win_id <= 1`，避免把假句柄交给 mpv。单测因此全部走降级路径。
6. **线程模型**：mpv 属性读写线程安全，但 `observe_property` 回调在 mpv 事件
   线程里执行。本页**不用 observer 更新界面**，而是 QTimer 60ms 轮询
   `time_pos`（`design.EDIT_PLAYHEAD_POLL_MS`）；参数改动 150ms 防抖
   （`design.EDIT_PREVIEW_DEBOUNCE_MS`），避免 vf 重建闪烁。
7. **关闭顺序**：`EditPage.cleanup()` 先停计时器/后台线程（`CropModeController.shutdown()`
   有界等待截帧 worker，超时进 `_pending_workers`）→ `PreviewPipeline.close()`
   → 清理 `tmp/sprites/`。`mpv.terminate()` 不可从事件线程调用，也不可与其它
   属性调用并发。
   - **雪碧图 / 池缓存**：缓存键含 `(mtime_ns, size)`（源被替换后重建），`_sprites_by_source`
     上限 8（超限淘汰未被序列引用的源）；`_prune_source_caches` 在移除片段/清空序列时清理。
   - **框选裁剪临时帧**：`FrameGrabWorker` 唯一文件名；`CropDialog` 用独立
     `tmp/crop/dialog-*` 目录并在关闭时清理；清理仅限 `tmp/crop` 内经
     `is_within_directory()` 校验的文件。
   - **控制器拆分**：`PreviewProxyController` / `CropModeController`（`edit_controllers.py`）、
     `ExportController`（`edit_controllers_export.py`）、`PlaybackController`
     （`edit_controllers_playback.py`）、`SequenceController`（`edit_controllers_sequence.py`）；
     `EditPage` 保留同名 property / 转发方法与 `_page_module()` 延迟 patch 目标约定；
     控件装配、导入/探测缓存、预览管线、分析/参数/模型同步、worker 生命周期仍在页内。
8. **多段导出走独立编排**：`core/sequence_export.build_sequence_plan()` 用多输入 +
   滤镜图 `concat`，**逐段输入侧 `-ss`/`-t`**、逐段统一分辨率 / 帧率 / 音轨；不要退回
   按清单合并的旧 demuxer 方案（它要求各段编码参数完全一致）。多段不支持流复制与
   高级处理（页面提前拦截），输出必须重编码；跳过输入校验（空序列 / 段时长非正 /
   非视频输出）返回 `None`，调用方负责提示。
9. **跨段播放与点击定位**：时间轴命中必须按**真实段区间**（`_clip_at()`，边界归后
   一段，与 `Sequence.locate` 一致），不能按段中点——否则第一段后半段会被判成第二
   段，点击 seek 时错误切源、定位被异步加载丢掉。跨段切源一律用
   `PreviewPipeline.open(path, start=...)`（mpv `loadfile` 的 per-file `start`）把
   「加载 + 定位」合并，再补 `seek` 只作兜底；点击素材块时不要先单独发
   `clip_selected`（页面会无定位地切一次源），由 `seek_requested` 统一做「选中 +
   切源 + 定位」。段尾判定用 `clip.out_point - _PLAY_END_GUARD`（0.12s，必须大于
   60ms 轮询间隔），并用 `_play_armed` 屏蔽切源后旧源的残留 `time_pos`；同一素材
   的不同段切源是空操作，续接时必须显式把 `ab-loop` 改到下一段范围。回归测试
   `tests/test_timeline.py::TestTimelineSequence` /
   `tests/test_gui_edit_page.py::TestPlaybackSequence` /
   `tests/test_preview_pipeline.py::TestPreviewPipeline::test_open_with_start_uses_loadfile_option`。
10. **输出==输入保护**：`build_export_plan()` 与 `build_sequence_plan()` 构建前用
    `_same_file()`（`samefile` 识别硬链接 + realpath/normcase）拒绝输出与输入（或
    任一 `-i` 源）相同，返回 `None`；converter 的 `run_command()` 还会校验
    `cmd[0]` 是已解析 ffmpeg 且输出为命令最后一个参数，二者共同防止 `-y` 截断源文件。
11. **多段上限与源校验**：`build_sequence_plan()` 每段源必须 `os.path.isfile`、
    段数 ≤ `MAX_SEQUENCE_CLIPS=64`、命令行总长 ≤ `MAX_COMMAND_LINE_CHARS=30000`，
    否则返回 `None`（页面应在导出前给中文提示）。
12. **启动清理**：UI 启动时调用 `core.export_plan.cleanup_stale()`（清 `tmp/subs/`
    超龄临时字幕）与 `core.sprites.cleanup_stale()`（清 `tmp/sprites/` 超龄目录）；
    只清 tmp 内普通文件/目录、跳过符号链接/联接点，异常不影响启动。

## 打包与运行库

- `requirements.txt` 已加 `python-mpv==1.0.8`（纯 Python ctypes 绑定）。
- **运行库不随源码分发**（`.gitignore` 忽略 `libmpv/*`，只提交 `libmpv/README.md`）：
  - **源码运行**：把 `libmpv-2.dll`（Windows）/ `libmpv.so*` / `libmpv.dylib` 放进
    仓库根 `libmpv/`。`preview_pipeline` 在常规 `import mpv` 失败后会临时让
    `ctypes.util.find_library` 指向该目录再重试（模块锁内串行、`finally` 还原，
    **不改 PATH**）；也可用 `MEDIACONVERTER_MPV_LIB` 指定 DLL 路径。**不搜索 CWD**
    （从下载目录 / 拖拽文件启动时不会加载工作目录里的同名库）。
  - **打包**：`build.py` 只要看到 `libmpv/` 下存在运行库，就会给 **GUI 的 Slim 与 Full
    都** `--add-binary`（`python-mpv` 在 `mpv.py` 同目录找 DLL，PyInstaller 冻结后即
    `_MEIPASS`）；TUI 包不内置（没有预览）。目录缺失不阻断打包，运行时自动降级。
  - **官方 CI 发布包（Windows GUI Slim / Full）已内置 libmpv**：
    `scripts/fetch_libmpv.py` 在 Windows build job 打包前下载固定版本
    （SourceForge shinchiro `mpv-dev-x86_64-*.7z`）、校验 SHA256、解压出
    `libmpv-2.dll` 并附许可证；版本 / 哈希常量在脚本顶部，更新流程见
    `libmpv/README.md`。Linux / macOS 发布包当前不内置 libmpv。
  - `libmpv/` 下同时放 Qt 的 `opengl32sw.dll` 时也会被内置，作为无 GPU / OpenGL
    软件渲染白屏的兜底。
- 许可证：`python-mpv` 为 GPLv2+ or LGPLv2.1+；shinchiro 的 Windows `libmpv-2.dll`
  是 GPLv2+ 构建（mpv 本体 GPLv2+），与本项目 GPLv3 兼容；`fetch_libmpv.py`
  会随包附 `LICENSE.GPL` / `Copyright`，发布说明里保留 libmpv/mpv 源码获取方式。
- 回归测试：`tests/test_preview_pipeline.py` / `tests/test_preview_quality.py` /
  `tests/test_proxy.py` / `tests/test_preview_stage.py`；打包相关见
  `tests/test_build_ui.py` 与 `tests/test_fetch_libmpv.py`。

## 验证

```powershell
# 静态检查 + 全量测试（GUI 用例 offscreen）
.venv\Scripts\ruff check .
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest discover tests -v

# 真实 libmpv 冒烟（有运行库时；无运行库时 --check 会 SKIP 返回 0）
.venv\Scripts\python scripts\mpv_smoke.py --lib-dir libmpv
# 或：$env:MC_MPV_LIB_DIR='D:\path\to\libmpv'; .venv\Scripts\python scripts\mpv_smoke.py

# 打包参数里确认预览库被内置（GUI Slim / Full 都应出现 libmpv --add-binary）
.venv\Scripts\python build.py --ui gui --variant slim --dry-run
.venv\Scripts\python build.py --ui gui --variant full --dry-run
.venv\Scripts\python scripts\fetch_libmpv.py --check   # 只校验固定 URL / 版本常量
```

已实测（2026-12-12，libmpv v0.42 + PyQt6 6.12.1 + FFmpeg 9.1）：

- 真实窗口嵌入播放、`vf` 应用（crop/transpose）、精确 seek、逐帧 ±1/30s、`ab-loop`；
- **2.39:1 素材**：`PreviewStage` 显示比例 2.388、视频层实际 `658×276`（2.384），预览卡内无黑边；
- **硬件加速开关**：设置页「性能」显示检测到的 GPU（本机实测 `Intel(R) UHD Graphics 630`），切换后转换页 / 剪辑页 / 批量的隐藏镜像状态与 `use_gpu` 同步；页面内不再显示 GPU 复选框；
- **智能代理**：1440p/8s 素材先以 vf 720p 播放，后台生成代理（`tmp/proxy/*.mp4`，约 2MB）；**播放中代理就绪 → 立即切到代理并继续播放**（保持播放进度 / 计时器），原片导出路径不变；
- 导出帧精确（首帧 SSIM 0.96 vs 源 10.5s 参考帧）、裁剪+旋转导出尺寸 200×400；
- 真实 694s 样片加载：`mpv duration` 与 ffprobe 一致、163 个关键帧、音轨列表正确；
- 高级导出：变速 1.25× + hqdn3d + 文字水印 + 裁剪 1280×720 + 分段 2s → 3 段，
  每段 `1280x720`、总时长 `4.85s ≈ 6s / 1.25`；图片/视频水印、封面、元数据、
  字幕烧录/内嵌字幕抽取、响度+静音切除、分段导出均通过真实 FFmpeg 9.1 执行验证。
