# 更新日志

MediaConverter 的版本变更记录。版本号与 `core/constants.py` 的 `APP_VERSION` 保持同一序列，发版时同步更新 `APP_VERSION`。

> 本文件自 v5.4 起开始记录；更早版本的变更请参考 README 的版本更新摘要。

## v5.7.9（2026-12-27）

独立审计与 backlog 收敛后的修复版本，重点修复输出判定、自检副作用与数据一致性边界，并固化类型/静态检查门禁。

### 数据安全与转换正确性

- **rc=0 空输出必须失败**：FFmpeg 返回码 0 但未生成临时输出或未生成任何分段文件时，不再显示“转换成功”、不写历史、不覆盖旧成品；输出大小读取失败同样判失败。
- **分段导出只上报本次产物**：`run_command` 新增向后兼容的 `segments_out`，`EditExportWorker` 改用本次真正改名的分段列表，不再用目录 glob 把上次残留分段混入本次结果；失败时列表保持为空。
- **预设类型收敛**：`options_to_dict` / `ParamPanel.apply_options` 对字段做类型收敛（复用 `core.options.sanitize_option_value`），畸形 JSON 的字符串/浮点不再触发 Qt `TypeError`；空串字段不下发，`0`/`False` 等合法值保留。
- 旋转角度常量统一在 `core/options.py`，`core/edit.py` 复用；补充合法/非法角度回归。

### 自检与更新

- **GUI/TUI 自检零副作用**：GUI 自检使用 `ThemeManager(isolated=True)` 内存渲染并校验 SVG，不读写 `history/`；TUI 把 `MC_TUI_SMOKE` 门控提前到日志安装与启动清理之前，`MediaConverterTUI(smoke=True)` 不创建转换器/历史/预设/更新状态；自检不再创建或删除用户数据。
- **GUI 更新包哈希移出 UI 线程**：下载 worker 在后台计算整包 SHA256 并随 `downloaded` 信号回传；GUI/TUI 立即更新时跳过 Python 侧重复哈希，安装前仍由更新器脚本 `Get-FileHash` 复核（保持 fail-closed）。
- 导出预设提示与历史表格 tooltip 统一转义用户可控文本，避免 Qt AutoText 解析 `<...>` 富文本。

### 平台兼容与依赖

- winget 启动参数统一经 `core/platform_compat.no_window_new_process_group_kwargs()`，业务层不再直接拼 `CREATE_NEW_PROCESS_GROUP`。
- 开发依赖新增 `mypy==2.5.0`，`requirements.lock` 更新为 27 包 / 342 条哈希；`gen_requirements_lock.py --check-direct` 增加直接依赖清单校验，可拦截“删除直接依赖但未更新 lock”的漂移。
- `ruff.toml` 启用 `F401/F841` 全仓检查（清理生产 18 处、测试 34 处未使用导入/变量）；CI 的 `lint` job 增加 `mypy`（`core` + 6 个脚本），`release.yml` 测试闸门同样执行 mypy。
- 文档与工作流同步（`AGENTS.md`、`docs/CONTRIBUTING.md`、`docs/agent-guides/*`）；macOS 发版继续暂停，本版发布 Windows（4 zip + 4 setup）与 Linux（2 tar.gz + AppImage）。

### 测试

- 全量 **2576 个用例通过**（`QT_QPA_PLATFORM=offscreen`，skipped=20），`ruff check .` 与 `mypy` 通过；补充空输出、预设畸形值、分段复用、GUI 更新哈希后台线程、自检零副作用、平台 helper 调用、旋转常量、依赖锁离线校验等回归。

## v5.7.8（2026-12-25）

全面审查（代码 / 文档 / 仓库卫生 / UI 排版）后的修复版本。

### 数据安全与转换正确性

- **修复空输出覆盖成品（严重）**：FFmpeg 在「没有编码任何帧」时（起始时间超过时长、时长为 0、滤镜无输出）仍以返回码 0 退出，只写一个容器头（MP4 实测 262 字节）。旧版会把这个空壳原子替换到输出路径，覆盖用户既有成品并显示「转换成功: 0.00 MB」；现在按 stderr 的 `Output file is empty` 判为失败、保留原文件并给出明确原因。
- **`scale=-2` 偶数尺寸**：只指定宽或高时未指定的一边从 `-1` 改为 `-2`，避免 1000×998 这类源在缩放到 1280 时得到奇数 1277 而让 libx264/x265 直接失败（预览滤镜链同步生效）。
- **VAAPI 导出修复**：高级导出与多段导出自拼命令时补上 `-vaapi_device <render node>`（此前只有常规转换注入），修复 Linux VAAPI 下 `hwupload` 报「A hardware device reference is required」。
- **`run_command` 输出路径校验**：命令尾部输出参数与声明目标不一致时拒绝执行，不再绕过 `validate_output_path` 写到任意路径。
- **流复制容器白名单**：对 GIF / WEBM 等装不下源编码的容器开启「流复制」时直接拒绝并提示，而不是抛出难懂的封装错误。
- **替换音频丢参数告警**：替换音轨走 `-c:v copy` 时，若同时设置了裁剪 / 缩放 / 旋转 / 帧率 / 翻转，明确提示这些画面参数不会生效。
- **分段导出不再返回残留文件**：`split_segments` 改为只返回本次真正改名产出的分段，不再把上次遗留的 `part_009.mp4` 当成结果。

### 健壮性

- 损坏的 `history/ffmpeg.sha256`（非法 UTF-8）不再让 `init()` 崩溃（`UnicodeDecodeError` 未被捕获）。
- 更新器 `_as_float` 捕获 `OverflowError`：JSON 里的超大整数不再让 `check_for_update()` 抛异常，也不会让 `UpdateSettings.load()` 崩溃导致 GUI 无法启动。
- `ffprobe` JSON 顶层非对象时返回空列表，不再把 `AttributeError`/`TypeError` 抛给调用方。
- `file_lock` 的 deadline 改为在线程锁获取之后计算，避免线程锁争用时误报超时。
- 含 `=` 的普通文件名（如 `a=b.mp4`）不再被留成相对路径。
- 失败诊断优先级修正：奇数尺寸错误不再被误报成「编码器初始化失败」。
- `cropdetect` 超时随时长线性放宽（长片不再固定 30s 超时后静默返回「未检测到黑边」）。
- 多段导出目标宽高统一取偶数，避免 `pad` 报「Padded dimensions cannot be smaller」。
- `UpdateSettings.save()` 兼容孤立代理字符（`UnicodeError`）。
- 代理缓存 LRU 淘汰前复核 mtime，避免删掉刚被使用 / 刚原子发布的代理。
- 变速显式传 0 时报告错误，不再静默当成 1×。
- 智能压缩反推码率增加 200 Mbps 上限（极短时长 + 大目标不再生成 FFmpeg 拒绝的码率）。

### 界面

- **窗口最小宽度**：从 560 上调到 1040（与断点一致），剪辑页使用独立断点 `BP_STACK_EDIT=1140`；此前允许拖到页面装不下的宽度，整页被硬裁。
- **剪辑页窄窗口**：视频池与时间轴在堆叠态改为上下排列（原先各 260px 最小宽被挤到 220/220）；参数栏给出最小高度，入点/出点之后不再完全不可见；时间轴卡的长操作提示移入 tooltip，修复提示文字压住时间轴的重叠。
- **批量页**：解除对话框形态的 780×600 最小尺寸，「开始批量转换」按钮不再被切掉。
- **转换历史**：搜索框由固定 200px 改为可收缩，窄窗口不再与筛选下拉重叠。
- **可访问性**：浅色主题三级文字对比度 3.31:1 → 4.59:1（达到 WCAG AA）；剪辑页 `Space` 快捷键从全局改为只作用于预览画面，复选框空格键恢复正常；转换页补充显式 Tab 焦点顺序；侧栏宽度 208 → 232，标题不再被截断。
- **TUI**：进度条改为跟随容器宽度（此前 80×24 终端溢出右边界）；新增窄终端（< 90 列）侧栏收窄到 34 列；Footer 只展示高频按键，其余保留可用但不占位（此前 120 列也放不下）。

### 仓库与构建

- **发布包排除运行时残留**：`pack_release.py` 不再把产物目录里的 `history/`、`tmp/`、`*.log`、`.DS_Store`、`__pycache__` 打进 zip/tar.gz——这些文件可能含本机绝对路径与媒体文件名。
- `.gitignore`：收窄会误吞正常源码的 `*副本*` 规则；补 `*.app/`（macOS 构建产物）、`.coverage` / `htmlcov/` / `.mypy_cache/` / `.pytest_cache/`。
- 移除 TUI 四个模块 docstring 中写死的开发机绝对路径；`scripts/capture_screenshot.py` / `check_flash.py` 补充运行时数据根隔离。
- `docs.yml` 补 `concurrency` 与 `PYTHONUTF8`；`build_installer.py` 去掉个人盘符候选路径。
- CI 的 macOS 测试矩阵保持 `macos-latest`；发版的 macOS job 因 runner 容量问题暂时停用（见 CI 小节）。
- `docs/reviews/` 归档报告中的本机绝对路径脱敏；脚本内写死的版本号改为占位写法。

### 文档

- 修正 README 的 FFmpeg 检测顺序（环境变量 → 本机 → 内置，此前写成 winget 优先）、GPU 开关位置（设置页「性能」）、设备版 tar.gz 命名（含平台后缀）、关于页构建类型、分辨率选项文案、SHA256 校验优先级、FFmpeg 候选目录。
- 修正 `gui/Agent.md` 的托盘开关位置（「设置 → 窗口」而非「关于」）、`core/Agent.md` 的 `merge_options` 现状与 `MAX_META_BYTES` 数值、`AGENTS.md` 的路径三级回落说明与 tag 示例、打包指南的资产五类。

### 测试

- 全量 **2525 个用例通过**（`QT_QPA_PLATFORM=offscreen`，skipped=20），`ruff check .` 通过；新增 33 条回归覆盖本轮修复（空输出判定、VAAPI device、流复制白名单、分段残留、probe 守卫、pack_release 过滤、.gitignore 与 TUI 布局契约等）。

### CI

- **暂时停用 macOS 发版**：近期 GitHub 的 macOS runner 长期容量不足，测试闸门排队 15 分钟仍拿不到机器会被自动取消，导致整个发版失败。本次发版只产出 Windows（4 便携版 zip + 4 安装包）与 Linux（2 tar.gz + AppImage）；macOS 的打包步骤代码保留（`if: runner.os == 'macOS'`），恢复时在 build/test 矩阵加回 `macos-latest` 并把资产断言改回 tar.gz 3 / dmg 1。

## v5.7.7（2026-12-23）

### 转换命令优化

- **补帧方式可选**：剪辑页「补帧 60fps」改为下拉选项，默认 `minterpolate`（CPU 运动补偿，显式 `scd=fdiff` 在转场处切换避免跨镜头鬼影），可选 `libplacebo`（GPU 时间帧混合，快速但运动画面可能有重影；需要 FFmpeg 含 `libplacebo` 滤镜与可用 Vulkan，缺失时自动回退 `minterpolate` 并在导出说明中提示）。
- **音频流复制**：ffprobe 摘要新增 `audio_codec`；常规转换与剪辑高级导出在无音频处理、未显式指定音频编码/码率且源音频与目标容器兼容时使用 `-c:a copy`（如 MP4 + AAC），避免不必要的重编码；FLAC/PCM 不再追加无意义的 `-b:a`；GIF 输出补 `-an`，单帧图片输出改用 `-frames:v 1 -an -update 1`，cropdetect / 缩略图命令补充 `-an` 等参数。
- **Intel QSV 解码修复**：FFmpeg 9+ 的 `-hwaccel qsv` 默认输出 qsv 显存帧，配合 CPU 滤镜会报格式无法转换；现在按需显式追加 `-hwaccel_output_format nv12`（有 CPU 滤镜或软件编码）或 `qsv`（无滤镜 QSV 零拷贝），CUDA / D3D11VA / VideoToolbox / VAAPI 路径保持原行为。
- **VAAPI 上传顺序修复**：高级导出与多段导出的 `format=nv12,hwupload` 移到所有 CPU 滤镜 / overlay / concat 之后，避免后续 CPU 滤镜拿到显存帧失败。

### 测试

- 全量 **2483 个用例通过**（`QT_QPA_PLATFORM=offscreen`，skipped=20），`ruff check .` 通过；新增音频流复制、QSV 输出格式、补帧后端选择 / 回退、VAAPI 上传顺序等回归用例。

## v5.7.6（2026-12-23）

### 安全与供应链

- **更新器与下载链**：`SHA256SUMS` 优先并与 API `digest` 交叉核对（不一致 fail-closed）；下载与页面 URL 仅允许 HTTPS + GitHub 域名且重定向逐跳校验；Atom 降级源拒绝 `DOCTYPE/ENTITY` 并限长；下载加 1 GiB / 30 分钟上限、整体时限与取消、随机 `.part` + 流式 SHA256 + `os.replace`；更新脚本改用绝对路径 PowerShell + 系统目录 cwd，`/DIR=` 盘符根引号修正，安装版改主程序 SHA256 变化判成功，等待校验 PID 身份 / 超时 / 关闭取消；便携版解压增加重解析点与 zip 炸弹（条目数 / 体积）防护。
- **代理与 FFmpeg 抓取**：预览代理目录 0700 + 跨进程按 key 锁 + 随机临时文件原子发布 + 符号链接拒绝；winget 安装补 `--source winget`、绝对路径优先、读线程超时、进程树收尸、取消与产物复核；`fetch_libmpv` 跳过符号链接、解压前成员校验、`--dest` 限制项目内、许可证临时目录重读校验。
- **打包与发布**：`ci.yml` 增加最小 `permissions`；新增 `requirements.lock`（22 包 / 106 条哈希）并在 CI 使用 `--require-hashes` 安装；appimagetool 固定 1.9.1、type2-runtime 固定 20251108 并校验 SHA256；条件代码签名接通（Windows Inno `SignTool` / macOS 由内到外 `codesign` + 可选 notarytool）；CI 失败不再上传含本机路径的 `history/*`；`main.py` 先装异常钩子再配日志、默认 `INFO`（`MEDIACONVERTER_DEBUG=1` 才 `DEBUG`）、未捕获异常弹窗去重限频；Inno 卸载清理 `{app}\tmp`、ISCC 调用加超时/异常处理、CI 固定 Inno 6.7.1；打包改显式二进制白名单并修 zip-slip 校验；`pack_release.py` 限制 `--dist` 在项目内并原子替换归档；`build.py` 交互确认捕 `EOFError`；冒烟脚本隔离数据根。

### 数据安全与转换稳定性

- **成品保护**：转换输出先写同目录唯一临时名，成功后 `os.replace`；失败 / 取消 / 超时不再破坏既有输出。输出路径允许根、扩展名白名单、输入 `isfile`、并发同输出、输出==输入与硬链接别名检查一起生效。
- **数据层**：历史 / 设置 / 预设读写加入进程内 + 跨进程文件锁与读改写合并；JSON 存储加 4 MiB / 深度 / 条目上限并拒绝 `NaN`/`Infinity`；`atomic_write_text` 清理 `BaseException` 残留并保留目标权限；只读安装回落改为独占私有临时目录；Windows 长路径 `\\?\` 仅用于数据文件 I/O。
- **子进程与队列**：批量取消改为按 owner 作用域（不再全局终止其它页面子进程）；`ConversionQueue` 任务 id 单调唯一、去重、重入保护与回调隔离；探测子进程统一登记/回收、stdin DEVNULL、超时 kill+wait、失败负缓存；GPU 检测缓存加锁、WMI 非 JSON 输出用 CSV 解析、FFmpeg 指纹变化向 UI 明确告警；日志/进度去控制字符；初始超时保持线性放宽并新增 12 小时绝对运行上限。
- **剪辑与导出**：修复文字水印 `%` / 单引号与字幕/水印路径单引号的转义（`expansion=none` + 无引号两级转义，已用真实 FFmpeg 逐像素验证）；循环视频水印补 `shortest=1` 与输出限长，不再无限写盘；`EditModel` / `ConvertOptions` 构造与赋值即清洗；命令构建尺寸取偶/上界与 GPU 家族分派、`use_gpu=False` 回退软件编码；`preview_pipeline` 不再搜索 CWD 并加锁；多段导出校验源文件存在性 / ≤64 段 / 命令行上限；雪碧图与临时字幕异常回收与启动清理。

### GUI / TUI

- **GUI**：快捷键不再绕过禁用按钮杀导出；命令预览与路径等用户文本统一 PlainText；分析结果陈旧守卫；输出目录解析与创建分离；多源 worker 字典管理 + 信息探测并发上限/单飞初始化；关闭、托盘退出与更新前确认运行中任务/未保存序列；背景滑条防抖与壁纸解码上限；压缩路径异步续跑；雪碧图缓存键含 mtime/size；启动清理、winget 取消接线；进度日志块上限/动画复用、时间轴前缀和、设置页后台统计。剪辑页按块拆分为 5 个控制器（`PreviewProxyController` / `CropModeController` / `ExportController` / `PlaybackController` / `SequenceController`），`edit_page.py` 2977 → 约 2260 行并保留兼容层。
- **TUI**：动态 `Static` 全部 `markup=False`；`InvalidSelectValueError` 兜底；输出目录无效时真实回退源目录；更新包哈希移后台线程、下载可取消/关窗停止、手动下载路径展示成对 SHA256 锚点；`_deliver`/`_busy` 兜底与两段式强制退出；探测/黑边异常回报与陈旧守卫；结果表 500 行 + 过滤去抖；历史/预设/安装询问移出事件循环；模态键拦截、`set_callbacks(owner=)`、ASCII 符号兜底；日志默认 INFO、`MEDIACONVERTER_DEBUG=1` 才 DEBUG；启动清理接线。

### 测试

- 全量 **2456 个用例通过**（`QT_QPA_PLATFORM=offscreen`，skipped=20 为 Windows 无符号链接权限 / POSIX 权限位等），`ruff check .` 通过；新增约 506 项回归用例（按域位于 `tests/test_review_{updater,converter,editor,data,gui,tui,build}.py` 等）。

## v5.7.5（2026-12-19）

### 新增

- **自定义背景图片**：设置页新增「自定义背景」卡片，支持选择 JPG / PNG / WEBP / BMP / GIF（QImageReader 校验可读），调整图片透明度（0–100%）、背景模糊（0–30 px）、当前主题柔和遮罩（0–80%）与填充方式（铺满裁剪 / 完整显示 / 拉伸）。`MainWindow.centralWidget` 换成 `BackgroundHost`，缓存缩放 / 裁剪 / 模糊结果；壁纸启用时页面 / 侧栏 / 卡片走玻璃 token（`ThemeManager.set_glass_background`），高级设置抽屉保持不透明可读。配置落在 `AppSettings.background_*`。
- **任务型二级导航**：左侧改为可展开的一级模块 + 二级任务树（视频 → 格式转换 / 压缩体积 / 批量处理；图片 → 格式转换；音频 → 格式转换；剪辑 → 视频剪辑），点一级模块展开并进入上次任务，箭头单独收起，rail 图标自动展开，Ctrl+1..5 / 历史回放兼容旧索引。
- **精简转换主页 + 高级设置抽屉**：主页右栏改为输出方案摘要与常用项（画质 / 图片质量 / 音频码率），完整 `ParamPanel` 移入右侧 780px 抽屉（Esc / 遮罩 / 收起按钮关闭）；新增 `BatchPage` 嵌入批量页面，视频页新增「压缩体积」任务模式（目标大小、预计码率、开始压缩）。
- **时间轴裁剪**：时间轴中键在鼠标位置裁断片段；时间轴卡「裁剪」按钮 / `Ctrl+K` 从游标裁成两段，新增 `Sequence.split` / `split_at`、`MIN_CLIP_SPAN=0.01` 及边界中文提示。

### 修复

- **真实导入多段导出静音**：`InfoWorker` 合并 `get_streams()` 的 `streams / audio_codec`，剪辑页也会回填已上轨（含拆分）片段的 `has_audio / audio_codec`，不再因 `has_audio=False` 使用 `anullsrc` 覆盖原音轨。
- **非帧对齐切点多停一帧**：多段导出每段在 `fps` 前加入 `setpts=PTS-STARTPTS`，并在输出侧 `-t` 封顶到 Σ 段时长，修复 0.813s 切点 +33ms / 多一帧（同时裁掉 AAC 尾填）。
- **导入/裁剪后提示**：修正 `video-editing.md` 信号清单漏列 `clip_split_requested`，并补写音轨元数据与导出帧对齐契约。

### 测试

- 全量 offscreen 用例与 `ruff check .` 通过；新增自定义背景、玻璃 QSS、应用设置、任务导航、紧凑转换页、批量页守卫、裁剪 / 音轨 / 导出回归用例，并补齐独立 QA（真实 viewport 中键链路与 InfoWorker → 拆分 → 导出闭环）。

## v5.7.4（2026-12-13）

### 新增

- **交互式框选裁剪**：剪辑页画面卡「框选裁剪」（`Ctrl+Shift+C`）内嵌覆盖层；视频转换 / 图片转换在「画面裁剪」组点蓝色「框选裁剪」按钮**单开独立裁剪页**（`gui/dialogs/crop_dialog.py`，图片直接加载、视频截当前帧）。支持拖拽新建框 / 框内移动 / 8 手柄缩放 / 框外暗化 / 比例锁定 / 实时 X/Y/W/H / 回车应用 / Esc 取消，与「裁剪 X/Y/宽/高」数值框双向同步；坐标为源像素系（crop 先于 rotate）。示例图由 `scripts/capture_crop_screenshot.py` 抓取（`docs/screenshots/gui-crop-overlay.png`）。
- **图片转换裁剪 / 旋转 / 翻转生效**：`build_image_opts()` 在 scale 之前应用 `build_transform_filters()`；「画面裁剪」组对 video / image 都可见（audio 隐藏），image 的 `get_options` / 预设回放 / 复位带上 crop。
- **时间轴素材块拖拽换位**：按住素材块水平拖动超阈值进入换位（插入指示线 + 被拖段遮罩），`clip_moved` → `Sequence.move()`，换位后选中被移动段且保留缩放；点击定位 / 刻度尺 scrub 不受影响。

### 修复

- **时间轴尾格缩略图横向压缩**：被段尾 / 片尾截断的格子改为按可见宽度等比裁剪源矩形（clipping 语义，与 Resolve / Premiere 一致），不再把整格挤进剩余宽度；取样用完整格中心，拖动入/出点时格子身份稳定。
- **入/出点拖短后无法拉回原长度**：拖拽改用原始时间（不钳序列总时长、允许负位移）+ 按下锚点相对位移；坐标系统一为「片段矩形 = 保留 span」，手柄 / 选区 / 命中与胶片条严格对齐（入点 > 0 不再错位）。
- **取消框选裁剪弹窗报错**（`RuntimeError: wrapped C/C++ object of type FrameGrabWorker has been deleted`）：worker finished 后清引用，退出 / 清理路径对已销毁对象 `cancel()` / `wait()` 包 `RuntimeError`。
- **退出应用 access violation**：`MediaProbe.cancel_active()` + `MediaConverter.cancel_probes()`，雪碧图 / 关键帧 worker 取消时联动终止 ffprobe，退出不再卡 `communicate` 崩溃。
- **代理 worker 取消超时潜在 abort**：超时未退出转 pending 由原生 `finished` 驱动清理，不再对运行中 QThread 直接 `deleteLater`。
- **普通导出误报上一次分段目录**：`_start_export()` 清空 `_last_segments`。
- **高级 / 多段导出进度按源全时长估算**：`ExportPlan.duration`（选区 span / 变速倍率 / 多段总时长）+ `run_command(progress_duration=…)` 作为进度基准。
- **水印复杂图忽略音轨选择**：复杂图分支按 `audio_track` 生成 `[0:a:N]` 链并只 map 选中轨。
- **字幕抽取 / 分段超时留孤儿进程**：超时分支先 `kill()` 收尸。
- **快速失败丢失错误尾行**：进程退出后等读线程投递完管道剩余行再收尾。
- **取消超时旧线程清掉新 worker 回调**：`reset_callbacks(owner=…)` 代际防护。
- **TUI 进度条整场停 0 / ETA 不显示**：`_post()` 按 kind 分别节流；批量同名素材输出 `seen_outputs` 去重；取消三态（True/False/None）显示「已取消」不计失败。
- **智能压缩预览与执行不一致**：共用 `_build_compress_options()`，预览命令含目标码率。
- **mpv 终端 warn 日志刷屏**（`timescale not set` 等）：`create()` 设 `msg_level='all=error'`。

### 优化 / 契约

- libmpv 运行库文件名平台分支收敛到 `platform_compat.libmpv_names()`；线程宽泛 `except Exception` 收窄为具体类型（确需兜底显式 `noqa: BLE001` + 理由）；序列模式只发 `clip_trim_changed`，页面单处理器写模型避免双写。

### 测试

- 全量 **1848 个用例通过**（`QT_QPA_PLATFORM=offscreen`），`ruff check .` 通过；新增框选裁剪 / 独立裁剪页 / 图片裁剪、时间轴 clipping / 换位 / 坐标对齐、取消防崩 / probe 收尸、导出进度基准 / 音轨映射 / 超时收尸、TUI 节流 / 去重 / 取消态等回归用例。

## v5.7.3（2026-12-13）

### 修复

- **多段预览播完一段不续接下一段**：段尾判定提前量由 0.02s 改为 0.12s（60ms 播放头轮询必须留出余量，否则 mpv `ab-loop` 会在轮询采到段尾前回绕，表现为第一段播完又回到开头重播）；轮询错过时用 `time_pos` 明显倒退兜底；切源后等新素材位置落回段内再做段尾判定，避免旧源残留时间连续跳段；段尾按源内出点判断，同一素材的多段切换时显式更新 `ab-loop`。
- **第一段后半段点击播放头跳回开头**：时间轴命中由「按段中点」改为真实段区间（边界归后一段，与 `Sequence.locate` 一致），第一段 50% 之后不再被误判成第二段；点击素材块不再先单独切源，统一由 `seek_requested` 做「选中 + 切源 + 定位」；跨段切源改用 mpv `loadfile(start=...)` 合并加载与定位，避免异步加载期间 `seek` 被丢弃。播放中点击其它段现在会继续播放。
- **时间轴右键删除素材**：素材块右键菜单新增「删除片段」，右键同时选中该素材；删除前自动暂停播放，并按删除位置修正选中段；`Delete` /「移除片段」与右键菜单共用同一删除逻辑。

### 测试

- 全量 **1758 个用例通过**（`QT_QPA_PLATFORM=offscreen`），`ruff check .` 通过；新增多段续接、ab-loop 回绕、切源定位、同素材多段、右键菜单与删除等回归用例。

## v5.7.2（2026-12-13）

### 修复

- **启动闪窗回归**：视频池空状态改用有父容器的 `QStackedWidget`，不再对无父 `QStackedLayout` 调用 `addWidget()`；后者会让空状态 `QLabel` 在挂父级前被显示，Windows 上先映射出一个独立小窗口。新增 `tests/test_gui_no_flash_windows.py::test_media_pool_does_not_show_orphan_label` 回归。
- **安装版更新器遮挡安装向导**：更新器 WinForms 进度窗口不再置顶；拉起 Inno Setup 前先 `Hide()` 自己，把前台让给安装向导；安装失败 / 用户取消时 catch 会重新显示窗口说明原因。`tests/test_updater.py::TestUpdateScript::test_installer_script` 已锁定脚本形状。

### 测试

- 全量 **1744 个用例通过**（`QT_QPA_PLATFORM=offscreen`），`ruff check .` 通过。

## v5.7.1（2026-12-13）

### 新增

- **独立设置页**：侧边栏左下角「设置」（`Ctrl+,`）打开 `SettingsPage`（栈索引 5），集中管理外观（主题 / 动画效果）、窗口（关闭到托盘）、性能（**GPU 硬件加速总开关**）、预览（画质档位 / 代理缓存策略 / libmpv 状态 / 清理缓存）、文件与历史（默认输出目录 / 历史保留上限 / 清空历史）；「关于」不再承载这些配置（更新设置仍保留在「关于」）。
- **硬件加速选项统一到设置页**：转换页 / 剪辑导出 / 批量对话框不再各自提供 GPU 开关；`AppSettings.hardware_acceleration` 总开关统一控制所有出口，关闭后全部走 CPU，检测到可用 GPU 时自动启用；设置页同时显示 GPU 型号或不可用原因，码率控制 / lookahead 等编码器细节仍留在各页参数中。
- **剪辑导出 / 批量转换补齐编码细节**：剪辑页「导出设置」与批量转换对话框新增「码率控制」（VBR / CBR / CQ / CQP）与「lookahead」（0–250 帧）；高级导出、多段导出与批量任务都会透传到 `ConvertOptions.rate_control` / `lookahead`，流复制时自动禁用。
- **预览画质四档**：原画 / 标准 / 流畅 / 智能代理；`core/preview_quality` + `PreviewPipeline.apply_quality()`，流畅档用 mpv vf 实时降到 720p（只缩不放），标准档降 GPU 缩放 / 后处理。
- **720p 预览代理（智能档）**：>1080p 或 >20Mbps 素材先由 mpv 硬解 + vf 实时降到 720p 直接播放，同时由 `ProxyWorker` 后台静默生成 H.264/AAC 720p 代理（预览卡底部进度条）；代理就绪后**立即异步切换预览源**并保留播放进度 / 状态；裁剪参数按源像素保存、预览时按代理尺寸换算；**导出始终用 `EditModel` 重链原片**，代理不参与导出。
- **代理缓存**：`core.proxy_cache` 只写 `<数据根>/tmp/proxy`（与更新缓存同根，不走系统 %TEMP%），默认 LRU 上限 2GB；设置页可切换「不缓存」并一键清理。
- **Windows GUI 发布包内置 libmpv**：`scripts/fetch_libmpv.py` 在 release workflow 的 Windows build 前下载固定版本（SHA256 校验）并附带许可证；GUI 的 **Slim / Full 都内置**，TUI 不内置。
- **历史记录上限可配置**：`HistoryManager.set_max_records()` / `trim()`，设置页 5–200 条并支持一键清空。
- **默认输出目录**：设置页可指定，转换页 / 剪辑导出作为默认值（仍可单次修改）。

### 修复

- **预览黑边**：新增 `PreviewStage`，按「源尺寸 → 裁剪 → 旋转 → 输出尺寸」计算显示比例摆放 mpv 视频层，外层用卡片背景托底，不再把视频塞进固定矩形预览框产生黑边；同时修正 `_on_picture_changed()` 用新 `EditModel` 覆盖高级处理字段的问题（改为 `dataclass.replace`）。
- **预览框比例 / 裁剪对齐**：视频层尺寸变化触发防抖 vf 重建，保证缩放上限与显示区域一致。

### 测试 / 依赖

- 新增 `tests/test_preview_stage.py` / `test_preview_quality.py` / `test_proxy.py` / `test_settings_page.py` / `test_fetch_libmpv.py` 等回归；本批全量 **1743 个用例通过**（`QT_QPA_PLATFORM=offscreen`）。
- 合并 Dependabot PR #3：`actions/download-artifact` v7 → v8.0.2（release workflow 资产汇总步骤）。

## v5.7.0（2026-12-12）

### 新增

- **视频剪辑页（GUI）**：新增「视频剪辑」导航页（`gui/pages/edit_page.py`）——libmpv 嵌入预览 + 时间轴（雪碧图缩略图、播放游标、入 / 出点手柄、滚轮缩放、Shift 吸附关键帧、←/→ 逐帧、Alt+I / Alt+O 设入出点）+ 画面参数（裁剪 / 旋转 / 翻转 / 缩放 / 帧率）实时预览；入 / 出点用输入侧 `-ss`/`-t`（转码时帧精确），流复制切割校验关键帧；普通导出走 `ConvertWorker`，与转换页共享进度 / 取消 / GPU 回退 / 历史记录。
- **剪辑高级处理**：变速不变调、降噪（hqdn3d / nlmeans）、60fps 补帧、响度归一化、静音切除、黑场 / 静音 / 场景 / 音量分析、自动修剪建议、关键帧列表、内嵌字幕提取与烧录、多音轨 / 字幕轨选择、文字 / 图片 / 视频水印与画中画、元数据、专辑封面、分段导出；由 `core/export_plan.build_export_plan()` 编成单条 FFmpeg 命令执行。
- **剪辑 core 模块**：`core/edit.py`（`EditModel` 唯一剪辑状态，`to_options()` / `to_mpv_vf()`）、`core/export_plan.py`（高级导出编排，含 `atempo_chain()`）、`core/analysis.py`（blackdetect / silencedetect / scdet / volumedetect / loudnorm 解析与中文报告）、`core/preview_pipeline.py`（`python-mpv` 懒加载、缺运行库抛 `PreviewUnavailable`）、`core/sprites.py`（时间轴雪碧图：默认关键帧快路径 + `fps+scale+tile` 回退）；对应 worker：`gui/workers/{edit_workers,analysis_worker,edit_export_worker}.py`。
- **预览运行库（可选）**：`requirements.txt` 新增 `python-mpv==1.0.8`。把 libmpv 运行库放进仓库根 `libmpv/` 后，`build.py --ui gui --variant full` 会自动 `--add-binary` 内置；源码运行与本地打包可用，官方 CI 发布包暂未内置（见 README「已知限制」）。
- **视频池 + 多段序列剪辑**：新增 `gui/widgets/media_pool.py`（视频池：添加 / 移除 / 清空、两行条目与空状态、双击加入时间轴、拖拽 MIME `application/x-mediaconverter-clip`）、`core/sequence.py`（`SequenceClip` / `Sequence`，段边界归后一段的 `locate()`）与 `core/sequence_export.py`（`build_sequence_plan()`：多输入 `-ss`/`-t` + 逐段 `scale/pad/setsar/fps/format=yuv420p` + 音频统一重采样 + `concat=n=N:v=1:a=1`，无音轨段补 `anullsrc`，支持元数据与 `-f segment` 分段；多段不应用高级处理、不支持流复制；CUDA / NVENC / AMF / QSV 可用，VAAPI 链尾 `format=nv12,hwupload`）。
- **剪辑页支持多段**：导入视频（Ctrl+O 多选 / 拖文件）进视频池，双击池条目或拖到时间轴才上轨；入 / 出点按当前选中段的源内时间，预览跨段自动切源；单段仍走原 `ConvertWorker` / `build_export_plan` 路径，多段走 `build_sequence_plan` + `EditExportWorker`；Delete /「移除片段」删段，轨道为空或未选段时提示；多段时禁用「流复制」与「高级处理」并给出原因。

### 修复

- **剪辑页右侧参数栏响应式**：新增 `FieldRow` / `ResponsiveRow` / `ResponsiveGrid`（`gui/widgets/responsive.py`）——窄容器下标签移到控件上方、整行自动堆叠、等宽按钮折行；右栏最小宽度 `EDIT_PARAMS_MIN_W = 320`、紧凑输入 `INPUT_MIN_W = 68`，水平滚动条恒定关闭，不再出现控件裁切或水平滚动。
- **时间轴缩略图重做 + 提速**：每帧显示宽度 = 轨道高度 × 源宽高比（下限 `TIMELINE_MIN_FRAME_W`），多段序列按段等比分格胶片条、段间 2px 分隔（不再每帧套边框 / 细条），取样时间为格子中心、帧数随缩放变化（同 DaVinci Resolve Filmstrip 语义）。生成默认走关键帧快路径（`ffprobe -skip_frame nokey` + `select` 抽稀 + `tile`，`-fps_mode passthrough` 防止 CFR 复制帧），`SpriteIndex.times` 记录每个 tile 实际时间并用 bisect 查找；关键帧 < 8 个 / 探测失败 / 无 ffprobe 时自动回退 `fps+scale+tile`。真实 694s 样片实测 47.6s → 8.1s（约 5.9×），`SpriteWorker` 与 `KeyframeWorker` 共用 `converter.get_keyframes()` 缓存。
- **长序列时间轴**：`TimelineView` 改为多段序列 + 单段兼容（选中段描边 / 入出点手柄 / 段名 chip、拖放视频池条目按鼠标 x 计算插入序号、空轨道引导文案「从左侧视频池把视频拖到这里」），总时长 = Σ 段时长；最小缩放从 2px/s 降到 0.2px/s（`design.TIMELINE_MIN_PX_PER_SEC`），长序列「适应」也能整段可见。
- **剪辑页双窗口布局**：下半区改为「视频池（左）+ 时间轴（右）」并排（视频池默认宽度 `POOL_DEFAULT_W = 340` / 最小 `POOL_MIN_W = 260`，`TIMELINE_MIN_W = 260`），预览控制条与动作条在窄窗口自动换行，不再溢出。
- **视频池文件名 / 信息被截断**：分栏从 220px 提到 340px（`POOL_MIN_W` 260）；条目文件名改为**中间省略**（开头与 `.mkv` 等扩展名保留），信息行改用 `ElidedLabel` 右省略（不再是 QLabel 硬裁）；信息行补充分辨率 `1920×1080`（未知不写），完整文件名 / 绝对路径 / 完整信息放进悬停提示。同时修复**文字上下被裁**：QSS `QListWidget::item` 的 padding 会压扁 `setItemWidget` 条目，`material.qss` 对 `#mediaPoolList::item` 显式 `padding: 0`，行高再由条目控件按字号测量并补 1px 给底部分隔线（`TestItemTextDisplay` / `TestItemVerticalLayout` 回归）。

### 移除

- **视频拼接（concat）下线**：由剪辑页取代，移除 GUI「视频拼接」按钮与对话框、TUI `j` 快捷键与 `ConcatModal`、`core.converter.concat_videos()`、`platform_compat.escape_concat_path()` 及相关测试与 e2e 冒烟步骤。

### 文档

- 新增 `docs/agent-guides/video-editing.md`（预览 / 时间轴 / 高级导出 / 打包契约），根 `AGENTS.md` Context Routing 挂链接；删除 `docs/reviews/*` 历史审查文档；README、模块 `Agent.md` 与各指南同步更新并去重。

### 测试

- 新增剪辑相关回归：`test_edit_model` / `test_export_plan` / `test_analysis` / `test_preview_pipeline` / `test_sprites`（含关键帧采样与 `SpriteIndex.times` 用例）/ `test_timeline`（`TestTimelineFilmstrip` / `TestTimelineSequence`）/ `test_responsive` / `test_gui_edit_page`（`TestResponsiveLayout` / `TestMultiClip`）/ `test_edit_workers_extra` / `test_mpv_smoke_script` / `test_review_2026_12_12`。
- 新增多段 / 视频池 / 序列导出回归：`test_media_pool` / `test_sequence` / `test_sequence_export`。
- 全量 `unittest discover tests` **1,562 个用例全部通过**，`ruff check .` 通过；新增用例覆盖剪辑模型 / 高级导出 / 分析 / 预览 / 雪碧图（含关键帧采样与 `SpriteIndex.times`）/ 时间轴（单段胶片条 + 多段序列）/ 响应式布局 / 剪辑页（含视频池多段流程）/ 视频池（含文件名省略与垂直裁切回归）/ 序列模型 / 序列导出 / 更新器版本用例等。

## v5.6.7（2026-12-09）

### 修复

- **视频拼接可能覆盖源视频（数据丢失）**：输出路径与任一输入相同时，FFmpeg 的 `-i` 是 concat 清单、看不到「输出==输入」，`-y` 会直接截断源文件。现在 `concat_videos()` / `convert()` 都用大小写与符号链接安全的方式拒绝同文件输出，并在拼接前校验输入存在、输出为视频格式。
- **GIF 输入转任何视频必失败**：`.gif` 同时命中图片扩展名，被路由到 image2 分支并传入 `-loop 1`，gif demuxer 报 `Option loop not found`。现在 `.gif` 只按视频输入处理，GIF→mp4/mkv/mov 等恢复正常。
- **替换音轨后音画错位**：`-ss`/`-t` 只作用于第一个输入，视频被裁剪而新音轨从 0 开始。现在两条输入都加 `-ss`，`-t` 放到输出侧统一限制时长。
- **GUI 槽函数 / 工作线程异常导致进程静默退出**：PyQt6 默认对逃出的异常 `qFatal`，而 GUI 是 `--windowed` 打包、没有 stderr。现在安装 `sys.excepthook` / `threading.excepthook` / `qInstallMessageHandler`，异常写入 `converter.log` 并弹中文错误框；更新下载等 worker 也统一兜底。
- **批量对话框取消后可能永久卡死**：`wait(10000)` 超时后仍把 `_is_running` 置 False，随后到达的 `all_done` 被丢弃、按钮永久禁用；`BatchWorker` 又从不发 `finished`，`deleteLater` 是死连接。现在业务完成走新的 `done` 信号、生命周期只由原生 `finished` 驱动，取消超时保留「停止中」状态等待线程收尾。
- **TUI 模态窗期间快捷键仍生效**：覆盖确认窗打开时按 `c`/`b` 会叠窗、覆盖 `_pending_request`，批量与单文件还可能共用同一 converter。现在任务类快捷键先检查模态栈，回调再检查 `_ensure_idle()`。
- **TUI 批量静默覆盖且不校验输入类型**：批量输出现在自动改名（与 GUI 一致），混入的图片/音频会进 `invalid` 而不是硬转。
- **更新器安全加固**：PowerShell 更新脚本在解压/启动安装包前用 `Get-FileHash` 复核 SHA256（缺少校验值直接失败）；`apply_update()` 拒绝无校验值的安装；资产容错必须版本严格匹配，避免装回旧版；`IncompleteRead` 等断流异常归一为 `UpdateError`；缓存哈希不符时只删除 `updates_dir()` 内文件。
- **转换超时误杀慢而健康的转码**：原 `时长×10+120` 硬阈值改为「收到进度就续期、无进度 180s 才终止」。
- **取消/失败残留半成品**：运行前不存在的新输出在失败/取消/超时后删除；历史文件出现非 dict 元素不再让之后每次转换都失败；队列取消不再被计成失败。
- **其他**：侧栏自动折叠后窗口拉宽不再锁死；批量表格状态不再错行；历史回放不再继承上一条记录的裁剪/截取/压缩参数；更新包缓存哈希改到后台线程；主题图标失败回落用户数据目录；TUI 英文界面不再混入中文日志、进度 100ms 节流。

### 变更

- GitHub Actions 全部 pin 到 commit SHA；新增文档契约 workflow（`docs.yml`），纯文档变更不再跳过 AGENTS/Release notes 校验。
- 发布流程：Inno Setup 缺失时硬失败；Release 资产数量硬断言（4 zip / 4 setup / 3 tar.gz / 1 AppImage / 1 dmg）；tar.gz 按平台固定加后缀；Release 先 draft 后公开；CHANGELOG 缺段落时 `--strict` 失败。
- 打包：Windows 主程序增加版本资源（`--version-file`）；FFmpeg 下载支持 `FFMPEG_URL` / `FFMPEG_SHA256` / `FFMPEG_REQUIRE_HASH`；AppImage `AppRun` 改显式脚本、`.desktop` 带 `%F`、TUI 自动 `Terminal=true`；dmg 增加 `/Applications` 软链与 ad-hoc 签名。
- 主题图标缓存不再写系统临时目录；删除与 `ico/Miku.ico` 完全重复的根 `icon.ico`；新增 `pyproject.toml`（mypy / coverage 配置）。
- 测试隔离：`scripts/e2e_smoke.py` 的运行时数据钉到 `tmp/e2e-data/`，不再改写仓库 `history/`。

### 测试

- **全量 1,221 个用例**（v5.6.6 的 1,197 个 + 本轮 24 个回归），`ruff check .` 通过。
- 新增回归：拼接同文件、GIF 路由、替换音轨参数、quality 上界、extra_args 出口、裁剪切序、半成品清理、probe 缓存失效、历史坏元素、队列取消三态、回放复位、侧栏自动展开、更新脚本哈希、版本容错、`--strict`、`.iss` 编码/AppId/权限契约、批量类型校验等。
- 打包后冒烟：新增 `MC_GUI_SMOKE=1` / `MC_TUI_SMOKE=1`，CI 在三平台真实执行打包产物后再上传。
- 真实 FFmpeg 9.1 端到端冒烟全通过（产物落 `tmp/e2e-data/`）。

### 待定

- 待定项：Windows 代码签名 / macOS notarization、FFmpeg 哈希强制、`MediaConverter` 与 TUI 结构拆分、GUI 退出异步收尾、安装版 Full↔Slim 语义等。

## v5.6.6（2026-12-08）

### 新增

- **关闭到系统托盘（默认开启，首次关闭时询问一次）**：点窗口 × 不再直接退出，而是弹窗询问「缩小到托盘 / 直接关闭 / 取消」，可勾选「记住我的选择」；选托盘后窗口收进托盘、程序继续在后台运行（正在进行的转换不中断），双击托盘图标或右键「显示主窗口」恢复，右键菜单另有「退出」。**最小化行为保持原样**（就是普通最小化，不再被托盘拦截）。「关于」新增「窗口」卡片可关闭该行为，偏好写入 `history/settings.json`（`core/app_settings.py` 的 `AppSettings`：`close_to_tray` / `close_tray_asked`，与 `update.json` 分开存放），切换后立即生效、无需重启。当前桌面没有托盘时（未装 AppIndicator 扩展的 GNOME、无托盘管理器的纯 X11 等）自动不启用，关闭窗口直接退出，**绝不会把窗口藏进不存在的地方**；托盘菜单「退出」与自动更新重启走 `_force_quit` 绕过托盘拦截，保证程序真能退出。
- **托盘右键菜单改为 4 项并带 Fluent 图标**：「显示主窗口 / 打开输出目录 / 关于 / 分隔 / 退出」。图标取自主题图标集（新增 `window` / `power` 两个线性图标，与 `folder` / `info` 同规格），主题切换后 `_apply_tray_icons()` 重新取色渲染；「打开输出目录」按「当前页 → 任意页最近一次输出」定位目录，还没有输出时自动置灰（`ConvertPage.last_output_dir()`）；转换进行中点「退出」先弹确认，取消时把窗口还给用户，避免误点打断任务。
- **GUI 动效体系按 WinUI 3 / Fluent 规范重做**：`gui/anim.py` 现在是全应用动效的唯一来源——时长改用 WinUI 3 的三档标准值（`ControlFasterAnimationDuration` 83ms / `ControlFastAnimationDuration` 167ms / `ControlNormalAnimationDuration` 250ms，大面板 333ms），缓动换成 Fluent 的 cubic-bezier 曲线（进场 `cubic-bezier(0,0,0,1)`、退场 `cubic-bezier(1,0,1,1)`、既有元素点到点 `cubic-bezier(0.55,0.55,0,1)`、纯透明度线性 83ms），并新增页面切换过渡：`page_enter()` 上滑 24epx / 400ms + 淡入 200ms（对应 `NavigationThemeTransition` / 页面刷新）。原先散在控件里的 160ms / 300ms / `OutCubic` 等自写参数全部收敛进令牌。
- **尊重系统「动画效果」开关**：新增 `platform_compat.animations_enabled()`（Windows 读 `SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION)`，与 WinUI 的 `UISettings.AnimationsEnabled` 同源；POSIX 暂按允许处理），`anim.motion_enabled()` 据此决定是否播放；关闭时所有过渡直接落终态并同步回调，不会把控件留在半透明/半高状态。也可用 `MEDIACONVERTER_REDUCE_MOTION=1` 手动关闭。
- **WinUI 规范锁测试**：新增 `tests/test_winui_spec.py`，把间距刻度（4/8/12/16/24）、圆角（4/8）、控件高度（32/36）、字阶（12/14/20/28）、QSS「无硬编码颜色 / 字阶外字号」以及「动效参数只能来自 anim.py」钉成断言（AST 扫描 `setDuration(字面量)`）。

### 变更

- **启动更新检查改为「每天第一次启动检查一次」+ 6 小时节流**：`UpdateSettings.should_auto_check()` 现在要求距上次**尝试**满 6 小时（`AUTO_CHECK_INTERVAL`）才发请求，同一天内反复启动不再重复打 GitHub API。失败也记 `last_attempt`（计入节流，避免网络不通时每次启动都重试）；`last_check` 仍只在检查成功时写，仅用于「关于」展示上次检查时间。配合下面的限流降级，未登录的 60 次/小时配额不会再被自己打满。
- **应用名字号 24px → 28px**：24 不在 Fluent 2 字阶上，改为 WinUI `Title`（28px Semibold，`design.FONT_TITLE`）；「关于」窗口初始尺寸同步放大到 620×660，容纳新增的「窗口」卡片。

### 修复

- **托盘右键菜单全黑**：样式表顶部的 `QWidget { background-color: transparent }` 同样命中了 `QMenu`，而模板里**一条 QMenu 规则都没有**，弹出层底板透明 → 实机上菜单整块黑色。现在补全 WinUI `MenuFlyout` 规格的菜单样式：`popup` 底板、`flyout_stroke` 1px 描边、8px 圆角（`OverlayCornerRadius`）、32epx 菜单项 + 4px 圆角、`control_secondary` 悬停 / `control_tertiary` 按下、`text_disabled` 禁用、`divider` 分隔线；托盘菜单额外设置 `WA_TranslucentBackground`，让 8px 圆角真正显示。新增 `ThemeManager.qss_text()`（只渲染不应用）以便测试局部套样式。
- **「关于」/「更新提醒」窗口只能打开一次**：两个对话框都重写了 `closeEvent` 却只 `event.accept()`，跳过了 `QDialog` 默认实现里的 `reject()`，因此点标题栏 × 关闭时 `finished` **不发出**。主窗口的 `_about_dialog` / `_update_dialog` 缓存永远不清，再点「关于」或再次发现新版本时只对那个**已隐藏**的实例调 `raise_()` / `activateWindow()`（对不可见窗口是空操作），表现为窗口再也打不开。现在 `closeEvent` 一律 `super().closeEvent(event)`（补发 `finished`），主窗口复用缓存前用 `_reopen_dialog()` 判可见性，隐藏未销毁的旧实例直接丢弃重建。
- **自动检查更新提示「GitHub API 请求受限或过于频繁」**：未登录的 `api.github.com` 每个 IP 每小时仅 60 次请求，共享网络极易触发 403 / 429。现在 `check_for_update()` 遇到 403 / 429 或 API 连不上时，自动改用**不消耗 API 配额**的 `releases.atom` 源完成检查（版本号、发布时间、更新说明、Release 页面；没有附件列表，所以 Windows 端会提示「打开下载页」手动下载）；两条路都失败才报限流，并把自动检查暂停 30 分钟（手动「检查更新」不受影响，成功后自动解除）。

### 测试

- **全量用例 1197 个（本轮净增 88 个）**：Windows 全绿；WSL Ubuntu 26.04 + Python 3.14 全绿（14 个 Windows-only 用例按 `skipUnless` 跳过）。
- 新增覆盖：托盘创建 / 无托盘降级 / **最小化不再收进托盘** / 首次关闭询问（托盘、直接关闭、取消、记住与不记住）/ 托盘恢复与「退出」绕过 / 「关于」开关即时生效；`AppSettings` 默认值、落盘、损坏回退、不可写不抛异常、`minimize_to_tray` 旧键迁移；6 小时节流（成功与失败两条时间线、`last_attempt` 与 `last_check` 分离）；对话框 × 关闭必须发 `finished`、主窗口对隐藏缓存对话框的丢弃重建；限流 `rate_limited` 标记与退避、`releases.atom` 解析（预发布标签跳过、HTML 转纯文本）、限流 / 网络失败两条降级路径。
- 新增动效用例（`tests/test_anim.py`，16 个）：时长 / 缓动 / 页面过渡数值契约、cubic-bezier 端点与单调性（二分法反解，避免牛顿法发散导致「进度回退」）、系统关闭动画时的降级、`page_enter` 的起始位移与结束边距恢复；新增规范锁用例（`tests/test_winui_spec.py`，12 个）。
- 新增菜单用例（`tests/test_gui_menu_style.py`，7 个 + `TestTray` 8 个）：离屏渲染断言菜单底板等于 `popup` token 且不为黑、菜单项确实绘制、父窗口无样式时同样着色、`qss_text()` 不污染全局样式表；托盘菜单 4 项文案与分隔线、显示/关于/打开输出目录动作接线、无输出时置灰、主题图标套用与缺失降级、转换中「退出」需确认。

### 实测

- **真机 Windows（真实平台插件）冒烟**：`system tray available: True` → 托盘创建成功；**最小化后窗口仍可见**（行为已还原）；首次点 × 弹出「缩小到托盘 / 取消 / 直接关闭」询问框，选择托盘后 `visible = False` 且 `close_to_tray=True`、`close_tray_asked=True` 落盘；再次关闭不再询问直接收进托盘；托盘双击恢复 `visible = True`；托盘「退出」后窗口关闭、托盘图标清理。
- **WSL Ubuntu 26.04 / Python 3.14**：`system tray available: False` → 不创建托盘；关闭窗口走「直接退出」而不是收进托盘，不会出现「窗口被藏丢」；最小化保持普通行为。
- **系统动画开关**：Windows 上 `SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION)` 返回 1 → `anim.motion_enabled() == True`；`MEDIACONVERTER_REDUCE_MOTION=1` 或 `set_motion_enabled(False)` 时全部动效降级为瞬时落位（有单测覆盖）。
- **托盘右键菜单（实机渲染）**：修复前菜单整块黑色；修复后底色 `(255,255,255)` = `popup` token，8px 圆角、分隔线、4 个带 Fluent 图标的菜单项正常绘制，`aboutToShow` 时「打开输出目录」在无输出任务时正确置灰。
- **离屏渲染核对**：`MainWindow`（1280×820）与「关于」窗口（620×674）截图中布局、卡片描边、强调色按钮、新增的「窗口 / 系统托盘」卡片均正常，标题字号已按 28px 渲染，无裁切或溢出。

## v5.6.5（2026-12-08）

### 修复

- **GUI「视频拼接」入口不可见**：单文件转换页创建并接线了「视频拼接」按钮，却漏了 `header.add_action()` 把它挂到页头动作区，按钮成为无父控件的孤儿、界面上完全不显示（「批量转换」按钮正常，所以一直没被发现）。现在视频页正常显示、图片 / 音频页隐藏。

### 测试

- **TUI 交互用例降耗 275s → 19s，全量 332s → 约 32s**：`test_tui_app.py` / `test_tui_update.py` 改用 `tests/fakes.py` 的常驻 headless App 会话（`AppHost` + `TuiAppCase`），把 Textual 每次 `run_test()` 的整树 CSS 解析与首次挂载 Screen 的样式重应用成本摊成一次；固定 `pilot.pause(0.2)` / 点击动画等待改为事件驱动 `wait_until` / `settle`。用例数与断言数均未减少。
- **测试不再改写项目运行时数据**：新增 `tests/isolation.py`，会把 `core.paths.data_root()` 钉到临时目录；跑全量用例不再覆盖 `history/history.json`。
- **消除重复覆盖**：删除与 `test_command_builder.py` 同构的 converter 侧委托包装用例（20 个收敛为 2 个转发断言）、8 个重复的格式基线用例；打包脚本静态契约合并进 `test_pack_release.TestPackagingScripts` 并删除 `test_packaging_scripts.py`（独有断言全部保留）。
- **补 GUI 主窗口 / 转换页用例**：新增 `test_gui_main_window.py` / `test_gui_convert_page.py`（156 个用例），GUI 测试 / 源码比从 0.19 提升到约 0.49；用例全部 offscreen 运行，FFmpeg、网络、QThread、对话框与文件对话框均为替身。
- **去掉 `os.path.exists` 全局布尔补丁**：转换 / 命令构建用例改用临时目录里真实存在的输入文件，不再把整个进程的文件系统判断改成 True。
- 全量用例 981 → 1107。

## v5.6.4（2026-12-08）

### 修复

- **应用内自动更新完全失效（致命）**：更新器进程带 `DETACHED_PROCESS` 启动时，`powershell.exe`（Windows PowerShell 5.1 与 PowerShell 7 均如此）会在启动阶段直接以退出码 0 静默退出——脚本一行不执行、不写日志、不弹窗口，用户看到的是「点立即更新 → 程序关闭 → 什么都没发生」。改为 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` 启动（保留可见的 WinForms 进度窗口），并增加启动存活探测：更新器起不来时抛 `UpdateError`、主程序**不退出**并提示手动下载。
- **便携版更新改为「暂存 → 校验 → 备份换入 → 失败回滚」**：不再逐文件直接覆盖程序目录。先解压到 `tmp/updater-stage` 并校验主程序存在，再逐文件备份到 `tmp/updater-backup` 后换入；任何一步失败自动回滚到更新前状态，回滚不彻底时保留暂存 / 备份并打印路径，避免留下「新 DLL + 旧 exe」的半更新目录。
- **安装版更新校验安装结果**：setup.exe 增加 `/DIR="<当前程序目录>"` 钉住安装目录，装完比对主程序 `LastWriteTimeUtc` 确认确实被替换；用户取消向导或安装失败时自动重新启动原版本（错误窗不再 8 秒后消失，改为最多等 30s 供用户查看）。
- **更新器等待主程序退出增加 180s 超时**：超时后取消更新并关闭窗口，不再永久停在「等待主程序退出…」。
- **TUI 转换 / 安装 FFmpeg 期间禁止立即更新**：避免非 daemon 线程拖住进程、更新器空等。

### 变更

- **启动更新检查改为每次启动执行一次**：移除 24 小时节流；`last_check` 仅用于「关于」界面展示上次检查时间。仍受「自动检查」开关、`MEDIACONVERTER_NO_UPDATE_CHECK` 环境变量与「不再提醒」控制；手动检查不受影响。

### 构建

- **发布流水线新增 `SHA256SUMS.txt` 完整性断言**：逐个校验每个 zip / setup.exe / tar.gz / AppImage / dmg 都能在校验文件中查到，缺一条直接 `::error::` 失败（客户端 fail-closed 会拒绝安装）。

### 测试

- 新增真实 PowerShell 更新器端到端验证（暂存/回滚、安装取消/装错目录、等待超时、主程序先退出等场景），全量用例增至 981。
- 新增 `scripts/e2e_smoke.py`：用真实 FFmpeg 跑通各转换链路的冒烟脚本（发版前手动执行）。

## v5.6.3（2026-12-07）

### 安全

- **更新包强制 SHA256 校验（fail-closed）**：下载完成后按 SHA256 校验更新包，校验值优先取 GitHub Release 资产的 `digest` 字段，其次取随 Release 发布的 `SHA256SUMS.txt`；**校验不通过或拿不到可信校验值时拒绝安装**（不再"字节数对就放行"）。缓存复用（`UpdateSettings.existing_download`）与安装前（`apply_update`）各再复核一次，防止 `tmp/updates/` 被本地替换。
- **便携版更新器增加 zip-slip 防护**：解压覆盖前拒绝含 `..` 段 / 绝对路径 / 盘符的条目，并对目标路径做 `GetFullPath` 前缀校验，确保不会写出程序目录。
- **发布流水线产出 `SHA256SUMS.txt`**（计算在资产重命名之后，保证文件名与最终上传名一致）。

### 新增

- **更新方式改为显式安装**：安装版不再静默运行 setup.exe，而是等待主程序退出后拉起可见的 Inno Setup 安装向导，由用户完成安装；便携版拉起带 Windows Forms 进度窗口的更新器，逐文件解压覆盖并显示进度（继续排除 `history/` 与 `tmp/`）。
- **TUI 视频拼接**：新增 `j` / 「视频拼接」入口，多行输入待拼接视频、指定输出路径与流复制开关，复用 `core.converter.concat_videos`。
- **TUI 主题切换**：`t` / 「切换主题」在 Textual 明暗主题间切换，偏好持久化到 `history/.tui_theme_pref`。
- **TUI 历史一键回放**：结果表选中历史记录后按 `Ctrl+R` / 「回放选中」，还原输入文件、媒体类型、输出格式、输出目录与全部转换参数。
- **参数预设方案**：GUI 与 TUI 均可保存 / 应用 / 导入 / 导出预设（`history/presets.json`），同名同媒体类型覆盖；预设可携带输出格式。
- **队列暂停 / 恢复与任务重排**：`ConversionQueue` 新增 `pause/resume/move_task/set_order`；GUI 批量对话框支持开始前上移 / 下移、运行中暂停 / 恢复，TUI 批量对话框支持「上移行 / 下移行」与 `z` 暂停 / 恢复。
- **更多 GPU 编码参数**：`ConvertOptions` 新增 `rate_control`（vbr / cbr / cq / cqp）与 `lookahead`（0-250），GUI / TUI 均可设置；按 NVENC / AMF / QSV / VAAPI / 软件 x264/x265 映射为对应 FFmpeg 参数。

### 修复

- **GUI 单文件页补齐格式默认参数基线**：新增 `core/options_builder.merge_options()`，单文件转换/预览现在会先取 `converter.get_default_opts(fmt, media_type)` 作为基线再合并界面值，与批量对话框、TUI 的行为对齐。修复了「同一个文件在单文件页转」与「批量对话框转」结果不一致的问题。用户可感知的变化：**GIF** 变为 480 宽 / 15fps / CRF 10（体积大幅下降）、**AVI** 使用 Xvid、**WebM** CRF 28（画质提升）、**音频**默认 192k；mp4 / mov / mkv / wmv 与图片基本无感（x264 默认本就是 CRF 23 + medium、图片滑块默认 85）。**智能压缩路径不注入基线**（它按目标大小自行反推码率）。

### 重构

- **智能压缩算法下沉 core**：新增 `core/target_size.py`（`target_size_to_bitrate`），GUI 只负责取值与提示，业务算法不再写死在界面层。
- **更新器脚本外移**：PowerShell 模板与脚本生成/执行移到 `core/updater_script.py`（`core/updater.py` 从 1024 行降到约 750 行，re-export 保持既有引用与测试 patch 点不变）。
- **GUI 通用表单件外移**：`CollapsibleSection` 与 6 个表单辅助函数移到 `gui/widgets/form_helpers.py`（`param_panel.py` 减少约 170 行，控件属性名契约不变）。
- **TUI 主程序拆分**：弹窗与模块级辅助函数拆到独立模块，`tui/app.py` 体积大幅下降（re-export 保持既有引用）。

### 变更

- **README 收敛**（516 → 约 270 行）：项目结构、测试、打包、安装包、CI 等开发者内容移出到 `docs/CONTRIBUTING.md` 与 `docs/agent-guides/*`，README 只保留用户向内容；「后续计划」改为「已知限制」（原计划中 5 项已实现）。
- **依赖锁版本**：新增 `requirements-dev.txt`（`-r requirements.txt` + 锁版本的 `ruff` / `pyinstaller`），CI 全部改读该文件，避免工具版本漂移导致「CI 绿 ≠ 本地绿」；`requirements.txt` 精确锁定的版本保持与 CI 一致。
- **发版标签硬校验**：`release.yml` 的 `version` job 在任何构建开始前校验 `tag == v<APP_VERSION>`，不一致直接失败（原为仅告警，会产出「Release 挂 vX、资产名 vY」，导致更新器退化成忽略版本号的容错匹配）。

### 移除

- **删除 `backup/` legacy CLI**（`backup/converter.py` + 19 个测试）：生产代码零引用、不参与打包，逻辑已被 `core/` 完整取代；同步移除 `colorama` 依赖与 CI 中的 legacy 测试步骤。
- **删除 POSIX 模拟层**（`scripts/sim_posix_tests.py` 与 2 个文档契约测试）：近似预演会给出虚假安全感（`Path` 仍是 Windows 语义、`os.pathsep`/`os.name` 不变），跨平台正确性改以 CI 的 ubuntu / macos job 为唯一权威；平台分支单元测试仍用 `tests/platform_fixtures.py`。

## v5.6.2（2026-12-07）

> 本次版本的主线是**跨平台支持**：GUI 与 TUI 在 Windows / Linux / macOS 上共用同一套 `core/`，打包与 CI 同步矩阵化。Windows 行为与既有测试保持零回归。

### 新增 / 变更

- **支持 Linux 与 macOS**：GUI（PyQt6）与 TUI（Textual）在三个平台共用同一套 `core/`，平台专有调用统一收敛到新增的 `core/platform_compat.py`（子进程隐藏控制台标志、文件管理器打开/定位、包管理器识别、系统语言、字体栈、PyInstaller 参数分隔符、命令回显与 concat demuxer 路径转义）。
- **FFmpeg 获取跨平台**：macOS 追加 Homebrew（`/opt/homebrew/bin`、`/usr/local/bin`）与 MacPorts（`/opt/local/bin`），Linux 追加 `/usr/bin`、`/usr/local/bin`、`/snap/bin`、`~/.local/bin`；缺失时 Windows 仍可一键 `winget` 安装，Linux/macOS 改为展示可复制的 `brew` / `sudo apt-get` / `dnf` / `pacman` 命令（依旧只提示一次）。
- **硬件编码扩展**：macOS 支持 VideoToolbox（`h264_videotoolbox` / `hevc_videotoolbox`，型号探测走 `system_profiler`），Linux 支持 NVENC + VAAPI（自动注入 `-vaapi_device` 与 `format=nv12,hwupload`，VAAPI 需真实渲染节点）；1 帧 lavfi 实测与 GPU 失败自动回退 CPU 的逻辑不变。
- **只读安装可运行**：历史 / 日志 / 临时文件默认仍落在程序目录，程序目录不可写时自动回落到用户数据目录（Linux `~/.local/share/MediaConverter`、macOS `~/Library/Application Support/MediaConverter`）；主题图标缓存、`.theme_pref` 与 FFmpeg SHA256 指纹同步迁到 `core.paths`。
- **GUI 跨平台适配**：Linux 设置 `desktopFileName`、非 Windows 使用 Fusion 风格；字体栈与等宽字体按平台注入 QSS token（Windows 渲染结果不变）；控件高度改为「最小高度 + 按字体行高增长」避免 CJK 裁字；打开输出目录统一走 `platform_compat.open_path()`（修掉 macOS 无 `xdg-open` 必然抛异常）；macOS 支持 Cmd 快捷键；批量文件名清洗按平台区分（Windows 保留名 + POSIX 只禁 `/`）。
- **TUI 跨平台适配**：`_prepare_stdio()` 三平台统一 UTF-8 重配置（修 `LANG=C` 终端启动崩溃）；系统语言优先走 `platform_compat.user_language()`；FFmpeg 安装提示按平台给命令、非 Windows 不提供自动安装；`MEDIACONVERTER_ASCII=1` 可在缺字终端切换 ASCII 前缀。
- **自动更新降级**：非 Windows 关闭自动检查 / 自动下载 / 自动安装（更新器依赖 PowerShell），关于与更新窗口只保留「检查更新 / 打开 Release 页面」，不会生成 `.ps1` 也不会启动 PowerShell；Windows 行为完全不变。
- **打包链路平台化**：`build.py` 的 `--add-data/--add-binary` 分隔符、图标（`.ico` / `.icns` / 不传）、可执行名与 macOS `.app`（`--windowed`）按平台处理，POSIX 默认 `slim`；`pack_release.py` Windows 出 `.zip`、Linux/macOS 出 `.tar.gz`（归档内路径统一 `/`，修 Linux 解压出反斜杠文件名的 bug）；新增 `packaging/`（`gen_icon.py` 生成 256px PNG + icns、`linux/build_appimage.sh` 产 AppImage、`macos/make_dmg.sh` 产 dmg）；`build_installer.py` 在非 Windows 友好退出。
- **CI 三平台矩阵**：`ci.yml` / `release.yml` 改为 windows / ubuntu / macOS 矩阵（全量测试、Slim 打包验证、AppImage 与 dmg 构建），版本号读取与 Release 资产汇总改用跨平台写法；新增 `.gitattributes` 强制脚本类文件 LF。

### 工程 / CI

- **Release 说明改为直接取自 CHANGELOG**：新增 `scripts/release_notes.py`，发版时把 `CHANGELOG.md` 里该版本的段落作为 Release 正文（标题 `# MediaConverter v<版本>`），底部固定保留「完整更新日志」链接，与 v5.6.0 及更早版本的说明格式一致；`release.yml` 由 `--generate-notes` 改为 `--notes-file`，已存在 Release 重跑时同步刷新说明。
- **修复 macOS 发布包版本号显示 0.0.0**：PyInstaller 生成的 `.app/Contents/Info.plist` 默认 `CFBundleShortVersionString = 0.0.0`，导致 dmg 包名变成 `*-v0.0.0-*.dmg`、「关于本机」版本错误。现在 `build.py` 打包后把 Info.plist 版本写成 `APP_VERSION`；`make_dmg.sh` 优先读 `core/constants.py` 的版本，读不到才退回 Info.plist。
- **Agent 文档规范化**：根 `AGENTS.md` 收敛为「项目概览 / 必备命令 / 全局护栏 / 上下文路由」四段（59 行），细节拆到 `core/Agent.md`、`gui/Agent.md`、`tui/Agent.md` 与 `docs/agent-guides/{platform,ffmpeg-and-gpu,build-and-release,testing}.md`，agent 按需加载；新增「文档规范」护栏与 `tests/test_agents_docs.py`（根文档 ≤200 行、章节顺序、路由链接有效），新增 `scripts/sim_posix_tests.py` 供 Windows 开发机做 POSIX 平台预演。
- **修复 Release 流水线测试闸门未真正生效**：`release.yml` 的测试闸门把单元测试与 legacy 测试写在同一个 `run` 块里，PowerShell 只按最后一条命令的退出码判定，单元测试失败时仍会继续打包。现拆成两个独立 step，任一失败即终止。
- **测试补齐到 883 用例（33 文件）**：新增 `test_platform_compat.py`（兼容层 API 与三平台分支）、`test_paths.py`（只读安装回落）、`test_gui_platform.py`（GUI 平台行为），并为 ffmpeg / command_builder / options / converter / build / pack_release / build_installer / updater / TUI 补齐平台参数化用例；`test_ffmpeg_setup.py` 的 winget 用例改为显式 patch 平台标志，可在 POSIX runner 上通过。

## v5.6.1（2026-12-06）

### 新增 / 变更

- **新增「关于」对话框**：GUI 侧边栏左下角的「关于」按钮与 `F1` 均可打开，展示作者（遇缘）、版本号、构建类型（GUI / TUI × Full / Slim，安装版 / 便携版 / 源码运行）、仓库地址与 GPLv3 许可信息，并集中提供**更新设置**（自动检查 / 自动下载 / 是否改用浏览器打开下载页）。
- **新增 GitHub Release 自动检查**：默认开启，启动后异步查询最新版本并做 **24 小时节流**；开关状态、上次检查时间与已下载更新包记录持久化在程序目录 `history/update.json`（缺失 / 损坏时回退默认值）。
- **新增更新提醒窗口**：发现新版本时提供「立即更新 / 下次再说 / 不再提醒」三个选项；「不再提醒」只忽略当前版本，后续版本仍会提示。
- **安装版支持一键更新**：自动下载对应的 `MediaConverter[-TUI]-v<版本>-<full|slim>-setup.exe`，退出程序后由更新器**静默运行安装包**完成覆盖安装并重启。
- **便携版内置 PowerShell 更新器**：自动下载对应的 `*-<full|slim>.zip`，程序生成 `tmp/updates/apply_update.ps1`，等待主进程退出后解压覆盖程序目录（robocopy 排除 `history/` 与 `tmp/`）并启动新版本；过程日志写入 `tmp/updates/apply_update.log`。
- **源码运行不自动替换**：直接打开 GitHub Release 页面由用户自行更新；关于界面还提供「用浏览器打开下载页」选项，改由浏览器下载安装包。
- **TUI 同步更新能力**：`F1` 打开关于界面、启动时自动检查更新、发现新版本弹出模态提醒窗口。
- 默认**自动下载**更新包（可在关于界面关闭），下载缓存落在 `tmp/updates/`，更新完成后自动清理。
- **作者显示名改为「遇缘（Yuyuano）」**（原「小特（Yuyuan / Yuyuano）」）：GitHub 账号与仓库地址不变，安装包发布者 / 公司 / 版权信息同步更新。

### 工程 / CI

- **新增 `core/updater.py`（纯业务，GUI 与 TUI 共用）**：版本解析与比较、GitHub Release 查询与解析、按构建形态选择更新包（安装版 `.exe` / 便携版 `.zip`）、带进度与可取消的下载、`UpdateSettings` 持久化，以及 PowerShell 更新器脚本的生成与启动（`build_update_script()` / `apply_update()` 可单测）。
- **GUI 新增 `gui/workers/update_worker.py`、`gui/dialogs/about_dialog.py`、`gui/dialogs/update_dialog.py`**：主窗口启动约 2.5s 后按 24h 节流触发自动检查；检查与下载都在后台线程执行，不阻塞界面。
- **CI 发布链路产出安装包**：`release.yml` 在 `pack_release.py` 之后自动定位 `ISCC.exe`（找不到时通过 Chocolatey 安装 Inno Setup，仍失败才告警跳过）并执行 `build_installer.py`；Actions 产物与 GitHub Release 现在**同时上传 4 个便携版 zip 与 4 个安装版 setup.exe**。
- **版本号升至 `5.6.1`**；`core/constants.py` 新增 `APP_AUTHOR` / `APP_REPO_OWNER` / `APP_REPO_NAME` / `APP_REPO_URL` / `APP_RELEASES_URL` / `APP_LICENSE` 常量，作者与仓库信息不再散落在各处硬编码。
- **新增 95 个测试用例**：`tests/test_updater.py`（47）、`tests/test_gui_update_dialogs.py`（25）、`tests/test_tui_update.py`（21）及导入测试扩展；全量 568 用例 + 19 legacy 用例全绿。

## v5.6.0（2026-12-06）

### 新增 / 变更

- **GUI 界面全面改造为 WinUI 3 / Fluent 风格（蓝白主色调）**：主题系统改为 `gui/theme.py` 的 WinUI 官方资源分层预混合（深 / 浅双主题，默认浅色），QSS 单模板 `material.qss` 注入实色 token；侧边栏改为 NavigationView 抽屉（窄窗口自动折叠为 64px 图标 rail），转换页改为页头 + 左右分栏 + 底部固定动作条，卡片 / 按钮 / 输入框 / 徽标统一到 WinUI 字阶与圆角规范；新增响应式容器与统一的 120/180/260ms 动效。
- **新增安装版（Inno Setup）**：GUI/TUI × Full/Slim 四个变体各产出一个独立 `setup.exe`（`dist-release/installer/`），与原有便携版并存；安装向导支持简体中文 / English、GPLv3 许可页、开始菜单 + 可选桌面快捷方式，默认仅当前用户安装（`%LOCALAPPDATA%\Programs`，免管理员），也可在向导中切换为所有用户（`Program Files`）；四个变体使用独立 `AppId`，可并存安装 / 单独卸载。
- **新增 `build_installer.py` 与 `installer/`**：`common.iss` 集中维护发布者（Yuyuano）、项目网址、版权（`Copyright © 2026 Yuyuano · GPLv3`）、图标、安装范围与快捷方式；版本号自动取自 `core/constants.py`，四个变体脚本只声明 `AppId` 与产物目录。附 `tests/test_build_installer.py`（6 用例）。
- **新增 GPLv3 `LICENSE`**：仓库根目录加入完整协议文本；`build.py` 会把 LICENSE 复制进四个便携产物目录，`pack_release.py` 打出的 zip 自动包含。
- **文档截图更新**：替换 README 的 GUI / TUI / FFmpeg 安装询问旧截图（v5.4.1 版），改为当前 v5.6.0 界面（GUI 浅色 + 深色、TUI 中文），并修正文档中残留的 MD3 / 旧版本描述。

### 修复

- **质量滑块（CRF）黑底**：`material.qss` 里滑块的禁用态选择器写成了 `QSlider:disabled::handle:horizontal` 这种非法顺序，Qt 会把规则当成控件级样式，把整条滑块背景涂成禁用色（浅色主题就是一条灰黑底）。改为 `QSlider::handle:horizontal:disabled` 等正确顺序后，正常状态只剩 4epx 轨道 + 蓝色圆点，禁用态样式仍保留。
- **启动时反复闪出小窗口**：`Card` 的标题行、`PageHeader` 的副标题、`CollapsibleSection` 的内容区都在「还没有父控件」时调用了 `setVisible(True)` / `show()`；Qt 会把无父控件的 QWidget 当成独立顶层窗口，Windows 立即映射出原生小窗口，随后 reparent 又销毁，因此主窗口出现前会连续闪窗。现在统一改为**先挂进布局（获得父控件）再设置可见性**；实测启动期间的瞬时顶层窗口由 22 个降为 0，主窗口直接出现。新增回归测试 `tests/test_gui_no_flash_windows.py`。

### 工程 / CI

- **新增 GitHub Actions 持续集成**：`ci.yml` 在推送 `main` 与 PR 时执行 `ruff` 静态检查、473 用例单元测试、legacy CLI 测试与打包参数自检（`main` 上额外打包 GUI/TUI Slim 版验证 PyInstaller 链路）；`release.yml` 在推送 `v*` 标签时自动下载 FFmpeg、打包 GUI/TUI × Full/Slim 四件套并创建 GitHub Release（已存在则补传）；`dependabot.yml` 每周自动升级 pip 依赖、每月升级 Actions。
- **新增 `ruff.toml`**：静态检查规则集只启用 E9/F63/F7/F82（语法错误 + 未定义名称），本地与 CI 完全一致，不引入风格类大范围改动。
- **新增 `pack_release.py`**：把 `build.py` 的四个产物目录压成与 Release 页面一致的发布 zip（`zip` 内保留产物目录）；CI 发版与本地手工发版共用同一逻辑，并补 `tests/test_pack_release.py`（6 用例）。
- **GitHub Actions 升级到 v7（node24）**：`actions/checkout`、`actions/setup-python`、`actions/upload-artifact` 由 v4 / v5 升到 v7，消除 runner 上 Node.js 20 弃用警告。
- **修复 8.3 短路径导致的 CI 误判**：Windows runner 的 `%TEMP%` 是短路径（`C:\Users\RUNNER~1\...`），而 `validate_output_dir()` 会 `realpath` 展开成长名；`tests/test_tui_worker.py` 的临时目录路径断言改为用 `_real()`（`normcase(realpath(...))`）归一化后再比较。

### 依赖

- **PyQt6 6.11.0 → 6.12.1**（含 Qt 6.11 → 6.12）：Dependabot 升级，已核验主题与控件无视觉回归（暗 / 亮两套主题 × 视频 / 图片 / 音频 / 历史 4 页截图逐像素一致，差异像素 0），473 用例 + 19 legacy 用例在 6.12.1 下全绿，CI（干净 Windows runner）同样通过。

## v5.5.1（2026-12-04）

### 修复

- **TUI 音频参数缺标签**：音频格式、音频码率下拉框此前只显示「自动」，分不清对应哪一项；现在补上「音频格式」「音频码率」标签（视频编码器 / 编码预设 / 旋转也一并补齐）。
- **TUI「批量」按钮被截断**：4 个操作按钮挤在一行时超出 50 列侧栏、右侧按钮文字被裁掉；改为两行（开始转换 / 取消、批量 / 预览），全部完整可见。

## v5.5.0（2026-12-04）

### 修复

- **转换成功却提示"转换失败，返回码: None"**（用户日志里连续出现 5 次）：`_run_ffmpeg()` 用独立读取线程消费 FFmpeg 输出，管道 EOF 时读取线程先结束、主循环直接 break，`process.returncode` 仍是 `None`，于是被当成失败。现在读取结束后显式 `wait()` 取真实返回码（`_wait_returncode()`）；返回码取不到但输出文件确实生成时按"完成（有警告）"处理；并用运行前后的 `(大小, mtime)` 快照判断输出是否真的写出来（避免旧文件残留误判）。取消后即使留下文件也不会被判成功。
- **报错日志不明确**：失败时不再只写一行"转换失败，返回码: X"。现在日志文件 `history/converter.log` 会记录**完整 FFmpeg 命令、返回码、输出文件大小、FFmpeg 输出尾部 20 行**，并由 `_explain_failure()` 把常见错误归类成中文原因（磁盘空间不足 / 权限或文件被占用 / 输入文件损坏 / 编码器不支持 / 驱动过旧 / 输出无法写入…）；日志面板同步显示原因 + 最后几行 FFmpeg 输出，并提示完整日志路径。
- **GPU 检测识别不到显卡、且静默回退 CPU**：新增 `core.ffmpeg.GPUStatus`，在编码器实测之外用 **nvidia-smi / WMI** 探测真实显卡（型号 + 驱动版本），把失败归类为 `driver_too_old`（例如内置 FFmpeg 9.1 的 NVENC 需要 NVIDIA 驱动 ≥ 610.00）、`driver_missing`、`runtime_missing`、`encoder_missing`、`verify_failed` 等，并生成可执行建议（更新驱动 / 使用 7.x 及更早的 FFmpeg / 自动回退 CPU）。"识别到显卡但不可用"改为 WARNING 级别，不再只记 DEBUG。
- **GPU 转换失败不再白等**：GPU 编码/解码路径失败（如 `-hwaccel` 与具体视频不兼容）时自动用 CPU 重试一次（`_retry_with_cpu()`），超时、已取消、磁盘/权限/输入损坏类失败不重试。

### 变更

- **硬件加速可用时默认开启**：GUI 视频页的「启用 GPU 加速」复选框、批量转换对话框的「GPU 加速」、TUI 的 `use-gpu` 开关在检测到硬件编码可用时默认打开（用户仍可手动取消；硬件编码不可用时保持禁用/关闭）。历史回放会按记录还原，不会把 CPU 转换记录误变成 GPU。
- GUI 状态栏显示真实显卡型号与不可用原因（`GPU: NVIDIA GeForce RTX 4060（未启用：驱动过旧）`），悬停可看完整诊断与修复建议；视频页日志面板输出同样的建议；GPU 复选框 tooltip 说明原因。
- TUI 状态栏/日志用中英成对文案说明 GPU 结论与建议，英文界面不再出现中文段落。
- `detect_gpu()` 的缓存改为保存完整 `GPUStatus`，三个页面的转换器仍共享一次检测。
- 日志文件补充启动环境摘要（FFmpeg 路径、GPU 原因码/型号/驱动版本），便于排障。

## v5.4.1

### 变更

- 发布包支持 **Slim / Full 两种变体**，GUI 与 TUI 各出两套（共 4 个包）：
  - **Full**：内置 `ffmpeg.exe` + `ffprobe.exe`（来自 `ffmpeg/` 目录或 `FFMPEG_PATH`），完全离线可用；
  - **Slim**：不内置 FFmpeg，启动时优先复用本机版本，缺失时只询问一次是否用 winget 自动安装。
- `build.py` 新增 `--variant slim|full|both` 与环境变量 `MC_VARIANT`（默认 `full`，兼容旧行为）；产物命名：Full 沿用原名，Slim 加 `-slim` 后缀（`MediaConverter-slim/`、`MediaConverterTUI-slim/`）。
- Full 版缺少 FFmpeg 时明确报错并提示获取方式（`FFMPEG_PATH` / `ffmpeg/` / `FFMPEG_AUTO_DOWNLOAD=true`），不再静默产出无 FFmpeg 的“Full”包。
- `APP_VERSION` 升至 `5.4.1`。

## v5.4

### 新增

- **Textual TUI 终端界面**：入口 `tui.py`，包 `tui/`；布局为顶部 `Header` + 左栏配置（媒体类型 / 输入文件 / 输出格式 / 视频·图片·音频参数 / 输出目录 / 操作按钮）+ 右栏（状态文案 + 进度条 + ETA + 日志·结果 `TabbedContent`）+ 底部 `Footer`。
- TUI 功能：单文件转换、批量转换（弹窗多行粘贴路径，并发 2）、文件信息探测、黑边检测、命令预览、转换历史（结果表 + 过滤）。
- TUI 快捷键：`c` 转换 / `x` 取消 / `b` 批量 / `p` 预览命令 / `i` 读取信息 / `d` 检测黑边 / `f` 过滤结果 / `r` 刷新历史 / `q` 退出。
- `tui/i18n.py`：`t('中文', 'English')` 成对文案，语言由环境变量 `MEDIACONVERTER_LANG=zh|en` 或系统语言决定。
- `tui/log_bridge.py`：控制台日志闸门 + logging → 日志面板桥接；运行日志写入 `history/converter.log`。
- **FFmpeg 本机检测 + winget 一键自动安装**（新增 `core/ffmpeg_setup.py`）：按「`FFMPEG_PATH` → 本机安装（PATH / WinGet / Scoop / Chocolatey / 常见目录）→ 随包内置」顺序选择 FFmpeg；本机与内置都没有时弹一次安装询问（GUI 对话框 / TUI 模态），选「是」后台执行 `winget install --id Gyan.FFmpeg -e` 并自动重新检测。
- 安装询问**只提醒一次**：状态持久化在 `history/ffmpeg_setup.json`，删除该文件可恢复询问。
- GUI 新增 `gui/workers/install_ffmpeg_worker.py`（QThread 包装 winget 安装，输出实时进日志面板）；TUI 新增 `InstallFFmpegModal` 安装询问弹窗。

### 变更

- GUI（`main.py` + `gui/`）与 TUI（`tui.py` + `tui/`）完全解耦、互不 import，只共享 `core/`。
- `build.py` 支持 `--ui gui|tui|both`（默认 `gui`，兼容旧用法）与环境变量 `MC_UI`，新增 `--dry-run` 只打印 PyInstaller 参数。
- TUI 打包产物 `MediaConverterTUI/` 保留控制台窗口（不加 `--windowed`），并用 `--collect-all=textual --collect-all=rich` 收集样式与数据文件；GUI 产物 `MediaConverter/` 行为不变。
- PyInstaller 改为延迟导入，`build.py` 可被测试直接 import。
- `core/ffmpeg.py` 的 `find_ffmpeg()` 改为复用 `core.ffmpeg_setup.candidate_paths()`：**本机安装优先、内置兜底**（`FFMPEG_PATH` 仍最高）；`_find_ffprobe()` 增加 `shutil.which` 回退。
- `APP_VERSION` 升至 `5.4`（版本号与 README / CHANGELOG 同步）。

### 修复

- **TUI 左栏参数被截断**：`#video-params` 等容器默认 `height: 1fr`，导致参数组撑满视口、子控件溢出压盖下方「输出目录 / 操作按钮」且侧栏无法滚动；改为 `height: auto` 后侧栏内容可滚动（回归测试 `test_sidebar_content_scrollable_and_not_clipped`）。
- TUI 初始化未完成时按 `i` 会因 ffprobe 尚未就绪而静默失败；现在明确提示并拦截，初始化日志也不再丢失。

### 说明

- 视频拼接（concat）与主题切换为 GUI 专属，TUI 不提供。
- TUI 运行依赖 `textual`（已加入 `requirements.txt`；GUI 不需要）。
- 冻结环境冒烟可用 `MC_TUI_SMOKE=1` 只验证「可导入」、不启动界面。
