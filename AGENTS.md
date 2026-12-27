# Project Overview

MediaConverter 是**音视频格式转换工具**（中文 UI）：PyQt6 GUI 与 Textual TUI 两套完全解耦的界面共享 `core/` 纯逻辑层，通过 FFmpeg / ffprobe 子进程完成视频、图片、音频互转（剪辑、裁剪、压缩、批量、硬件加速、自动更新），可打包为便携版 / 安装版，跨 **Windows / Linux / macOS**。技术栈：Python 3.12 · PyQt6 · Textual · FFmpeg · PyInstaller · GitHub Actions。

## Essential Commands

```bash
# 依赖（Windows 用 .venv\Scripts\...，Linux / macOS 用 .venv/bin/...）
.venv\Scripts\pip install -r requirements.txt        # 运行 GUI / TUI
.venv\Scripts\pip install -r requirements-dev.txt    # 含 ruff / mypy / pyinstaller（打包与静态检查）
.venv\Scripts\pip install --require-hashes -r requirements.lock   # CI 同款可复现安装（改 requirements 后跑 scripts/gen_requirements_lock.py --prefer-installed 重新生成）

# 运行
.venv\Scripts\python main.py          # GUI
.venv\Scripts\python tui.py           # TUI

# 测试（改代码后必须跑；GUI 用例需要 offscreen）
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest discover tests -v

# 静态检查（ruff 全仓规则：语法 / 未定义名称 / 未使用导入与变量；mypy 查 core + scripts 纯脚本）
.venv\Scripts\ruff check .
.venv\Scripts\python -m mypy

# 打包（--ui gui|tui|both × --variant full|slim|both）
.venv\Scripts\python build.py --ui both --variant slim
.venv\Scripts\python build.py --ui tui --variant slim --dry-run
.venv\Scripts\python pack_release.py          # -> dist-release/*.zip（Windows）/ *.tar.gz（POSIX）
.venv\Scripts\python build_installer.py       # 仅 Windows：Inno Setup 安装包

# 发版（版本号唯一来源：core/constants.py 的 APP_VERSION；tag 必须等于 v<APP_VERSION>，否则 release.yml 在构建前直接失败）
# 下面用 5.7.7 只是示例，请替换为当前 APP_VERSION：
git tag v5.7.7 && git push origin v5.7.7
```

POSIX 上把解释器换成 `.venv/bin/python` 即可；Linux AppImage 与 macOS dmg 见打包指南。
**Windows 没有 `python` 在 PATH 上时**必须用完整 `.venv\Scripts\python.exe`。

## Global Guardrails

- **平台专有调用只能走 `core/platform_compat.py`**：禁止 `subprocess.CREATE_NO_WINDOW`、`os.startfile`、`xdg-open`、`where`、`ffmpeg.exe` 字面量；改用 `no_window_kwargs()` / `open_path()` / `reveal_path()` / `shutil.which()` / `FFMPEG_EXE`。
- **不写项目目录之外的文件**：日志 / 历史 / 临时文件只落 `history/`、`tmp/`（经 `core/paths.py`）。例外仅限 `core/paths.py` 的三级回落：程序目录不可写 → 用户数据目录 → 进程独占（0700）私有临时目录；业务代码不要自己拼系统临时目录。
- **不改系统环境**：不设/删环境变量、不改 PATH 与注册表、不装全局包；`pip` 只能装进项目 venv。
- **未经用户明确要求，不做仓库级操作**：不 commit / push / tag / 改 `.git`，不改 `installer/*.iss` 的 UTF-8 BOM 与编码。
- 异常必须写具体类型（`OSError` / `ValueError` / `SubprocessError` …），禁止裸 `except`。
- GUI 文案中文；TUI 可见文案必须成对 `t('中文', 'English')`，**TUI 禁止 `print`**。
- **不硬编码颜色**：QSS `{token}` 或 `theme_manager.tokens.get(key)`；不要新增内联样式。
- 改代码后必须：`ruff check .` + `python -m mypy` + 全量 `unittest discover tests`；跨平台改动以 CI 的 ubuntu / macos job 为准。
- `build/`、`dist/`、`dist-release/`、`MediaConverter*/`、`ffmpeg/`、`history/`、`tmp/` 是生成物 / 运行时数据，不要手改或提交。
- **文档规范**：根 `AGENTS.md` 只保留四段（Overview / Essential Commands / Global Guardrails / Context Routing）且 **≤200 行**；新的模块或主题知识必须写进对应 `Agent.md` 或 `docs/agent-guides/*.md`，并在 Context Routing 挂上链接（按需加载，禁止把细节堆回根文件）。`tests/test_agents_docs.py` 会校验行数、章节顺序与链接有效性。

## Context Routing

| 要改的东西 | 先读 |
|---|---|
| 转换引擎与失败诊断、队列 / 历史 / 参数校验、更新器降级 | [`core/Agent.md`](core/Agent.md) |
| FFmpeg 探测顺序、GPU 硬件编码（NVENC/AMF/QSV/VideoToolbox/VAAPI）、命令构建 | [`docs/agent-guides/ffmpeg-and-gpu.md`](docs/agent-guides/ffmpeg-and-gpu.md) |
| 跨平台契约、只读安装回落、字体栈、非 Windows 安装/更新降级 | [`docs/agent-guides/platform.md`](docs/agent-guides/platform.md) |
| GUI：主窗口 / 页面 / 控件 / 主题 QSS / design / 线程安全 | [`gui/Agent.md`](gui/Agent.md) |
| 视频预览与实时剪辑（libmpv 嵌入、EditModel、时间轴、帧精确导出、打包运行库） | [`docs/agent-guides/video-editing.md`](docs/agent-guides/video-editing.md) |
| TUI：分层、线程模型、i18n、日志闸门、布局回归 | [`tui/Agent.md`](tui/Agent.md) |
| 打包（PyInstaller / AppImage / dmg）、Inno Setup 安装包、CI 与发版 | [`docs/agent-guides/build-and-release.md`](docs/agent-guides/build-and-release.md) |
| 测试布局、平台夹具、CI 失败排查 | [`docs/agent-guides/testing.md`](docs/agent-guides/testing.md) |
