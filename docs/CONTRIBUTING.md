# 贡献与开发指南

> 面向想改这个仓库的人。用户向的功能说明与下载方式见根目录 [README](../README.md)；
> 打包 / 安装包 / CI 的内部细节见 [`docs/agent-guides/build-and-release.md`](agent-guides/build-and-release.md)；
> AI agent 的入口约束见根目录 [AGENTS.md](../AGENTS.md)。

## 环境搭建

```bash
# 1) 克隆
git clone https://github.com/Yuyuano/MediaConverter.git
cd MediaConverter

# 2) 建虚拟环境
python -m venv .venv

# 3) 装依赖（Windows 用 .venv\Scripts\...，Linux / macOS 用 .venv/bin/...）
.venv\Scripts\pip install -r requirements.txt        # 仅运行 GUI / TUI
.venv\Scripts\pip install -r requirements-dev.txt    # 加 ruff + pyinstaller（开发/打包用）
```

- **直接跑**：`.venv\Scripts\python main.py`（GUI）/ `.venv\Scripts\python tui.py`（TUI）。
- **Linux 需要桌面与 Qt 运行库**：`sudo apt install libgl1 libegl1 libxkbcommon-x11-0 libxcb-cursor0 libdbus-1-3 libfontconfig1`；
  无显示环境（服务器 / CI）设置 `QT_QPA_PLATFORM=offscreen`。
- **TUI** 需要等宽终端；中文字符需终端字体支持。
- 不需要本机装 FFmpeg 也能跑测试（全部 mock）；只有打包 Full 变体才需要真实二进制。

> `requirements.txt` 是**运行期**依赖，`requirements-dev.txt` 是**开发期**依赖（它会 `-r requirements.txt`）。
> 两者都锁精确版本，改版本请同时确认 CI 能过。

## 项目结构

```
MediaConverter/
├── AGENTS.md                     # Agent 入口文档（概览 / 命令 / 护栏 / 上下文路由，≤200 行）
├── README.md                     # 用户向文档（安装、功能、下载、快捷键）
├── main.py                       # GUI 入口（PyQt6）
├── tui.py                        # TUI 入口（先关日志闸门、定语言，再 import App）
├── build.py                      # 打包脚本（--ui gui|tui|both × --variant slim|full）
├── build_installer.py            # Inno Setup 安装包构建（仅 Windows）
├── pack_release.py               # 发布包打包（Windows zip / POSIX tar.gz，CI 发版同款）
├── packaging/                    # 跨平台打包辅助（gen_icon / AppImage / dmg 脚本）
├── installer/                    # Inno Setup 脚本（common.iss + 四个变体，仅 Windows）
├── core/                         # 业务逻辑层（无 Qt / Textual 依赖）
│   ├── platform_compat.py        # 跨平台唯一出口（子进程标志/文件管理器/包管理器/语言/字体）
│   ├── converter.py              # 转换引擎（组合 Probe / CommandBuilder / ProgressParser）
│   ├── options.py                # ConvertOptions 字段校验与归一化
│   ├── options_builder.py        # 格式默认参数基线合并（单文件 / 批量 / TUI 共用）
│   ├── command_builder.py        # FFmpeg 命令行构建（含 GPU 码率控制 / lookahead 映射）
│   ├── target_size.py            # 智能压缩：按目标大小反推码率（GUI / TUI 共用纯逻辑）
│   ├── ffmpeg.py                 # FFmpeg 路径查找 + 版本 + GPU 检测与实测
│   ├── ffmpeg_setup.py           # FFmpeg 来源探测 + winget 自动安装（Windows）+ 安装提示
│   ├── probe.py                  # ffprobe 探测（JSON 解析 + 缓存）
│   ├── progress_parser.py        # 进度解析 + ETA
│   ├── queue.py                  # 批量队列（暂停 / 恢复、任务重排）
│   ├── history.py                # 历史记录（原子写入）
│   ├── presets.py                # 参数预设（保存 / 导入导出，非参数收集层）
│   ├── updater.py                # 更新检查 / 下载 / 校验编排
│   ├── updater_script.py         # 更新器 PowerShell 脚本模板与执行
│   ├── validators.py             # 参数白名单 + 路径校验 + 尺寸解析
│   └── paths.py                  # 运行时路径（frozen 适配；只读安装回落用户数据目录）
├── gui/                          # PyQt6 GUI 层
│   ├── main_window.py            # 主窗口（侧边栏 + QStackedWidget + 状态栏）
│   ├── pages/convert_page.py     # 自包含转换页（实例化 3 次：视频/图片/音频）
│   ├── widgets/                  # param_panel / form_helpers / file_drop / 格式选择 / 进度日志 / 历史表
│   ├── dialogs/                  # 批量 / 拼接 / 媒体信息 / 关于 / 更新提醒
│   ├── workers/                  # QThread：转换、批量、检测、裁剪、信息、拼接、安装、更新检查
│   ├── theme.py                  # WinUI 3 双主题 token 管理器
│   └── styles/material.qss       # QSS 模板（{token} 占位符）
├── tui/                          # Textual TUI 层（与 gui/ 互不 import，只共享 core/）
│   ├── app.py                    # UI：主类（布局 / 快捷键 / @work / 主题偏好）
│   ├── modals_files.py           # 弹窗：覆盖确认 / 文本输入 / 拼接 / 批量 / 命令预览
│   ├── modals_install.py         # 弹窗：FFmpeg 安装询问
│   ├── modals_update.py          # 弹窗：关于 + 更新
│   ├── ui_helpers.py             # TUI 模块级辅助函数
│   ├── worker.py                 # 业务：探测 / 转换 / 批量 / 拼接 / 命令预览
│   ├── log_bridge.py             # 控制台日志闸门 + logging → 日志面板桥接
│   └── i18n.py                   # t('中文','English') 成对文案
├── tests/                        # unittest（GUI 用例需 QT_QPA_PLATFORM=offscreen）
├── docs/agent-guides/            # Agent 主题指南：platform / ffmpeg-and-gpu / build-and-release / testing
├── scripts/release_notes.py      # 从 CHANGELOG 生成 Release 说明
├── .github/workflows/            # CI（ci.yml）+ 发布（release.yml），三平台矩阵
├── ruff.toml                     # 静态检查配置（本地与 CI 一致）
├── requirements.txt              # 运行期依赖（精确版本）
└── requirements-dev.txt          # 开发期依赖（ruff / pyinstaller，精确版本）
```

## 测试与静态检查

```bash
# 全量单元测试（改代码后必须跑；GUI 用例需要 offscreen）
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest discover tests -v
# Linux / macOS：
# QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover tests -v

# 静态检查（与 CI 同一配置）
.venv\Scripts\ruff check .
```

- 用例覆盖 `core/` 逻辑、GUI worker、TUI 分层/线程约束/布局回归（headless `App.run_test()`）、
  FFmpeg 探测与安装（mock，不真的调用 winget）、打包 / 发布命名与安装包构建参数。
- 单跑某个模块：`.venv\Scripts\python -m unittest tests.test_param_panel -v`。
- **跨平台正确性以 CI 的 ubuntu / macos job 为唯一权威**；历史 POSIX 模拟脚本已删除，
  原因与替代做法见 [`docs/agent-guides/testing.md`](agent-guides/testing.md)。
- 测试布局、平台夹具（`windows_platform()` / `posix_platform()`）、易踩回归点见同一份测试指南。

## 提交前检查清单

1. `.venv\Scripts\ruff check .` 无输出；
2. `QT_QPA_PLATFORM=offscreen` 下全量 `unittest discover tests` 全绿；
3. 新增/修改的行为有对应用例（纯文档改动除外）；
4. TUI 改动保持分层约束与 `t()` 成对，GUI 改动不引入内联样式与硬编码颜色；
5. 平台专有调用只经 `core/platform_compat.py`（详见 [AGENTS.md](../AGENTS.md) 的 Global Guardrails）；
6. 改了用户可见功能时同步 `CHANGELOG.md` 的「未发布」段落；改版本号只动 `core/constants.py` 的 `APP_VERSION`。

提交 PR 后 GitHub Actions 会跑同一套检查（`lint` + 三平台 `test` + 打包自检）；
`main` 上的检查与打包自检通过后再合并更稳妥。

## 真实 FFmpeg 冒烟（发版前手动跑，不进 CI）

单元测试全部 mock 掉 FFmpeg，只能证明逻辑正确。发版前或换 FFmpeg 大版本后，建议在真实环境跑一次端到端：

```bash
# 需要 PATH 上有真实的 ffmpeg / ffprobe
.venv\Scripts\python scripts\e2e_smoke.py      # Windows
# .venv/bin/python scripts/e2e_smoke.py        # Linux / macOS
```

它会用 ffmpeg 自己生成测试素材，然后真实跑通：视频→mp4、视频→gif（并断言基线 **480 宽 / 15fps** 生效）、
音频→mp3、图片→jpg、视频拼接、智能压缩反推码率、更新包 SHA256 解析与篡改检测、命令构建。
产物落在 `tmp/e2e/`（gitignore 覆盖），退出码 0 表示全部通过。

## 打包与发版

不在本文件展开，见：

- 本地打包 / 发布包 / AppImage / dmg / Inno Setup / 发版步骤：[`docs/agent-guides/build-and-release.md`](agent-guides/build-and-release.md)
- CI 与 Release 流水线、资产命名规则：同上；
- 用户向的产物说明（安装版 vs 便携版、体积、平台支持）：[README](../README.md)。
