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
.venv\Scripts\pip install -r requirements-dev.txt    # 加 ruff + mypy + pyinstaller（开发/打包用）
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
├── AGENTS.md                     # Agent 入口（概览 / 命令 / 护栏 / 上下文路由）
├── README.md                     # 用户向文档（安装、功能、下载、快捷键）
├── main.py / tui.py              # GUI / TUI 入口
├── build.py / build_installer.py / pack_release.py   # 打包 / 安装包 / 发布包
├── core/                         # 业务逻辑层（无 Qt / Textual 依赖）→ core/Agent.md
├── gui/                          # PyQt6 GUI 层 → gui/Agent.md
├── tui/                          # Textual TUI 层 → tui/Agent.md
├── libmpv/                       # 可选的视频预览运行库（仅 README 入库，二进制被 .gitignore）
├── packaging/                    # gen_icon / AppImage / dmg 脚本
├── installer/                    # Inno Setup 脚本（common.iss + 四个变体，仅 Windows）
├── scripts/                      # 发版 / 冒烟 / 截图工具（见 testing.md 清单）
├── docs/reviews/                 # 历史审查报告与逐域修复覆盖（归档，只读）
├── tests/                        # unittest（GUI 用例需 QT_QPA_PLATFORM=offscreen）
├── docs/agent-guides/            # platform / ffmpeg-and-gpu / build-and-release / testing / video-editing
├── .github/workflows/            # CI（ci.yml）、文档契约（docs.yml）、发布（release.yml）
├── ruff.toml / pyproject.toml    # ruff 配置 / mypy（core + scripts 纯脚本）与 coverage 配置
├── requirements.txt              # 运行期依赖（精确版本）
└── requirements-dev.txt          # 开发期依赖（ruff / mypy / pyinstaller，精确版本）
```

> 各模块的文件清单与职责以 `core/Agent.md`、`gui/Agent.md`、`tui/Agent.md` 为准，**不要在本文件重复维护**（容易漂移）。

## 测试与静态检查

```bash
# 全量单元测试（改代码后必须跑；GUI 用例需要 offscreen）
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python -m unittest discover tests -v
# Linux / macOS：
# QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover tests -v

# 静态检查（ruff 配置与 CI 相同，全仓含未使用导入/变量；mypy 检查 core + scripts 纯脚本）
.venv\Scripts\ruff check .
.venv\Scripts\python -m mypy
```

- 门禁以 `ruff check .` + `python -m mypy` + 全量 `unittest` 为准。`ruff.toml` 的规则集（E9/F63/F7/F82/F401/F841）全仓生效（含 `tests/`）；`mypy` 当前覆盖 `core/` 与 `scripts/` 的 6 个纯脚本（`gen_requirements_lock.py` / `release_notes.py` / `fetch_libmpv.py` / `mpv_smoke.py` / `verify_release.py` / `e2e_smoke.py`），`gui/`、`tui/`、入口脚本与 `build.py` 存量尚未纳入。CI 的 `lint` job 与 `release.yml` 的测试闸门都会运行 `python -m mypy`。
- 用例覆盖 `core/` 逻辑、GUI worker、TUI 分层/线程约束/布局回归（headless `App.run_test()`）、
  FFmpeg 探测与安装（mock，不真的调用 winget）、打包 / 发布命名与安装包构建参数。
- 单跑某个模块：`.venv\Scripts\python -m unittest tests.test_param_panel -v`。
- **跨平台正确性以 CI 的 ubuntu / macos job 为唯一权威**；历史 POSIX 模拟脚本已删除，
  原因与替代做法见 [`docs/agent-guides/testing.md`](agent-guides/testing.md)。
- 测试布局、平台夹具（`windows_platform()` / `posix_platform()`）、易踩回归点见同一份测试指南。

## 提交前检查清单

1. `.venv\Scripts\ruff check .` 无输出、`.venv\Scripts\python -m mypy` 无错误；
2. `QT_QPA_PLATFORM=offscreen` 下全量 `unittest discover tests` 全绿；
3. 新增/修改的行为有对应用例（纯文档改动除外）；
4. TUI 改动保持分层约束与 `t()` 成对，GUI 改动不引入内联样式与硬编码颜色；
5. 平台专有调用只经 `core/platform_compat.py`（详见 [AGENTS.md](../AGENTS.md) 的 Global Guardrails）；
6. 改了用户可见功能时在 `CHANGELOG.md` 顶部新增/更新该版本段落（发版流水线用 `--strict`，缺段落会直接失败）；改版本号只动 `core/constants.py` 的 `APP_VERSION`。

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
音频→mp3、图片→jpg、智能压缩反推码率、更新包 SHA256 解析与篡改检测、命令构建。
运行期数据钉在 `tmp/e2e-data/`（产物在其 `tmp/e2e/` 子目录，gitignore 覆盖），退出码 0 表示全部通过。

序列 / 拆分 / 分段导出由另一个脚本覆盖（用色条 + 音阶判据核验切点前后是否真的对）：

```bash
.venv\Scripts\python scripts\e2e_sequence_smoke.py --sweep   # Windows
# .venv/bin/python scripts/e2e_sequence_smoke.py --sweep     # Linux / macOS
```

推完 tag 后可用 `python scripts/verify_release.py` 回头校验线上 Release（资产齐全 / CI 结论 /
更新检查可见）；两者都需要网络。完整清单见 [`docs/agent-guides/testing.md`](agent-guides/testing.md)。

## 打包与发版

不在本文件展开，见：

- 本地打包 / 发布包 / AppImage / dmg / Inno Setup / 发版步骤：[`docs/agent-guides/build-and-release.md`](agent-guides/build-and-release.md)
- CI 与 Release 流水线、资产命名规则：同上；
- 用户向的产物说明（安装版 vs 便携版、体积、平台支持）：[README](../README.md)。
