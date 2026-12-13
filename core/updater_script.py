"""更新器 PowerShell 脚本模板 / 渲染 / 生成与执行。

从 :mod:`core.updater` 拆出的纯脚本层：``@@NAME@@`` 占位符渲染、安装版与便携版
两套脚本主体，以及更新脚本的生成（:func:`build_update_script`）与启动
（:func:`apply_update`）。

设计约定
--------
* 模板使用 ``@@NAME@@`` 占位符而不是 f-string，PowerShell 自身的 ``{0}`` /
  ``$var`` / ``{}`` 都不需要转义；:func:`_render_script` 一次扫描替换，
  插入值不会被再次替换。
* 本模块**不**在顶层 import ``core.updater``（两者会循环导入）。平台闸门、
  更新缓存目录与异常仍以 ``core.updater`` 为唯一出处，在函数内延迟取回：
  这样 ``core.updater.auto_update_supported`` / ``core.updater.updates_dir``
  这些既有 patch 点，以及 ``core.updater.UpdateError`` 的异常身份都不变。
* 更新器脚本是 PowerShell，应用内自动更新仅在 Windows 可用：非 Windows 在
  写任何文件、启动任何进程之前就抛 :class:`UpdateError`。
* 版本号唯一来源是 ``core.constants.APP_VERSION``。
"""

import re
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from . import platform_compat as pc
from .constants import APP_VERSION

if TYPE_CHECKING:  # 仅类型检查：运行时 import core.updater 会循环导入
    from .updater import BuildInfo


#: 启动更新器后观察其是否存活的时长（秒）
#:
#: 更新器起不来时（启动参数错误 / 被安全策略拦截）PowerShell 通常在 100ms 内
#: 就退出，留 0.8s 足够区分；进程存活则说明脚本已进入等待循环。
UPDATER_STARTUP_PROBE_SECONDS = 0.8

#: 更新器等待主程序退出的最长时间（秒）
#:
#: 主程序正常退出只需几百毫秒；GUI 关闭时最多等检测 / 安装类 worker 几秒。给 3
#: 分钟足够，超过就取消更新（绝不能无限等，否则用户会看到一个永不消失的窗口）。
UPDATER_WAIT_TIMEOUT_SECONDS = 180

#: 最近一次成功启动的更新器进程（保持 Popen 引用，避免它被回收时告警；
#: 子进程拥有独立控制台，父进程退出后仍会继续运行）
_LAST_UPDATER_PROCESS = None


def _updater_module():
    """延迟取回 :mod:`core.updater` 模块（避免与 core.updater 顶层循环导入）。

    这里必须走 ``core.updater`` 而不是本模块的副本：

    * ``auto_update_supported`` / ``updates_dir`` 的既有 patch 点都在
      ``core.updater`` 上（``patch.object(core.updater, ...)``）；
    * ``UpdateError`` / ``AUTO_UPDATE_UNSUPPORTED_MESSAGE`` 定义在
      ``core.updater``，搬走会改变 ``core.updater.UpdateError`` 的异常身份。
    """
    from . import updater

    return updater


# ══════════════════════════════════════════════════════════
#  更新器（等待退出 → 安装 / 解压覆盖 → 重启）
# ══════════════════════════════════════════════════════════
def _ps_quote(value: object) -> str:
    """PowerShell 单引号字符串（内部单引号双写转义）。"""
    return "'" + str(value).replace("'", "''") + "'"


def _render_script(template: str, **values: object) -> str:
    """一次扫描替换 ``@@NAME@@`` 占位符（插入值不会被再次替换）。"""
    def _replace(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            return match.group(0)
        return str(values[key])

    return re.sub(r'@@([A-Z_]+)@@', _replace, template)


#: 更新器 PowerShell 模板。使用 ``@@NAME@@`` 占位符而不是 f-string，
#: 这样 PowerShell 自身的 ``{0}`` / ``$var`` / ``{}`` 都不需要转义。
_UPDATE_SCRIPT_TEMPLATE = r"""# MediaConverter v@@VERSION@@ 自动更新脚本（由程序生成，请勿手动修改）
$ErrorActionPreference = 'Stop'
$AppDir = @@APP_DIR@@
$Package = @@PACKAGE@@
$WaitPid = @@WAIT_PID@@
$WaitTimeout = @@WAIT_TIMEOUT@@
$LogPath = @@LOG_PATH@@
$Executable = @@EXECUTABLE@@
$ExpectedSha = @@EXPECTED_SHA@@

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Write-UpdateLog([string]$Message) {
    try {
        Add-Content -LiteralPath $LogPath -Encoding UTF8 `
            -Value ('[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message)
    } catch { }
}

function New-UpdateWindow {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'MediaConverter 更新器'
    $form.ClientSize = New-Object System.Drawing.Size(560, 150)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    # 不要置顶：安装版随后会拉起 Inno Setup 向导，置顶的更新器会挡住向导。
    $form.TopMost = $false
    $label = New-Object System.Windows.Forms.Label
    $label.AutoSize = $false
    $label.Location = New-Object System.Drawing.Point(16, 18)
    $label.Size = New-Object System.Drawing.Size(528, 44)
    $label.Text = '正在准备更新…'
    $bar = New-Object System.Windows.Forms.ProgressBar
    $bar.Location = New-Object System.Drawing.Point(16, 78)
    $bar.Size = New-Object System.Drawing.Size(528, 24)
    $bar.Minimum = 0
    $bar.Maximum = 100
    $bar.Value = 0
    $form.Controls.Add($label)
    $form.Controls.Add($bar)
    $form.Show()
    $form.Activate()
    [System.Windows.Forms.Application]::DoEvents()
    return @{ Form = $form; Label = $label; Bar = $bar }
}

function Set-UpdateStatus($Window, [string]$Message, [int]$Percent) {
    try {
        $Window.Label.Text = $Message
        if ($Percent -lt 0) {
            $Window.Bar.Style = [System.Windows.Forms.ProgressBarStyle]::Marquee
        } else {
            $Window.Bar.Style = [System.Windows.Forms.ProgressBarStyle]::Continuous
            $Window.Bar.Value = [Math]::Max(0, [Math]::Min(100, $Percent))
        }
        [System.Windows.Forms.Application]::DoEvents()
    } catch { }
}

function Restart-AppIfNeeded {
    # 更新失败 / 被取消时尽量把用户拉回原版本，避免出现「程序不见了」
    try {
        if (-not (Test-Path -LiteralPath $Executable)) {
            Write-UpdateLog '原版本主程序不存在，无法自动重启，请手动运行或重新安装'
            return
        }
        $name = [System.IO.Path]::GetFileNameWithoutExtension($Executable)
        $running = Get-Process -Name $name -ErrorAction SilentlyContinue
        if (-not $running) {
            Start-Process -FilePath $Executable -WorkingDirectory $AppDir
            Write-UpdateLog '已重新启动原版本'
        }
    } catch {
        Write-UpdateLog ('重新启动原版本失败: ' + $_.Exception.Message)
    }
}

function Assert-PackageHash {
    # 安装/解压前再校验一次：Python 侧校验与真正使用之间隔着等待主进程退出，
    # tmp/updates 里的文件在这段时间内可被替换，必须由脚本自己复核。
    if (-not $ExpectedSha) {
        throw '更新包缺少 SHA256 校验值，已取消更新（请重新下载）'
    }
    $actual = (Get-FileHash -LiteralPath $Package -Algorithm SHA256).Hash
    if ($actual.ToLowerInvariant() -ne $ExpectedSha.ToLowerInvariant()) {
        throw '更新包校验失败（SHA256 不匹配），已取消更新并保留原版本'
    }
    Write-UpdateLog '更新包 SHA256 校验通过'
}

$Window = New-UpdateWindow
Write-UpdateLog '更新器已启动，等待主程序退出'
try {
    $deadline = (Get-Date).AddSeconds($WaitTimeout)
    $timedOut = $false
    while (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue) {
        if ((Get-Date) -gt $deadline) {
            $timedOut = $true
            break
        }
        Set-UpdateStatus $Window '等待主程序退出…' -1
        Start-Sleep -Milliseconds 200
    }
    if ($timedOut) {
        Write-UpdateLog ('等待主程序退出超时（' + $WaitTimeout + ' 秒），已取消更新')
        Set-UpdateStatus $Window '等待主程序退出超时，已取消更新。' 0
        Start-Sleep -Seconds 5
        $Window.Form.Close()
    } else {
        Write-UpdateLog '主程序已退出'
        Assert-PackageHash
@@BODY@@        Write-UpdateLog '更新完成'
    }
} catch {
    Write-UpdateLog ('更新失败: ' + $_.Exception.Message)
    try {
        # 安装版把窗口隐藏后失败（用户取消 / 安装器报错）时要重新显示，
        # 否则用户看不到失败原因，只会看到旧版本突然重新启动。
        if (-not $Window.Form.Visible) {
            $Window.Form.Show()
            $Window.Form.Activate()
        }
        Set-UpdateStatus $Window ('更新失败: ' + $_.Exception.Message) 0
        $Window.Label.ForeColor = [System.Drawing.Color]::DarkRed
        Start-Sleep -Milliseconds 300
        # 让用户看清原因：等用户关窗，最多 30s（无人值守时自动继续）
        $closeDeadline = (Get-Date).AddSeconds(30)
        while ($Window.Form.Visible -and (Get-Date) -lt $closeDeadline) {
            [System.Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 100
        }
        $Window.Form.Close()
    } catch { }
    Restart-AppIfNeeded
}
"""

#: 安装版：显式拉起 Inno Setup 安装向导，由用户点击完成安装（不再静默）。
#:
#: * 用 ``/DIR`` 把安装目录钉在当前程序目录，避免用户上次装到别处时「更新成功但
#:   版本没变」；
#: * 装完以主程序的 ``LastWriteTimeUtc`` 变化作为「确实装了」的校验；
#: * 用户取消 / 安装失败一律 ``throw``，由模板的 catch 重新拉起原版本。
_INSTALLER_BODY = r"""    $before = $null
    if (Test-Path -LiteralPath $Executable) {
        $before = (Get-Item -LiteralPath $Executable).LastWriteTimeUtc
    }
    Set-UpdateStatus $Window '正在启动安装程序，请按向导完成安装…' 0
    Write-UpdateLog ('启动安装程序，目标目录: ' + $AppDir)
    # 先隐藏更新器窗口，把前台让给 Inno Setup 安装向导；否则即使不置顶，
    # 同尺寸的进度窗口也可能盖在向导上，用户会以为安装器“点不动”。
    $Window.Form.Hide()
    [System.Windows.Forms.Application]::DoEvents()
    $proc = Start-Process -FilePath $Package `
        -ArgumentList @('/CLOSEAPPLICATIONS', '/NORESTART', ('/DIR="' + $AppDir + '"')) -PassThru
    Set-UpdateStatus $Window '安装程序已启动，请在弹出的向导中完成安装…' -1
    while (-not $proc.HasExited) {
        Start-Sleep -Milliseconds 300
        [System.Windows.Forms.Application]::DoEvents()
    }
    Write-UpdateLog ('安装程序退出码: ' + $proc.ExitCode)
    if ($proc.ExitCode -ne 0) {
        if ($proc.ExitCode -eq 2) {
            throw '用户取消了安装，未安装更新'
        }
        throw ('安装程序返回码 ' + $proc.ExitCode + '，未安装更新')
    }
    # 返回 0 不代表装到了当前目录：校验主程序确实被替换（时间戳前进）
    $after = $null
    if (Test-Path -LiteralPath $Executable) {
        $after = (Get-Item -LiteralPath $Executable).LastWriteTimeUtc
    }
    if ($null -eq $after -or ($null -ne $before -and $after -le $before)) {
        $reason = '安装程序返回成功，但 ' + $AppDir + ' 下的主程序没有被更新（可能装到了其它目录），请从开始菜单启动新版本或手动重新安装'
        throw $reason
    }
    Write-UpdateLog '安装完成，主程序已更新'
    Set-UpdateStatus $Window '安装完成，正在启动新版本…' 100
    Start-Sleep -Milliseconds 500
    Remove-Item -LiteralPath $Package -Force -ErrorAction SilentlyContinue
    # 安装包可能已经自行拉起新版本（[Run] postinstall），稍等再判断，避免重复启动
    Start-Sleep -Milliseconds 1500
    $running = Get-Process -Name ([System.IO.Path]::GetFileNameWithoutExtension($Executable)) `
        -ErrorAction SilentlyContinue
    if (-not $running -and (Test-Path -LiteralPath $Executable)) {
        Start-Process -FilePath $Executable -WorkingDirectory $AppDir
    }
    $Window.Form.Close()
"""

#: 便携版：先解压到 ``<AppDir>\tmp\updater-stage``，校验通过后再逐文件「备份 → 换入」。
#:
#: 相比直接覆盖，这样做的好处：解压阶段失败时程序目录一个字节都没动；换入阶段
#: 失败会按备份回滚，不会留下「新 DLL + 旧 exe」的半更新目录。暂存与备份都在
#: ``tmp\``（更新时排除的目录）内，且结束后清理。
_PORTABLE_BODY = r"""    $StageDir = Join-Path $AppDir 'tmp\updater-stage'
    $BackupDir = Join-Path $AppDir 'tmp\updater-backup'
    foreach ($stale in @($StageDir, $BackupDir)) {
        if (Test-Path -LiteralPath $stale) {
            Remove-Item -LiteralPath $stale -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $stale) {
            throw ('无法清理上次遗留的暂存目录: ' + $stale + '，已取消更新（原文件未修改）')
        }
    }
    New-Item -ItemType Directory -Path $StageDir -Force | Out-Null
    $relativePaths = New-Object System.Collections.ArrayList
    $zip = [System.IO.Compression.ZipFile]::OpenRead($Package)
    try {
        $prefix = ''
        foreach ($entry in $zip.Entries) {
            if ($entry.FullName.Contains('/')) {
                $prefix = $entry.FullName.Substring(0, $entry.FullName.IndexOf('/') + 1)
                break
            }
        }
        $fileEntries = @($zip.Entries | Where-Object { $_.Name -ne '' })
        $total = [Math]::Max(1, $fileEntries.Count)
        $done = 0
        $sep = [System.IO.Path]::DirectorySeparatorChar
        Set-UpdateStatus $Window ('正在解压到暂存目录（0/{0}）…' -f $total) 0
        foreach ($entry in $fileEntries) {
            $relative = $entry.FullName
            if ($prefix -and $relative.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                $relative = $relative.Substring($prefix.Length)
            }
            if (-not $relative) { continue }
            $relative = $relative.Replace('/', $sep)
            $lower = $relative.ToLowerInvariant()
            if ($lower -eq 'history' -or $lower.StartsWith('history' + $sep) -or
                $lower -eq 'tmp' -or $lower.StartsWith('tmp' + $sep)) {
                $done++
                continue
            }
            # zip-slip 防护：拒绝绝对路径 / 盘符 / 含 .. 段的手工构造条目
            if ([System.IO.Path]::IsPathRooted($relative) -or
                $relative -match '(^|[\\/])\.\.([\\/]|$)') {
                Write-UpdateLog ('跳过可疑条目: ' + $entry.FullName)
                $done++
                continue
            }
            $target = Join-Path $StageDir $relative
            # 双重确认：规范化后的目标必须仍在暂存目录内，否则丢弃
            $rootFull = [System.IO.Path]::GetFullPath($StageDir).TrimEnd($sep) + $sep
            $targetFull = [System.IO.Path]::GetFullPath($target)
            if (-not $targetFull.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
                Write-UpdateLog ('跳过越界条目: ' + $entry.FullName)
                $done++
                continue
            }
            $parent = [System.IO.Path]::GetDirectoryName($target)
            if ($parent -and -not (Test-Path -LiteralPath $parent)) {
                New-Item -ItemType Directory -Path $parent -Force | Out-Null
            }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
            $null = $relativePaths.Add($relative)
            $done++
            $percent = [int](($done / $total) * 100)
            Set-UpdateStatus $Window ('正在解压（{0}/{1}）: {2}' -f $done, $total, $entry.Name) $percent
        }
    } finally {
        $zip.Dispose()
    }
    # 暂存校验：必须有主程序，否则拒绝动程序目录（此时原目录完全没变）
    $exeName = [System.IO.Path]::GetFileName($Executable)
    $stagedExe = Join-Path $StageDir $exeName
    if (-not (Test-Path -LiteralPath $stagedExe)) {
        throw ('更新包内缺少主程序 ' + $exeName + '，已取消更新（原文件未修改）')
    }
    # 逐文件「备份 → 换入」；任何一步失败都回滚到更新前
    $applied = New-Object System.Collections.ArrayList
    $backedUp = New-Object System.Collections.ArrayList
    $totalFiles = [Math]::Max(1, $relativePaths.Count)
    try {
        $index = 0
        foreach ($relative in $relativePaths) {
            $index++
            $source = Join-Path $StageDir $relative
            $target = Join-Path $AppDir $relative
            $parent = [System.IO.Path]::GetDirectoryName($target)
            if ($parent -and -not (Test-Path -LiteralPath $parent)) {
                New-Item -ItemType Directory -Path $parent -Force | Out-Null
            }
            if (Test-Path -LiteralPath $target) {
                $backup = Join-Path $BackupDir $relative
                $backupParent = [System.IO.Path]::GetDirectoryName($backup)
                if ($backupParent -and -not (Test-Path -LiteralPath $backupParent)) {
                    New-Item -ItemType Directory -Path $backupParent -Force | Out-Null
                }
                [System.IO.File]::Move($target, $backup)
                $null = $backedUp.Add($relative)
            }
            [System.IO.File]::Move($source, $target)
            $null = $applied.Add($relative)
            $percent = [int](($index / $totalFiles) * 100)
            Set-UpdateStatus $Window ('正在覆盖（{0}/{1}）: {2}' -f $index, $totalFiles, [System.IO.Path]::GetFileName($target)) $percent
        }
    } catch {
        $reason = $_.Exception.Message
        Write-UpdateLog ('文件覆盖失败，开始回滚: ' + $reason)
        $rollbackFailed = $false
        foreach ($relative in $applied) {
            try {
                $target = Join-Path $AppDir $relative
                if (Test-Path -LiteralPath $target) {
                    $source = Join-Path $StageDir $relative
                    $sourceParent = [System.IO.Path]::GetDirectoryName($source)
                    if ($sourceParent -and -not (Test-Path -LiteralPath $sourceParent)) {
                        New-Item -ItemType Directory -Path $sourceParent -Force | Out-Null
                    }
                    [System.IO.File]::Move($target, $source)
                }
            } catch {
                $rollbackFailed = $true
                Write-UpdateLog ('回滚新文件失败: ' + $relative + ' / ' + $_.Exception.Message)
            }
        }
        foreach ($relative in $backedUp) {
            try {
                $backup = Join-Path $BackupDir $relative
                if (Test-Path -LiteralPath $backup) {
                    $target = Join-Path $AppDir $relative
                    $targetParent = [System.IO.Path]::GetDirectoryName($target)
                    if ($targetParent -and -not (Test-Path -LiteralPath $targetParent)) {
                        New-Item -ItemType Directory -Path $targetParent -Force | Out-Null
                    }
                    [System.IO.File]::Move($backup, $target)
                }
            } catch {
                $rollbackFailed = $true
                Write-UpdateLog ('回滚旧文件失败: ' + $relative + ' / ' + $_.Exception.Message)
            }
        }
        if ($rollbackFailed) {
            Write-UpdateLog ('回滚未完全成功，暂存与备份已保留供手动恢复: ' + $StageDir + ' / ' + $BackupDir)
            throw ('文件覆盖失败，回滚未完全成功：' + $reason + '（暂存: ' + $StageDir + '，备份: ' + $BackupDir + '）')
        }
        Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
        Write-UpdateLog '回滚结束，程序目录已恢复到更新前状态'
        throw ('文件覆盖失败，已回滚到更新前状态：' + $reason)
    }
    # 成功：清理暂存 / 备份 → 启动新版本
    Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
    Set-UpdateStatus $Window '文件已覆盖，正在启动新版本…' 100
    Start-Sleep -Milliseconds 500
    Start-Process -FilePath $Executable -WorkingDirectory $AppDir
    $Window.Form.Close()
    Remove-Item -LiteralPath $Package -Force -ErrorAction SilentlyContinue
"""


def build_update_script(
    package_path: Path,
    build_info: 'BuildInfo',
    wait_pid: int,
    stage_dir: Optional[Path] = None,
    expected_sha256: str = '',
) -> str:
    r"""生成 PowerShell 更新脚本（纯字符串，便于单测）。

    * 安装版：等待主进程退出后**可见地**拉起 setup.exe（带 ``/DIR`` 钉住当前
      程序目录），装完校验主程序确实被替换；
    * 便携版：等待主进程退出 → 解压到 ``tmp\updater-stage`` → 校验主程序存在 →
      逐文件备份换入（失败回滚）→ 启动新程序 → 清理。

    Note:
        两类脚本都带 ``@@WAIT_TIMEOUT@@``（:data:`UPDATER_WAIT_TIMEOUT_SECONDS`）：
        主程序超过该时长仍未退出就取消更新，避免更新器永远卡在等待状态。

    Args:
        package_path: 已下载的更新包
        build_info: 当前构建形态
        wait_pid: 需要等待退出的主进程 PID
        stage_dir: 兼容旧调用保留；暂存目录固定为 ``<AppDir>\tmp\updater-stage``

    Raises:
        UpdateError: 当前平台不支持应用内自动更新（非 Windows）
        ValueError: 源码运行（未冻结）没有可替换的程序目录
    """
    upd = _updater_module()
    del stage_dir  # 兼容旧签名；暂存目录固定用 <AppDir>\tmp\updater-stage
    if not upd.auto_update_supported():
        raise upd.UpdateError(upd.AUTO_UPDATE_UNSUPPORTED_MESSAGE)
    if build_info.is_source:
        raise ValueError('源码运行不支持自动更新')
    package = Path(package_path)
    app_dir = Path(build_info.program_dir)
    if build_info.exe_path:
        executable = Path(build_info.exe_path)
    else:
        # 兜底：PyInstaller --name 会把变体后缀写进主程序名
        # （MediaConverter.exe / MediaConverter-slim.exe / MediaConverterTUI[-slim].exe）
        base = 'MediaConverterTUI' if build_info.ui == 'tui' else 'MediaConverter'
        variant = build_info.variant if build_info.variant in ('full', 'slim') else 'full'
        suffix = '-slim' if variant == 'slim' else ''
        executable = app_dir / pc.app_executable(base + suffix)
    log_path = upd.updates_dir() / 'apply_update.log'
    body = _INSTALLER_BODY if build_info.installed else _PORTABLE_BODY
    return _render_script(
        _UPDATE_SCRIPT_TEMPLATE,
        VERSION=APP_VERSION,
        APP_DIR=_ps_quote(app_dir),
        PACKAGE=_ps_quote(package),
        WAIT_PID=int(wait_pid),
        WAIT_TIMEOUT=int(UPDATER_WAIT_TIMEOUT_SECONDS),
        LOG_PATH=_ps_quote(log_path),
        EXECUTABLE=_ps_quote(executable),
        EXPECTED_SHA=_ps_quote(upd.normalize_sha256(expected_sha256)),
        BODY=body,
    )


def apply_update(
    package_path: Path,
    build_info: 'BuildInfo',
    wait_pid: int,
    stage_dir: Optional[Path] = None,
    expected_sha256: Optional[str] = None,
) -> Path:
    """写出更新脚本并启动独立更新进程，返回脚本路径。

    调用方（GUI / TUI）应在调用后立即退出程序：脚本会等待 ``wait_pid``
    对应的进程结束，再安装 / 解压覆盖并重启新版本。

    Args:
        expected_sha256: 下载时记录的更新包 SHA256。传入时会在写脚本**之前**
            重新校验一次（纵深防御：防止缓存文件在下载与安装之间被替换）。
            为空则跳过这次复核，由 :func:`core.updater.download_update` 的
            下载期校验与 ``UpdateSettings.existing_download`` 的缓存校验兜住。

    Note:
        仅 Windows 可用。非 Windows 平台在写任何文件之前就抛
        :class:`UpdateError`，不会生成 ``.ps1``，也不会启动
        ``powershell.exe``。

        更新器进程用 :func:`core.platform_compat.updater_launch_kwargs`
        （``CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP``，**不含**
        ``DETACHED_PROCESS``）启动；启动后会做一次存活探测，起不来就抛
        :class:`UpdateError`，调用方此时**不要**退出程序。

    Raises:
        UpdateError: 平台不支持、更新包缺失 / 不匹配 / 校验失败、更新器无法启动
    """
    upd = _updater_module()
    if not upd.auto_update_supported():
        raise upd.UpdateError(upd.AUTO_UPDATE_UNSUPPORTED_MESSAGE)
    if build_info.is_source:
        raise upd.UpdateError('源码运行不支持自动更新，请使用 Git 拉取更新')
    package = Path(package_path)
    try:
        exists = package.is_file()
    except OSError:
        exists = False
    if not exists:
        raise upd.UpdateError('更新包不存在，请重新下载')
    extension = package.suffix.lower()
    if build_info.installed and extension != '.exe':
        raise upd.UpdateError('安装版需要使用 setup.exe 更新包')
    if not build_info.installed and extension != '.zip':
        raise upd.UpdateError('便携版需要使用 zip 更新包')
    if expected_sha256:
        expected = upd.normalize_sha256(expected_sha256)
        if not expected:
            raise upd.UpdateError('更新包校验值格式无效，已拒绝安装')
        try:
            actual = upd.file_sha256(package)
        except OSError as exc:
            raise upd.UpdateError(f'无法读取更新包：{exc}') from exc
        if actual != expected:
            raise upd.UpdateError('更新包校验失败（SHA256 不匹配），已拒绝安装')
    else:
        raise upd.UpdateError('缺少更新包校验值，请重新下载更新包')

    script_text = build_update_script(package, build_info, wait_pid, stage_dir,
                                      expected_sha256=expected_sha256)
    script_path = upd.updates_dir() / 'apply_update.ps1'
    try:
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(script_text, encoding='utf-8-sig')
    except OSError as exc:
        raise upd.UpdateError(f'无法写入更新脚本：{exc}') from exc

    # 关键：不能带 DETACHED_PROCESS（PowerShell 会静默退出，见
    # platform_compat.updater_launch_kwargs 的说明），但也不能与调用方共用控制台。
    try:
        process = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-File', str(script_path)],
            cwd=str(upd.updates_dir()),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **pc.updater_launch_kwargs(),
        )
    except OSError as exc:
        raise upd.UpdateError(f'无法启动更新程序：{exc}') from exc
    if not _updater_survived_startup(process):
        raise upd.UpdateError(
            '更新程序启动后立即退出（可能被安全策略或杀毒软件拦截），'
            '已取消本次更新；请手动从 Release 页面下载更新包')
    global _LAST_UPDATER_PROCESS
    _LAST_UPDATER_PROCESS = process
    return script_path


def _updater_survived_startup(
    process,
    timeout: float = UPDATER_STARTUP_PROBE_SECONDS,
) -> bool:
    """确认更新器进程没有「一启动就退出」。

    启动参数错误（例如误加 ``DETACHED_PROCESS``）或被安全策略拦截时，
    ``powershell.exe`` 会立刻退出且几乎不留下任何痕迹：所有输出都进了 DEVNULL。
    若此时主程序照常退出，用户看到的就是「程序关了，却没更新」，只能手动重开
    旧版本。因此在返回前做一次短存活探测，失败时让调用方把错误显示出来、
    **不退出程序**。

    Args:
        process: :class:`subprocess.Popen` 返回的进程对象
        timeout: 最长观察时间（秒）

    Returns:
        bool: True 表示进程仍在运行（或无法判断，例如测试里 mock 的 Popen）
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        code = process.poll()
        if code is not None:
            # mock 的 Popen.poll() 返回非 int（MagicMock）：无法判断，按存活处理
            return not isinstance(code, int)
        if time.monotonic() >= deadline:
            return True
        time.sleep(0.05)
