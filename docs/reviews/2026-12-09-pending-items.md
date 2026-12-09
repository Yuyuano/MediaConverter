# 待定项清单（TBD）

记录 2026-12-09 审查修复中**有意不随本次 5.6.7 发版**的条目。它们不影响已发布功能的正确性，
但需要证书、外部输入或单独的重构窗口；后续按编号立项即可。

状态说明：`TBD` = 已确认、待排期；完成时把状态改为 `DONE` 并附 PR / 版本号。

| 编号 | 条目 | 状态 | 原因 / 前置条件 | 建议下一步 |
|---|---|---|---|---|
| TBD-1 | Windows 代码签名 + macOS notarization | TBD | 需要 Windows 代码签名证书、Apple Developer 账号与 CI secrets；当前 macOS 仅 ad-hoc 签名 | 配好证书后在 `build.py` / `make_dmg.sh` / workflow 增加 `signtool`、`codesign + notarytool` 步骤，并把签名验证加进冒烟 |
| TBD-2 | 发布 CI 强制 FFmpeg 哈希 | TBD | 机制已支持（`FFMPEG_URL` / `FFMPEG_SHA256` / `FFMPEG_REQUIRE_HASH`），但需先确定要固定的上游构建与其 SHA256 | 选定 gyan.dev 具体版本，把哈希写进 `release.yml` 环境变量并设 `FFMPEG_REQUIRE_HASH=true`，失败即阻断 Full 版打包 |
| TBD-3 | `MediaConverter` 拆分 + `get_default_opts` 迁出 | TBD | 架构级重构，影响 GUI/TUI/队列/测试三条路径；本次只修缺陷不搬代码 | 新建 `core/engine.py` + `core/format_baselines.py`，先加命令形状基线测试再迁移 |
| TBD-4 | GUI 退出异步收尾（去掉最长 11s 同步 wait） | TBD | 需要改退出协议：`DetectWorker` / 安装线程不可中断，盲目缩短 wait 会让 QThread 在运行中被销毁 | 引入 `aboutToQuit` 计数器 + 进度提示，或把 GPU 检测拆成可取消的子进程；先补退出路径集成测试 |
| TBD-5 | GUI/TUI 结构拆分（`MainWindow` controller 化、TUI `app.py` / `worker.py` 拆分） | TBD | 纯可维护性收益，回归面大；当前静态分层约束仍成立 | 按 `gui/Agent.md` / `tui/Agent.md` 的拆分建议单独立项，保持公开导入路径 re-export |
| TBD-6 | 安装版 Full↔Slim 并存 / 卸载残留语义 | TBD | 产品语义问题：两个变体本来就设计为可并存；要改需产品决策 | 在 `InitializeSetup` 检测另一变体并提示；`[UninstallDelete]` 清理 `tmp`、征询是否保留 `history` |
| TBD-7 | 少量 P3 兜底色值 | TBD | `theme.py` 旧调色板与 `progress_panel` 的 `#a6adc8` 兜底只在无 ThemeManager 时触发，运行期不可达 | 等主题 token 表整理时一并迁入；或在 `test_winui_spec` 中把 Python 侧兜底加入白名单/扫描 |

> 这些条目已从 [修复记录](2026-12-09-fix-log.md) 的“未完成”段落迁移到本清单；发版说明与 README 不再把它们描述成“待修 bug”。
