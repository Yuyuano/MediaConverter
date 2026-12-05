# 更新日志

MediaConverter 的版本变更记录。版本号与 `core/constants.py` 的 `APP_VERSION` 保持同一序列，发版时同步更新 `APP_VERSION`。

> 本文件自 v5.4 起开始记录；更早版本的变更请参考 README 的版本更新摘要。

## 未发布

### 工程 / CI

- **新增 GitHub Actions 持续集成**：`ci.yml` 在推送 `main` 与 PR 时执行 `ruff` 静态检查、465 用例单元测试、legacy CLI 测试与打包参数自检（`main` 上额外打包 GUI/TUI Slim 版验证 PyInstaller 链路）；`release.yml` 在推送 `v*` 标签时自动下载 FFmpeg、打包 GUI/TUI × Full/Slim 四件套并创建 GitHub Release（已存在则补传）；`dependabot.yml` 每周自动升级 pip 依赖、每月升级 Actions。
- **新增 `ruff.toml`**：静态检查规则集只启用 E9/F63/F7/F82（语法错误 + 未定义名称），本地与 CI 完全一致，不引入风格类大范围改动。
- **新增 `pack_release.py`**：把 `build.py` 的四个产物目录压成与 Release 页面一致的发布 zip（`zip` 内保留产物目录）；CI 发版与本地手工发版共用同一逻辑，并补 `tests/test_pack_release.py`（6 用例）。
- **GitHub Actions 升级到 v7（node24）**：`actions/checkout`、`actions/setup-python`、`actions/upload-artifact` 由 v4 / v5 升到 v7，消除 runner 上 Node.js 20 弃用警告。
- **修复 8.3 短路径导致的 CI 误判**：Windows runner 的 `%TEMP%` 是短路径（`C:\Users\RUNNER~1\...`），而 `validate_output_dir()` 会 `realpath` 展开成长名；`tests/test_tui_worker.py` 的临时目录路径断言改为用 `_real()`（`normcase(realpath(...))`）归一化后再比较。

### 依赖

- **PyQt6 6.11.0 → 6.12.1**（含 Qt 6.11 → 6.12）：Dependabot 升级，已核验主题与控件无视觉回归（暗 / 亮两套主题 × 视频 / 图片 / 音频 / 历史 4 页截图逐像素一致，差异像素 0），465 用例 + 19 legacy 用例在 6.12.1 下全绿，CI（干净 Windows runner）同样通过。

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


