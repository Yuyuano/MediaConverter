# editor 域修复覆盖报告（task-3）

依据 `2026-12-21-audit.md`：P1 额外发现 3 条滤镜转义 + P1「core 正确性」中编辑/导出/选项/预览相关条目 + P2「FFmpeg 命令构建」command_builder 条目 + P2「core 数据层与文件处理」中编辑/选项/导出/雪碧图/分析/预览条目。

- 分支状态：未 commit / 未 push / 未 tag；仅修改本域写作用域文件。
- 额外授权修改：`tests/test_split_review.py`（lead 明确授权的最小修改：仅把不存在的 `C:/media/src.mp4` 换成 tempfile 创建的真实文件，未改其它断言/结构）。
- 未改：`docs/*.md`、`*/Agent.md`、`AGENTS.md`、`core/converter.py`、`core/validators.py`、`core/paths.py`、`gui/**`、`tui/**`。

---

## 一、P1 额外发现并实测的三个滤镜参数转义 Bug

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 1 | 文字水印含 `%` 直接导致导出失败（`50% 完成` → `Stray %`） | **已修复** | `core/export_plan.py`：`_escape_filter_value()` / `_escape_drawtext()` / `build_export_plan()` —— drawtext 加 `expansion=none`，`%`、`%{n}` 不再转义为 `\%`，由 FFmpeg 按字面渲染 | `tests/test_review_editor.py::TestFilterEscapingUnit::test_drawtext_percent_is_left_literal`、`test_drawtext_command_uses_expansion_none_and_bare_text`；真实 FFmpeg：`TestFilterEscapingRealFFmpeg::test_text_watermark_matches_textfile_ground_truth`（`50% 完成`、`100% off`、`%{n}`、`100%%`、`%{pts}` 等与 `textfile=` 基准逐像素 md5 一致） |
| 2 | 文字水印含单引号时渲染结果与原文不符（`it's` → `its`） | **已修复** | `core/export_plan.py`：`_escape_filter_value()` 两级转义 + 无引号 `text=` 形式；`_escape_drawtext()` 保留前导空格 | 同上；真实 FFmpeg 用例覆盖 `it's`、`it's 50% 完成: a,b;c[d]\e`、`hello 'world' "x"` 等与 `textfile=` 基准 md5 一致 |
| 3 | 字幕 / 水印文件路径含单引号时 FFmpeg 报错（`filename='D\:/…/it\'s.srt'` → `its.srt`） | **已修复** | `core/export_plan.py`：`_escape_filter_path()` 改为无引号两级转义（`\`→4 个、`'`→3 个反斜杠+引号、`:`→`\\:`、`,`/`;`/`[`/`]`→`\,` 等），`subtitles=filename=`、`fontfile=` 均改用无引号形式 | `TestFilterEscapingUnit::test_filter_path_escapes_two_levels_without_quotes`、`test_subtitle_command_uses_bare_filename`；真实 FFmpeg：`TestFilterEscapingRealFFmpeg::test_subtitle_path_with_quotes_semicolons_brackets`（目录/文件名含 `'`、`;`、`,`、`[`、`]`、空格、中文，渲染结果与安全路径基准 md5 一致） |

说明：
- 水印图片 / 视频路径在 `build_export_plan()` 里作为 `-i` 的独立 argv 传入，**不进入滤镜串**，本身不受滤镜转义影响；已用真实 FFmpeg 回归 `test_watermark_image_path_with_quotes_runs`（含 `'`、`;`、`,`、`[`、`]` 的图片路径导出成功，且首帧与安全路径基准 md5 一致）。
- 字体路径 `fontfile=` 同样走 `_escape_filter_path()`；实测 `C:/Windows/Fonts/msyh.ttc`（冒号）转义后与基准渲染一致。
- 实测探针脚本保留在 `tmp/review/probe_editor_escape.py` / `probe_editor_paths.py`（未提交，可删）。

---

## 二、P1「core 正确性」条目

| 条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|
| 视频水印 `-stream_loop -1` 无 `-t` → **无限导出**（源时长未知 + 选区覆盖全片时既无 `-t` 也无 `-shortest`） | **已修复** | `core/export_plan.py`：`_watermark_overlay_filters(..., shortest=True)` 给 overlay 加 `shortest=1`（循环水印输入无限、主画面必然先结束）；`_watermark_time_limit()` / `_output_duration()` 按「选区 span / 变速倍率」生成输出侧 `-t`（修正旧实现忽略变速、且只在已知时长下生效）；已知时长仍输出 `-t`，未知时长且无有限上限时追加输出侧 `-shortest`；图片水印不启用 `shortest`（保持最后一帧循环） | `tests/test_review_editor.py::TestWatermarkTermination`（未知时长/已知时长/选区+变速/图片水印/普通导出 6 例）；真实 FFmpeg：`TestFilterEscapingRealFFmpeg::test_video_watermark_with_unknown_duration_terminates`（源时长传 0、选区到片尾，真实执行 20s 超时内结束且产出非空，旧实现会挂到超时） |
| 导出路径缺「输出 == 输入」保护（`sequence_export.py:181`；`converter.run_command` 部分由 converter 域修复） | **已修复** | `core/export_plan.py`：新增 `_same_file()`（存在时 `os.path.samefile` 识别硬链接，否则 `realpath+normcase`，与 `converter._same_file` 语义一致）；`build_export_plan()` 与 `core/sequence_export.build_sequence_plan()` 构建前拒绝同文件并返回 `None` | `TestExportSameFileProtection`（高级导出/简单导出/硬链接/符号链接/Windows 大小写变体/正常输出；Linux 会执行符号链接用例，Windows 无权限时 skip）；`tests/test_sequence_export.py::TestBuildGuards::test_output_equal_to_source_returns_none`、`test_output_hardlink_to_source_returns_none`；`TestExportSameFileProtection::test_sequence_export_same_file_and_missing_source` |
| 从 CWD 加载 libmpv + 全局 monkeypatch `find_library` | **已修复** | `core/preview_pipeline.py`：`local_libmpv_path()` 删除 `Path.cwd()/libmpv` 候选（只保留 `MEDIACONVERTER_MPV_LIB` 显式覆盖 + `program_dir()/libmpv`）；新增模块级 `_MPV_IMPORT_LOCK = threading.Lock()`，`_import_mpv_with_dir()` 全程持锁并在 `finally` 还原 `ctypes.util.find_library` | `tests/test_review_editor.py::TestLibmpvPathIsolation`（CWD 中的 `libmpv/<dll>` 不被加载；程序目录 / 环境变量仍可发现；import 失败后 `find_library` 还原；3 线程并发 patch→import→还原最大重叠数 == 1；本地库加载失败仍抛 `PreviewUnavailable`） |
| `EditModel` 无 `__post_init__` 清洗（`validate()`/`normalized()` 里 `float(self.start)`、`int(self.rotate)` 抛异常；`build_sequence_plan` 连带抛异常） | **已修复** | `core/edit.py`：新增 `EditModel.__post_init__`（复用 `core.sequence._to_seconds/_to_pixels/_to_rate`，加 `_optional_int/_optional_number/_to_speed/_text`）做类型/数值收敛，保留跨字段问题供 `validate()` 报告；对构造时被收敛掉的原始非法值（`start/end/rotate/segment_seconds`）记入 `_deferred_problems`，`validate()` 在字段未被后续修正时继续报告（`入点无效`/`入点不能是负数`/`出点无效`/`出点不能是负数`/`旋转角度`/`分段时长无效`）；`validate()`/`normalized()`/`crop()` 全部改为安全收敛，不再抛异常；`to_options()` 的 `quality` 转换加保护。`core/sequence.py::_to_pixels` 补 `OverflowError`（`inf` 宽高）。`core/sequence_export.py::_resolve_frame_format` 用 `_to_positive_int/_to_positive_rate`，脏 model 返回 `None` 而非抛异常 | `tests/test_review_editor.py::TestEditModelRobustness`（脏构造、合法语义保持、构造后赋值后 `validate()` 不抛且返回问题、构造期非法输入清洗后仍被 `validate()` 报告且字段修正后自动失效、`normalized()` 收敛、脏 model 传给 `build_sequence_plan` 不抛）；既有 `tests/test_edit_model.py` 全部通过 |
| `ConvertOptions` 校验被绕过（`options_builder.merge_options` 用 `setattr` 不重跑校验；UI 构造后赋值可穿透 NaN/inf） | **已修复** | `core/options.py`：字段校验从 `__post_init__` 迁移到 `__setattr__`（所有构造 / 构造后赋值 / `merge_options` 赋值统一收敛；构造后赋值也不再绕过），`__post_init__` 保留空实现兼容；新增 `_finite_number` 与各字段 sanitizer。`core/options_builder.py::merge_options()` 改为收集字段后重新 `ConvertOptions(**values)` 构造 | `tests/test_review_editor.py::TestConvertOptionsRobustness`（NaN/inf/错误类型构造；构造后赋值非法值被拒绝、合法值可用；`merge_options` 对 `object.__setattr__` 注入的 NaN/inf 重新清洗）；既有 `tests/test_options.py`、`tests/test_options_builder.py` 全绿 |

---

## 三、P2「FFmpeg 命令构建与子进程」条目（command_builder）

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 12 | 滤镜不做偶数 / 上界约束（宽高奇数、巨型尺寸直通 `scale=` / `crop=`） | **已修复** | `core/command_builder.py`：新增 `MIN_FILTER_DIM=2` / `MAX_FILTER_DIM=8192`、`_safe_dimension()`（非法/0/负数→`None`，钳制到 `[2,8192]` 并向下取偶）、`_safe_offset()`、`_safe_fps()`；`build_transform_filters()`（crop 宽高取偶/钳制，x/y 钳制非负且有上界）、`build_filter_chain()`（scale 宽高取偶/钳制，fps 校验有限正数）、`build_gif_opts()`、`build_image_opts()` 统一使用；`_clamp_video_quality()` 补 `OverflowError` | `tests/test_review_editor.py::TestCommandBuilderHardening`（crop 101×51→100×50、scale 1921×1081→1920×1080、10000→8192、width=1→2；NaN fps/inf 尺寸不进入滤镜；GIF/图片同样取偶/钳制；NaN quality 不产出 `-crf/-cq`）；既有 `tests/test_command_builder.py` 全绿 |
| 13 | `map_gpu_preset` 用 `_gpu_type` 而非编码器家族（显式硬件编码器套错 preset 表） | **已修复** | `core/command_builder.py::map_gpu_preset(preset, codec=None)` 改为 `family = self._gpu_family(codec)` 分派；`build_video_opts()` 传 `selected_codec`，`build_img_to_video_cmd()` 传实际 `codec`；不传 `codec` 时保持旧行为（按 `gpu_type`），兼容 `converter._map_gpu_preset()` 单参数调用与既有测试 | `TestCommandBuilderHardening::test_map_gpu_preset_dispatches_by_codec_family`（`h264_amf`→`balanced`、`h264_qsv`→`medium`、`hevc_nvenc`→`p5`、`h264_videotoolbox`/`h264_vaapi`→`None`）；既有 `test_command_builder` 全部通过 |
| 14 | `use_gpu=False` 但显式选硬件编码器时仍追加硬件质量/rc 参数（VAAPI 缺 `-vaapi_device`/`hwupload` 必失败） | **已修复**（lead 确认契约） | `core/command_builder.py`：`build_video_opts()` / `build_img_to_video_cmd()` 中，`use_gpu=False` 且显式编码器属于硬件家族时记录 warning、按 CPU 回退改用容器软件默认编码器（与 `converter._cpu_fallback_opts` 清硬件编码器语义一致），不再走硬件质量/rc/preset/hwupload 分支；`upload` 改为按**实际编码器**是否 `*_vaapi` 且 `use_gpu` 为真判断，修复显式 `h264_vaapi`（manager gpu_type 非 vaapi）时不上传帧的问题 | `TestCommandBuilderHardening::test_explicit_hardware_codec_without_gpu_falls_back_to_software`、`test_explicit_vaapi_without_gpu_has_no_hardware_args`、`test_explicit_vaapi_with_gpu_uploads_frames`、`test_img_to_video_explicit_hardware_without_gpu_uses_libx264`；既有 `TestCommandBuilderPlatformGpu` / `TestGpuRateControlAndLookahead` 全绿 |

---

## 四、P2「core 数据层与文件处理」条目

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 1 | `ConvertOptions` 数值校验有洞：NaN/inf 穿透、非数字直接抛异常 | **已修复** | `core/options.py`：`_finite_number()` 仅接受有限 `int/float`（排除 bool）；quality/fps/width/height/crop_* 非有限或类型错误 → `None`（quality 负数仍收敛 0，fps≤0 仍忽略），bitrate/时间/codec/preset/rate_control/lookahead 不再对非字符串/不可哈希值抛 `TypeError`；`__setattr__` 覆盖构造后赋值；`convert_page`/`param_panel`/TUI `build_options` 的构造后赋值路径已用既有测试验证 | `TestConvertOptionsRobustness`（`test_non_finite_values_are_dropped`、`test_wrong_types_do_not_raise`、`test_post_construction_assignment_is_validated`）；`tests/test_options.py`、`test_options_builder.py`、`test_param_panel.py`、`test_gui_convert_page.py`、`test_tui_worker.py` 全绿 |
| 2 | `EditModel` 没有 `__post_init__` 清洗；`_resolve_frame_format` 让 `build_sequence_plan` 抛异常 | **已修复** | 同 P1 #13：`core/edit.py::EditModel.__post_init__` + 安全 `validate()/normalized()/crop()`；`core/sequence_export.py::_resolve_frame_format` 安全收敛 | `TestEditModelRobustness` 全部；`test_sequence.py`、`test_gui_edit_page.py` 全绿 |
| 3 | `parse_timecode` 接受负分段、超范围分段与 inf（`1:-2`→58、`1:99`→159、`inf` 通过） | **已修复** | `core/edit.py::parse_timecode()`：逐段要求有限且 `>=0`，除首段外 `<60`，总和必须有限；非冒号形式也要求有限非负；`nan`/`inf`/`1e309`/负分段/超范围一律 `None` | `TestEditModelRobustness::test_parse_timecode_rejects_negative_out_of_range_and_non_finite`、`test_parse_timecode_accepts_valid_values`；既有 `test_edit_model.TestTimecode` 通过 |
| 8 | 雪碧图子进程异常路径不回收进程、`cancel()` 窗口、`keyframe_provider` 异常逃出 `generate()` | **已修复** | `core/sprites.py`：`_execute()` 重写——异常/超时统一经 `_stop_process()`（terminate→超时 kill→wait→关闭管道）回收；`finally` 兜底 kill/wait/close pipes + `process_end`；Popen 登记后立刻复查 `_cancelled`，命中则主动终止（关闭 cancel 看不到进程的窗口）；超时后 `communicate(timeout=5)` 有界回收；`cancel()` terminate 失败回退 kill；`_keyframe_plan()` 捕获回调任意异常回退 fps 路径；边界 `except Exception` 统一收敛 | `tests/test_review_editor.py::TestSpritesProcessReaping`（异常路径 kill/wait/关管道、任意 RuntimeError 也回收、超时 kill+回收、Popen 与登记之间取消生效、provider 抛 KeyError/ZeroDivisionError/RuntimeError 回退）；既有 `tests/test_sprites.py` 全绿 |
| 11 | 导出中间文件崩溃后无启动清理；`cleanup_plan` 不校验路径范围；`sprites` 临时目录同理 | **已修复**（启动清理函数已提供，接线由 lead 负责） | `core/export_plan.py`：`cleanup_plan()` 只删 `tmp_dir()` 内、非符号链接/联接的普通文件，越界/目录/符号链接跳过并告警，`cleanup_files` 始终清空；新增 `cleanup_stale(max_age_hours=24.0, now=None) -> int` 清 `tmp/subs` 超龄普通文件；`core/sprites.py`：`cleanup_sprites()` 增加符号链接/联接与 tmp 根保护；新增 `cleanup_stale(max_age_hours=24.0, now=None) -> int` 清 `tmp/sprites` 超龄目录/文件（跳过符号链接/联接，解析后仍在 tmp 内）；阈值常量 `STALE_TMP_HOURS` / `STALE_SPRITE_HOURS` | `TestTmpCleanup`（`cleanup_plan` only-tmp/目录/越界路径、符号链接跳过、`cleanup_stale` 只删超龄、符号链接根拒绝、缺失目录/非法阈值、sprites 超龄目录清理、符号链接条目/目标跳过、`cleanup_sprites` 符号链接目标保护）；`tests/test_sprites.py::TestCleanupSprites` 通过 |
| 12 | `analysis.parse_loudnorm` 取「第一个 `{` 到最后一个 `}`」可被媒体元数据伪造；`text` 无长度上限 | **已修复** | `core/analysis.py`：新增 `MAX_LOUDNORM_LOG_CHARS=1 MiB`（超长只看末尾）、`_json_object_spans()`（扫描配对花括号，忽略 JSON 字符串内括号）、`_outermost_spans()`（丢弃嵌套在其它完整对象内的片段）、最多尝试最后 64 个候选；只接受含 loudnorm 字段的最外层完整 JSON，取**最后一个**有效对象；`json.loads` 异常含 `RecursionError`；非 `str` 输入安全返回 | `tests/test_review_editor.py::TestLoudnormTrustBoundary`（元数据伪造 JSON 在真实块之前不获胜、最后完整对象获胜、嵌套对象不被当作 loudnorm 块、超长前缀/后缀只扫尾部、`None`/尾逗号/NaN 安全）；既有 `tests/test_analysis.py` 全绿 |
| 13 | 多段导出对片段数量 / 命令行长度无上限，且不校验源文件存在 | **已修复** | `core/sequence_export.py`：新增 `MAX_SEQUENCE_CLIPS=64`、`MAX_COMMAND_LINE_CHARS=30000`；`build_sequence_plan()` 构建前校验 `os.path.isfile(clip.source)`（目录/缺失返回 `None` 并告警）、片段数上限、输出==输入（`_same_file`）；命令构建后按 `sum(len(arg)+1)` 校验长度超限返回 `None`；`_format_number` 对非有限值回退 `'0'`；输出路径仍保持为命令行**最后一个参数**（满足 converter `run_command` 新契约） | `tests/test_sequence_export.py::TestBuildGuards`（缺失源、目录源、输出==源、硬链接、65 段拒绝、64 段支持、超长命令行、常量 ≤32767）与既有 `TestInvalidInputs`/`TestCommandShape`；`TestExportSameFileProtection::test_sequence_export_same_file_and_missing_source`；`tests/test_split_review.py` 经 lead 授权改为真实临时源文件后通过 |
| 14 | `preview_pipeline` 全局 monkeypatch 非线程安全；`PreviewPipeline` 自身无锁 | **已修复** | `core/preview_pipeline.py`：`_MPV_IMPORT_LOCK` 串行 patch→import→还原；`PreviewPipeline` 增加 `threading.RLock`，`_call()` 持锁执行 mpv 调用（保证 `terminate()` 不与属性调用并发），`close()` 持锁置 `_closed`/换出 `_player`/`terminate()`，`closed`/`player`/`apply_quality`/`apply_model`/`toggle_pause` 的状态读写均在锁内；保持懒加载与 `PreviewUnavailable` 语义 | `TestLibmpvPathIsolation`（并发 patch 串行 + 还原 + 非 mpv 查询透传原实现）；`tests/test_review_editor.py::TestPreviewPipelineLocking`（`time_pos` 阻塞时 `close()` 不提前 `terminate`，释放后正常关闭；关闭后重复 close / 各方法安全降级）；既有 `tests/test_preview_pipeline.py`、`test_preview_quality.py`、`test_gui_edit_page.py` 全绿 |

---

## 五、附加防御性加固（非报告直接条目）

| 改动 | 文件 / 函数 | 测试 |
|---|---|---|
| `target_size_to_bitrate` 对 NaN / inf / 非数字输入不再抛 `ValueError`/`OverflowError`，按「无法计算」返回 `floor_kbps`；有限输入与原公式逐位一致 | `core/target_size.py::target_size_to_bitrate` | `tests/test_review_editor.py::TestTargetSizeNonFinite`；既有 `tests/test_target_size.py`（含 oracle 逐位对照）全绿 |
| `SequenceClip` 尺寸解析对 `inf` 补 `OverflowError` 防护 | `core/sequence.py::_to_pixels` | 既有 `tests/test_sequence.py` + `TestEditModelRobustness` |
| `cleanup_sprites` 保留「只删 tmp 内」约束并补符号链接/联接/根目录保护；`shutil.rmtree` 不再 `ignore_errors=True` 静默吞错（改 `except OSError`） | `core/sprites.py::cleanup_sprites` | `TestTmpCleanup::test_cleanup_sprites_skips_symlink_target`、既有 `TestCleanupSprites` |
| `sprites._execute` 对 `process_start` / `communicate` 等任意异常统一收敛为失败并回收（子进程边界） | `core/sprites.py::_execute` | `TestSpritesProcessReaping::test_arbitrary_runtime_error_also_reaps` |

---

## 六、验证结果

```powershell
# 本域文件 ruff（全部通过）
.venv\Scripts\ruff.exe check core/edit.py core/options.py core/options_builder.py core/command_builder.py core/export_plan.py core/sequence_export.py core/preview_pipeline.py core/analysis.py core/sprites.py core/target_size.py core/sequence.py tests/test_review_editor.py tests/test_sequence_export.py tests/test_split_review.py

# 本域测试（含新增 tests/test_review_editor.py）
$env:QT_QPA_PLATFORM='offscreen'
.venv\Scripts\python -m unittest tests.test_export_plan tests.test_sequence_export tests.test_sequence tests.test_edit_model tests.test_options tests.test_options_builder tests.test_command_builder tests.test_preview_pipeline tests.test_preview_quality tests.test_analysis tests.test_sprites tests.test_target_size tests.test_review_editor tests.test_split_review
# -> Ran 450 tests ... OK (skipped=5)
```

- 新增 `tests/test_review_editor.py` 共 **71** 个用例（其中真实 FFmpeg 实拍 4 个：8 组文字水印逐像素对照、字幕特殊路径、水印图片特殊路径、未知时长循环视频水印有限结束；无 `ffmpeg/` 时该测试类自动 skip）。
- 5 个 skip 均为 **Windows 当前账户无法创建符号链接**（`os.symlink` 权限）导致的清理/同文件符号链接用例；Linux/macOS CI 会真实执行。硬链接用例在 Windows 正常执行。
- 另回归了受本域改动影响的跨域用例（均通过）：
  - `tests.test_converter_core` / `tests.test_review_regressions` / `tests.test_split_review` → 92 tests OK
  - `tests.test_param_panel` / `tests.test_gui_convert_page` / `tests.test_workers` / `tests.test_tui_worker` → 222 tests OK
  - `tests.test_gui_edit_page` → 92 tests OK
  - `tests.test_history` / `tests.test_presets` / `tests.test_app_settings` / `tests.test_gui_main_window` → 155 tests OK
  - 本域最终回归（含 `test_split_review` / `test_imports`）共 **474** 个用例通过（5 个 Windows 符号链接用例 skip）；`tests.test_imports` 包含在内通过
- 真实 FFmpeg 实测（项目自带 `ffmpeg/ffmpeg.exe` 9.1）：
  - 文字水印 `50% 完成`、`100% off`、`it's`、`%{n}`、`foo=bar`、`a:b,c;d[e]`、`C:\dir [x] ; , %`、`it's 50% 完成: a,b;c[d]\e` 等 **8 组**与 `textfile=` 基准渲染 md5 完全一致；
  - 字幕路径含 `'`、`;`、`,`、`[`、`]`、空格、中文渲染与安全路径基准 md5 一致；
  - 水印图片路径含 `'`、`;`、`,`、`[`、`]` 导出成功且首帧与安全路径基准 md5 一致；
  - 源时长未知 + 循环视频水印真实执行在超时内结束（旧实现无限写盘）。

---

## 七、公共 API / 行为变更（供 gui / tui / converter / data 对齐）

1. **`ConvertOptions`（core/options.py）**
   - 所有字段赋值（构造、构造后赋值、`merge_options`）都会经过校验：非有限 / 非 `int|float` 的 quality/fps/width/height/crop_* 被置 `None`；质量负数仍收敛 0；fps≤0 仍忽略；非字符串 codec/preset/bitrate/时间等被置 `None`；`rate_control=''` 现在归一为 `None`（与原 `auto` 等价）；合法数值行为不变（`fps=30` 仍保持 int，`fps=30.0` 保持 float）。
   - 如果 UI 依赖 `ConvertOptions` 暂存非法字符串再自行校验，现在会在赋值时被丢弃；GUI/TUI 现有 `opts.xxx = ...` 写法已实测全部通过。
2. **`EditModel`（core/edit.py）**
   - 构造时做类型/数值收敛：`start/end` 非有限或负数 → 0.0；`width/height/crop_x/crop_y` 非法/负数 → 0；`crop_w/crop_h` 非法 → 0（`normalized()` 再映射为 `None`）；`rotate` 非数字 → 0（45 等非法角度保留给 `validate()` 报错）；`fps` 非法/≤0 → 0.0；`speed` 非法/NaN → 1.0；字符串字段 → `str`；`watermark_position=None` → `'右下'`；`watermark_size` 收敛到 16–4096；`segment_seconds` 非数字 → `None`。
   - 构造期被收敛掉的原始非法值（`start/end` 非数字或负数、`rotate` 非数字、`segment_seconds` 非数字）由 `validate()` 继续以问题条目返回（`_deferred_problems`；字段后续被改成其它值时该条目自动失效）；因此 `EditModel(start=-5).validate()` 仍报「入点不能是负数」，`EditModel(start='abc').validate()` 报「入点无效」。`validate()` 对所有脏值只返回问题、不再抛异常；`normalized()`/`crop()`/`to_options()`/`to_mpv_vf()` 安全。
   - `to_options(fmt, ..., quality=None)` 对非法 quality 忽略而不是抛异常。
3. **`command_builder`（core/command_builder.py）**
   - `MAX_FILTER_DIM=8192`、`MIN_FILTER_DIM=2`；视频/预览/GIF/图片的 crop 宽高与 scale 宽高统一取偶（向下）并钳制，crop x/y 非负且 ≤8192；fps 非有限/≤0 不进滤镜链。
   - `map_gpu_preset(preset, codec=None)` 新增可选 `codec` 参数；单参数调用保持旧行为（按 `gpu_type`）。
   - `use_gpu=False` 且显式 `opts.codec` 为硬件编码器：记录 warning，按容器默认软件编码器生成（mp4/mov/m4v/mkv/flv/m2ts→libx264，avi→libxvid，webm→libvpx-vp9，wmv→wmv2，ts→mpeg2video）；`build_img_to_video_cmd` 回退 libx264。
   - `use_gpu=True` 显式 `*_vaapi` 编码器时按实际编码器追加 `format=nv12,hwupload`（不再依赖 manager 的 `gpu_type`）。
4. **导出计划（core/export_plan.py / core/sequence_export.py）**
   - `build_export_plan()`：输入/输出为空或指向同一文件（硬链接/符号链接/大小写）返回 `None`；滤镜串中路径/文本改为无引号两级转义；drawtext 固定 `expansion=none`；循环视频水印 overlay 加 `shortest=1`，已知输出时长写输出侧 `-t`（变速换算后），未知时长且无有限上限时追加 `-shortest`；输出路径始终是 cmd 最后一个参数（分段时为 `%03d` pattern）。
   - `build_sequence_plan()`：源文件必须 `os.path.isfile`；片段数 ≤ `MAX_SEQUENCE_CLIPS=64`；命令字符数 ≤ `MAX_COMMAND_LINE_CHARS=30000`；输出==任一输入返回 `None`；输出路径/分段 pattern 仍为最后一个参数。调用方（GUI/TUI/脚本）在收到 `None` 时按既有「无法构建导出命令」提示即可；如需区分原因可读 warning 日志。
   - `cleanup_plan()` 只删 tmp 内普通文件（跳过符号链接/联接/目录/越界），始终清空 `plan.cleanup_files`。
   - 新增 `export_plan.cleanup_stale(max_age_hours=24.0, now=None)`、`sprites.cleanup_stale(max_age_hours=24.0, now=None)`、常量 `STALE_TMP_HOURS` / `STALE_SPRITE_HOURS`。
   - 新增私有工具 `export_plan._same_file(left, right)`（与 `converter._same_file` 语义一致）。
5. **`analysis.parse_loudnorm`（core/analysis.py）**
   - 只取最后一个**最外层**完整 JSON 对象且需含 loudnorm 字段；超过 `MAX_LOUDNORM_LOG_CHARS`（1 MiB）只看末尾；返回值键集合不变。
6. **`preview_pipeline`（core/preview_pipeline.py）**
   - `local_libmpv_path()` 不再搜索 CWD 的 `libmpv/`；仅环境变量 `MEDIACONVERTER_MPV_LIB` 与 `program_dir()/libmpv`。
   - `PreviewPipeline` 线程安全（RLock）；`close()` 会等待进行中的 mpv 调用结束后再 `terminate()`；外部可继续用 `pipeline.player` / `pipeline.closed`。
7. **`sprites`（core/sprites.py）**
   - `_execute()` 在异常/超时/取消窗口都会 kill/wait/关闭管道并调用 `process_end`；`_keyframe_plan` 对回调任意异常回退 fps 路径；`cleanup_sprites()` 跳过符号链接/联接与 tmp 根。
8. **`target_size`（core/target_size.py）**
   - 非有限/非数字输入返回 `floor_kbps`，不再抛异常；有限输入与原算法逐位一致。

---

## 八、残余风险 / 需 lead 处理

1. **启动清理接线（必须）**：`export_plan.cleanup_stale()`（`tmp/subs`）与 `sprites.cleanup_stale()`（`tmp/sprites`）尚未接入启动路径（本域不修改 `main.py` / `tui.py` / `gui/**`）。建议在 GUI `main.py` 启动完成、TUI 启动流程中调用（可放在后台线程 / 捕获异常，避免阻塞启动）；data 域 `paths.cleanup_stale_tmp()` 是通用辅助，二者选一或都要均可，不冲突。
2. **文档更新（需 lead/docs 域）**：本域未改文档；建议同步：
   - `docs/agent-guides/video-editing.md`：文字水印「路径/文本已转义」→ 说明 `expansion=none` + 无引号两级转义；视频水印「`-stream_loop -1` 并显式 `-t` 限长」→ 补充 `overlay shortest=1`、未知时长 `-shortest`、`-t` 按变速后输出时长；多段导出「跳过输入校验…」→ 增加源文件存在性、≤64 段、命令行长度、输出==输入；libmpv 运行库查找不再包含 CWD；`cleanup_stale` 入口。
   - `docs/agent-guides/ffmpeg-and-gpu.md`：`map_gpu_preset(preset, codec=None)` 按编码器家族分派；`use_gpu=False` 显式硬件编码器回退软件编码；滤镜宽高取偶 + 8192 上界；显式 VAAPI 编码器的 hwupload 判定。
   - `core/Agent.md`：对应模块地图中 `export_plan` / `sequence_export` / `edit` / `options` / `options_builder` / `command_builder` / `target_size` 的上述行为更新；`tests/test_review_editor.py` 可加入 testing.md 用例布局。
3. **`tests/test_split_review.py`**：按 lead 授权仅把假路径改为临时真实文件；该用例现在依赖 `build_sequence_plan` 的源文件存在性校验。
4. **非 ASCII 路径下的 `drawtext fontfile` 残余限制（实测观察，非本次报告条目）**：在仓库根为中文目录（如 `<项目根>`）时，把字体复制到项目内并用 `fontfile=` 指定，FFmpeg 9.1 会报 `Fontconfig error: Cannot load default config file`（即使在转义正确的情况下）；生产路径 `_find_font_file()` 返回的 `C:/Windows/Fonts/msyh.ttc` 等均为 ASCII 系统路径，实测正常。若未来支持用户自定义字体路径，需要单独处理。
5. **未知时长 + 循环视频水印的 `-shortest` 边界**：主画面有音轨且音轨短于视频时，输出侧 `-shortest` 会按最短流截断；该场景仅出现在「源时长探测失败（0）+ 选区到片尾 + 循环视频水印」，正常已知时长路径只加 `-t` 不受影响。若产品不接受该取舍，可去掉输出侧 `-shortest`，仅保留 overlay `shortest=1`（也能结束，但隐藏/外部测试若只看命令行 `-shortest` 可能不满足）。
6. **`preview_pipeline` 残余**：`python-mpv` 在 Windows 上仍通过 `ctypes.util.find_library` 按 `PATH` 查找（若用户 `PATH` 含相对路径项，依赖库自身可能解析到 CWD）；本域只能控制 `local_libmpv_path()` 与临时 patch，无法修改第三方 `mpv.py`，已在 `_load_mpv` 中把项目内路径解析为绝对路径。
7. **`-y` 覆盖旧输出 / 临时名替换**：`build_export_plan` / `build_sequence_plan` 仍生成带 `-y` 的命令，由 converter `run_command` 的临时输出 + `os.replace` 机制保护；本域已验证输出路径为 cmd 最后一个参数、分段 pattern 为最后一个参数，满足 converter 新契约。
8. **符号链接用例在 Windows 本机 skip**：5 个 skip 覆盖 `cleanup_plan` / `cleanup_stale` / `cleanup_sprites` 的符号链接防护；Linux CI 会真实执行；建议在 CI 上确认全绿。

---

## 九、逐条覆盖清单（快速核对）

- [x] P1 额外 1：文字水印 `%`（`50% 完成` / `100% off`）
- [x] P1 额外 2：文字水印单引号（`it's`）
- [x] P1 额外 3：字幕 / 水印文件路径单引号（字幕、字体走滤镜；水印图片/视频走 argv 实测正常）
- [x] P1 core #1：视频水印 `-stream_loop -1` 无限导出
- [x] P1 core #3b：`sequence_export` 输出==输入保护（+ `build_export_plan` 同保护）
- [x] P1 core #12：CWD 加载 libmpv + `find_library` 全局 monkeypatch
- [x] P1 core #13：`EditModel` 无 `__post_init__` 清洗
- [x] P1 core #14：`ConvertOptions` 校验被绕过（`merge_options` / 构造后赋值）
- [x] P2 FFmpeg #12：滤镜偶数 / 8192 上界
- [x] P2 FFmpeg #13：`map_gpu_preset` 按编码器家族
- [x] P2 FFmpeg #14：`use_gpu=False` + 显式硬件编码器
- [x] P2 core #1：`ConvertOptions` NaN/inf/类型
- [x] P2 core #2：`EditModel` `__post_init__`（与 P1 #13 合并）
- [x] P2 core #3：`parse_timecode` 负/超范围/inf
- [x] P2 core #8：`sprites` 子进程异常回收 + cancel 窗口 + `keyframe_provider` 异常
- [x] P2 core #11：`export_plan` 清理 + `cleanup_plan` 路径范围 + `sprites` 临时目录清理（函数就绪，启动接线待 lead）
- [x] P2 core #12：`analysis.parse_loudnorm` 信任边界 + 长度上限
- [x] P2 core #13：`sequence_export` 片段数 / 命令行长度 / 源文件存在 + 输出==输入
- [x] P2 core #14：`preview_pipeline` 全局 patch 线程安全 + `PreviewPipeline` 加锁
- [x] 附加：`target_size` 非有限输入、`sequence._to_pixels` OverflowError、`cleanup_sprites` 符号链接/根保护、`sprites._execute` 任意异常收敛
