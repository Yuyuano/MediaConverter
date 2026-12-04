# MediaConverter - 媒体格式转换工具

Windows 环境的一体化媒体转换工具，基于 FFmpeg，支持视频/图片/音频格式互转。

**v5.4 更新：新增 Textual TUI 终端界面（与 GUI 完全解耦）/ 打包脚本支持 --ui 分别打包 / TUI 中英双语 / 控制台日志闸门 / FFmpeg 本机检测 + winget 一键自动安装 / 修复 TUI 左栏参数被截断。**

**v5.3 更新：音频编码器选择生效/历史回放补全/超时保护修复/批量模板修复/智能压缩边界/健壮性加固。**

**v5.2 更新：架构重构/并发安全加固/命令行预览/历史还原参数/旋转翻转滤镜/MD3 双主题/漏洞修复。**

## 功能特性

### 视频转换
- 一键转码：MP4、AVI、MKV、MOV、WEBM、WMV、FLV
- 自主选择编码器：H.264 / H.265 / VP9 / Xvid / WMV2 / GPU 加速
- 视频转 GIF 动图（自动优化调色板）
- 提取音频为 MP3 / WAV / FLAC 等
- 智能压缩（指定目标文件大小，自动计算码率）
- 视频裁剪（指定起始时间和持续时长）
- GPU 硬件加速（NVIDIA NVENC / AMD AMF / Intel QSV，启动自动检测）
- **流复制** — 快速转换容器格式，不重新编码（只改封装）
- **音频控制** — 移除原音频、替换为外部音频文件
- **自动裁剪检测** — 一键检测视频黑边区域并应用裁剪
- **视频拼接** — 多视频文件合并，支持流复制无损拼接
- **旋转/翻转** — 90°旋转、270°旋转、水平镜像、垂直翻转

### 音频转换
- 音频格式互转：MP3 / WAV / AAC / FLAC / OGG / WMA / M4A

### 图片转换
- 格式互转：JPG、PNG、WEBP、BMP、GIF、TIFF
- 视频提取帧为图片
- 图片合成视频（幻灯片效果）

### 信息与工具
- **媒体信息查看** — 展示编码、分辨率、帧率、时长、码率、文件大小 + 缩略图预览
- **信息导出** — 文件信息导出为 TXT / JSON
- **批量模板** — 支持 `{原名}/{格式}/{序号}/{日期}/{原路径}` 自定义输出路径
- **FFmpeg 自动检测** — 本机已安装优先复用，缺失时可用 winget 一键自动安装（只询问一次），最后回退到随包内置版本

### GUI 功能
- 侧边栏三页导航（视频/图片/音频独立页面 + 历史记录）
- 拖拽选择文件 + 文件信息展示
- **FFmpeg 自动检测与 winget 一键安装** — 状态栏显示来源，缺失时弹一次安装询问
- 分辨率/帧率/质量/码率/编码器/编码预设 — 预设按钮 + 自定义输入
- 编码器下拉选择（自动 / CPU / GPU 编码器随检随显）
- 裁剪/压缩/流复制/音频控制 — 勾选启用，不干扰其他参数
- **自动裁剪检测** — 检测视频黑边并自动填入裁剪参数
- 转换进度实时百分比 + **剩余时间 (ETA) 显示**
- **转换完成弹出通知**
- **媒体信息对话框** — 缩略图 + 详细文件信息 + TXT/JSON 导出
- 批量转换 — 拖入多个文件或整个文件夹，设定并发数 + **模板自定义输出路径**
- **视频拼接对话框** — 拖拽排序文件列表，支持流复制
- **历史记录一键重转** — 自动还原上次转换的所有参数（分辨率/质量/裁剪/旋转等）
- **打开输出目录** — 历史记录中一键打开已生成文件的所在文件夹
- **命令行预览** — 转换前预览将执行的完整 FFmpeg 命令
- 卡片化 UI + 渐变按钮 + 芯片格式 + MD3 双主题（亮/暗可切换，随系统偏好）

## 下载使用

### 直接使用

发布包提供四种组合（GUI / TUI × Full / Slim）：

| 下载包 | 说明 |
|--------|------|
| `MediaConverter-*-full.zip` | GUI 内置 FFmpeg，解压双击 `MediaConverter.exe` 即可离线使用 |
| `MediaConverter-*-slim.zip` | GUI 精简包（约 37 MB），本机检测 FFmpeg，缺失时 winget 自动安装 |
| `MediaConverterTUI-*-full.zip` | TUI 内置 FFmpeg：终端运行 `MediaConverterTUI.exe` |
| `MediaConverterTUI-*-slim.zip` | TUI 精简包（约 14 MB）：终端运行 `MediaConverterTUI-slim.exe` |

1. 解压后运行对应 exe（TUI 需在终端窗口内运行，程序保留控制台）
2. 本机已安装 FFmpeg 时优先复用；没有时可让程序用 winget 一键安装（只询问一次）
3. 完全离线场景请选 `full` 版

### FFmpeg 检测与自动安装

程序启动时按以下优先级选择 FFmpeg（GUI 与 TUI 相同）：

1. 环境变量 `FFMPEG_PATH` 指定的路径（最高优先级，支持目录或可执行文件）；
2. **本机已安装**的 FFmpeg：`PATH`、WinGet（Links / 包目录）、Scoop、Chocolatey、`C:\ffmpeg\bin` 等常见位置；
3. **随程序内置**的 `ffmpeg.exe`（程序目录或 `ffmpeg/` 子目录）；
4. 以上都没有 → 首次启动弹一次询问：是否用 winget 自动安装（`Gyan.FFmpeg`）。
   选「是」自动安装并立刻重新检测；选「否」不再提醒。

- **只询问一次**：询问状态持久化在 `history/ffmpeg_setup.json`，删除该文件可恢复再次询问（例如换了环境后想重新装）。
- 自动安装需要系统可用 `winget`（Windows 10 1809+ 一般自带）；不可用时程序会提示手动安装：
  `winget install --id Gyan.FFmpeg -e`
- 安装完成后无需重启：程序会直接探测 WinGet 安装目录（不依赖当前进程的 PATH 是否刷新）。
- 界面状态栏 / TUI 状态行会显示当前 FFmpeg 来源（本机 / 内置 / 环境变量）。

### 从源码运行

```bash
# 克隆项目
git clone https://github.com/Yuyuano/MediaConverter.git
cd MediaConverter

# 创建虚拟环境并安装依赖（requirements.txt 同时包含 GUI 的 PyQt6 与 TUI 的 Textual）
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 运行 GUI 版
.venv\Scripts\python main.py

# 运行 TUI 版（终端界面）
.venv\Scripts\python tui.py

# 运行测试
.venv\Scripts\python -m unittest discover tests -v
```

### 打包成 exe

每个 UI 都支持两种打包变体，可任意组合 `--ui` 与 `--variant`：

| 变体 | 说明 | 产物目录 |
|------|------|----------|
| `full`（默认） | **内置 FFmpeg**（ffmpeg.exe + ffprobe.exe），离线可用 | `MediaConverter/`、`MediaConverterTUI/` |
| `slim` | 不内置 FFmpeg：运行时本机检测，缺失时可 winget 自动安装 | `MediaConverter-slim/`、`MediaConverterTUI-slim/` |

Full 版需要先在 `ffmpeg/` 目录准备 ffmpeg.exe / ffprobe.exe：

```bash
# 方式 A：指定本地 FFmpeg 路径（推荐）
set FFMPEG_PATH=C:\ffmpeg\bin
# 方式 B：手动把 ffmpeg.exe / ffprobe.exe 放入 ffmpeg/ 目录
# 方式 C：让脚本自动下载官方 essentials 构建
set FFMPEG_AUTO_DOWNLOAD=true
```

打包命令：

```bash
# 默认：GUI Full（内置 FFmpeg，兼容旧用法）
.venv\Scripts\python build.py
# 四种组合
.venv\Scripts\python build.py --ui gui --variant full    # GUI Full
.venv\Scripts\python build.py --ui gui --variant slim    # GUI Slim
.venv\Scripts\python build.py --ui tui --variant full    # TUI Full
.venv\Scripts\python build.py --ui tui --variant slim    # TUI Slim
# 发布用：四种组合一次打包
.venv\Scripts\python build.py --ui both --variant both
# 只打印 PyInstaller 参数（调试/校验用）
.venv\Scripts\python build.py --ui tui --variant slim --dry-run
```

- 环境变量 `MC_UI=gui|tui|both`、`MC_VARIANT=slim|full|both` 与参数等价；
- Full 版把 `ffmpeg/` 中的 exe/dll 放到 exe 同目录，但启动时仍**优先使用本机 FFmpeg**（版本通常更新），没有本机版本时才回退到内置版本；
- Slim 版不内置 FFmpeg：启动时本机检测，缺失时只询问一次是否用 winget 安装；
- 产物位于项目根目录：GUI 版双击 exe 运行；TUI 版需在终端窗口运行（保留控制台，否则界面无法显示）。

- 环境变量 `MC_UI=gui|tui|both` 与 `--ui` 参数等价；
- 生成的 `MediaConverter/`、`MediaConverterTUI/` 文件夹位于项目根目录，两者都内置 `ffmpeg/` 目录下的二进制；
- TUI 产物额外用 `--collect-all=textual --collect-all=rich` 收集 Textual/Rich 的样式与数据文件；
- GUI 产物双击 `MediaConverter.exe` 运行；TUI 产物需在终端窗口中运行 `MediaConverterTUI\MediaConverterTUI.exe`（程序保留控制台，请勿关闭窗口）。

## TUI 版本

除 GUI 外另提供 Terminal UI（基于 Textual）版本，覆盖常用转换流程，纯键盘操作。

```bash
# 源码运行
.venv\Scripts\python tui.py

# 或运行打包产物（见上文「打包成 exe」的 --ui tui）
MediaConverterTUI\MediaConverterTUI.exe
```

界面结构：顶部 `Header` + 左栏配置（媒体类型 / 输入文件 / 输出格式 / 视频·图片·音频参数 / 输出目录 / 操作按钮）+ 右栏（状态文案 + 进度条 + ETA + 日志·结果 `TabbedContent`）+ 底部 `Footer`。

### 快捷键

| 按键 | 功能 |
|------|------|
| `c` | 开始转换 |
| `x` | 取消当前任务 |
| `b` | 批量转换（弹窗多行粘贴文件路径，并发 2） |
| `p` | 预览将执行的 FFmpeg 命令 |
| `i` | 读取输入文件信息 |
| `d` | 检测黑边并填入裁剪参数 |
| `f` | 过滤结果表 |
| `r` | 刷新转换历史 |
| `q` | 退出 |

### 与 GUI 的差异

- **视频拼接（concat）与主题切换为 GUI 专属**，TUI 不提供；
- TUI 为纯键盘操作，无鼠标拖拽与缩略图预览，输入文件直接粘贴路径；
- 其余能力对齐：单文件转换、批量转换（并发 2）、文件信息探测、黑边检测、命令预览、转换历史（结果表 + 过滤）。

### FFmpeg 自动安装（TUI）

首次启动若本机与内置都没有 FFmpeg，会弹一次「是否用 winget 自动安装」的询问
（与 GUI 共用同一套检测逻辑和「只询问一次」状态）：

- 选「自动安装」：后台执行 `winget install --id Gyan.FFmpeg -e`，安装输出实时写入日志面板，完成后自动重新初始化并进入就绪状态；
- 选「跳过」：不再提醒，可稍后手动安装或把 `ffmpeg.exe` 放到程序目录；
- 安装期间转换/批量/读取信息会被暂时拦截，`q` 也会提示等待安装结束。

### 界面语言

TUI 支持中英双语，文案以 `t('中文', 'English')` 成对维护：

```bash
set MEDIACONVERTER_LANG=zh   # 中文
set MEDIACONVERTER_LANG=en   # English
```

不设置时跟随系统语言（无法识别时回退英文）；GUI 仍为中文界面。

运行日志写入 `history/converter.log`。TUI 启动时会关闭控制台日志闸门，避免日志输出覆盖终端界面。

## 可自定义参数

| 参数 | 预设选项 | 自定义 |
|------|----------|--------|
| 分辨率 | 原图 / 4K / 1080p / 720p / 480p | 如 1600x900 |
| 帧率 | 原帧 / 24 / 30 / 60 / 120 | 如 29.97（支持浮点） |
| 质量 (CRF) | 无损(0) / 高质量(15) / 默认(23) / 低质量(35) / 极小(51) | 0-51 滑块（可切换按钮） |
| 码率 | 1M / 2M / 5M / 10M / 20M | 如 5000k |
| 编码器 | 自动 / H.264 / H.265 / VP9 / Xvid / WMV2 / GPU | 下拉选择 |
| 编码预设 | 最快 / 较快 / 中等 / 较慢 / 最慢 | 下拉完整列表（按钮可取消） |
| GPU 加速 | 自动检测 NVIDIA/AMD/Intel | 勾选启用 |
| 视频裁剪 | — | 起始时间 + 时长（勾选启用） |
| 智能压缩 | — | 目标 MB 数（勾选启用） |
| **流复制** | 勾选启用（无损改封装） | 视频+音频透传，不变码 |
| **音频控制** | — | 移除音频 / 替换为外部文件 |
| **自动裁剪** | 检测黑边并填入裁剪参数 | 一键检测按钮 |
| **旋转/翻转** | — | ↻90° ↺270° ⇄水平 ⇅垂直（可切换按钮） |

## 项目结构

```
MediaConverter/
├── main.py                  # GUI 入口
├── tui.py                   # TUI 入口（先关日志闸门、定语言，再 import App）
├── core/                    # 业务逻辑层（无 Qt 依赖）
│   ├── constants.py         # 共享文件扩展名常量 + 版本号
│   ├── converter.py         # 核心转换引擎（组合 Probe/CommandBuilder/ProgressParser）
│   ├── probe.py             # ffprobe 探测层（JSON 解析 + filepath 缓存）
│   ├── command_builder.py   # FFmpeg 命令行构建器（独立可测）
│   ├── progress_parser.py   # 进度行解析 + ETA 计算
│   ├── options.py           # ConvertOptions 参数数据类（含字段白名单校验）
│   ├── ffmpeg.py            # FFmpeg 路径查找（本机优先/内置兜底）+ GPU 检测 + SHA256 指纹校验
│   ├── ffmpeg_setup.py      # FFmpeg 来源探测 + winget 自动安装 + 安装询问状态（只问一次）
│   ├── paths.py             # 运行时路径（程序目录/项目内临时目录，frozen 适配）
│   ├── history.py           # 历史记录管理（原子写入 + frozen 打包适配）
│   ├── queue.py             # 批量转换队列
│   └── validators.py        # FFmpeg 参数白名单 + 路径校验 + 尺寸解析
├── gui/                     # PyQt6 GUI 层
│   ├── main_window.py       # 主窗口（侧边栏 + QStackedWidget）
│   ├── pages/               # 独立功能页面
│   │   └── convert_page.py  # 自包含转换页面（实例化 3 次）
│   ├── widgets/             # 可复用控件
│   │   ├── sidebar.py       # 侧边栏导航（4 项）
│   │   ├── param_panel.py   # 参数面板（分辨率/帧率/质量/码率/编码器/预设/GPU/流复制/音频/裁剪）
│   │   ├── file_drop.py     # 文件拖拽 + 信息按钮
│   │   ├── format_selector.py # 输出格式选择（芯片式按钮）
│   │   ├── progress_panel.py # 进度条 + ETA + 日志
│   │   └── history_table.py # 历史记录表格
│   ├── workers/             # QThread 后台线程
│   │   ├── convert_worker.py # 转换 + 批量 Worker
│   │   ├── concat_worker.py  # 拼接 Worker (从 concat_dialog 迁出)
│   │   ├── detect_worker.py  # GPU 检测 + FFmpeg 初始化
│   │   ├── install_ffmpeg_worker.py # winget 自动安装 FFmpeg
│   │   ├── crop_worker.py    # 裁剪检测
│   │   ├── info_worker.py    # 文件信息加载 (异步化 ffprobe)
│   │   └── thumbnail_worker.py # 缩略图提取 (从 info_dialog 迁出)
│   ├── dialogs/             # 对话框
│   │   ├── batch_dialog.py  # 批量转换（格式选择 + 路径模板）
│   │   ├── concat_dialog.py # 视频拼接（拖拽排序 + 流复制）
│   │   └── info_dialog.py   # 媒体信息（缩略图 + 详情 + 导出）
│   ├── theme.py             # MD3 双主题管理器（亮/暗 token 系统）
│   └── styles/material.qss  # MD3 双主题 QSS 模板（{token} 占位符渲染）
├── tui/                     # Textual TUI 层（与 gui/ 互不 import，只共享 core/）
│   ├── app.py               # 只做 UI：布局 / 快捷键 / @work(thread=True) 启动器
│   ├── worker.py            # 只做业务：探测 / 单文件与批量转换 / 命令预览（无 textual 依赖）
│   ├── log_bridge.py        # 控制台日志闸门 + logging → 日志面板桥接
│   └── i18n.py              # t('中文','English') 成对文案 + 语言解析
├── tests/                   # 核心模块单元测试（424 tests，19 文件）
├── ico/                     # 应用图标
├── ffmpeg/                  # FFmpeg 二进制（gitignore）
├── build.py                 # PyInstaller 打包脚本
├── requirements.txt
└── README.md
```

## 技术细节

- GUI：PyQt6 + MD3 双主题 QSS（亮/暗可切换）
- TUI：Textual + Rich（`tui.py` 入口；`tui/app.py` 只做 UI、`tui/worker.py` 只做业务，耗时任务 `@work(thread=True)` + `call_from_thread` 更新界面；文案中英成对）
- 核心引擎：FFmpeg 7.x
- 视频编码：H.264 (libx264/GPU)、H.265 (libx265)、VP9 (libvpx-vp9)、Xvid (libxvid)、WMV2
- 硬件加速：`-hwaccel cuda/d3d11va/qsv` 解码 + GPU 编码器
- 音频编码：AAC / libopus / wmav2 / libmp3lame / FLAC / PCM / libvorbis（按格式自动选择）
- 图片处理：Lanczos 缩放、高质量压缩、GIF 调色板优化、旋转/翻转滤镜
- 并发：每页独立 MediaConverter 实例 + ThreadPoolExecutor + `threading.Event` 取消 + `_cancel_event` TOCTOU 防护
- 进度：实时解析 `ffmpeg stderr:time=` 输出为百分比 + `speed=` 计算 ETA
- 超时：stdout 读取线程 + 队列轮询 + 截止时间检查，ffmpeg 挂起时自动终止
- 安全：extra_args 白名单 + 值黑名单、SHA256 指纹校验、输出超时保护、覆盖确认弹窗、批量模板穿越清洗
- 批量模板：`{原名}` `{格式}` `{序号}` `{日期}` `{原路径}` 自定义文件名（变量值单独清洗，输出始终为合法文件名）
- 拼接：`-f concat` demuxer + 项目内临时文件列表，支持 `-c copy` 无损
- 产物约束：日志/历史/临时文件全部落在程序目录内（`history/`、`tmp/`），不写系统 %TEMP%
- 打包：PyInstaller（目录模式，~120MB 含 FFmpeg）

## 测试

```bash
# 核心测试（424 tests，19 文件）
.venv\Scripts\python.exe -m unittest discover tests -v

# 旧版 CLI 模块测试（19 tests，在 backup/ 目录）
.venv\Scripts\python.exe -m unittest backup.test_converter -v
```

## 注意事项

- 首次构建需确保 FFmpeg 文件正确放置
- 打包前关闭运行中的 MediaConverter.exe
- 自动创建不存在的输出目录

## 许可证

- 本项目代码：[GNU General Public License v3.0](https://www.gnu.org/licenses/gpl-3.0.html)
- FFmpeg：GPL/LGPL 许可（详见 [FFmpeg 官网](https://ffmpeg.org/legal.html)）

## 致谢

- [FFmpeg](https://ffmpeg.org/) - 多媒体处理框架
- [PyQt6](https://riverbankcomputing.com/software/pyqt/) - Qt Python 绑定
- [PyInstaller](https://pyinstaller.org/) - Python 打包工具
- [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) - Windows FFmpeg 构建版本



