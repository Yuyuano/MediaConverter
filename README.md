# 🎬 MediaConverter 媒体格式转换工具

![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)
![Python](https://img.shields.io/badge/python-3.12-blue.svg)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)
![Version](https://img.shields.io/badge/version-5.7.8-green.svg)

[![CI](https://github.com/Yuyuano/MediaConverter/actions/workflows/ci.yml/badge.svg)](https://github.com/Yuyuano/MediaConverter/actions/workflows/ci.yml)
[![Release](https://github.com/Yuyuano/MediaConverter/actions/workflows/release.yml/badge.svg)](https://github.com/Yuyuano/MediaConverter/actions/workflows/release.yml)

**v5.7.8** · [GitHub](https://github.com/Yuyuano/MediaConverter) · [Releases](https://github.com/Yuyuano/MediaConverter/releases) · [CHANGELOG](CHANGELOG.md) · [TUI 快捷键](#-tui-快捷键)

---

MediaConverter 是跨平台（**Windows / Linux / macOS**）的一体化媒体转换工具，基于 **FFmpeg**，支持视频 / 图片 / 音频格式互转。
同时提供两套完全解耦的界面：**PyQt6 GUI**（拖拽、主题、视频剪辑、智能压缩）与 **Textual TUI**（终端界面、中英双语，支持鼠标点击与键盘快捷键），
两者共享同一套 `core/` 业务层，可分别打包为 **Slim**（不内置 FFmpeg）或 **Full**（内置 FFmpeg）版本。

启动时会自动检测 FFmpeg，优先级为 **`FFMPEG_PATH` 环境变量 → 本机已安装 → 随包内置（Full 变体）**；三者都没有时才提示安装：**Windows** 可一键用 `winget`，**Linux / macOS** 给出 `brew` / `apt` / `dnf` / `pacman` 命令（都只提示一次）。

### 🖼️ 界面预览

| 🖥️ GUI（PyQt6 · WinUI 3 双主题） | ⌨️ TUI（Textual · 中英双语） |
|:---:|:---:|
| <img src="docs/screenshots/gui.png" width="520" alt="GUI 浅色主题"> | <img src="docs/screenshots/tui.png" width="520" alt="TUI"> |

<sub>TUI 左侧配置 + 右侧「进度 / 日志·结果」，支持鼠标点击（按钮、下拉框、Tab、滚动）与键盘快捷键；截图使用中文界面。</sub>

<sub>GUI 默认浅色（蓝白 WinUI 3），可在侧边栏底部切换深色主题：</sub>

<img src="docs/screenshots/gui-dark.png" width="520" alt="GUI 深色主题">

**视频剪辑**页（左侧视频池 + 多段时间轴 + libmpv 预览 + 高级处理，实现细节见 [video-editing 指南](docs/agent-guides/video-editing.md)）：

<img src="docs/screenshots/gui-edit.png" width="560" alt="视频剪辑页">

**框选裁剪**（画面卡「框选裁剪」按钮或 `Ctrl+Shift+C`）：在源画面定格帧上拖拽框选 / 8 手柄缩放 / 框外暗化 / 比例锁定，实时显示 X/Y/W/H，回车应用 / Esc 取消，与「裁剪 X/Y/宽/高」数值框双向同步（示例图由 `scripts/capture_crop_screenshot.py` 抓取）：

<img src="docs/screenshots/gui-crop-overlay.png" width="560" alt="框选裁剪覆盖层">

**自定义背景**（设置 →「自定义背景」：选择壁纸并调整图片透明度 / 背景模糊 / 柔和遮罩 / 填充方式；页面、侧栏与卡片自动变为半透明玻璃表面，壁纸与参数立即保存）：

<img src="docs/screenshots/gui-background.png" width="640" alt="自定义背景壁纸效果">

**设置**页（左下角「设置」或 `Ctrl+,`：主题 / 动画、自定义背景、窗口、硬件加速、预览画质与代理缓存、默认输出目录与历史）：

<img src="docs/screenshots/gui-settings.png" width="560" alt="设置页">

### 📋 功能特性

| 能力 | GUI | TUI | 说明 |
|------|:---:|:---:|------|
| 分层任务导航 / 精简设置 | ✅ | — | 左侧一级模块（视频 / 图片 / 音频 / 剪辑）点击即展开并进入二级任务；主页只留「输出方案」摘要和常用项，完整参数收进右侧高级设置抽屉；视频下含「格式转换 / 压缩体积 / 批量处理」三个任务页 |
| 自定义背景图片 | ✅ | — | 设置 →「自定义背景」可选壁纸并调整图片透明度 / 背景模糊 / 主题遮罩 / 填充方式；页面、侧栏与卡片切为半透明玻璃表面，配置保存在 `history/settings.json` |
| 视频转视频 | ✅ | ✅ | MP4 / AVI / MKV / MOV / WEBM / WMV / FLV |
| 视频转 GIF / 提取音频 | ✅ | ✅ | GIF 默认 480 宽 / 15fps / 优化调色板 |
| 音频互转 | ✅ | ✅ | MP3 / WAV / AAC / FLAC / OGG / WMA / M4A |
| 图片互转 | ✅ | ✅ | JPG / PNG / WEBP / BMP / GIF / TIFF |
| 编码器与预设 | ✅ | ✅ | H.264 / H.265 / VP9 / Xvid / WMV2 + preset |
| GPU 硬件加速 | ✅ | ✅ | NVENC / AMF / QSV / VideoToolbox / VAAPI 自动检测；GUI 总开关在「设置 → 性能」，关闭后全部走 CPU |
| GPU 码率控制 / lookahead | ✅ | ✅ | VBR / CBR / CQ / CQP + 0-250 帧 lookahead |
| 裁剪 / 自动黑边检测 | ✅ | ✅ | 检测后自动填入裁剪参数 |
| 交互式框选裁剪 | ✅ | — | 剪辑页「框选裁剪」（Ctrl+Shift+C）内嵌覆盖层；视频转换 / 图片转换在「画面裁剪」组点蓝色「框选裁剪」按钮**单开独立裁剪页**（图片直接加载、视频截当前帧）；拖拽框选 / 8 手柄缩放 / 框外暗化 / 比例锁定 / 实时 X/Y/W/H / 回车应用 Esc 取消，与数值框双向同步；图片转换的裁剪 / 旋转 / 翻转同样生效 |
| 旋转 / 翻转 / 流复制 / 音频控制 | ✅ | ✅ | 90°·270°、镜像、去音频、换音轨 |
| 批量转换 | ✅ | ✅ | 并发 2；支持暂停 / 恢复与任务重排；GUI 也可从「视频 → 批量处理」二级页进入，可统一设置码率控制 / lookahead |
| 媒体信息 / 命令预览 | ✅ | ✅ | 转换前预览完整 FFmpeg 命令行 |
| 历史记录 | ✅ | ✅ | GUI / TUI 均支持一键回放全部参数 |
| 智能压缩（目标大小） | ✅ | — | 按目标 MB 自动计算码率（GUI「视频 → 压缩体积」二级页；算法在 `core/target_size.py`） |
| 视频池 / 多段剪辑 | ✅ | — | 导入多个视频进视频池，双击或拖到时间轴组成多段序列（池条目可拖到任意段之间插入）；可增删 / 逐段调整入出点；预览跨段自动切源；导出用 `concat` 滤镜合并成一条视频（多段必须重编码） |
| 时间轴裁剪（裁成两段） | ✅ | — | 鼠标**中键点击时间轴**即可在鼠标位置把所在片段裁断；时间轴卡「**裁剪**」按钮或 `Ctrl+K` 从游标位置裁剪为两部分（自动选中后段并定位到裁断点，总时长与导出内容不变；距片段两端不足 0.01s / 段边界会中文提示并拒绝） |
| 视频预览 / 实时剪辑 | ✅ | — | libmpv 嵌入预览 + 多段时间轴胶片条（关键帧雪碧图）、入/出点帧精确剪切、裁剪/旋转/缩放实时预览；Windows GUI 的 Slim / Full 发布包已内置 libmpv，TUI 与 Linux/macOS 包无预览（缺库时自动降级为无预览但可编辑 / 导出，详见 [video-editing 指南](docs/agent-guides/video-editing.md)） |
| 预览画质 / 代理缓存 | ✅ | — | 原画 / 标准 / 流畅 / 智能代理四档；智能档对 >1080p 素材后台生成 720p 代理并异步切源，导出始终重链原片；代理缓存放 `tmp/proxy`（默认 LRU 2GB，可改为不缓存 / 一键清理） |
| 剪辑高级处理 | ✅ | — | 变速不变调、降噪（hqdn3d/nlmeans）、60fps 补帧、响度归一化、静音切除、黑场/静音自动修剪、场景检测、关键帧列表、字幕烧录/提取、多音轨选择、文字/图片/视频水印与画中画、元数据/封面、分段导出、导出码率控制（VBR/CBR/CQ/CQP）与 lookahead；多段序列暂不支持部分高级项（见「已知限制」） |
| 参数预设方案 | ✅ | ✅ | 保存 / 应用 / 导入 / 导出（`history/presets.json`） |
| 亮 / 暗主题切换 | ✅ | ✅ | GUI WinUI 3 token / TUI 内置明暗主题 |
| 设置页 | ✅ | — | 左下角「设置」（Ctrl+,）：主题 / 动画效果、关闭到托盘、**GPU 硬件加速总开关**、预览画质与代理缓存清理、默认输出目录、历史记录上限与清空 |
| 中英双语 | — | ✅ | `MEDIACONVERTER_LANG=zh\|en`（GUI 保持中文界面） |
| FFmpeg 检测 / 自动安装 | ✅ | ✅ | 环境变量 → 本机 → 内置兜底；都没有才提示 winget / 包管理器安装 |
| 关于 / 检查更新 | ✅ | ✅ | 侧栏左下角「关于」/ `F1`；GitHub Release 自动检查 + 一键更新 |
| 拖拽选择 / 缩略图预览 | ✅ | — | GUI 能力 |

### 🖥️ 安装与运行

```bash
# 1) 克隆仓库
git clone https://github.com/Yuyuano/MediaConverter.git
cd MediaConverter

# 2) 创建虚拟环境并安装依赖
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt      # 装 ruff / pyinstaller 用 requirements-dev.txt

# 3) 运行
.venv\Scripts\python main.py                       # GUI
.venv\Scripts\python tui.py                        # TUI（终端界面）

# 4) 运行测试（GUI 用例需要 offscreen）
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest discover tests -v
```

Linux / macOS 把 `.venv\Scripts\` 换成 `.venv/bin/`。Linux 需要桌面环境与 Qt 运行库（Debian / Ubuntu 可执行
`sudo apt install libgl1 libegl1 libxkbcommon-x11-0 libxcb-cursor0 libdbus-1-3 libfontconfig1`）；
无显示环境（服务器 / CI）时设置 `QT_QPA_PLATFORM=offscreen`。TUI 需要等宽终端，中文字符需终端字体支持。

> 普通用户无需配置 Python 环境：**Windows** 下载**安装版 setup.exe** 或**便携版 zip**；**Linux / macOS** 下载 **AppImage / dmg / tar.gz** 即可。
> 开发、测试、打包与发版的完整流程见 [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md)。

### 📦 下载发布包

全部产物见 [Releases](https://github.com/Yuyuano/MediaConverter/releases)。Windows 每种组合都提供**安装版**与**便携版**：

| 产物 | 界面 | 变体 | 体积 | 说明 |
|------|:---:|:---:|------|------|
| `MediaConverter-v<版本>-full-setup.exe` | GUI | Full | 82 MB | **安装版**，内置 FFmpeg，离线可用 |
| `MediaConverter-v<版本>-slim-setup.exe` | GUI | Slim | 27 MB | 安装版，本机检测 FFmpeg，缺失时 winget 自动安装 |
| `MediaConverterTUI-v<版本>-full-setup.exe` | TUI | Full | 69 MB | 安装版，终端运行 |
| `MediaConverterTUI-v<版本>-slim-setup.exe` | TUI | Slim | 14 MB | 安装版，精简包 |
| `MediaConverter-v<版本>-full.zip` | GUI | Full | 113 MB | **便携版**，解压双击 `MediaConverter.exe` |
| `MediaConverter-v<版本>-slim.zip` | GUI | Slim | 36 MB | 便携版，解压即用 |
| `MediaConverterTUI-v<版本>-full.zip` | TUI | Full | 91 MB | 便携版，终端运行 `MediaConverterTUI.exe` |
| `MediaConverterTUI-v<版本>-slim.zip` | TUI | Slim | 14 MB | 便携版，终端运行 |

**Linux / macOS**（由 CI 三平台矩阵构建）：

| 产物 | 平台 | 说明 |
|------|------|------|
| `MediaConverter[-slim]-v<版本>-<架构>.AppImage` | Linux | 单文件可执行，`chmod +x` 后双击或命令行运行 |
| `MediaConverter[-slim]-v<版本>-<架构>.dmg` | macOS | 打开后把 `.app` 拖入「应用程序」 |
| `MediaConverter-v<版本>-<full\|slim>-<linux\|macos>.tar.gz` | Linux / macOS | 免安装解压版（tar 保留可执行权限位；CI 会追加平台后缀） |

> **macOS 提示**：近期 GitHub 的 macOS 构建机器长期容量不足，官方 Release 暂时只提供 Windows / Linux 产物；macOS 用户可从源码运行（`python main.py` / `python tui.py`），或自行用 `packaging/macos/make_dmg.sh` 打包。恢复发版后此处会重新提供 `.dmg`。

- **安装版**：向导支持**简体中文 / English**（默认跟随系统语言）；默认**仅当前用户**安装（`%LOCALAPPDATA%\Programs`，免管理员），
  也可切换为所有用户（`Program Files`，需管理员）；开始菜单快捷方式默认创建，桌面快捷方式可选；安装向导显示 **GPLv3** 协议，
  安装目录附带 `LICENSE`；可通过 Windows「应用和功能」卸载；历史与日志保存在安装目录的 `history/`、`tmp/`（安装包已确保可写）。
- **便携版**：解压即用，所有配置 / 历史 / 日志都落在程序目录内，删除目录即可完全清理。
- Full 包内置的 FFmpeg 位于程序目录的 `_internal/` 下（PyInstaller 目录布局），程序自动识别；
  即使使用 Full 包，只要本机已安装 FFmpeg 仍会**优先使用本机版本**，没有时才回退到内置版本。
- Windows GUI 的 **Slim / Full 都内置 libmpv**（视频剪辑预览用；约增加 30–45MB 压缩包体积），
  因此上表体积为 v5.7.0 参考值；**v5.7.1 起**带内置 libmpv 的 Windows GUI 包会相应增大，TUI 包不内置 libmpv。
- **Linux / macOS 的 `full` 变体不内置 FFmpeg**（发行包体积与许可考虑），请优先用系统包管理器安装
  （`brew install ffmpeg` / `sudo apt install ffmpeg` 等），或用 `FFMPEG_PATH` 指向自备的 FFmpeg。
- 首次运行 AppImage 若提示缺少 FUSE，可用 `./MediaConverter-*.AppImage --appimage-extract` 解包运行，或安装 `libfuse2`。
- macOS 未做代码签名，首次打开如被 Gatekeeper 拦截，可在「系统设置 → 隐私与安全性」中允许，
  或执行 `xattr -dr com.apple.quarantine /Applications/MediaConverter.app`。
- 程序目录不可写时（例如装到 `/usr` 或只读挂载），历史记录 / 日志 / 临时文件会**自动回落到用户数据目录**
  （Linux `~/.local/share/MediaConverter`、macOS `~/Library/Application Support/MediaConverter`）。

### 🔄 关于与自动更新

侧边栏左下角的「**关于**」按钮（或按 `F1`）会打开关于界面：显示作者 **遇缘**、当前版本与**构建类型**（安装版 / 便携版 · Full / Slim；源码运行为「源码运行」）、仓库地址与 **GPLv3** 许可信息，并提供**更新设置**（自动检查、自动下载、是否改为用浏览器打开下载页）。

- **自动检查**：默认**开启**，**每天第一次启动检查一次**（距上次尝试满 6 小时才会再次请求，避免未登录 GitHub API 的 60 次/小时配额）；开关、上次检查时间与已下载记录保存在程序目录的 `history/update.json`；
- **更新提醒**：发现新版本时弹窗提供三个选项 —— **立即更新** / **下次再说** / **不再提醒**（「不再提醒」只忽略当前版本，后续版本仍会提示）；
- **完整性校验**：更新包下载完成后按 **SHA256** 校验（优先取随 Release 发布的 `SHA256SUMS.txt`，并与 Release 资产的 `digest` 字段交叉核对；两者不一致时拒绝）；**校验不通过或拿不到可信校验值时一律拒绝安装**，缓存复用与安装前还会各复核一次；
- **安装版（setup.exe）**：下载对应的 `*-setup.exe`，退出程序后**拉起可见的安装向导**（用 `/DIR` 钉住当前安装目录），装完校验主程序确实被替换后重启；用户取消或安装失败时自动重新启动原版本；
- **便携版（zip）**：下载对应的 `*-<full|slim>.zip`，由程序生成的 **PowerShell 更新器**等待主进程退出后，先解压到 `tmp/updater-stage` 校验、再逐文件备份换入（失败自动回滚），**保留 `history/` 与 `tmp/`**，随后重新启动新版本；
- **源码运行**：不替换本地文件，直接打开 GitHub Release 页面，由用户自行 `git pull`；
- 默认**自动下载**更新包，也可在关于界面关闭；下载缓存位于 `tmp/updates/`，更新完成后自动清理；
- **Linux / macOS**：程序内的自动更新（下载 + 安装 + 重启）依赖 PowerShell 更新器，**仅 Windows 实现**。
  这两个平台上自动检查默认关闭且开关置灰，但仍可手动「检查更新」并跳转 **Release 页面**自行下载 AppImage / dmg / tar.gz。

### 🔍 FFmpeg 检测与自动安装

程序启动时按以下优先级选择 FFmpeg（GUI 与 TUI 相同）：

1. 环境变量 `FFMPEG_PATH`（最高优先级，支持目录或可执行文件）；
2. **本机已安装**：
   - Windows：`PATH`、WinGet（Links / 包目录）、Scoop、Chocolatey、`C:\ffmpeg\bin`、`C:\Program Files\ffmpeg\bin`；
   - macOS：`/opt/homebrew/bin`（Apple Silicon Homebrew）、`/usr/local/bin`、MacPorts `/opt/local/bin`；
   - Linux：`/usr/bin`、`/usr/local/bin`、`/bin`、`/snap/bin`、`~/.local/bin`；
3. **随包内置**：程序目录 / `ffmpeg/` 子目录 / PyInstaller `_MEIPASS`（仅 Full 变体，且仅 Windows 发布包内置）；
4. 以上都没有 → 首次启动**只提示一次**：
   - **Windows**：询问是否用 `winget` 自动安装（`Gyan.FFmpeg`）；
   - **Linux / macOS**：不代跑安装，直接给出可复制的包管理器命令
     （`brew install ffmpeg` / `sudo apt-get install -y ffmpeg` / `sudo dnf install -y ffmpeg` / `sudo pacman -S --needed ffmpeg`）。

- 选「自动安装」（仅 Windows）：后台执行 `winget install --id Gyan.FFmpeg -e`，输出实时写入日志，安装完成后无需重启即可重新检测；
- 选「跳过」：不再提醒，可稍后手动安装，或把 `ffmpeg`（Windows 下为 `ffmpeg.exe`）放到程序目录；
- 询问状态持久化在 `history/ffmpeg_setup.json`，删除该文件可恢复询问；自动安装需要系统可用 `winget`（Windows 10 1809+ 一般自带）。

<img src="docs/screenshots/tui-ffmpeg.png" width="640" alt="FFmpeg 安装询问">

### ⚡ GPU 硬件加速与驱动兼容

启动时会先按平台枚举 FFmpeg 的硬件编码器，再用 1 帧实测确认可用，同时识别**真实显卡型号与驱动版本**：

| 平台 | 硬件编码 | 硬件解码 | 型号 / 驱动探测 |
|------|----------|----------|------------------|
| Windows | NVENC / AMF / QSV | `cuda` / `d3d11va` / `qsv` | `nvidia-smi`、WMI（`Win32_VideoController`） |
| macOS | VideoToolbox（`h264_videotoolbox` / `hevc_videotoolbox`） | `videotoolbox` | `system_profiler SPDisplaysDataType` |
| Linux | NVENC / VAAPI（`h264_vaapi` / `hevc_vaapi`）/ QSV | `cuda` / `vaapi` / `qsv` | `nvidia-smi`、`lspci -nn` |

- 可用：状态栏显示 `GPU: NVIDIA GeForce RTX 4060`（macOS 为 `Apple M2`、Linux 为 VAAPI 设备名），**GPU 加速默认已开启**（GUI 总开关在「设置 → 性能」，TUI 在左栏开关），需要时手动关闭即可；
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
| `b` | 批量转换（弹窗粘贴多行路径，可上移 / 下移行重排，并发 2） |
| `p` | 预览将执行的 FFmpeg 命令 |
| `i` | 读取输入文件信息 |
| `d` | 检测黑边并填入裁剪参数 |
| `f` | 过滤结果表 |
| `r` | 刷新转换历史 |
| `Ctrl+R` | 回放结果表中选中的历史记录（还原全部参数） |
| `t` | 切换 TUI 明 / 暗主题 |
| `z` | 暂停 / 恢复批量队列 |
| `F1` | 关于 / 检查更新 |
| `q` | 退出（任务进行中会先要求取消） |

### 🌐 界面语言

TUI 支持**简体中文**与 **English**，文案统一以 `t('中文', 'English')` 成对维护，实现位于 `tui/i18n.py`：

```bash
set MEDIACONVERTER_LANG=zh   # 中文
set MEDIACONVERTER_LANG=en   # English
```

不设置时跟随系统界面语言（无法识别时回退英文）；语言在启动时解析一次，修改环境变量后需重新启动。GUI 保持中文界面。

### 🎛️ 可自定义参数

| 参数 | 预设选项 | 自定义 |
|------|----------|--------|
| 分辨率 | 原图 / 4K / 1080p / 720p / 480p | 如 1600x900 |
| 帧率 | 原帧 / 24 / 30 / 60 / 120 | 如 29.97（支持浮点） |
| 质量 (CRF) | 无损(0) / 高质量(15) / 默认(23) / 低质量(35) / 极小(51) | 0-51 滑块（可切换按钮） |
| 码率 | 1M / 2M / 5M / 10M / 20M | 如 5000k |
| 编码器 | 自动 / H.264 / H.265 / VP9 / Xvid / WMV2 | 下拉选择（GPU 由设置页总开关 + 显卡家族自动映射） |
| 编码预设 | 最快 / 较快 / 中等 / 较慢 / 最慢 | 下拉完整列表 |
| GPU 加速 | 自动检测 NVIDIA / AMD / Intel / Apple / VAAPI | 设置页「性能」总开关 |
| GPU 码率控制 | 自动 / VBR / CBR / CQ / CQP | 下拉选择 |
| lookahead | 0-250 帧 | 勾选后填写（留空 / 0 = 关闭或自动） |
| 参数预设 | 保存的当前类型方案 | 应用 / 保存 / 导入 / 导出 |
| 视频裁剪 | — | 起始时间 + 时长 |
| 智能压缩 | — | 目标 MB 数（GUI） |
| 流复制 | 无损改封装（视频 + 音频透传） | 勾选启用 |
| 音频控制 | — | 移除音频 / 替换为外部文件（GUI） |
| 自动裁剪 | 检测黑边并填入裁剪参数 | 一键检测按钮 |
| 旋转 / 翻转 | ↻90° ↺270° ⇄水平 ⇅垂直 | 可切换按钮 |

### 🧠 技术细节

- **架构**：`core/`（纯逻辑，无 Qt / Textual 依赖）← `gui/` / `tui/` 两个互不依赖的 UI 层；两套 UI 只共享 `core/`。
- **跨平台**：所有平台专有调用集中在 `core/platform_compat.py`，业务层只依赖它。
- **线程模型**：TUI 耗时任务走 `@work(thread=True)`，UI 更新统一经 `call_from_thread`；GUI 使用 QThread + 信号。
- **编码**：H.264 (`libx264`/GPU)、H.265 (`libx265`)、VP9 (`libvpx-vp9`)、Xvid、WMV2；音频 AAC / libopus / wmav2 / libmp3lame / FLAC / PCM / libvorbis。
- **硬件加速**：Windows `-hwaccel cuda/d3d11va/qsv`、macOS `videotoolbox`、Linux `cuda/vaapi/qsv`，配对应硬件编码器（启动自动检测 + 1 帧实测；VAAPI 自动注入 `-vaapi_device` 与 `format=nv12,hwupload`）。
- **图片 / 进度 / 超时**：Lanczos 缩放与 GIF 调色板优化；解析 `ffmpeg stderr` 的 `time=` 与 `speed=` 算百分比与 ETA；stdout 读取线程 + 截止时间检查，FFmpeg 挂起时自动终止。
- **安全**：extra_args 白名单 + 值黑名单、输出目录穿越校验、覆盖确认；**更新包强制 SHA256 校验**（fail-closed），解压覆盖带 zip-slip 防护。
- **批量模板**：`{原名}` `{格式}` `{序号}` `{日期}` `{原路径}`，变量单独清洗保证文件名合法（Windows 额外过滤保留名 `CON/NUL/COM1` 等）。
- **视频剪辑**：`core/edit.EditModel` 是唯一剪辑状态；预览（libmpv `vf`）与导出（FFmpeg `-vf`）共用同一份滤镜纯函数，所见即所得；入/出点用输入侧 `-ss`/`-t`（转码时 FFmpeg `-accurate_seek` 帧精确）；多段序列用视频池（`gui/widgets/media_pool.py`）组织，`core/sequence.py` 维护顺序与总时长，`core/sequence_export.py` 以多输入 + `concat` 滤镜统一分辨率 / 帧率 / 音轨后合并（多段必须重编码，暂不支持高级处理与流复制）；时间轴雪碧图优先走关键帧快路径（`ffprobe -skip_frame nokey` + `select` 抽稀 + `tile`，逐 tile 记录实际时间），失败自动回退 `fps+scale+tile`；高级处理（变速 / 降噪 / 补帧 / 响度 / 静音切除 / 黑场静音分析 / 关键帧 / 字幕 / 水印 / 画中画 / 元数据 / 封面 / 分段）由 `core/export_plan.py` 编成单条 FFmpeg 命令执行，分段用 `-f segment` 一次编码直接切分。详见 [docs/agent-guides/video-editing.md](docs/agent-guides/video-editing.md)。
- **产物约束**：日志 / 历史 / 临时文件默认全部落在程序目录内（`history/`、`tmp/`），不写系统 `%TEMP%`；
  程序目录不可写（只读安装、AppImage 只读挂载）时自动回落到用户数据目录。

### ⚠️ 已知限制

- **Linux / macOS 发布包未做代码签名**：首次运行需手动放行（见上文 Gatekeeper / AppImage 说明）。
- **程序内自动更新仅 Windows 实现**（依赖 PowerShell 更新器）；非 Windows 只提供「检查更新 / 打开 Release 页面」。
- **智能压缩目前只有 GUI 入口**（算法已在 `core/target_size.py`，TUI 入口待补）。
- **视频剪辑预览的 libmpv 运行库**：Windows GUI 的 **Slim / Full 都内置**（CI 固定版本 + SHA256 校验，随包附许可证）；TUI 没有预览；Linux / macOS 发布包当前未内置 libmpv（可手动放入运行库，缺库时预览自动降级为「无预览但可编辑 / 导出」，不影响其它功能）。源码运行请把 `libmpv-2.dll` 等放进仓库根 `libmpv/`（见 [libmpv/README.md](libmpv/README.md)）；因此 Windows GUI 包体积会因内置 libmpv 明显增大。
- **多段剪辑序列暂不支持部分能力**：多段导出**不支持流复制**（必须重编码），也**不支持高级处理**（变速 / 降噪 / 补帧 / 响度 / 静音切除 / 字幕 / 水印 / 封面 / 音轨选择）；每段使用各自源分辨率应用裁剪参数，跨分辨率的裁剪坐标不做换算。
- **GIF 输出的分辨率/帧率不可用「原图」绕过**：`gif` 的默认参数是 480 宽 + 15fps（与批量、TUI 一致），界面选「原图」仍会套用该下限；需要更高分辨率请直接填自定义尺寸。
- Linux Wayland 下的文件拖拽与 HiDPI 分数缩放细节仍在打磨。

### 🧭 待定计划

- 暂无待定项。原「剪辑页交互式框选裁剪」已落地（见功能特性表与 [video-editing 指南](docs/agent-guides/video-editing.md)）。

### 🙏 致谢

- [FFmpeg](https://ffmpeg.org/) — 多媒体处理框架
- [mpv / libmpv](https://mpv.io/) + [python-mpv](https://github.com/jaseg/python-mpv) — 视频预览与实时滤镜（GPLv2+/LGPLv2.1+）
- [PyQt6](https://riverbankcomputing.com/software/pyqt/) — Qt Python 绑定
- [Textual](https://textual.textualize.io/) / [Rich](https://github.com/Textualize/rich) — 终端 UI
- [PyInstaller](https://pyinstaller.org/) — 打包工具
- [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) — Windows FFmpeg 构建

### 📄 许可证

- 本项目代码：[GNU General Public License v3.0](https://www.gnu.org/licenses/gpl-3.0.html)，完整协议见仓库根目录 [LICENSE](LICENSE)
- 安装版安装向导会展示 GPLv3 协议，安装目录与便携包内均附带 `LICENSE`
- FFmpeg：GPL / LGPL（详见 [FFmpeg 法律说明](https://ffmpeg.org/legal.html)）

### 👥 贡献

欢迎提交 Issue 与 Pull Request。环境搭建、项目结构、测试与提交前检查清单见 **[docs/CONTRIBUTING.md](docs/CONTRIBUTING.md)**；
打包与发版细节见 **[docs/agent-guides/build-and-release.md](docs/agent-guides/build-and-release.md)**。

### 📧 联系

- 作者：遇缘（Yuyuano）
- 仓库：https://github.com/Yuyuano/MediaConverter
- 发布：https://github.com/Yuyuano/MediaConverter/releases

[![](https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white)](https://github.com/deepseek-ai/deepseek-harness)
