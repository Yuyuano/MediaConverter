# updater 域审查修复覆盖（task-1）

- 日期：2026-12-22
- 范围：`core/updater.py`、`core/updater_script.py`、`core/proxy.py`、`core/proxy_cache.py`、`core/ffmpeg_setup.py`、`scripts/fetch_libmpv.py`、`gui/dialogs/update_dialog.py`（+ lead 授权：`gui/workers/proxy_worker.py`、`tests/test_tui_update.py` 单行夹具）
- 基线：P0 已完成（`build.py` / `release.yml` / `converter.py` / `history.py` 等未回退；本域未改这些文件）
- 覆盖范围：P1「更新器与下载链」8 条 + P2「更新器与下载链」23 条 + P2 构建 #7（updater/update_dialog URL 白名单）+ P2 构建 #11（fetch_libmpv http/py7zr）+ 交叉项 P1 core 表 `ffmpeg_setup` 相对路径条目
- 回归测试：新增 `tests/test_review_updater.py`（41 条）；既有 `tests/test_updater.py`、`tests/test_proxy.py`、`tests/test_ffmpeg_setup.py`、`tests/test_fetch_libmpv.py`、`tests/test_gui_update_dialogs.py` 同步更新并补充用例
- 约束：不 commit/push/tag；未运行整仓格式化；未改 docs/*.md、*/Agent.md、AGENTS.md、tui/**（除 lead 授权的 `tests/test_tui_update.py` 一行夹具）

---

## 一、P1 — 更新器与下载链（8 条）

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| P1-1 | 期望哈希与被校验内容同源（`asset.digest` 与 `SHA256SUMS` 同属 API JSON） | **已缓解（残余风险已文档化）** | `core/updater.py::resolve_expected_sha256`：改为**优先**同 Release 的 `SHA256SUMS*` 独立附件；若 API `digest` 同时存在则**交叉核对**，不一致直接 `UpdateError` fail-closed；`SHA256SUMS` 读取失败时才回退 `digest`（可用性兜底）。另叠加 URL 白名单 + 重定向逐跳校验（见 P1-4）。函数 docstring 写明残余风险：二者仍同属一个 Release，无签名/证书固定时防不住发布者账号或仓库被攻破。 | `test_updater.TestDownloadIntegrity.test_resolve_prefers_sha256sums_over_api_digest` / `test_resolve_rejects_conflicting_digest_and_sums` / `test_resolve_falls_back_to_api_digest_when_sums_unreadable` / `test_resolve_uses_api_digest_without_sums_asset` |
| P1-2 | `powershell.exe` 裸名 + `cwd=updates_dir()`（搜索顺序/DLL 劫持可提权） | **已修复** | `core/updater_script.py`：新增 `_powershell_executable()`（优先 `%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe`，次选 `Sysnative`，最后仅接受 PATH 解析出的**绝对路径**，否则 fail-closed 抛 `UpdateError`）；`apply_update()` 用绝对路径启动，`cwd` 改为 PowerShell 自身所在系统目录（不再是可被低权限用户写入的 `tmp/updates`）。 | `test_review_updater.TestUpdateScriptHardening.test_powershell_resolution_prefers_system32` / `test_powershell_fails_closed_without_absolute_path` / `test_powershell_fallback_uses_absolute_which` / `test_apply_update_uses_absolute_powershell_and_safe_cwd`；`test_updater.TestApplyUpdate.test_apply_portable_writes_script_and_starts_powershell`（已更新断言） |
| P1-3 | 下载无大小上限、无整体超时（`auto_download` 默认开启） | **已修复** | `core/updater.py`：新增 `MAX_UPDATE_BYTES = 1 GiB`、`MAX_DOWNLOAD_SECONDS = 1800`；`download_update(..., max_bytes=None, overall_timeout=None)` 在开流前检查 `asset.size`、读到 `Content-Length` 立即检查、循环内累计超限立即中止并清理临时文件；循环内检查整体 deadline。 | `test_review_updater.TestDownloadHardening.test_rejects_declared_size_over_limit_before_opening` / `test_rejects_content_length_over_limit` / `test_aborts_when_stream_exceeds_limit` / `test_overall_deadline_aborts_slow_stream` |
| P1-4 | URL 无 scheme/host 白名单；urllib 跟随 https→http 降级 | **已修复** | `core/updater.py`：新增 `is_trusted_update_url()` / `_require_trusted_url()` / `_TrustedRedirectHandler` / `_urlopen()`；`_http_get_json` / `_http_get_text` / `_open_stream` / `_fetch_text` / `download_update` / `parse_release` / `parse_release_feed` / `open_url` 全部接入。仅允许 `https://` + `github.com` / `api.github.com` / `objects.githubusercontent.com` / `release-assets.githubusercontent.com` / `raw.githubusercontent.com` / `codeload.github.com`（及 `*.githubusercontent.com`），拒绝 `http:`、`file:`、带用户信息、第三方主机；**每一跳重定向**重新校验（拒绝降级与跳转）。`parse_release` 丢弃不受信任附件地址，`html_url`/Atom `href` 不受信任时回退 `APP_RELEASES_URL`。 | `test_review_updater.TestUrlWhitelist` 全部 7 条；`TestReleaseParsingHardening.test_parse_release_drops_untrusted_asset_urls` / `test_parse_release_untrusted_page_url_falls_back` / `test_parse_feed_untrusted_link_falls_back`；`TestDownloadHardening.test_rejects_untrusted_asset_url_before_opening` |
| P1-5 | Atom 降级源用 `ElementTree.fromstring`（实体膨胀 DoS） | **已修复** | `core/updater.py::parse_release_feed`：解析前拒绝含 `<!DOCTYPE` / `<!ENTITY` 的输入（大小写不敏感），并按 `MAX_FEED_BYTES`（4 MiB）限制输入体积；`_http_get_text` 读取时按 `MAX_FEED_BYTES` 限长（`_read_limited`）。未引入 `defusedxml` 新依赖。 | `test_review_updater.TestReleaseParsingHardening.test_parse_feed_rejects_doctype_entity` / `test_parse_feed_rejects_oversize_input` / `test_http_get_json_oversize_raises_value_error` / `test_fetch_text_oversize_raises_value_error` / `test_read_limited_rejects_oversize_metadata` |
| P1-6 | `/DIR="<AppDir>"` 手工拼引号（盘符根 `C:\` 引号被吃） | **已修复** | `core/updater_script.py::_INSTALLER_BODY`：新增 `Get-InnoDirArgument`，先 `TrimEnd('\')`，盘符根时把结尾反斜杠双写（`/DIR="C:\\"`）；安装参数改用 `$innoDirArg`。`_ps_quote` 同时拒绝换行/NUL（P2-15）。 | `test_review_updater.TestUpdateScriptHardening.test_installer_script_dir_quoting_hash_and_timeout`；`test_updater.TestUpdateScript.test_installer_script_pins_dir_and_verifies_install`（已更新断言） |
| P1-7 | 安装版用 mtime 前进判定「是否装上」 | **已修复** | `core/updater_script.py::_INSTALLER_BODY`：安装前后各算一次主程序 `Get-FileHash -Algorithm SHA256`，哈希变化才算更新成功；删除 `LastWriteTimeUtc` 判定（可复现构建 / 重发旧构建 / 同秒写入不再误报失败）。 | `test_review_updater.TestUpdateScriptHardening.test_installer_script_dir_quoting_hash_and_timeout`；`test_updater.TestUpdateScript.test_installer_script_pins_dir_and_verifies_install` |
| P1-8 | `wait_pid` 未校验 `> 0`（0/负值跳过等待） | **已修复** | `core/updater_script.py`：`build_update_script` 对非正整数 `wait_pid` 抛 `ValueError`；`apply_update` 提前校验并抛 `UpdateError`（在写脚本 / 启动进程之前）；脚本模板增加 `$WaitPid -le 0` 兜底 `throw`。 | `test_review_updater.TestUpdateScriptHardening.test_wait_pid_must_be_positive` / `test_apply_update_rejects_invalid_wait_pid` |

---

## 二、P2 — 更新器与下载链（23 条）

### 下载校验

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 1 | 下载无大小上限、无整体超时、默认不可取消 | **已修复（上限/时限）；默认 `cancel=None` 保持 API 兼容** | 同 P1-3；`download_update` 保留 `cancel` 可选参数（GUI `UpdateDownloadWorker` 已传事件；TUI 侧传 `cancel=` 属 TUI 域，见「跨域」）。`auto_download` 默认值未改（保持既有 UX），风险由硬上限 + 整体 timeout 约束。 | 同 P1-3；`test_updater.TestDownload.test_download_cancelled_before_start` / `test_download_cancelled_midway` |
| 2 | 畸形 `Content-Length` 的 `ValueError` 逃出核心 API；JSON/文本无读取上限 | **已修复** | `core/updater.py`：新增 `_content_length()`（缺失/非数字/非正数→0）、`_declared_asset_size()`、`_read_limited()`；`_http_get_json` / `_http_get_text` / `_fetch_text` 改为限长读取（`MAX_META_BYTES` / `MAX_FEED_BYTES`）；`download_update` 异常元组补 `ValueError`（映射为 `UpdateError`）。`UpdateSettings.load` 改用 data 域 `atomic.read_json_limited`（顺带获得 4 MiB/深度/NaN 防护）。 | `test_review_updater.TestDownloadHardening.test_malformed_content_length_does_not_escape_core_api`；`TestReleaseParsingHardening.test_read_limited_rejects_oversize_metadata` / `test_http_get_json_oversize_raises_value_error` / `test_fetch_text_oversize_raises_value_error` |
| 3 | `.part` 文件名可预测、写入不排他、哈希与 `os.replace` 之间有窗口 | **已修复** | `core/updater.py::download_update`：改用 `tempfile.mkstemp(prefix=f'.{filename}.', suffix='.part', dir=target_dir)`（`O_EXCL` + 0600，不可预测）；边写边 `hashlib.sha256().update`；校验通过后 `os.replace`；目标路径为符号链接直接拒绝；失败/取消/超时清理唯一临时文件。 | `test_review_updater.TestDownloadHardening.test_predictable_part_symlink_is_not_followed` / `test_target_symlink_is_rejected` / `test_success_leaves_no_part_files`；`test_updater.TestDownload.test_download_success_with_progress` 等 |
| 4 | 资产/页面 URL 无白名单；urllib 默认跟随重定向 | **已修复** | 同 P1-4（`core/updater.py` 白名单 + `_TrustedRedirectHandler`；`gui/dialogs/update_dialog.py` 的 `open_url` 调用自动受限）。 | 同 P1-4 |
| 5 | Atom 用 `ElementTree.fromstring` 实体膨胀 DoS | **已修复** | 同 P1-5。 | 同 P1-5 |
| 6 | 缓存复用读失败时不清记录 | **已修复** | `core/updater.py::UpdateSettings.existing_download`：`file_sha256` 抛 `OSError` 时 `forget_download()` 并返回 None；缓存路径缺失 / 为符号链接时同样清记录（符号链接不删除外部目标）。 | `test_review_updater.TestSettingsCacheHardening.test_read_failure_clears_stale_cache_record` / `test_symlink_candidate_is_not_reused` |

### 归档解包

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 7 | 便携版解压/清理不检查重解析点，无条目数/解压体积上限 | **已修复** | `core/updater_script.py::_PORTABLE_BODY` + 模板：新增 `Test-ReparsePoint` / `Assert-NoReparsePoint` / `Assert-SafeParents`；清理/创建 `tmp`、`updater-stage`、`updater-backup` 前检查重解析点（PowerShell 5.1 的 `Remove-Item -Recurse` 对 junction 可能删到目标内容）；解压前检查条目数（`UPDATER_MAX_ENTRIES = 20000`）与声明总大小，解压中累计实际大小超 `UPDATER_MAX_EXTRACT_BYTES = 2 GiB` 即 throw（此时程序目录尚未被改动）；解压/换入逐段检查父路径无重解析点。 | 脚本字符串断言：`test_review_updater.TestUpdateScriptHardening.test_portable_script_reparse_and_zip_bomb_guards`（含 `Assert-NoReparsePoint` 早于 `Remove-Item`）；`test_updater.TestUpdateScript.test_portable_script*`、`test_script_has_wait_timeout` 保持通过 |
| 8 | `fetch_libmpv` 复制资产跟随符号链接 | **已修复** | `scripts/fetch_libmpv.py::copy_assets`：遍历改 `os.walk(..., followlinks=False)`，跳过符号链接目录与符号链接文件；目标为符号链接时拒绝写入。`_target_name()` 仍只取 basename（无路径穿越）。 | `test_fetch_libmpv.TestAssetFiltering.test_copy_assets_skips_symlinks`（无符号链接权限时 skip） |
| 9 | `fetch_libmpv` 的 7z/py7zr 兜底不做条目校验 | **已修复** | `scripts/fetch_libmpv.py`：新增 `validate_member_names()`（拒绝绝对路径 / 盘符 / `..` 段 / NUL / 空名）、`_list_7z_members()`（`7z l -slt` 解压前列条目，无法列出即 fail-closed）、`assert_safe_extract_tree()`（解压后兜底拒绝符号链接与越界路径）；`_run_7z` 解压前校验；`_extract_with_py7zr` 先 `handle.getnames()` 校验、检查 `FileInfo.is_symlink` 再 `extractall`。 | `test_fetch_libmpv.TestExtraction.test_extract_archive_rejects_unsafe_member_names` / `test_validate_member_names` / `test_extract_archive_uses_fake_7z_output`（已更新为「先列后解」）/ `test_extract_archive_failure_reports_both_backends` |
| 10 | `fetch_libmpv` 的 `--dest` 未校验项目内；许可证 `.part` 写 dest | **已修复** | `scripts/fetch_libmpv.py::install_libmpv`：`dest.resolve()` 必须位于 `PROJECT_ROOT` 内（否则 `FetchError`，且用 resolve 后的路径落盘）；`fetch_licenses(dest, temp_dir)` 改为下载到 `--dest` 下 0700 临时目录（`temp_root`），**重读文件**算 SHA256 校验后再 `os.replace` 到 dest，dest 不留可预测 `.part`。 | `test_fetch_libmpv.TestInstallPipeline.test_install_rejects_dest_outside_project` / `test_install_success_and_cleanup`（已更新：许可证临时目录断言）；`TestLicenseFetching.test_fetch_licenses_verifies_reread_and_publishes` / `test_fetch_licenses_rejects_hash_mismatch` |

### 更新脚本

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 11 | `/DIR="<AppDir>"` 手工拼引号 | **已修复** | 同 P1-6。 | 同 P1-6 |
| 12 | 安装版 mtime 前进判定 | **已修复** | 同 P1-7。 | 同 P1-7 |
| 13 | 主进程等待只按 PID（PID 复用）；同名进程判断误匹配 | **已修复** | `core/updater_script.py`：等待循环记录主进程 `StartTime`，PID 相同但启动时间变化即视为已退出；`Restart-AppIfNeeded` / 安装后重复启动判断改用 `Test-AppRunning`（遍历进程按可执行文件完整路径精确匹配，`$item.Path` 访问包 try/catch）；模板不再使用 `Get-Process -Name`。**仍不 kill 任何进程**。 | `test_review_updater.TestUpdateScriptHardening.test_portable_script_waits_with_pid_identity_and_cancel` / `test_installer_script_dir_quoting_hash_and_timeout` |
| 14 | `wait_pid` 未校验；向导等待无上限；窗口可被关闭但不取消更新 | **已修复** | `core/updater_script.py`：`wait_pid` 校验（P1-8）；安装向导等待加 `UPDATER_INSTALL_TIMEOUT_SECONDS = 1800` deadline（超时只停止等待并 `throw` 提示，**不终止安装进程**）；`New-UpdateWindow` 挂 `FormClosing`：更新进行中用户点 × 时 `e.Cancel = $true` + 置 `$script:CancelRequested`，等待/解压/安装等待/换入循环检查并中止；超时与错误提示阶段设置 `$script:AllowClose = $true` 允许正常关窗。 | `test_review_updater.TestUpdateScriptHardening.test_portable_script_waits_with_pid_identity_and_cancel` / `test_installer_script_dir_quoting_hash_and_timeout`（含 `$installDeadline`、`$proc.Kill` 不存在） |
| 15 | `_render_script` 只转义单引号、未拒绝换行 | **已修复（防御性）** | `core/updater_script.py::_ps_quote`：值含 `\r` / `\n` / `\0` 时 `ValueError`（`BODY` 走 `_render_script` 的模板常量，不受影响）；`_render_script` 仍一次扫描替换，插入值不会被二次替换。 | `test_review_updater.TestUpdateScriptHardening.test_ps_quote_rejects_control_characters` |

### 临时文件与缓存

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 16 | 缓存/更新目录默认权限、可被预置；代理写侧不防符号链接 | **已修复（含 lead 授权的 `proxy_worker.py` 改动）** | `core/proxy_cache.py::proxy_dir`：`mkdir(mode=0o700)` + POSIX 新建后显式 `chmod 0700`；`core/updater.py::updates_dir`：`mkdir(mode=0o700)`；`core/proxy.py::_ensure_safe_output`：`build_proxy_command` 在输出为符号链接 / 目录时抛 `ValueError`；`gui/workers/proxy_worker.py`（lead 授权，仅输出发布相关）：FFmpeg 输出写随机临时文件，成功后才 `publish_output`（`os.replace`）；`publish_output` 拒绝符号链接 / 目录目标；失败/取消清理临时文件。 | `test_proxy.TestProxyDir.test_proxy_dir_is_private_on_posix`；`TestBuildProxyCommand.test_rejects_symlink_output`；`TestProxyWorker.test_symlink_target_is_rejected_without_overwriting`；`test_review_updater.TestSettingsCacheHardening.test_updates_dir_is_private_on_posix` |
| 17 | 代理缓存无锁、无原子发布，`is_cached` 可能把半成品当可用 | **已修复（含 lead 授权的 `proxy_worker.py`）** | `core/proxy_cache.py`：新增 `cache_lock(source)`（复用 data 域 `atomic.file_lock`：线程锁 + 跨进程锁）、`new_partial_path(output)`（UUID 随机隐藏 `.part`）、`publish_output(part, output)`（原子 `os.replace`）、`discard_partial`；`list_entries` 只统计正式 `<key>.mp4`（锁文件 / `.part` 不参与 LRU）。`ProxyWorker.run` 先取 key 锁再生成，超时/冲突发 `failed`；`is_cached` 只可能看到已原子发布的完整文件。 | `test_proxy.TestProxyCacheFiles.test_cache_lock_serializes_same_key` / `test_new_partial_path_is_unique_and_hidden`；`TestProxyWorker.test_success_emits_progress_and_ready` / `test_failure_removes_partial_and_emits_failed` / `test_cancel_midway_terminates_and_removes_partial`（均断言无 `.part` 残留） |
| 18 | `proxy.py` `target_size` 与文档契约不符（<2 放大、`scaled_width` 无上限） | **已修复** | `core/proxy.py`：`_make_even` 对 <2 返回 0；`target_size` 在「不放大」分支也检查 `MAX_PROXY_WIDTH = 4096`，超限 / 偶数化后 <2 返回 `(0, 0)`，调用方走有界 `scale=1280:720:force_original_aspect_ratio=decrease` 兜底；仅当 `scaled_width <= 4096` 才生成精确 `scale=`。 | `test_proxy.TestTargetSize.test_extreme_aspect_ratio_falls_back`；`TestBuildProxyCommand.test_extreme_source_uses_bounded_fallback_scale`（原有 6 条 target_size 测试保持通过） |

### FFmpeg 安装

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 19 | `install_ffmpeg_via_winget` 超时管不到读管道；失败不收割进程树；退出码 0 即成功；无 cancel | **已修复（UI 侧 cancel 接线未做，见跨域）** | `core/ffmpeg_setup.py`：新增 `cancel` 参数；输出改「独立读线程 + `queue.Queue` + 带超时 `get`」，整体 timeout 生效；`_terminate_process_tree()`（Windows 绝对路径 `taskkill /PID <pid> /T /F`，失败/非 Windows 回退 `kill()`）；启动加 `CREATE_NEW_PROCESS_GROUP`；`finally` 统一收进程树 + 关管道 + join 读线程；退出码 0 后 `detect_ffmpeg()` 复核，探测不到返回 False 并提示；`OSError` 读失败也收进程树。 | `test_ffmpeg_setup.TestWinget.test_install_success_streams_logs` / `test_install_returns_false_when_ffmpeg_still_missing` / `test_install_cancel_terminates_tree` / `test_install_timeout_ignores_blocked_stdout` / `test_install_timeout_kills_process` / `test_install_popen_error` |
| 20 | winget 命令未固定 source；可执行文件走 PATH 解析 | **已修复（签名校验列为残余风险）** | `core/ffmpeg_setup.py`：`winget_install_command(executable=None)` 增加 `--source winget`；新增 `winget_executable()`：优先 `%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe` / `%ProgramFiles%\WindowsApps\winget.exe` 绝对路径，PATH 回退仅接受位于 `WindowsApps` 或 `WinGet\Links` 的受管路径，其它位置忽略并告警；`winget_available()` 与安装均使用它。**未做 Authenticode 签名校验**（需 WinTrust / PowerShell 与真实 winget，离线测试不可覆盖），详见残余风险。 | `test_ffmpeg_setup.TestWinget.test_winget_command` / `test_winget_command_uses_resolved_executable` / `test_winget_available` / `test_winget_prefers_absolute_windowsapps_path` / `test_winget_rejects_untrusted_path_fallback` |
| 21 | `fetch_libmpv` 异常元组漏 `HTTPException`；下载无大小上限；`unlink` 掩盖原始错误；`LIBMPV_URL` 允许 `http://` | **已修复** | `scripts/fetch_libmpv.py`：`download_file` 异常元组补 `http.client.HTTPException`；新增 `LIBMPV_MAX_DOWNLOAD_BYTES = 256 MiB` / `LICENSE_MAX_DOWNLOAD_BYTES = 1 MiB` 与 `max_bytes` 参数，`Content-Length` 与累计字节超限立即中止并删半成品；`_safe_unlink()` 清理失败只记日志不掩盖原始错误；`_validate_constants` 要求 `LIBMPV_URL` 为 `https://`；`_probe_url` 也补 `HTTPException`。 | `test_fetch_libmpv.TestConstants.test_validate_constants_rejects_plain_http_url`；`TestDownload.test_download_rejects_oversize_early` / `test_download_rejects_oversize_content_length` / `test_download_maps_http_exception_to_fetch_error` |
| 22 | `fetch_libmpv.find_7z` 直接判断 `os.name`；PATH 优先于 ProgramFiles | **已修复（脚本层豁免已注明；7z 签名列为残余风险）** | `scripts/fetch_libmpv.py::find_7z`：去掉 `os.name` 判断（脚本层按环境变量探测并注明平台契约豁免，不触 `core/platform_compat.py`）；**绝对路径优先**（`ProgramFiles` / `ProgramFiles(x86)` / `ProgramW6432` 下 `7-Zip\7z.exe`/`7zr.exe`），找不到才回退 `shutil.which`。 | `test_fetch_libmpv.TestExtraction.test_find_7z_prefers_program_files_over_path` / `test_find_7z_falls_back_to_program_files` / `test_find_7z_uses_shutil_which` / `test_find_7z_returns_none_without_tool` |

### 平台兼容

| # | 报告条目 | 状态 | 改动文件 / 函数 | 回归测试 |
|---|---|---|---|---|
| 23 | 非 Windows 降级只有「打开下载页」，手动路径无哈希锚点 | **已缓解（GUI 已展示；TUI 可选接入）** | `core/updater.py::manual_checksum_hint(result)`：优先展示 API 返回的资产 `digest`（`SHA256SUMS` 期望值）；无 digest 但存在 `SHA256SUMS*` 附件时提示下载该附件核对并给出 URL；都没有则明确提示未提供校验值。`gui/dialogs/update_dialog.py`：非 Windows 降级状态文案与 `_open_page` 结果均附该提示。TUI 由 TUI 域决定是否接入（API 已导出，无破坏性变更）。 | `test_review_updater.TestManualChecksumHint` 3 条；`test_gui_update_dialogs.TestNonWindowsDialogs.test_update_dialog_shows_checksum_anchor` |

---

## 三、构建域交叉条目

| 条目 | 状态 | 说明 | 测试 |
|---|---|---|---|
| P2 构建 #7：更新器对 API/Atom 返回的 URL 不做主机白名单（`updater.py:741/711/816-818/1081-1088`、`update_dialog.py:352`） | **已修复** | 见 P1-4。`parse_release` 丢弃非 GitHub HTTPS 附件；`_fetch_text` 校验 `SHA256SUMS` 地址；Atom `href` 不可信回退 `APP_RELEASES_URL`；`open_url` 拒绝不可信地址（覆盖 `update_dialog.py` 与 about/TUI 的打开链接调用）。 | `test_review_updater.TestUrlWhitelist`、`TestReleaseParsingHardening` |
| P2 构建 #11：`fetch_libmpv` 常量允许 `http://`、py7zr 兜底无路径校验 | **已修复** | 见 P2-21、P2-9（`LIBMPV_URL` 强制 https；py7zr 先 `getnames()` + `is_symlink` 校验；7z 先列条目；解压后树校验）。 | `test_fetch_libmpv.TestConstants.test_validate_constants_rejects_plain_http_url`；`TestExtraction.test_extract_archive_rejects_unsafe_member_names` / `test_validate_member_names` |
| P1 构建/发布/供应链 #7（CI 失败时上传 `history/*.json` / `*.log`） | **不涉及本域** | 该条位于构建/发布域（`ci.yml` artifact 上传），不涉及 updater/update_dialog/fetch_libmpv；本域未改 `.github/`。 | — |
| P1 core 表：`ffmpeg_setup` 信任 PATH 且 `LOCALAPPDATA` 为空时退化为相对路径 | **部分修复（相对路径已修；PATH 信任残余）** | `core/ffmpeg_setup.py`：模块级 `WINGET_LINK_DIRS` / `WINGET_PACKAGE_DIR` 改为调用时函数 `winget_link_dirs()` / `winget_package_dir()`，环境变量为空返回空/None（不再 `Path('')/'Microsoft'/...`）；`system_candidates()` 过滤非绝对路径（含 `pc.system_ffmpeg_dirs()` 可能产生的相对项、相对 PATH 项）。「整条发现链无签名/哈希校验」中的 ffmpeg 二进制指纹校验属 `core/ffmpeg.py`（另一域），本域未触碰。 | `test_ffmpeg_setup.TestWinget.test_winget_dirs_skip_empty_localappdata` |

---

## 四、安全不变量核对

- **fail-closed SHA256**：未回退；下载期（唯一临时文件 → 边写边算 → 校验后 `os.replace`）、安装前（`apply_update` 复核）、脚本内（`Assert-PackageHash`）三层仍在；新增 SHA256SUMS/API digest 交叉核对与显式非法 `expected_sha256` 拒绝（`test_malformed_explicit_expected_sha256_fails_closed`）。
- **Zip Slip**：原三道（`IsPathRooted` + `..` 段正则 + `GetFullPath` 前缀）全部保留，新增 `Assert-SafeParents` 逐段重解析点检查；解压目标仍是 `tmp\updater-stage`，未直接写程序目录。
- **不 kill 进程**：更新脚本仍**不调用任何 kill / Stop-Process / taskkill**；安装向导超时只停止等待并提示。`winget` 安装器（非更新脚本）在超时/取消/失败时收进程树（`taskkill /T /F`），符合 P2-19 要求。
- **POSIX 不生成 .ps1 / 不启动 PowerShell**：`auto_update_supported()` 闸门顺序未变（`build_update_script` / `apply_update` 在写文件、启动进程前抛 `UpdateError`）；`_powershell_executable` 仅在 `apply_update` 通过平台闸门后调用。`test_updater.TestNonWindowsDegradation` 全绿。
- **平台判断只经 `platform_compat.py`**：`core/` 内未新增 `sys.platform` / `os.name` 判断；`updater_script.py` 的 PowerShell 路径解析走 `SystemRoot`/`WINDIR` 环境变量，无平台分支；`ffmpeg_setup.py` 的 Windows 分支继续用 `pc.IS_WINDOWS`；`scripts/fetch_libmpv.py` 去掉了原有 `os.name` 判断（脚本层按环境变量探测，已在 docstring 注明豁免）。
- **异常写具体类型**：无新增裸 `except`；`core/` 新代码均为具体异常元组；PowerShell 侧 `catch { }` 为脚本容错（既有风格）。
- **不写项目目录外文件**：更新包 / 脚本 / 日志仍在 `tmp/updates`；代理临时文件仍在 `tmp/proxy`；`fetch_libmpv --dest` 现在强制位于项目目录内；测试全部写测试临时目录。
- **P0 未回退**：未改 `build.py` / `release.yml` / `converter.py` / `history.py`；`build.py` 的 FFMPEG 哈希逻辑未触碰。

---

## 五、接口 / 跨域变更

1. **`core.updater` 公共 API：向后兼容，无破坏性变更**
   - 新增：`is_trusted_update_url`、`manual_checksum_hint`、`MAX_UPDATE_BYTES`、`MAX_DOWNLOAD_SECONDS`、`MAX_META_BYTES`、`MAX_FEED_BYTES`、`TRUSTED_UPDATE_HOSTS`；`download_update` 新增可选 `max_bytes` / `overall_timeout`；`build_update_script` / `apply_update` 签名不变（`wait_pid` 校验更严）；`UpdateSettings.load` 行为不变（损坏回退默认）。
   - 行为收紧：`check_for_update` / `parse_release` 会丢弃非 GitHub HTTPS 附件；`open_url` 拒绝非 GitHub HTTPS 链接；`resolve_expected_sha256` 优先 SHA256SUMS 并交叉核对。
   - TUI / GUI 依赖：`tui/modals_update.py`、`gui/workers/update_worker.py`、`gui/main_window.py` 现有调用全部兼容；`tests/test_tui_update.py` 仅 `_release()` 的 `browser_download_url` 夹具改为 GitHub release URL（**lead 授权**；TUI agent 尚未启动，启动时 lead 会同步）。
2. **`core.proxy_cache`**：新增 `new_partial_path` / `publish_output` / `discard_partial` / `cache_lock`；`list_entries` 只返回正式 `<key>.mp4`（不再把锁文件/临时文件计入 LRU）。`proxy_dir()` 权限收紧为 0700。
3. **`core.proxy`**：`target_size` 对极宽/极窄/1px 源返回 `(0, 0)`（调用方走既有兜底表达式，`build_proxy_command` 已覆盖）；`build_proxy_command` 对符号链接/目录输出抛 `ValueError`。
4. **`gui/workers/proxy_worker.py`**（**lead 授权**，仅输出发布相关）：FFmpeg 写入随机 `.part`，成功 `publish_output` 原子发布；失败/取消清理 `.part`；取 `cache_lock`。未改动该文件其它逻辑。
5. **`core.ffmpeg_setup`**：新增 `winget_executable()`、`winget_link_dirs()`、`winget_package_dir()`；`winget_install_command(executable=None)` 新增 `--source winget`；`install_ffmpeg_via_winget(..., cancel=None)` 新增可选 `cancel` 与进程树收割/产物复核。TUI `tui/worker.py`、GUI `gui/workers/install_ffmpeg_worker.py` 现有调用兼容；**未接线 UI 取消**（需要 GUI/TUI 域把 `cancel` 事件传进来；`install_ffmpeg_via_winget` 已支持）。
6. **`scripts/fetch_libmpv.py`**：`download_file(..., max_bytes=None)`、`fetch_licenses(dest, temp_dir=None)`、`find_7z` 顺序调整、`install_libmpv` 强制 `--dest` 在项目内；`--check` / `--sha256` 行为不变。
7. **`tests/test_tui_update.py`**：仅 `_release()` 的 `browser_download_url` 夹具由 `https://example.com/...` 改为 GitHub release 下载 URL（lead 授权；避免被新的主机白名单过滤导致 TUI 测试失败）。

---

## 六、残余风险 / 未根除项

1. **期望哈希与被校验内容同源（P1-1）**：无代码签名 / 证书固定 / TUF 类离线信任根时无法根除。已做：SHA256SUMS 优先 + 与 API digest 交叉核对、GitHub HTTPS 主机白名单、重定向逐跳校验、禁止降级、fail-closed、脚本内二次复核。**残余**：发布者 GitHub 账号 / 仓库 / token 被攻破时可同时替换包、SHA256SUMS 与 Release 页面；`update.json` 被本地篡改仍需配合重算哈希（缓存复用会重算并拒绝）。需外部证书/签名基础设施才能根除（报告 P1 构建 #4 亦已记录）。
2. **winget 可执行文件未做 Authenticode 签名校验（P2-20）**：已改为绝对路径优先（`WindowsApps\winget.exe`）+ PATH 回退仅接受 `WindowsApps` / `WinGet\Links` 受管目录；未调用 WinTrust / PowerShell `Get-AuthenticodeSignature`（需真实 winget 与签名信任链，离线单测不可覆盖）。残余：同用户/管理员权限攻击者可替换这些用户可写目录中的别名；系统级 `Program Files\WindowsApps` 受 ACL 保护。
3. **7z 可执行文件未校验签名（P2-22）**：已改为 `ProgramFiles` 绝对路径优先、PATH 回退；未验证 7z 二进制签名（离线测试不可覆盖）。CI runner 由 GitHub 托管；本地运行脚本者需自行确保 7z 可信。
4. **UI 无法取消 winget 安装（P2-19 后半）**：`install_ffmpeg_via_winget(..., cancel=None)` 已支持，但 GUI `install_ffmpeg_worker.py` / TUI `worker.py` 尚未传入取消事件（跨域，未改）。
5. **TUI 更新弹窗未传 `cancel=`、手动下载页未展示 `manual_checksum_hint`**：属 TUI 域（`tui/modals_update.py`）；core API 已就绪（`download_update(cancel=...)` 既有、`manual_checksum_hint` 新增）。
6. **代理缓存 `.part` / `.lock` 孤儿文件**：正常失败/取消路径 worker 会清理 `.part`；进程被强杀时可能残留隐藏 `.part`，`list_entries` 不计入 LRU，`clear()`/`prune_lru()` 不会清理它们（仅影响缓存体积统计，不影响 `is_cached` 正确性）；如需要可在后续加启动清理。
7. **`pc.system_ffmpeg_dirs()` 在 `LOCALAPPDATA` 为空时仍可能返回相对项**：`core/platform_compat.py` 不在本域写作用域；`ffmpeg_setup.system_candidates()` 已统一过滤非绝对路径，探测行为不再受 CWD 影响。建议 platform 域在 `system_ffmpeg_dirs()` 内同步修掉。
8. **`paths.tmp_dir()` 回退系统临时目录时的预置风险**：data 域已收紧为 `tempfile.mkdtemp(prefix=..., dir=系统临时目录)`（0700 独占，并校验/忽略不可信旧目录，见 `core/paths.py::_private_temp_root`），因此该风险已大幅消除；本域再把 `tmp/updates` 与 `tmp/proxy` 按 0700 创建，并在发布/写入前拒绝符号链接目标（纵深防御）。若极小概率下 `<数据根>/tmp` 已存在且被他人预置为宽权限，本域仍按 0700 语义使用并校验文件属主不可控的边界——需由 data/paths 域在启动时做目录属主校验才能完全根除。
9. **测试环境未执行真实 PowerShell 更新脚本**：脚本行为（重解析点、zip 炸弹、FormClosing、/DIR 双写、哈希判定、PID 身份）通过字符串断言与 `_render_script` 模板测试锁定；Linux CI 无法执行 PowerShell，Windows CI 全量运行 `test_updater` 中 `TestApplyUpdate`（`skipUnless(os.name == 'nt')`）。
10. **`fetch_libmpv` 未做 7z 解压后真实归档端到端验证**：单测用伪造 7z 输出；`_list_7z_members` 解析依赖 `7z l -slt` 的 `Path = ` / `Type = ` 字段，真实 CI 首次运行需观察一次（若 7z 版本输出格式变化会 fail-closed，不会盲目解压）。

---

## 七、验证结果

- 本域测试：
  ```powershell
  $env:QT_QPA_PLATFORM='offscreen'
  .venv\Scripts\python -m unittest tests.test_updater tests.test_proxy tests.test_ffmpeg_setup tests.test_fetch_libmpv tests.test_gui_update_dialogs tests.test_review_updater
  ```
  结果见最终消息（本轮最后一次运行记录；另有跨域验证：`test_tui_update`、`test_gui_main_window`、`test_gui_platform`、`test_gui_edit_page`、`test_gui_install_worker`、`test_ffmpeg`、`test_settings_page`、`test_platform_compat`、`test_imports` 均通过）。
- `ruff check` 本域文件（含测试）通过。
- 未运行整仓 `unittest discover` / 整仓格式化（其他 6 个 agent 在并行改动；由 lead 统一集成验证）。
