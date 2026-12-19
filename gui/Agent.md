# gui 层（PyQt6，WinUI 3 风格双主题）

GUI 与 `tui/` **互不 import**，只共享 `core/`。入口 `main.py`：建 `QApplication` → 平台适配 → `ThemeManager` 加载 QSS → `MainWindow`。

## 组成

| 路径 | 职责 |
|---|---|
| `main.py` | 入口：日志、`configure_application()`（Linux `desktopFileName`、非 Windows `Fusion` 风格、PNG/ico 图标）、主题与主窗口 |
| `main_window.py` | 薄壳：任务树侧栏 + `QStackedWidget` + `BackgroundHost`→`centralWidget`；`route_changed` 处理二级任务路由（视频页 `_task_mode` / 批量页 / 常规页面）；**每页独立 `MediaConverter` 实例**（互不阻塞）；状态栏（`_status_label` + GPU badge + 版本）；响应式断点；Ctrl+1..5、`Ctrl+,` 设置、`F1` 关于；启动时把 `AppSettings` 统一应用到各页面（`_apply_startup_settings`）与 `_apply_background_settings()` |
| `pages/convert_page.py` | 自包含转换页（实例化 3 次：视频/图片/音频）：`PageHeader` → `QSplitter`（左：源文件/格式/输出位置；右：方案摘要卡 + 常用项）→ 底部动作条。完整 `ParamPanel` 收进右侧 `SideDrawer` 高级设置抽屉（`_drawer`）；视频页 `_task_mode` 支持 `convert`（格式转换）/ `compress`（压缩体积，显示目标大小卡、`check_compress` 保持开启） |
| `pages/edit_page.py` | 视频剪辑页（栈索引 3）：顶部 mpv 预览 + 参数栏，下半区「视频池（`gui/widgets/media_pool.py`）+ `TimelineView` 多段序列」双窗口：导入进池 → 双击 / 拖到时间轴 → 入出点与画面参数 → 导出；时间轴卡「裁剪」按钮 / `Ctrl+K` 从游标裁成两段，时间轴中键在鼠标位置裁断；单段走 `ConvertWorker` / `build_export_plan`，多段走 `core/sequence_export.build_sequence_plan` + `EditExportWorker`；预览画质档位 / 720p 代理见 `docs/agent-guides/video-editing.md` |
| `pages/batch_page.py` | 批量处理页（栈索引 6）：`BatchPage(BatchDialog)` 嵌入主窗口页面栈；隐藏模态对话框的「关闭」按钮，补 `is_converting` / `cleanup` / `conversion_done` / `set_hardware_acceleration` / `set_gpu_available` |
| `pages/settings_page.py` | 独立设置页（栈索引 5，非导航项）：外观 / 自定义背景（图片 / 透明度 / 模糊 / 柔和遮罩 / 填充方式）/ 窗口 / 性能（GPU 硬件加速总开关 + 状态）/ 预览画质与代理缓存 / 文件与历史；只读写 `AppSettings` 并发信号，背景改动经 `background_changed` → `MainWindow._apply_background_settings()` |
| `widgets/` | `sidebar`（可展开任务树：一级模块 + 二级任务；`NAV_TREE` / `route_changed(str)`）/ `side_drawer`（右侧高级设置抽屉：遮罩点击 / Esc / 收起按钮关闭，宽 780）/ `background`（`BackgroundHost` 壁纸绘制层：cover / contain / stretch、透明度、主题遮罩、缓存 QGraphicsBlurEffect 模糊）/ `param_panel` / `form_helpers` / `progress_panel` / `file_drop` / `format_selector` / `history_table` / `card` / `responsive` / `media_pool`（视频池：多选导入 / 拖拽 MIME / 双击加入时间轴）/ `preview_stage`（按显示比例摆放 mpv 视频层，消除黑边）/ `timeline`（QGraphicsView 多段时间轴：每段胶片条 + 段分隔 + 游标 + 入出点手柄 + 缩放 / 关键帧吸附 + 拖放插入 + 素材块拖拽换位 + 右键删除 + 中键裁断 `clip_split_requested`；尾格 clipping 不压缩）/ `crop_overlay`（交互式框选裁剪：源帧定格 + 8 手柄 + 比例锁定 + 回车/Esc，与数值框双向同步）/ `edit_advanced`（速度/降噪/补帧/分析/字幕/水印/元数据/分段面板） |
| `dialogs/` | 批量 / 媒体信息 / 关于 / 更新提醒 |
| `workers/` | QThread 封装：转换、批量、GPU 检测、裁剪、信息、缩略图、安装 FFmpeg、更新；`edit_workers`（雪碧图 / 关键帧）、`analysis_worker`（`AnalysisWorker` 分析 / `StreamsWorker` 轨道列表）、`edit_export_worker`（高级导出）、`proxy_worker`（720p 预览代理生成 / 进度 / 取消） |
| `theme.py` + `styles/material.qss` | 双主题 token + QSS 模板（`{token}` 占位） |
| `design.py` | 布局数字唯一来源（间距 / 圆角 / 控件高度 / 断点 / 快捷键序列） |
| `anim.py` | 动效唯一来源：WinUI 时长档位、cubic-bezier 缓动、页面刷新过渡、系统动画开关 |

## 主题与 QSS（硬规则）

- 颜色只能来自 token：`material.qss` 里全部是 `{token_name}`，由 `ThemeManager.load_theme()` 注入；Python 侧用 `theme_manager.tokens.get(key)`，**禁止内联硬编码颜色**。
- WinUI 资源是带 alpha 的分层填充，`_build_tokens()` 按 base → layer → card → control 预混合成实色（QSS 不能叠加背景层）；token 名与 WinUI 资源名对齐（`card` / `control` / `stroke` / `text_secondary` / `accent_fill` …）。
- 图标是每个主题渲染的 SVG（`history/.icons/<theme>/`），QSS 用 `{icons_dir}`；控件缓存图标后必须实现 `refresh_icons()` / `refresh_theme()`，主题切换后重新调用。
- 字体：QSS 注入 `{font_family}` / `{font_mono}`，Windows 族名（Segoe UI Variable / Microsoft YaHei UI）排在前，追加 PingFang SC / Noto Sans CJK SC 等 POSIX fallback。
- 控件高度：`design.apply_control_height(widget, base)` 在 Windows 仍 `setFixedHeight(base)`；非 Windows 改最小高度（字体行高 + padding），QSS 侧同源注入 `{minh_*}`，避免 CJK 裁字。
- `QWidget` 子类要画 QSS 背景必须 `WA_StyledBackground`（Sidebar / sidebarSep / centralWidget 已设）。
- **自定义背景**：`MainWindow.centralWidget` 是 `gui.widgets.background.BackgroundHost`。`_apply_background_settings()` 从 `AppSettings.background_*` 读图片 / 透明度 / 模糊 / 遮罩 / 填充方式，成功加载后调 `ThemeManager.set_glass_background(True)` 再把页面、侧栏、卡片 token 换成半透明（`page_bg` 透明、`card` 0.86、`sidebar_bg` 0.62；`centralWidget` 自绘壁纸）。`QFrame#card[drawer="true"]` 保持 `{dialog}` 不透明（高级设置可读）；`ThemeManager.qss_text()` 不修改原始 `tokens`，只改本次渲染副本。主题切换时 `_refresh_theme_ui()` 把 base 同步给 host 并重绘；`BackgroundHost` 只在窗口尺寸 / 填充 / 模糊变化时重算缩放缓存，改透明度 / 遮罩只重绘。`tests/test_gui_background.py` 覆盖绘制 / 玻璃 QSS，`TestCustomBackground` 覆盖接线。
- `BackgroundHost` 的 `paintEvent` 在启用且图片成功读取时不调用 `super().paintEvent`（自行填 base + 壁纸 + 遮罩）；禁用 / 读图失败回退 `super().paintEvent()` 走普通 QSS。`QImageReader.setAutoTransform(True)` 处理 JPEG 方向；空路径 / 不存在文件 `set_background()` 返回 False 并把错误放 `load_error`。

## 线程与 worker 生命周期

- 每个 `ConvertPage` 自己管 `_worker` / `_batch_worker` / `_crop_worker`；各页面 `MediaConverter` 独立。`EditPage` 也一样：`_worker`（导出）/ `_sprite_worker` / `_keyframe_worker` / `_info_worker` / `_analysis_worker` / `_streams_worker` / `_proxy_workers`（720p 预览代理，可多段并行），统一登记在 `_pending_workers` 里等待原生 `finished` 再释放，并额外持有 mpv 播放器（`_pipeline`）。
- **业务完成信号叫 `done`，不要覆盖 `QThread.finished`**（`MediaWorker` 已定义 `done(bool, str)`）：覆盖同名信号会把 `deleteLater` 挂到 `run()` 返回前发出的业务信号上，实测触发 `QThread: Destroyed while thread is still running` 并 abort。线程生命周期只用原生 `finished`。
- 重新开始转换：断开旧 `done` → `converter.cleanup()` 杀 ffmpeg → `requestInterruption()` → `wait(10000)` → `self._worker = None`。
- **结束后必须把 worker 置 None**（`_on_convert_done` / `_on_cancel` / `cleanup`），别只依赖 `deleteLater`；但处置顺序是先挂到 `_pending_workers`、等原生 `finished` 再 `deleteLater`。

- **禁止 `QThread.terminate()`**；`_stop_worker(worker, wait_ms)` 超时后把 worker 放进 `_pending_workers` 并连 `finished → deleteLater`（不能删除运行中的 QThread）。
- 对话框 `closeEvent` 先断开 `log/progress/progress_pct/eta/done` 再取消 worker，防止信号投递到已销毁对象。
- 对话框 `closeEvent` 清理完必须调 `super().closeEvent(event)`：`QDialog` 的默认实现内部 `reject()` 才会发 `finished`，只 `event.accept()` 会跳过它，主窗口缓存的对话框永不清理 → 表现为「关于 / 更新窗口只能打开一次」。主窗口复用缓存实例前用 `MainWindow._reopen_dialog()` 判 `isVisible()`，隐藏未销毁的旧实例走 `_discard_dialog()` 后重建（`raise_()` 对不可见窗口是空操作）。
- 批量对话框：取消后 `wait(10000)` 超时**不能**把 `_is_running` 置 False（否则随后到达的 `all_done` 被丢弃，按钮永久禁用）；`BatchWorker` 必须在 `finally` 里 emit `done`，线程释放只由原生 `finished` 驱动。
- `main.py` 安装 `sys.excepthook` / `threading.excepthook` / `qInstallMessageHandler`：PyQt6 对槽与 `QThread.run` 中逃出的异常默认 `qFatal`，GUI 是 `--windowed` 打包，不接管就会「窗口突然消失且无日志」。
- 历史回放 `ParamPanel.apply_options()` 必须先 `_reset_controls()` 再写字段，否则没有裁剪 / 截取的记录会沿用上一条记录的参数。
- 更新包缓存的 SHA256 复核走 `UpdateCacheWorker`（后台线程），不要在 `showEvent` 的 GUI 线程里哈希整包。

- 无父控件的 `QWidget` 本身就是顶层窗口：构造期间先 `addWidget`/`setParent` 再 `setVisible`，否则 Windows 启动会连续闪窗（回归测试 `test_gui_no_flash_windows.py`）。

## 导航 / 页面栈

- **左侧导航是「一级模块 + 任务二级页」**（`Sidebar.NAV_TREE`）：视频 → 格式转换 / 压缩体积 / 批量处理；图片 → 格式转换；音频 → 格式转换；剪辑 → 视频剪辑；「记录 / 历史记录」是独立一级项，设置 / 关于在底部。点一级模块会展开并进入该组上次使用的任务页（首次为第一个子页）；右侧箭头只负责展开 / 收起、不切页；同时间只展开一组。折叠成 64px rail 时二级任务隐藏，点一级图标会先展开侧栏再进入任务。
- **路由**：`Sidebar.route_changed(str)` + `MainWindow._on_route_changed()` 负责 `video.convert` / `video.compress`（同一视频页切 `_task_mode`），`video.batch` 进批量页，其余页面路由由 `page_changed(int)` 照旧切换栈。`Sidebar.page_changed(int)` 保留旧页面栈索引语义；`_on_click(idx)` / `set_active(idx)` 仍接受旧的 0-4 页索引并映射到默认任务（Ctrl+1..5 / 历史回放不变）。`clear_active()` 清空高亮（设置页不是导航项）。
- **栈索引**：`0-2` = 视频 / 图片 / 音频转换，`3` = 视频剪辑（`_EDIT_INDEX`），`4` = 历史记录（`_HISTORY_INDEX`），`5` = 设置（`SettingsPage`），`6` = **批量处理**（`BatchPage(BatchDialog)` 嵌进页面栈，隐藏对话框的「关闭」按钮，由左侧导航切走；共用视频页 converter）。共用 converter 时两页 `shared_busy_checker` 互相检查对方 `is_converting()`，批量 / 单文件转换不允许并发（`reset_cancellation()` 会作废对方在途任务）；`_PAGE_ORDER` 只包含三个转换页，历史回放路由仍按 0-2。新增页面时同步 `_connect_signals`（`status_message` / `conversion_done`）、`_apply_responsive`、`_refresh_theme_ui`、`closeEvent` 清理与 `_any_conversion_running` / `_tray_output_dir` 候选列表。
- 转换页主页不再铺满 `ParamPanel`：右栏是 `summary_card`（`summaryPanel` + `summaryKey` / `summaryValue` + 常用画质 / 质量 / 码率按钮 + `btn_advanced`）；完整参数面板在 `SideDrawer` 的 `param_card` 里，按钮 / 抽屉 `closed` 信号 / 预设应用后刷新摘要。抽屉宽 780，桌面上不会出现横向滚动条；窄窗口允许出现滚动条而不是裁掉右列控件。`ParamPanel` 的水平滚动策略因此从 AlwaysOff 改为 AsNeeded（剪辑页仍自行保持无横向滚动）。
- **压缩体积**是视频页的第二个任务模式（不是新 `ConvertPage`）：`set_task_mode('compress')` 把页头换成「压缩体积」、中间显示目标大小卡 `compress_card`（`compress_target` 与 `param_panel.spin_compress` 双向同步）、隐藏摘要卡与顶栏批量按钮、自动选 MP4、底部按钮改为「开始压缩」；压缩模式强制 `check_compress` 开启，切回 `convert` 再清掉。`_update_compress_estimate()` 用 `target_size_to_bitrate` 估算码率；`_on_compress_toggled` 防止在抽屉里把压缩开关关掉后误走普通转换。

## 视频剪辑页（libmpv 预览 + 多段序列）

- 预览用 libmpv 嵌入 `QWidget.winId()`；`python-mpv` 是**可选运行库**：`core/preview_pipeline` 懒加载，缺 DLL 时 `PreviewPipeline.available()` 为 False，页面显示中文原因并保持「可编辑 / 可导出」。
- **预览黑边**：`PreviewStage`（`gui/widgets/preview_stage.py`）按「源尺寸 → 裁剪 → 旋转 → 输出尺寸」算显示比例，只把 `preview_surface` 摆成该比例并居中；`_update_preview_aspect()` 在选段 / 画面参数变化时同步，`video_resized` 触发 vf 重建。不要把 `preview_surface` 直接塞进布局当满幅矩形。
- **画质档位 / 代理**：四档 `original / standard / smooth / smart`（`core.preview_quality`）；`smart` 对 >1080p 素材先以 mpv 硬解 + vf 实时降到 720p 播放，同时启动 `ProxyWorker` 后台生成 720p 代理；代理就绪后**立即异步切源**（保留 `time-pos` / 播放状态），`_preview_source_for()` 决定预览用代理还是原片，`_preview_model_for_source()` 把源像素裁剪框换算到代理坐标；代理缓存由 `core.proxy_cache` 管理（`tmp/proxy`，LRU 2GB / 不缓存，设置页可清理），**导出永远用原片**。
- **硬件加速总开关**：唯一入口是设置页「性能」（`AppSettings.hardware_acceleration`）；转换页 / 剪辑页 / 批量对话框不再显示 GPU 复选框（保留隐藏镜像 `check_gpu` 供历史回放与测试），MainWindow 启动与切换时通过 `set_hardware_acceleration()` 同步到所有页面。
- **offscreen 环境禁止建播放器**：`winId()` 返回 1（非 HWND）。`EditPage._ensure_preview()` 先判断 `QApplication.platformName()` 与 `win_id <= 1`；`tests/test_gui_edit_page.py` 全部走降级路径。
- 多段序列：`EditPage._sequence`（`core.sequence.Sequence`）是唯一序列状态；导入视频只进视频池（`MediaPool`，Ctrl+O 多选 / 拖文件进池），双击池条目或拖到时间轴才上轨（`open_file()` 外部入口仍直接加一段，兼容历史回放/主窗口）；入 / 出点按「当前选中段」的源内时间，预览跨段自动切源（段尾提前量 + ab-loop 回绕兜底 + 切源后重新武装，见 `docs/agent-guides/video-editing.md` 契约 9）；`Delete` /「移除片段」/ 右键素材块删除当前段，空轨道或未选段时提示先拖入。**音轨判定不能只看 `get_file_summary()`**：`InfoWorker` 会合并 `get_streams()` 的 `streams` / `audio_codec`，`_on_streams_ready` 还要回填已在序列（含已拆分）片段的 `has_audio` / `audio_codec`；否则 `has_audio=False` 会让多段导出给真实音轨补 `anullsrc`。
- 多段导出：`core/sequence_export.build_sequence_plan()` 多输入 + `concat` 滤镜统一分辨率 / 帧率 / 音轨（无音轨段补 `anullsrc`）；**多段不支持高级处理与流复制**，页面禁用对应控件并提示；目标尺寸 / 帧率取参数或第一段。
- 参数改动 150ms 防抖（`design.EDIT_PREVIEW_DEBOUNCE_MS`）后重建 mpv `vf`；播放游标用 QTimer 轮询 `time_pos`（`EDIT_PLAYHEAD_POLL_MS`），**不要**把 mpv `observe_property` 回调直接接到控件（它在 mpv 事件线程执行）。完整线程 / 预览契约见 `docs/agent-guides/video-editing.md`。
- 时间轴 `TimelineView` 只发信号（`seek_requested` / `range_changed` / `clip_selected` / `clip_trim_changed` / `clip_dropped` / `clip_delete_requested` / `clip_moved` / `clip_split_requested` / `scrub_started/finished` / `zoom_changed`），页面负责写 `Sequence` / `EditModel`；点击素材块的「选中 + 切源 + 定位」统一由 `seek_requested` 处理（不先单独发 `clip_selected`，避免无定位地切源）；中键在时间轴上按下只发 `clip_split_requested(鼠标位置对应的序列时间)`（不改选中 / 游标 / 不触发 scrub），页面 `_split_sequence_at()` 用 `Sequence.split()` 裁成前后两段并选中后段；「裁剪」按钮 / `Ctrl+K` 取 `timeline.playhead` 走同一路径；滚轮缩放、Shift 吸附关键帧、←/→ 逐帧、Alt+I/Alt+O 设入出点；**右下角缩放滑条**由模块级函数 `_zoom_from_slider()` / `_slider_from_zoom()`（对数刻度）双向同步，`fit_to_width()` 是「适应」按钮。
- 时间轴渲染契约（多段：每段等比分格胶片条 + 2px 段间分隔、选中段描边 / 入出点手柄 / 段名 chip、总时长 = Σ 段时长、最小缩放 0.2px/s；帧宽 = 轨道高度 × 源宽高比）见 `docs/agent-guides/video-editing.md`，改前先读。
- 「高级处理」卡在 `gui/widgets/edit_advanced.py`：速度/降噪/补帧/响度/静音切除、分析按钮（黑场/静音/场景/音量/响度/自动修剪）、关键帧列表、音轨/字幕轨、烧录字幕、文字/图片/视频水印与画中画、元数据/封面/分段。面板只发 `changed` / `analysis_requested` / `keyframe_jump_requested`，不直接碰子进程。
- 导出分支：单段时 `EditModel.has_advanced_effects()` 为真用 `core/export_plan.build_export_plan()` + `EditExportWorker`，否则走 `ConvertWorker`；多段时走 `core/sequence_export.build_sequence_plan()` + `EditExportWorker`。两条路径共用 `ProgressPanel` / 取消 / GPU 回退 / 历史记录。
- 导出前必须做 `EditModel.validate()`（单段按当前段时长）与流复制关键帧校验（`converter.get_keyframes()`，仅单段流复制）；轨道为空 / 未选段时先提示从视频池拖入。
- `cleanup()` 顺序：停计时器 → 停预览/分析/代理 worker → `PreviewPipeline.close()`（`terminate()`）→ `cleanup_sprites()` 删 `tmp/sprites/`；缓存模式为「不缓存」时额外 `proxy_cache.clear()`；`mpv.terminate()` 不可在 mpv 事件线程内调用。

## 参数面板响应式（剪辑页 / 转换页）

- 通用件在 `gui/widgets/responsive.py`：`FieldRow`（标签在左；行窄于「标签 + 字段最小宽度」时标签移到字段上方，符合 Fluent 2 表单规范，`minimumSizeHint` 按堆叠态计算）、`ResponsiveRow`（整行放不下 → 纵向堆叠，`minimumSizeHint` 允许被压到堆叠宽度）、`ResponsiveGrid(items, max_columns=N)`（等宽按钮折行、固定高度）。
- 数值来自 `design.EDIT_PARAMS_MIN_W = 320`（右栏最小宽度）与 `design.INPUT_MIN_W = 68`（紧凑输入控件最小宽度）；`EditPage.params_scroll` 的水平滚动条恒定关闭，参数卡内部不允许出现水平滚动条或控件裁切。
- 剪辑页下半区布局：视频池默认宽度 `design.POOL_DEFAULT_W = 340`（最小 `design.POOL_MIN_W = 260`）、时间轴 `design.TIMELINE_MIN_W = 260`，水平 `QSplitter` 中池固定宽度、时间轴拉伸；池条目文件名中间省略（保留扩展名）、信息行右省略并带完整悬停提示，避免中文长文件名被硬裁；时间轴最小缩放 `design.TIMELINE_MIN_PX_PER_SEC = 0.2`（长序列「适应」也能整段可见）。
- 视频池条目是 `QListWidget.setItemWidget` 的两行控件：QSS `QListWidget::item` 的 `padding` 会把条目控件上下各压掉 8px（文字被裁），`material.qss` 对 `#mediaPoolList::item` 显式 `padding: 0`；`_ClipItemWidget.polished_size_hint()` 另加 1px 抵消 QSS `border-bottom`。改池子样式或高度时先看 `tests/test_media_pool.py::TestItemVerticalLayout`。
- **视频池空状态用 `QStackedWidget`，不要用裸 `QStackedLayout`**：对一个还没有父容器的 layout 调用 `addWidget()` 会立刻显示第一个子控件，而子控件此时也没有父控件，Windows 会先映射出一个独立小窗口，表现为启动闪窗；回归测试 `tests/test_gui_no_flash_windows.py::test_media_pool_does_not_show_orphan_label`。
- 回归测试：`tests/test_gui_edit_page.py::TestResponsiveLayout`、`tests/test_responsive.py`。取舍与验收细节见 `docs/agent-guides/video-editing.md`。

## 动效规范（WinUI 3 / Fluent）

**唯一来源是 `gui/anim.py`**：控件里禁止 `setDuration(160)`、`QEasingCurve.Type.OutCubic` 这类自写参数（`tests/test_winui_spec.py` 用 AST 扫描兜底，新增违规会直接失败）。

| 用途 | 参数 | WinUI 依据 |
|---|---|---|
| 时长档位 | `DURATION_FASTER 83` / `DURATION_FAST 167` / `DURATION_NORMAL 250` / `DURATION_SLOW 333` | `ControlFaster/Fast/NormalAnimationDuration`（333ms 是 Flyout 等大面板的字面量） |
| 进场缓动 | `EASE_ENTER` = `cubic-bezier(0, 0, 0, 1)`（Fast Out, Slow In） | Timing and easing |
| 退场缓动 | `EASE_EXIT` = `cubic-bezier(1, 0, 1, 1)`（Slow Out, Fast In） | 同上 |
| 既有元素点到点 | `EASE_MOVE` = `cubic-bezier(0.55, 0.55, 0, 1)` | Motion in Windows 用途表 |
| 纯透明度 | `EASE_FADE` = Linear，83ms | 同上「Bare Minimum」 |
| 页面切换 | `page_enter()`：上滑 24epx / 400ms（`EASE_ENTER`）+ 淡入 200ms | `NavigationThemeTransition` / 页面刷新（`EntranceNavigationTransitionInfo`） |

- 切页一律 `anim.page_enter(page)`；内容出现/消失用 `fade_in` / `fade_out`；折叠展开、侧栏折叠、进度条取值用 `animate_height` / `animate_fixed_width` / `EASE_MOVE`。
- 位移必须走布局（`contentsMargins`），**不能**直接改 widget 几何——后者会被布局在下一帧覆盖；`page_enter` 结束（或被中断）时恢复原始边距。
- **必须尊重系统动画开关**：`anim.motion_enabled()` 的优先级是「代码覆盖 > `MEDIACONVERTER_REDUCE_MOTION=1` > Windows『设置 → 辅助功能 → 动画效果』（`pc.animations_enabled()`，读 `SPI_GETCLIENTAREAANIMATION`）」。关闭时不播动画、直接落终态并同步调用 `on_finished`，绝不把控件留在半透明 / 半高状态。
- Qt 限制：QSS 没有 transition，也没有 focus-visible（鼠标点击同样触发 `:focus`），因此焦点视觉仍是 1px 强调色描边，不做 WinUI 的 2px 外置焦点矩形——写进规范前先确认不会让鼠标用户看到“键盘焦点”。

## 平台适配（GUI 侧）

- 打开输出目录 / 定位文件：统一 `pc.open_path()` / `pc.reveal_path()`（macOS 没有 `xdg-open`）。
- 非 Windows 默认 `Fusion` 风格；Linux 设置 `app.setDesktopFileName("mediaconverter")`；图标优先 `ico/MediaConverter.png`，缺省回退 `ico/Miku.ico`。
- 快捷键：`design.shortcut_sequences("Ctrl+O")` 在 macOS 额外注册 `Meta+O`。
- 文件对话框过滤器写 `所有文件 (*)`，不要 `*.*`（GTK/macOS 原生对话框看不到无扩展名文件）。
- 批量文件名清洗按平台：Windows 保留非法字符集 + 保留名（CON/PRN/AUX/NUL/COM1-9/LPT1-9）+ 结尾空格/点；POSIX 只禁 `/` 与 NUL。
- 命令预览：非 Windows 用 `pc.shell_join()`（zsh 下 `$`/反引号安全）。
- FFmpeg 缺失提示 / 更新动作按平台分支：Windows 保留 winget 自动安装与一键更新；macOS/Linux 只给安装命令、更新只跳 Release 页。

## 常用约定

- GPU 展示：`param_panel.set_gpu_status(status)` 接收 `GPUStatus`；不可用时禁用复选框并把原因写进 tooltip；`hardware_type` 支持 `nvidia/amd/intel/apple/vaapi`，编码器优先用 `status.encoder`。
- GPU 高级参数：转换页「编码设置 → 编码细节」、剪辑页「导出设置」与批量对话框都有 `combo_rate_control`（由 `core.options.RATE_CONTROLS` 生成）与 `check_lookahead` + `spin_lookahead`（0-`MAX_LOOKAHEAD`）；`get_options()` / 导出计划写入 `ConvertOptions.rate_control/lookahead`，`apply_options()` 负责回放。流复制时禁用。
- **格式默认参数基线**：`convert_page._get_options(sel)` 会用 `core.options_builder.merge_options()` 把 `converter.get_default_opts(fmt, media_type)` 合并进来（界面值等于 `ConvertOptions()` 默认值时采用基线）。**智能压缩路径必须传 `with_baseline=False`**——它按目标大小自行反推码率，注入基线里的 `quality` 会和 `-b:v` 打架。新增第三条转换路径时同样要接这个合并，否则会重现「单文件页与批量页结果不一致」。
- 参数预设：`param_panel` 顶部「参数预设」组（应用 / 保存 / 删除 / 导入 / 导出），走 `core.presets`；保存时带当前输出格式，应用后通过 `preset_applied` 信号让页面同步 `FormatSelector`。
- 批量队列：`BatchDialog` 的「上移 / 下移」只在开始前调整提交顺序；「暂停 / 恢复」在运行中调用 `BatchWorker.pause()/resume()`，只阻止未开始任务，正在转换的任务继续完成。
- 更新动作：安装版可见地拉起安装向导（脚本无 `/SILENT`），便携版拉起带进度窗口的更新器；对话框文案会在应用时说明「按向导操作」或「更新窗口显示进度」。
- `progress_panel` 用 `QTextEdit` + `insertHtml()`/`insertBlock()`（`appendHtml()` 已在 PyQt6 6.7 移除）；ffmpeg 原始行先 `html.escape`；日志默认折叠，warning/error 自动展开。
- 状态栏消息用动态属性 `level` 驱动 QSS，不写 inline stylesheet。
- 关于 / 更新设置：`about_dialog.py`；更新提醒：`update_dialog.py`；网络与版本比较全部在 `core/updater.py`。

## 系统托盘（关闭到托盘）

- **点窗口 × 时收进托盘**（**不是**最小化——最小化仍是普通最小化，`changeEvent` 不再拦截）；偏好存 `history/settings.json`（`core.app_settings.AppSettings`：`close_to_tray` 默认开、`close_tray_asked` 记录是否问过），「关于」→「窗口」卡片的「关闭窗口时缩小到系统托盘」可关闭，切换后立即生效（`MainWindow._set_close_to_tray()`），不需要重启。
- **首次关闭询问**：`_resolve_close_action()` 在 `closeEvent` 里决定 `'tray' / 'quit' / 'cancel'`；未询问过时弹「缩小到托盘 / 直接关闭 / 取消」+「记住我的选择」，勾选则写回 `close_to_tray` 并标记 `close_tray_asked`；不勾选则下次关闭继续问；取消 = `event.ignore()`，什么都不改。
- **必须能真正退出**：托盘菜单「退出」、自动更新重启会先置 `_force_quit = True` 再 `close()`，绕过「关闭到托盘」；`_teardown_tray()` 只在真正退出（或用户在「关于」里关掉开关）时调用。
- `MainWindow._setup_tray()` 只在 `close_to_tray` 为真 **且** `QSystemTrayIcon.isSystemTrayAvailable()` 为真时创建托盘图标。GNOME 未装 AppIndicator 扩展等场景没有托盘，此时 `close_to_tray` 不生效、关闭窗口直接退出——否则窗口会被藏进不存在的地方。
- 托盘菜单「显示主窗口 / 打开输出目录 / 关于 / 分隔 / 退出」，全部带 Fluent 线性图标（`theme.icon_path()` 的 `window` / `folder` / `info` / `power`，主题切换后 `_apply_tray_icons()` 重取）；`aboutToShow` 时 `_refresh_tray_menu()` 按「当前页 → 任意页最近一次输出」把「打开输出目录」置灰/启用。
- 托盘「退出」前若任一页 `is_converting()` 为真，先弹确认（默认「否」）；取消时把窗口还给用户，避免误点打断转换。
- 双击图标恢复（`showNormal()` + `raise_()` + `activateWindow()`）；首次收进托盘弹一次气泡提示。
- **菜单样式**：`material.qss` 里有完整的 `QMenu` 规则（`popup` 底板 + `flyout_stroke` 描边 + 8px 圆角 + 32epx 项 + `control_secondary` 悬停 + `divider` 分隔线）。缺了它菜单会**整块变黑**——顶层 `QWidget { background-color: transparent }` 会命中 `QMenu`，弹出层没有底板就透出黑色；托盘菜单还要 `WA_TranslucentBackground` 才能显示圆角。回归测试见 `tests/test_gui_menu_style.py`。
- 测试见 `tests/test_gui_main_window.py::TestTray`：`QSystemTrayIcon` 整体替身，`_ask_close_action` 默认返回「直接关闭」，需要弹窗语义的用例自己覆盖；`tests/test_app_settings.py` 覆盖默认值、落盘、「记住 / 不记住」以及 `minimize_to_tray` 旧键迁移。

## 测试入口

```bash
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest tests.test_param_panel tests.test_gui_platform tests.test_gui_no_flash_windows tests.test_gui_update_dialogs -v
```

新增平台相关行为请加到 `tests/test_gui_platform.py`，断言 Windows 行为时用 `tests/platform_fixtures.py` 的 `windows_platform()`（详见 `docs/agent-guides/testing.md`）。
