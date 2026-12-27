# 跨平台契约（Windows / Linux / macOS）

目标：**同一份业务代码在三个平台行为都可预期**，平台差异只允许在 `core/platform_compat.py` 里判断。

## 唯一出口：core/platform_compat.py

| API | 用途 / 平台差异 |
|---|---|
| `IS_WINDOWS` / `IS_MACOS` / `IS_LINUX`、`current_platform()` | 平台标志（测试用 `tests/platform_fixtures.py` patch） |
| `EXE_SUFFIX` / `FFMPEG_EXE` / `FFPROBE_EXE` | `.exe` 后缀与可执行名，禁止手写 `ffmpeg.exe` |
| `no_window_kwargs()` | `Popen(..., **pc.no_window_kwargs())`；Windows 加 `CREATE_NO_WINDOW`，POSIX 返回 `{}` |
| `no_window_new_process_group_kwargs()` | 无窗口 + 独立进程组（winget 安装 / 更新器等）：Windows `CREATE_NO_WINDOW \| CREATE_NEW_PROCESS_GROUP`，**禁用 `DETACHED_PROCESS`**；POSIX 返回 `{}` |
| `detached_kwargs()` | 分离进程（仅打开文件管理器 / 外部程序）：Windows `DETACHED_PROCESS`，POSIX `start_new_session` |
| `updater_launch_kwargs()` | 拉起更新器（PowerShell）：复用 `no_window_new_process_group_kwargs()`（**禁用 `DETACHED_PROCESS`**，会启动即静默退出）；POSIX 返回 `{}` |
| `open_path()` / `reveal_path()` | `os.startfile` / `open` / `xdg-open` / `explorer /select` |
| `package_manager()` / `ffmpeg_install_command()` / `ffmpeg_install_hint(lang)` / `system_ffmpeg_dirs()` | 包管理器识别与 FFmpeg 安装指引 |
| `auto_update_supported()` | 仅 Windows 支持应用内自动更新 |
| `animations_enabled()` | 系统「动画效果」开关：Windows 读 `SPI_GETCLIENTAREAANIMATION`，POSIX 按允许处理（异常回退 True） |
| `user_language()` | Win32 API / macOS `defaults` / `LANG` 环境变量 → `zh` / `en` |
| `gui_font_family()` / `monospace_font_family()` | 注入 QSS 的字体栈 |
| `app_executable(name)` / `path_sep()` | PyInstaller 产物名与 `--add-data` 分隔符（Windows `;`、POSIX `:`） |
| `shell_join(cmd)` | 命令回显：Windows `list2cmdline`，POSIX `shlex.join` |
| `decode_console_output(bytes)` | 子进程输出解码（优先 UTF-8，Windows 回退 GBK） |

**禁止**在业务代码里写 `subprocess.CREATE_NO_WINDOW`（POSIX 上不存在，直接 AttributeError）、`os.startfile`、`xdg-open`、`where`、`ffmpeg.exe`。`sys.platform` / `os.name` 判断只允许出现在本模块（`core/constants.py` 的超时取值除外）。

> 跨平台文件锁（`msvcrt.locking` / `fcntl.flock`，见 `core/atomic.file_lock()`）与 Windows 长路径 `\\?\` 前缀（`core/paths.extended_path()`）是后加的底层原语，已封装在 `atomic.py` / `paths.py` 内部并只经 `pc.IS_WINDOWS` 分支；业务代码不要直接 `import msvcrt` / `fcntl` 或手工拼 `\\?\`。

## 产物落盘与只读安装

- 默认全部落在程序目录：`history/`（历史、日志、更新设置、主题偏好、FFmpeg 指纹）、`tmp/`（雪碧图、缩略图、字幕抽取临时文件、更新下载）。
- `core/paths.py::data_root()` 用**写探针**检测：程序目录不可写（Linux 装 `/usr`、macOS `/Applications`、AppImage 只读挂载）→ 回落 `user_data_dir()`（Linux `~/.local/share/MediaConverter`、macOS `~/Library/Application Support/MediaConverter`、Windows `%LOCALAPPDATA%\MediaConverter`）→ 再不行才用系统临时目录下**本进程独占的私有目录**（旧 `<temp>/MediaConverter` 校验安全才复用，否则 `mkdtemp` 0700；不安全的既有目录只告警、不删除；`tmp_dir()` 不会返回共享 `/tmp` 根）。
- **不要**在业务代码里自己拼 `%LOCALAPPDATA%` / `~` 路径；统一用 `history_dir()` / `tmp_dir()`。

## 非 Windows 的显式降级

| 能力 | Windows | Linux / macOS |
|---|---|---|
| FFmpeg 自动安装 | winget 一键安装（询问一次） | 只展示可复制的包管理器命令（`brew` / `sudo apt-get` / `dnf` / `pacman`） |
| 应用内自动更新 | 下载 + 可见安装向导 / 可见进度覆盖 + 重启（`powershell.exe` 绝对路径 + 系统目录 cwd） | 关闭自动检查与下载，只保留「检查更新 / 打开 Release 页面」并展示 `manual_checksum_hint` 期望 SHA256；绝不生成 `.ps1`、绝不启动 PowerShell |
| GPU 编码 | NVENC / AMF / QSV | Linux NVENC + VAAPI（+QSV），macOS VideoToolbox |
| 打开输出目录 | `os.startfile` | Linux `xdg-open`，macOS `open` |
| 字体 / 控件高度 | Segoe UI + 32px 固定高 | PingFang / Noto CJK fallback + 最小高度按行高增长 |

## 调试与测试

- 平台分支用 `tests/platform_fixtures.py`：`windows_platform()` / `posix_platform()` / `WindowsBehaviorMixin`（注意 `path_sep()` 读 `os.pathsep`，夹具会一并 patch）。
- 排序/去重类逻辑用 `os.path.normcase`，不要 `str.lower()`；路径断言统一 `_real()`（`os.path.normcase(os.path.realpath(...))`）。
- 日志默认 `INFO`（GUI `main.py` 与 TUI `tui/log_bridge.py` 一致），仅 `MEDIACONVERTER_DEBUG=1`（精确值）时降为 `DEBUG`；`history/converter.log` 不再默认写入 DEBUG 噪声与绝对路径之外的诊断细节。
