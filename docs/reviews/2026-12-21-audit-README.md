# 《MediaConverter 审查报告》修复总览（2026-12-22/23）

> 归档：原文为 `2026-12-21-audit.md`，本目录下 `2026-12-21-audit-<域>.md` 为逐域覆盖报告。

基线：审查报告 181 条（P0 3 · P1 56 · P2 122）。P0 已由用户侧完成并在本轮回归验证中保持通过；
本轮修复 P1 56 条 + P2 122 条。未 commit / push / tag。

## 最终验证

- `ruff check .` → **All checks passed**
- `QT_QPA_PLATFORM=offscreen python -m unittest discover tests` → **Ran 2456 tests — OK (skipped=20)**
  （基线 1950 用例，新增约 506 项回归；skip 为 Windows 当前账户无符号链接权限 / POSIX 权限位等，Linux/macOS CI 会执行）
- `python build.py --ui tui --variant slim --dry-run` / `--ui gui --variant full --dry-run` → 正常输出
- `python main.py --self-test` → exit 0
- `tests.test_agents_docs` / `tests.test_release_notes` → 18 项 OK
- `git diff --check` → 无空白错误

## 逐域覆盖（详细逐条表见各域文件）

| 域 | 文件 | 覆盖条目 | 状态 |
|---|---|---|---|
| 更新器 / 下载链 / 代理 / winget / libmpv 抓取 | `updater.md` | P1 8 + P2 23 + 构建交叉 2 | 全部已修复/已缓解（残余风险见下） |
| 转换执行 / 探测 / 队列 / 校验 | `converter.md` | P1 core 10 + P2 FFmpeg 23 + P2 core 2 + P2 GUI #7 | 全部已修复 |
| 编辑 / 导出 / 滤镜转义 / 选项 / 预览 / 雪碧图 | `editor.md` | P1 额外 3 + P1 core 5 + P2 FFmpeg 3 + P2 core 8 | 全部已修复 |
| 数据层 / 路径 | `data.md` | P1 core 2 + P2 core 5 | 全部已修复（#11/#15 协作/保守实现） |
| GUI | `gui.md` | P1 10 + P2 23（含 #18 拆分） | 全部已修复；`edit_page.py` 2977→约 2260 行，拆出 5 个控制器 |
| TUI | `tui.md` | P1 10 + P2 21 + 补充轮次（手动 SHA256 锚点 / 日志默认 INFO / 死代码） | 全部已修复 |
| 构建 / 发布 / 仓库 | `build.md` | P1 8 + P2 12 + P2 GUI #13 | 全部已修复/已缓解（签名、哈希来源需外部基础设施） |

## Lead 集成期处理

1. **converter 初始超时与旧回归测试冲突**：`_initial_timeout()` 恢复历史线性约定（2h 视频 72120s，
   旧测试 `test_review_2026_12_12` 保持通过），实际运行改由 `_run_ffmpeg()` 的绝对上限
   `_MAX_TOTAL_TIMEOUT=12h` 约束；新增/调整 `TestAbsoluteTimeoutCap` 用例并同步 `core/Agent.md`。
2. **启动清理接线**：GUI `MainWindow.showEvent` → `_run_startup_cleanup()`；
   TUI `tui.py::_cleanup_stale_runtime()`。均调用 `core.export_plan.cleanup_stale()` +
   `core.sprites.cleanup_stale()`，异常隔离、不阻塞启动。
3. **跨域测试夹具授权修改**：`tests/test_tui_update.py::_release()`（GitHub 主机白名单）、
   `tests/test_split_review.py`（`build_sequence_plan` 源文件存在性校验）；均已保留并注明。
4. **TUI 补充轮次**：手动下载路径成对 SHA256 锚点（P2 更新器 #23）；
   `tui/log_bridge.py` 默认 INFO、`MEDIACONVERTER_DEBUG=1` 才 DEBUG（P2 构建 #2 对齐）。
5. **文档同步**：`AGENTS.md`、`core/Agent.md`、`gui/Agent.md`、`tui/Agent.md`、
   `docs/agent-guides/{platform,ffmpeg-and-gpu,video-editing,build-and-release,testing}.md`。

## 残余风险 / 需外部条件才能根除（如实记录）

1. **代码签名（P1 构建 #4）**：已实现 Windows Inno `SignTool` 与 macOS 由内到外 `codesign` +
   可选 notarytool 的条件签名与 release secrets 接线；无证书时照常出未签名包。真实签名需仓库
   secrets（`WINDOWS_CERT_PFX_BASE64` / `MACOS_CERT_P12_BASE64` 等）与在 runner 上首次实测。
2. **期望哈希与包同源（P1 更新器 #1）**：已做 `SHA256SUMS` 优先 + 与 API digest 交叉核对、
   HTTPS/GitHub 主机白名单、重定向逐跳校验、大小/时限上限、fail-closed；无代码签名/证书固定时
   仍防不住发布者账号或仓库被攻破。
3. **依赖哈希来源（P1 构建 #5）**：`requirements.lock` 22 包 / 106 条哈希取自 PyPI JSON（HTTPS），
   已在全新 venv 通过 `--require-hashes` 安装验证；Linux/macOS 实际安装待 CI 首跑。
4. **appimagetool / runtime 钉版本（P1 构建 #3）**：已固定 1.9.1 / 20251108 + SHA256 并真实下载校验；
   Linux CI 的 AppImage 首次完整构建待验证。
5. **winget / 7z 可执行文件签名（P2 更新器 #20/#22）**：已改绝对路径优先 + 受管目录回退；
   未做 Authenticode 签名校验（离线无法覆盖）。
6. **长路径（P2 core #15）**：`\\?\` 仅用于数据文件 I/O（原子写 / JSON / 锁 / mkdir），
   FFmpeg/Qt 参数仍用普通路径；保留设备名 / UNC / 根约束已由 validators + app_settings 收紧。
7. **自检开关（P2 构建 #1）**：保留 `MC_GUI_SMOKE` / `--self-test` / `MC_TUI_SMOKE` 并在
   `main.py` / `tui.py` / `docs/agent-guides/build-and-release.md` 登记语义与退出码；
   未改外部驱动。
8. **P2 GUI #18**：已拆出 `PreviewProxyController` / `CropModeController` / `ExportController` /
   `PlaybackController` / `SequenceController` 5 个控制器并保留兼容层；`ProbeController` /
   `ModelController` 未拆（与控件/分析/裁剪交叉，测试直接读写状态）。
9. **TUI 批量 2 worker 共享 converter（P2 TUI #11）**：保留 `max_workers=2`（与 GUI 对齐）+
   文档化 + 批量期间抑制进度互窜；取消走 owner 作用域。
10. **未作为独立条目处理**：报告排期建议中的 `tui/app.py` / `tui/worker.py` 按区块拆分未列为
    181 条问题之一，本轮未做结构性拆分；`edit_page.py` 拆分（P2 GUI #18）已完成。

## 备注

- 各域覆盖文件：`updater.md` / `converter.md` / `editor.md` / `data.md` / `gui.md` / `tui.md` / `build.md`。
- `tmp/` 整体被 gitignore；这些覆盖文档仅作本轮验收证据，不进入仓库。
