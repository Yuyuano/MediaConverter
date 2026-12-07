# 🎬 MediaConverter 媒体格式转换工具

![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)
![Python](https://img.shields.io/badge/python-3.12-blue.svg)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)
![Version](https://img.shields.io/badge/version-5.6.2-green.svg)

[![CI](https://github.com/Yuyuano/MediaConverter/actions/workflows/ci.yml/badge.svg)](https://github.com/Yuyuano/MediaConverter/actions/workflows/ci.yml)
[![Release](https://github.com/Yuyuano/MediaConverter/actions/workflows/release.yml/badge.svg)](https://github.com/Yuyuano/MediaConverter/actions/workflows/release.yml)

**v5.6.2** · [GitHub](https://github.com/Yuyuano/MediaConverter) · [Releases](https://github.com/Yuyuano/MediaConverter/releases) · [CHANGELOG](CHANGELOG.md) · [TUI 快捷键](#-tui-快捷键)

---

MediaConverter 是跨平台（**Windows / Linux / macOS**）的一体化媒体转换工具，基于 **FFmpeg**，支持视频 / 图片 / 音频格式互转。
同时提供两套完全解耦的界面：**PyQt6 GUI**（拖拽、主题、拼接、智能压缩）与 **Textual TUI**（终端界面、中英双语，支持鼠标点击与键盘快捷键），
两者共享同一套 `core/` 业务层，可分别打包为 **Slim**（不内置 FFmpeg）或 **Full**（内置 FFmpeg）版本。

启动时会自动检测本机 FFmpeg；找不到时 **Windows** 可一键用 `winget` 安装，**Linux / macOS** 给出 `brew` / `apt` / `dnf` / `pacman` 安装命令（都只提示一次），最后回退到随包内置版本（Full 变体）。

### 🖼️ 界面预览

| 🖥️ GUI（PyQt6 · WinUI 3 双主题） | ⌨️ TUI（Textual · 中英双语） |
|:---:|:---:|
| <img src="docs/screenshots/gui.png" width="520" alt="GUI 浅色主题"> | <img src="docs/screenshots/tui.png" width="520" alt="TUI"> |

<sub>TUI 左侧配置 + 右侧「进度 / 日志·结果」，支持鼠标点击（按钮、下拉框、Tab、滚动）与键盘快捷键；截图使用中文界面。</sub>

<sub>GUI 默认浅色（蓝白 WinUI 3），可在侧边栏底部切换深色主题：</sub>

<img src="docs/screenshots/gui-dark.png" width="520" alt="GUI 深色主题">

### 📋 功能特性

| 能力 | GUI | TUI | 说明 |
|------|:---:|:---:|------|
| 视频转视频 | ✅ | ✅ | MP4 / AVI / MKV / MOV / WEBM / WMV / FLV |
| 视频转 GIF / 提取音频 | ✅ | ✅ | GIF 自动优化调色板 |
| 音频互转 | ✅ | ✅ | MP3 / WAV / AAC / FLAC / OGG / WMA / M4A |
| 图片互转 | ✅ | ✅ | JPG / PNG / WEBP / BMP / GIF / TIFF |
| 编码器与预设 | ✅ | ✅ | H.264 / H.265 / VP9 / Xvid / WMV2 + preset |
| GPU 硬件加速 | ✅ | ✅ | NVENC / AMF / QSV 启动自动检测 |
| 裁剪 / 自动黑边检测 | ✅ | ✅ | 检测后自动填入裁剪参数 |
| 旋转 / 翻转 / 流复制 / 音频控制 | ✅ | ✅ | 90°·270°、镜像、去音频、换音轨 |
| 批量转换 | ✅ | ✅ | TUI 弹窗粘贴多行路径，并发 2 |
| 媒体信息 / 命令预览 | ✅ | ✅ | 转换前预览完整 FFmpeg 命令行 |
| 历史记录 | ✅ | ✅ | GUI 支持一键回放；TUI 支持查看与过滤 |
| 智能压缩（目标大小） | ✅ | — | 按目标 MB 自动计算码率 |
| 视频拼接（concat） | ✅ | — | 拖拽排序 + 流复制无损 |
| 亮 / 暗主题切换 | ✅ | — | WinUI 3 token 系统 |
| 中英双语 | — | ✅ | `MEDIACONVERTER_LANG=zh\|en` |
| FFmpeg 检测 / 自动安装 | ✅ | ✅ | 本机优先 → winget → 内置兜底 |
| 关于 / 检查更新 | ✅ | ✅ | 侧栏左下角「关于」/ `F1`；GitHub Release 自动检查 + 一键更新 |
| 拖拽选择 / 缩略图预览 | ✅ | — | GUI 能力 |

### 🖥️ 安装与运行

```bash
# 1) 克隆仓库
git clone https://github.com/Yuyuano/MediaConverter.git
cd MediaConverter

# 2) 创建虚拟环境并安装依赖（含 GUI 的 PyQt6 与 TUI 的 Textual）
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt      # Windows
# .venv/bin/pip install -r requirements.txt         # Linux / macOS

# 3) 运行 GUI 版
.venv\Scripts\python main.py                       # Windows
# .venv/bin/python main.py                         # Linux / macOS

# 4) 运行 TUI 版（终端界面）
.venv\Scripts\python tui.py                        # Windows
# .venv/bin/python tui.py                          # Linux / macOS

# 5) 运行测试
.venv\Scripts\python -m unittest discover tests -v  # Windows
# .venv/bin/python -m unittest discover tests -v    # Linux / macOS
```

Linux 需要桌面环境与 Qt 运行库（Debian / Ubuntu 可执行
`sudo apt install libgl1 libegl1 libxkbcommon-x11-0 libxcb-cursor0 libdbus-1-3 libfontconfig1`）；
无显示环境（服务器 / CI）时设置 `QT_QPA_PLATFORM=offscreen`。

TUI 需要等宽终端（Windows Terminal / 各平台现代终端均可）；中文字符需终端字体支持，建议使用等宽中文字体。

> 普通用户无需配置 Python 环境：**Windows** 下载**安装版 setup.exe** 或**便携版 zip**；**Linux / macOS** 下载 **AppImage / dmg / tar.gz** 即可。

### 📦 下载发布包

每种组合都提供**安装版（setup.exe）**与**便携版（免安装 zip）**两种形式：

#### 安装版（推荐）

| 安装包 | 体积 | 说明 |
|--------|------|------|
| `MediaConverter-v5.6.2-full-setup.exe` | 82.1 MB | GUI · **内置 FFmpeg**，离线可用 |
| `MediaConverter-v5.6.2-slim-setup.exe` | 26.6 MB | GUI · 本机检测 FFmpeg，缺失时 winget 自动安装 |
| `MediaConverterTUI-v5.6.2-full-setup.exe` | 69.1 MB | TUI · **内置 FFmpeg**，终端运行 |
| `MediaConverterTUI-v5.6.2-slim-setup.exe` | 13.6 MB | TUI · 精简包，终端运行 |

- 安装向导支持**简体中文 / English**（默认跟随系统语言）；
- 默认**仅当前用户**安装（`%LOCALAPPDATA%\Programs`，免管理员），安装时也可切换为所有用户（`Program Files`，需管理员）；
- 开始菜单快捷方式默认创建，桌面快捷方式可选；
- 安装向导显示 **GPLv3** 许可协议，安装目录附带 `LICENSE`；
- 安装后可通过 Windows「应用和功能」卸载；历史记录与日志保存在安装目录的 `history/`、`tmp/`（安装包已确保可写）；
- 安装版同样支持**自动更新**：发现新版本时下载对应的 `*-setup.exe` 并静默安装（更新设置见「关于」界面，见下文[关于与自动更新](#-关于与自动更新)）。

#### 便携版（免安装）

| 发布包 | 体积 | 说明 |
|--------|------|------|
| `MediaConverter-v5.6.2-full.zip` | 113 MB | GUI · **内置 FFmpeg**，完全离线可用，解压双击 `MediaConverter.exe` |
| `MediaConverter-v5.6.2-slim.zip` | 36 MB | GUI · 精简包，本机检测 FFmpeg，缺失时 winget 自动安装 |
| `MediaConverterTUI-v5.6.2-full.zip` | 91 MB | TUI · **内置 FFmpeg**，终端运行 `MediaConverterTUI.exe` |
| `MediaConverterTUI-v5.6.2-slim.zip` | 14 MB | TUI · 精简包，终端运行 `MediaConverterTUI-slim.exe` |

> Full 包内置的 FFmpeg 位于程序目录的 `_internal/` 下（PyInstaller 目录布局），程序自动识别；
> 即使使用 Full 包，只要本机已安装 FFmpeg 仍会**优先使用本机版本**，没有时才回退到内置版本。
> 便携版解压即用，所有配置 / 历史 / 日志都落在程序目录内，删除目录即可完全清理。
> 下载：[Releases](https://github.com/Yuyuano/MediaConverter/releases)

#### Linux / macOS

Linux 与 macOS 由 CI 三平台矩阵构建，产物形式：

| 发布包 | 平台 | 说明 |
|--------|------|------|
| `MediaConverter[-slim]-v<版本>-<架构>.AppImage` | Linux | 单文件可执行，`chmod +x` 后双击或命令行运行 |
| `MediaConverter[-slim]-v<版本>-<架构>.dmg` | macOS | 打开后把 `.app` 拖入「应用程序」 |
| `MediaConverter-v<版本>-<full\|slim>.tar.gz` | Linux / macOS | 免安装解压版（tar 保留可执行权限位） |

- Linux / macOS 的 `full` 变体**不内置 FFmpeg**（发行包体积与许可考虑），请优先用系统包管理器安装
  （`brew install ffmpeg` / `sudo apt install ffmpeg` 等），或用 `FFMPEG_PATH` 指向自备的 FFmpeg；
- 首次运行 AppImage 若提示缺少 FUSE，可用 `./MediaConverter-*.AppImage --appimage-extract` 解包运行，
  或安装 `libfuse2`；
- macOS 未做代码签名，首次打开如被 Gatekeeper 拦截，可在「系统设置 → 隐私与安全性」中允许，
  或执行 `xattr -dr com.apple.quarantine /Applications/MediaConverter.app`；
- 程序目录不可写时（例如装到 `/usr` 或只读挂载），历史记录 / 日志 / 临时文件会**自动回落到用户数据目录**
  （Linux `~/.local/share/MediaConverter`、macOS `~/Library/Application Support/MediaConverter`）。

### 🔄 关于与自动更新

侧边栏左下角的「**关于**」按钮（或按 `F1`）会打开关于界面：显示作者 **遇缘**、当前版本与**构建类型**（GUI / TUI × Full / Slim，安装版 / 便携版 / 源码运行）、仓库地址与 **GPLv3** 许可信息，并提供**更新设置**（自动检查、自动下载、是否改为用浏览器打开下载页）。

- **自动检查**：默认**开启**，启动后自动查询 GitHub Release 的最新版本；同一台机器 **24 小时内最多检查一次**（节流），开关与检查记录保存在程序目录的 `history/update.json`；
- **更新提醒**：发现新版本时弹窗提供三个选项 —— **立即更新** / **下次再说** / **不再提醒**（「不再提醒」只忽略当前版本，后续版本仍会提示）；
- **安装版（setup.exe）**：下载对应的 `*-setup.exe`，退出程序后由更新器**静默安装**新版本并重新启动；
- **便携版（zip）**：下载对应的 `*-<full|slim>.zip`，由程序生成的 **PowerShell 更新器**等待主进程退出后解压覆盖程序目录（**保留 `history/` 与 `tmp/`**），随后重新启动新版本；
- **源码运行**：不替换本地文件，直接打开 GitHub Release 页面，由用户自行 `git pull`；
- 默认**自动下载**更新包，也可在关于界面关闭；下载缓存位于 `tmp/updates/`，更新完成后自动清理；
- **Linux / macOS**：程序内的自动更新（下载 + 静默安装 + 重启）依赖 PowerShell 更新器，**仅 Windows 实现**。
  这两个平台上自动检查默认关闭且开关置灰，但仍可手动「检查更新」并跳转 **Release 页面**自行下载 AppImage / dmg / tar.gz。

### 🔍 FFmpeg 检测与自动安装

程序启动时按以下优先级选择 FFmpeg（GUI 与 TUI 相同）：

1. 环境变量 `FFMPEG_PATH`（最高优先级，支持目录或可执行文件）；
2. **本机已安装**：
   - Windows：`PATH`、WinGet（Links / 包目录）、Scoop、Chocolatey、`C:\ffmpeg\bin`；
   - macOS：`/opt/homebrew/bin`（Apple Silicon Homebrew）、`/usr/local/bin`、MacPorts `/opt/local/bin`；
   - Linux：`/usr/bin`、`/usr/local/bin`、`/snap/bin`、`~/.local/bin`；
3. **随包内置**：程序目录 / `ffmpeg/` 子目录 / PyInstaller `_MEIPASS`（仅 Full 变体，且仅 Windows 发布包内置）；
4. 以上都没有 → 首次启动**只提示一次**：
   - **Windows**：询问是否用 `winget` 自动安装（`Gyan.FFmpeg`）；
   - **Linux / macOS**：不代跑安装，直接给出可复制的包管理器命令
     （`brew install ffmpeg` / `sudo apt-get install -y ffmpeg` / `sudo dnf install -y ffmpeg` / `sudo pacman -S --needed ffmpeg`）。

- 选「自动安装」（仅 Windows）：后台执行 `winget install --id Gyan.FFmpeg -e`，输出实时写入日志，安装完成后无需重启即可重新检测；
- 选「跳过」：不再提醒，可稍后手动安装，或把 `ffmpeg`（Windows 下为 `ffmpeg.exe`）放到程序目录；
- 询问状态持久化在 `history/ffmpeg_setup.json`，删除该文件可恢复询问；
- 自动安装需要系统可用 `winget`（Windows 10 1809+ 一般自带），否则程序会给出手动安装命令。

<img src="docs/screenshots/tui-ffmpeg.png" width="640" alt="FFmpeg 安装询问">

### ⚡ GPU 硬件加速与驱动兼容

启动时会先按平台枚举 FFmpeg 的硬件编码器，再用 1 帧实测确认可用，同时识别**真实显卡型号与驱动版本**：

| 平台 | 硬件编码 | 硬件解码 | 型号 / 驱动探测 |
|------|----------|----------|------------------|
| Windows | NVENC / AMF / QSV | `cuda` / `d3d11va` / `qsv` | `nvidia-smi`、WMI（`Win32_VideoController`） |
| macOS | VideoToolbox（`h264_videotoolbox` / `hevc_videotoolbox`） | `videotoolbox` | `system_profiler SPDisplaysDataType` |
| Linux | NVENC / VAAPI（`h264_vaapi` / `hevc_vaapi`）/ QSV | `cuda` / `vaapi` / `qsv` | `nvidia-smi`、`lspci -nn` |

- 可用：状态栏显示 `GPU: NVIDIA GeForce RTX 4060`（macOS 为 `Apple M2`、Linux 为 VAAPI 设备名），**GPU 加速默认已开启**（GUI 视频页 / 批量转换对话框 / TUI 开关），需要时手动取消即可；
- **识别到显卡但编码不可用**（例如内置 FFmpeg 9.1 的 NVENC 要求 NVIDIA 驱动 **≥ 610.00**，本机驱动较旧）：状态栏显示 `GPU: NVIDIA GeForce RTX 4060（未启用：驱动过旧）`，悬停可看完整原因与修复建议，日志面板也会给出同样的可执行提示；
- 修复方式（任选其一）：**① 更新显卡驱动 / 系统**（推荐，更新后重启程序）；② 使用 **7.x 及更早版本的 FFmpeg**（其 NVENC 兼容旧驱动），并把 `FFMPEG_PATH` 指向该 `ffmpeg`；
- Linux VAAPI 还需要可用的渲染节点（`/dev/dri/renderD*`）与 `libva` 驱动栈（`intel-media-va-driver` / `mesa-va-drivers`），程序会自动注入 `-vaapi_device` 与 `format=nv12,hwupload`；
- 未修复前程序会自动用 CPU 编码；若 GPU 路径在实际转换中失败（如硬件解码与某个视频不兼容），会自动改用 CPU **重试一次**，不会白等一场；
- 转换失败时 `history/converter.log` 会记录完整 FFmpeg 命令、返回码、输出文件大小和错误输出尾部，日志面板同时给出中文原因（磁盘空间不足 / 权限被占用 / 输入文件损坏 / 驱动过旧等）。

### ⌨️ TUI 快捷键

TUI 同时支持**鼠标点击**（按钮、下拉框、Tab 切换、滚动、结果表行）与键盘操作，常用快捷键如下：

| 按键 | 功能 |
|------|------|
| `c` | 开始转换 |
| `x` | 取消当前任务 |
| `b` | 批量转换（弹窗粘贴多行文件路径，并发 2） |
| `p` | 预览将执行的 FFmpeg 命令 |
| `i` | 读取输入文件信息 |
| `d` | 检测黑边并填入裁剪参数 |
| `f` | 过滤结果表 |
| `r` | 刷新转换历史 |
| `F1` | 关于 / 检查更新 |
| `q` | 退出（任务进行中会先要求取消） |

### 🌐 界面语言

TUI 支持**简体中文**与 **English**，文案统一以 `t('中文', 'English')` 成对维护：

```bash
set MEDIACONVERTER_LANG=zh   # 中文
set MEDIACONVERTER_LANG=en   # English
```

不设置时跟随系统界面语言（无法识别时回退英文）；GUI 保持中文界面。
语言在启动时解析一次，修改环境变量后需重新启动。实现位于 `tui/i18n.py`。

### 🎛️ 可自定义参数

| 参数 | 预设选项 | 自定义 |
|------|----------|--------|
| 分辨率 | 原尺寸 / 4K / 1080p / 720p / 480p | 如 1600x900 |
| 帧率 | 原帧 / 24 / 30 / 60 / 120 | 如 29.97（支持浮点） |
| 质量 (CRF) | 无损(0) / 高质量(15) / 默认(23) / 低质量(35) / 极小(51) | 0-51 滑块（可切换按钮） |
| 码率 | 1M / 2M / 5M / 10M / 20M | 如 5000k |
| 编码器 | 自动 / H.264 / H.265 / VP9 / Xvid / WMV2 / GPU | 下拉选择 |
| 编码预设 | 最快 / 较快 / 中等 / 较慢 / 最慢 | 下拉完整列表 |
| GPU 加速 | 自动检测 NVIDIA / AMD / Intel / Apple / VAAPI | 勾选启用 |
| 视频裁剪 | — | 起始时间 + 时长 |
| 智能压缩 | — | 目标 MB 数（GUI） |
| 流复制 | 无损改封装（视频 + 音频透传） | 勾选启用 |
| 音频控制 | — | 移除音频 / 替换为外部文件（GUI） |
| 自动裁剪 | 检测黑边并填入裁剪参数 | 一键检测按钮 |
| 旋转 / 翻转 | ↻90° ↺270° ⇄水平 ⇅垂直 | 可切换按钮 |

### 📁 项目结构

```
MediaConverter/
├── AGENTS.md                     # Agent 入口文档（概览 / 命令 / 护栏 / 上下文路由）
├── main.py                       # GUI 入口（PyQt6）
├── tui.py                        # TUI 入口（先关日志闸门、定语言，再 import App）
├── build.py                      # 打包脚本（--ui gui|tui|both × --variant slim|full，平台自适应）
├── build_installer.py            # Inno Setup 安装包构建（仅 Windows；其它平台提示后退出）
├── pack_release.py               # 发布包打包（Windows zip / Linux·macOS tar.gz，CI 发版同款）
├── packaging/                    # 跨平台打包辅助脚本
│   ├── gen_icon.py               # ico → 256×256 PNG + macOS icns
│   ├── linux/build_appimage.sh   # onedir + AppDir → AppImage
│   ├── linux/mediaconverter.desktop
│   └── macos/make_dmg.sh         # .app → dmg（hdiutil）
├── LICENSE                       # GPLv3 许可全文（安装包 / 便携包都会附带）
├── core/                         # 业务逻辑层（无 Qt / Textual 依赖）
│   ├── Agent.md                  # 本层 Agent 文档（引擎机制 / 队列 / 更新器 / 方法表）
│   ├── platform_compat.py        # 跨平台兼容层（子进程标志/文件管理器/包管理器/语言/字体）
│   ├── converter.py              # 转换引擎（组合 Probe/CommandBuilder/ProgressParser）
│   ├── ffmpeg.py                 # FFmpeg 路径查找 + GPU 检测（NVENC/AMF/QSV/VideoToolbox/VAAPI）
│   ├── ffmpeg_setup.py           # FFmpeg 来源探测 + winget 自动安装（Windows）+ 安装提示
│   ├── updater.py                # 更新检查 / 下载 / 更新器脚本（非 Windows 只提示手动下载）
│   ├── probe.py                  # ffprobe 探测（JSON 解析 + 缓存）
│   ├── command_builder.py        # FFmpeg 命令行构建（独立可测）
│   ├── progress_parser.py        # 进度解析 + ETA
│   ├── options.py                # ConvertOptions 参数校验
│   ├── queue.py                  # 批量队列（ThreadPoolExecutor）
│   ├── history.py                # 历史记录（原子写入）
│   ├── validators.py             # 参数白名单 + 路径校验 + 尺寸解析
│   └── paths.py                  # 运行时路径（frozen 适配；只读安装回落用户数据目录）
├── gui/                          # PyQt6 GUI 层
│   ├── Agent.md                  # GUI Agent 文档（主题 / 控件 / 线程安全 / 平台适配）
│   ├── main_window.py            # 主窗口（侧边栏 + QStackedWidget + 状态栏）
│   ├── pages/convert_page.py     # 自包含转换页（实例化 3 次：视频/图片/音频）
│   ├── widgets/                  # 参数面板 / 文件拖拽 / 格式选择 / 进度日志 / 历史表
│   ├── dialogs/                  # 批量 / 拼接 / 媒体信息 / 关于 / 更新提醒 对话框
│   ├── workers/                  # QThread：转换、批量、检测、裁剪、信息、拼接、安装、更新检查
│   ├── theme.py                  # WinUI 3 双主题 token 管理器
│   └── styles/material.qss       # WinUI 3 QSS 模板（{token} 占位符）
├── tui/                          # Textual TUI 层（与 gui/ 互不 import，只共享 core/）
│   ├── Agent.md                  # TUI Agent 文档（分层 / 线程模型 / i18n / 布局回归）
│   ├── app.py                    # 只做 UI：布局 / 快捷键 / @work(thread=True)
│   ├── worker.py                 # 只做业务：探测 / 转换 / 批量 / 命令预览
│   ├── log_bridge.py             # 控制台日志闸门 + logging → 日志面板桥接
│   └── i18n.py                   # t('中文','English') 成对文案
├── tests/                        # unittest（883 用例 / 33 文件）
├── scripts/sim_posix_tests.py    # POSIX 平台预演（Windows 开发机上模拟 Linux 跑全量）
├── docs/agent-guides/            # Agent 主题指南：platform / ffmpeg-and-gpu / build-and-release / testing
├── installer/                    # Inno Setup 脚本（common.iss + 四个变体，仅 Windows）
├── .github/workflows/            # CI（ci.yml）+ 发布（release.yml），三平台矩阵
├── docs/screenshots/             # README 截图
├── ffmpeg/                       # 打包用 FFmpeg 二进制（gitignore）
├── ruff.toml                     # 静态检查配置（本地与 CI 一致）
└── requirements.txt
```

### 🧪 测试

```bash
# 核心 + GUI + TUI 测试（883 用例）
.venv\Scripts\python -m unittest discover tests -v
# Linux / macOS：
# .venv/bin/python -m unittest discover tests -v

# 旧版 CLI 模块测试（19 用例）
.venv\Scripts\python -m unittest backup.test_converter -v

# 静态检查（与 CI 相同；规则集见 ruff.toml）
.venv\Scripts\pip install ruff
.venv\Scripts\ruff check .
```

测试覆盖 `core/` 逻辑、GUI worker、TUI 分层/线程约束/布局回归（headless `App.run_test()`）、
FFmpeg 探测与安装（mock，不真的调用 winget）、打包 / 发布命名以及安装包构建参数；GUI 测试使用 `QT_QPA_PLATFORM=offscreen`。

### 📦 打包为可执行程序

每个 UI 支持两种变体，可任意组合 `--ui` 与 `--variant`：

| 变体 | 说明 | 产物目录 |
|------|------|----------|
| `full`（Windows 默认） | 内置 `ffmpeg` + `ffprobe`，离线可用（**仅 Windows 发布包内置**） | `MediaConverter/`、`MediaConverterTUI/` |
| `slim`（POSIX 默认） | 不内置 FFmpeg，运行时本机检测（Windows 另可 winget 安装） | `MediaConverter-slim/`、`MediaConverterTUI-slim/` |

```bash
# 准备内置用的 FFmpeg（仅 Windows 的 full 变体需要，三选一）
set FFMPEG_PATH=C:\ffmpeg\bin
# 或手动把 ffmpeg.exe / ffprobe.exe 放入 ffmpeg/ 目录
# 或让脚本自动下载官方 essentials 构建（仅 Windows 支持自动下载）
set FFMPEG_AUTO_DOWNLOAD=true

.venv\Scripts\pip install "pyinstaller>=5.0"

# 默认：Windows 上为 GUI Full；Linux / macOS 上为 GUI Slim
.venv\Scripts\python build.py

# 四种组合
.venv\Scripts\python build.py --ui gui --variant full    # GUI Full
.venv\Scripts\python build.py --ui gui --variant slim    # GUI Slim
.venv\Scripts\python build.py --ui tui --variant full    # TUI Full
.venv\Scripts\python build.py --ui tui --variant slim    # TUI Slim
.venv\Scripts\python build.py --ui both --variant both   # 发布用：四种一次打包

# 只打印 PyInstaller 参数（不实际打包）
.venv\Scripts\python build.py --ui tui --variant slim --dry-run
```

> 环境变量 `MC_UI`、`MC_VARIANT` 与对应参数等价。TUI 产物保留控制台窗口（否则界面无法显示），
> 并用 `--collect-all=textual --collect-all=rich` 收集 Textual 的样式与数据文件；
> PyInstaller 生成的 `.spec` 会在打包结束后自动清理。打包前请关闭正在运行的 MediaConverter。
>
> **平台差异**：`--add-data/--add-binary` 的分隔符自动取 `os.pathsep`（Windows `;`、POSIX `:`）；
> 图标 Windows 用 `icon.ico`、macOS 用 `build/icons/MediaConverter.icns`（先跑 `python packaging/gen_icon.py`）、
> Linux 不传图标；GUI 在 macOS 上产出 `MediaConverter[-slim].app`（`--windowed`），可再打成 dmg。

打完包可以再压成与 Release 页面一致的发布包（CI 发版用的就是同一个脚本）：

```bash
# 版本号默认取 core/constants.py 的 APP_VERSION，输出到 dist-release/
# Windows → *.zip；Linux / macOS → *.tar.gz（保留可执行权限位）
.venv\Scripts\python pack_release.py
.venv\Scripts\python pack_release.py --dist dist-release --version 5.6.2
```

#### Linux：AppImage

```bash
# 1) 先打包（onedir 目录）
.venv/bin/python build.py --ui both --variant slim

# 2) 生成 256×256 PNG 图标（AppImage 与 macOS .app 共用）
.venv/bin/python packaging/gen_icon.py

# 3) 打成 AppImage（需要 appimagetool；可用 APPIMAGETOOL 指定路径）
.venv/bin/bash packaging/linux/build_appimage.sh MediaConverter-slim dist-release
# → dist-release/MediaConverter-slim-v<版本>-<架构>.AppImage
```

#### macOS：.app + dmg

```bash
.venv/bin/python packaging/gen_icon.py                 # 生成 icns（打包时自动使用）
.venv/bin/python build.py --ui gui --variant slim      # → MediaConverter-slim.app
bash packaging/macos/make_dmg.sh MediaConverter-slim.app dist-release
# → dist-release/MediaConverter-slim-v<版本>-<arch>.dmg
```

### 🧰 制作安装包（Inno Setup，仅 Windows）

便携版目录生成后，用 Inno Setup 的 `ISCC.exe` 编译四个安装包（需本机安装 Inno Setup 6/7；
Linux / macOS 不支持，`build_installer.py` 会直接提示并退出）：

```bash
# 自动查找 ISCC.exe，编译全部四个安装包
.venv\Scripts\python build_installer.py

# 指定 Inno Setup 路径（例如 Inno Setup 7 安装在 D:\Inno Setup 7）
.venv\Scripts\python build_installer.py --iscc "D:\Inno Setup 7\ISCC.exe"

# 只编译某个变体 / 只打印命令
.venv\Scripts\python build_installer.py --variant tui-slim
.venv\Scripts\python build_installer.py --dry-run
```

- 输出：`dist-release/installer/MediaConverter[-TUI]-v<版本>-<full|slim>-setup.exe`；
- 安装包元数据集中在 `installer/common.iss`（发布者 / 网址 / 版权 / 图标 / 许可页 / 安装范围 / 快捷方式），版本号自动取自 `core/constants.py` 的 `APP_VERSION`；
- 四个变体使用独立 `AppId`，可并存安装、分别卸载；
- `.iss` 文件须保存为 **UTF-8 with BOM**（版权行含 `©` / `·`），否则 Inno Setup 会按 ANSI 解析导致乱码。

### 🤖 持续集成（GitHub Actions）

仓库自带两条流水线，测试与打包均为 **Windows / Ubuntu / macOS 三平台矩阵**：

| 工作流 | 触发 | 内容 |
|--------|------|------|
| [`ci.yml`](.github/workflows/ci.yml) | 推送到 `main`、任意 PR、手动 | `lint`（Windows + Ubuntu）跑 `ruff check .` → `test` 三平台矩阵跑全量单元测试 + 19 用例 legacy 测试 + `build.py --dry-run` 参数自检 → `package`（仅 `main`）三平台各打一轮 Slim 并产出 Windows onedir / Linux AppImage / macOS dmg 验证打包链路 |
| [`release.yml`](.github/workflows/release.yml) | 推送 `v*` 标签、手动 | 三平台测试闸门 → Windows 打包 **GUI/TUI × Full/Slim** 四件套并用 `FFMPEG_AUTO_DOWNLOAD=true` 下载 FFmpeg、`pack_release.py` 压 4 个 zip、Inno Setup 编译 setup.exe；Linux / macOS 打 Slim 并产出 `*.tar.gz` + AppImage / dmg → 汇总全部平台资产创建 GitHub Release（已存在则补传更新） |

**发版流程**（版本号只改 `core/constants.py` 的 `APP_VERSION`）：

```bash
# 1) 提交改动并更新版本号 / CHANGELOG
# 2) 打标签推送，CI 自动打包并发布
git tag v5.6.2
git push origin v5.6.2
```

- 也可以在 Actions 页面手动运行 `Release`（勾选 `make_release` 才会创建 Release，否则只产出 14 天有效的 Actions 产物）；
- CI 不依赖本机 FFmpeg：测试全部 mock，Windows Full 包打包时由 `FFMPEG_AUTO_DOWNLOAD=true` 自动下载；
- CI 产出：Windows 便携版 zip 与安装版 setup.exe、Linux `tar.gz` + `AppImage`、macOS `tar.gz` + `dmg`；
  `windows-latest` 默认没有 Inno Setup，流水线会先尝试用 Chocolatey 安装，失败只跳过安装包编译（不影响 zip 发版）；
- Linux / macOS 未做代码签名（不会触发苹果公证），用户首次打开需在系统设置里放行；
- 想验证打包但不想发版：手动运行 `Release`，到该次运行页面下载对应平台产物即可。

### 🛡️ TUI 日志隔离

Textual 使用终端交替屏幕缓冲区，任何直接写 `sys.stdout` 的日志都会覆盖界面。TUI 在
`tui.py` 入口与 `MediaConverterTUI.__init__` 中关闭**全局控制台日志闸门**
（共享可静音流 + `NullHandler` 兜底），保证：

- 配置加载、模块导入、转换线程、运行期新导入模块的日志都不会写终端；
- 日志仍会进入 TUI 的「📋 日志」面板；
- GUI 的行为不受影响（TUI 与 GUI 使用各自独立入口）。

实现位于 `tui/log_bridge.py`；日志文件写入 `history/converter.log`，便于打包后排查问题。

### 🧠 技术细节

- **架构**：`core/`（纯逻辑）← `gui/` / `tui/` 两个互不依赖的 UI 层；两套 UI 只共享 `core/`
- **跨平台**：所有平台专有调用集中在 `core/platform_compat.py`（Windows / Linux / macOS），业务层只依赖它
- **线程模型**：TUI 所有耗时任务走 `@work(thread=True)`，UI 更新统一经 `call_from_thread`；GUI 使用 QThread + 信号
- **编码**：H.264 (`libx264`/GPU)、H.265 (`libx265`)、VP9 (`libvpx-vp9`)、Xvid、WMV2；音频 AAC / libopus / wmav2 / libmp3lame / FLAC / PCM / libvorbis
- **硬件加速**：Windows `-hwaccel cuda/d3d11va/qsv`、macOS `videotoolbox`、Linux `cuda/vaapi/qsv`，配对应硬件编码器（启动自动检测 + 1 帧实测；VAAPI 自动注入 `-vaapi_device` 与 `format=nv12,hwupload`）
- **图片**：Lanczos 缩放、高质量压缩、GIF 调色板优化、旋转/翻转滤镜
- **进度**：解析 `ffmpeg stderr` 的 `time=` 与 `speed=` 计算百分比与 ETA
- **超时**：stdout 读取线程 + 队列轮询 + 截止时间检查，FFmpeg 挂起时自动终止
- **安全**：extra_args 白名单 + 值黑名单、SHA256 指纹校验、输出目录穿越校验、覆盖确认
- **批量模板**：`{原名}` `{格式}` `{序号}` `{日期}` `{原路径}`，变量单独清洗保证文件名合法（Windows 额外过滤保留名 `CON/NUL/COM1` 等）
- **拼接**：`-f concat` demuxer + 项目内临时文件列表，支持 `-c copy` 无损（路径转义按平台区分）
- **产物约束**：日志 / 历史 / 临时文件默认全部落在程序目录内（`history/`、`tmp/`），不写系统 `%TEMP%`；
  程序目录不可写（只读安装、AppImage 只读挂载）时自动回落到用户数据目录

### 🛠️ 后续计划

- [ ] TUI：视频拼接与主题切换（当前为 GUI 专属）
- [ ] TUI：历史记录一键回放（还原上次全部参数）
- [ ] 参数预设方案保存 / 导入（GUI + TUI）
- [ ] 队列暂停 / 恢复与任务重排
- [ ] 更多 GPU 编码参数（码率控制模式、lookahead）
- [ ] Linux / macOS 发布包代码签名（当前未签名，首次运行需手动放行）
- [ ] Linux Wayland 下的文件拖拽与 HiDPI 分数缩放细节打磨

### 🙏 致谢

- [FFmpeg](https://ffmpeg.org/) — 多媒体处理框架
- [PyQt6](https://riverbankcomputing.com/software/pyqt/) — Qt Python 绑定
- [Textual](https://textual.textualize.io/) / [Rich](https://github.com/Textualize/rich) — 终端 UI
- [PyInstaller](https://pyinstaller.org/) — 打包工具
- [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) — Windows FFmpeg 构建

### 📄 许可证

- 本项目代码：[GNU General Public License v3.0](https://www.gnu.org/licenses/gpl-3.0.html)，完整协议见仓库根目录 [LICENSE](LICENSE)
- 安装版安装向导会展示 GPLv3 协议，安装目录与便携包内均附带 `LICENSE`
- FFmpeg：GPL / LGPL（详见 [FFmpeg 法律说明](https://ffmpeg.org/legal.html)）

### 👥 贡献

欢迎提交 Issue 与 Pull Request。提交前请运行：

```bash
.venv\Scripts\python -m unittest discover tests -v
.venv\Scripts\python -m unittest backup.test_converter -v
.venv\Scripts\ruff check .          # 与 CI 相同的静态检查
```

并保持 TUI 布局回归（`test_sidebar_content_scrollable_and_not_clipped`）与分层约束测试为绿。
提交 PR 后 GitHub Actions 会自动跑同一套检查；`main` 上的检查与打包自检通过后再合并更稳妥。

### 📧 联系

- 作者：遇缘（Yuyuano）
- 仓库：https://github.com/Yuyuano/MediaConverter
- 发布：https://github.com/Yuyuano/MediaConverter/releases

