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

import os
import re
import shutil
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

#: 安装版等待 Inno Setup 安装向导结束的最长时间（秒）
#:
#: 超过后只停止等待并提示用户手动处理，**绝不终止安装进程 / 任何进程**
#: （更新器不 kill 任何进程是硬约束）。
UPDATER_INSTALL_TIMEOUT_SECONDS = 1800

#: 便携版更新包允许的最大条目数（防 zip 炸弹 / 海量小文件）
UPDATER_MAX_ENTRIES = 20000

#: 便携版更新包解压后的最大总体积（2 GiB，解压阶段累计超限即中止）
UPDATER_MAX_EXTRACT_BYTES = 2 * 1024 ** 3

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
    """PowerShell 单引号字符串（内部单引号双写转义）。

    Raises:
        ValueError: 值包含换行 / NUL 等控制字符（会破坏生成的脚本结构）。
    """
    text = str(value)
    if any(char in text for char in ('\r', '\n', '\0')):
        raise ValueError('PowerShell 字符串值不能包含换行或 NUL 字符')
    return "'" + text.replace("'", "''") + "'"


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
$InstallTimeout = @@INSTALL_TIMEOUT@@
$MaxEntries = @@MAX_ENTRIES@@
$MaxTotalBytes = @@MAX_TOTAL_BYTES@@
$LogPath = @@LOG_PATH@@
$Executable = @@EXECUTABLE@@
$ExpectedSha = @@EXPECTED_SHA@@

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression.FileSystem

$script:AllowClose = $false
$script:CancelRequested = $false

function Write-UpdateLog([string]$Message) {
    try {
        Add-Content -LiteralPath $LogPath -Encoding UTF8 `
            -Value ('[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message)
    } catch { }
}

function Test-ReparsePoint([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    try {
        $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
        return (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    } catch {
        return $true
    }
}

function Assert-NoReparsePoint([string]$Path) {
    if (Test-ReparsePoint $Path) {
        throw ('检测到重解析点（符号链接 / 目录联接），已拒绝操作: ' + $Path)
    }
}

function Assert-SafeParents([string]$Root, [string]$Relative) {
    # 逐级检查目标路径的每一段：已存在的重解析点（junction / symlink）可能把
    # 写入重定向到程序目录之外，直接拒绝（由调用方回滚 / 中止，原目录不受影响）。
    $current = $Root
    foreach ($segment in ($Relative -split '[\\/]')) {
        if (-not $segment) { continue }
        $current = Join-Path $current $segment
        if (Test-Path -LiteralPath $current) {
            if (Test-ReparsePoint $current) {
                throw ('目标路径包含重解析点（符号链接 / 目录联接），已拒绝操作: ' + $current)
            }
        }
    }
}

function Test-AppRunning {
    # 按可执行文件完整路径匹配正在运行的进程（不再只按同名进程名）
    try {
        $target = [System.IO.Path]::GetFullPath($Executable)
    } catch {
        return $false
    }
    foreach ($item in @(Get-Process -ErrorAction SilentlyContinue)) {
        try {
            if ($item.Path -and ([System.IO.Path]::GetFullPath($item.Path) -ieq $target)) {
                return $true
            }
        } catch { }
    }
    return $false
}

function Get-InnoDirArgument([string]$Dir) {
    # Inno Setup 把引号前的 \" 当作转义引号：路径以反斜杠结尾（如盘符根 C:\）
    # 时必须把结尾反斜杠双写，否则 /DIR="C:\" 会解析错乱。
    $clean = $Dir.TrimEnd('\')
    if ($clean -match '^[A-Za-z]:$') {
        return '/DIR="' + $clean + '\\"'
    }
    return '/DIR="' + $clean + '"'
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
    # 用户点 × 时不直接销毁窗口：置取消标志，由主流程中止并显示原因，
    # 避免「窗口关了但更新仍在后台覆盖文件」。
    $form.Add_FormClosing({
        param($sender, $e)
        if (-not $script:AllowClose) {
            $e.Cancel = $true
            $script:CancelRequested = $true
            Write-UpdateLog '用户关闭更新器窗口，正在取消更新'
            try { $sender.Text = 'MediaConverter 更新器（正在取消…）' } catch { }
            try { [System.Windows.Forms.Application]::DoEvents() } catch { }
        }
    })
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
        if (-not (Test-AppRunning)) {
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
    if ($WaitPid -le 0) {
        throw ('主进程 PID 无效（' + $WaitPid + '），已取消更新')
    }
    $waitStartTime = $null
    try {
        $waitProc = Get-Process -Id $WaitPid -ErrorAction Stop
        $waitStartTime = $waitProc.StartTime
    } catch { }
    $deadline = (Get-Date).AddSeconds($WaitTimeout)
    $timedOut = $false
    while ($true) {
        if ($script:CancelRequested) {
            throw '用户取消了更新'
        }
        $current = Get-Process -Id $WaitPid -ErrorAction SilentlyContinue
        if (-not $current) { break }
        # PID 复用防护：同一 PID 的启动时间变了，说明原主进程已退出、PID 被复用
        if ($null -ne $waitStartTime) {
            try {
                if ($current.StartTime -ne $waitStartTime) { break }
            } catch { }
        }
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
        # 超时后允许用户直接关窗（不再被 FormClosing 拦截）
        $script:AllowClose = $true
        Start-Sleep -Seconds 5
        if ($Window.Form.Visible) { $Window.Form.Close() }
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
        # 错误提示期间允许用户关窗（FormClosing 只在更新进行中拦截并置取消标志）
        $script:AllowClose = $true
        # 让用户看清原因：等用户关窗，最多 30s（无人值守时自动继续）
        $closeDeadline = (Get-Date).AddSeconds(30)
        while ($Window.Form.Visible -and (Get-Date) -lt $closeDeadline) {
            [System.Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 100
        }
        if ($Window.Form.Visible) { $Window.Form.Close() }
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
_INSTALLER_BODY = r"""    $beforeHash = $null
    if (Test-Path -LiteralPath $Executable) {
        $beforeHash = (Get-FileHash -LiteralPath $Executable -Algorithm SHA256).Hash
    }
    Set-UpdateStatus $Window '正在启动安装程序，请按向导完成安装…' 0
    Write-UpdateLog ('启动安装程序，目标目录: ' + $AppDir)
    # 先隐藏更新器窗口，把前台让给 Inno Setup 安装向导；否则即使不置顶，
    # 同尺寸的进度窗口也可能盖在向导上，用户会以为安装器“点不动”。
    $Window.Form.Hide()
    [System.Windows.Forms.Application]::DoEvents()
    # /DIR 经 Get-InnoDirArgument 处理：盘符根（C:\）等以反斜杠结尾的路径
    # 会把结尾反斜杠双写，避免 \" 被 Inno Setup 当作转义引号。
    $innoDirArg = Get-InnoDirArgument $AppDir
    Write-UpdateLog ('安装目录参数: ' + $innoDirArg)
    $proc = Start-Process -FilePath $Package `
        -ArgumentList @('/CLOSEAPPLICATIONS', '/NORESTART', $innoDirArg) -PassThru
    Set-UpdateStatus $Window '安装程序已启动，请在弹出的向导中完成安装…' -1
    $installDeadline = (Get-Date).AddSeconds($InstallTimeout)
    while (-not $proc.HasExited) {
        if ($script:CancelRequested) {
            throw '用户取消了更新（安装向导可能仍在运行，请自行完成或关闭）'
        }
        if ((Get-Date) -gt $installDeadline) {
            throw ('等待安装向导超过 ' + $InstallTimeout + ' 秒仍未结束，已停止等待；请完成安装后手动启动程序')
        }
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
    # 返回 0 不代表装到了当前目录：比较主程序内容哈希确实变化。
    # 不再用 mtime「前进」判定：可复现构建 / 重发旧构建 / 同秒写入都会让时间戳
    # 不前进，从而「装成功却报未更新」并拉起旧版本。
    $afterHash = $null
    if (Test-Path -LiteralPath $Executable) {
        $afterHash = (Get-FileHash -LiteralPath $Executable -Algorithm SHA256).Hash
    }
    if ($null -eq $afterHash -or ($null -ne $beforeHash -and $afterHash -eq $beforeHash)) {
        $reason = '安装程序返回成功，但 ' + $AppDir + ' 下的主程序没有被更新（可能装到了其它目录），请从开始菜单启动新版本或手动重新安装'
        throw $reason
    }
    Write-UpdateLog '安装完成，主程序已更新'
    Set-UpdateStatus $Window '安装完成，正在启动新版本…' 100
    Start-Sleep -Milliseconds 500
    Remove-Item -LiteralPath $Package -Force -ErrorAction SilentlyContinue
    # 安装包可能已经自行拉起新版本（[Run] postinstall），稍等再判断，避免重复启动
    Start-Sleep -Milliseconds 1500
    if (-not (Test-AppRunning) -and (Test-Path -LiteralPath $Executable)) {
        Start-Process -FilePath $Executable -WorkingDirectory $AppDir
    }
    $script:AllowClose = $true
    $Window.Form.Close()
"""

#: 便携版：先解压到 ``<AppDir>\tmp\updater-stage``，校验通过后再逐文件「备份 → 换入」。
#:
#: 相比直接覆盖，这样做的好处：解压阶段失败时程序目录一个字节都没动；换入阶段
#: 失败会按备份回滚，不会留下「新 DLL + 旧 exe」的半更新目录。暂存与备份都在
#: ``tmp\``（更新时排除的目录）内，且结束后清理。
_PORTABLE_BODY = r"""    $StageDir = Join-Path $AppDir 'tmp\updater-stage'
    $BackupDir = Join-Path $AppDir 'tmp\updater-backup'
    # 清理 / 创建前先确认 tmp 与暂存、备份路径都不是重解析点（junction / symlink）：
    # PowerShell 5.1 的 Remove-Item -Recurse 对目录联接可能删到目标内容。
    Assert-NoReparsePoint (Join-Path $AppDir 'tmp')
    foreach ($stale in @($StageDir, $BackupDir)) {
        Assert-NoReparsePoint $stale
        if (Test-Path -LiteralPath $stale) {
            Remove-Item -LiteralPath $stale -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $stale) {
            throw ('无法清理上次遗留的暂存目录: ' + $stale + '，已取消更新（原文件未修改）')
        }
    }
    New-Item -ItemType Directory -Path $StageDir -Force | Out-Null
    Assert-NoReparsePoint $StageDir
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
        # 条目数与解压体积上限：解压阶段就超限即中止（此时程序目录尚未被改动）
        if ($fileEntries.Count -gt $MaxEntries) {
            throw ('更新包条目数过多（' + $fileEntries.Count + ' 个，上限 ' + $MaxEntries + '），已取消更新（原文件未修改）')
        }
        $declaredBytes = 0
        foreach ($probe in $fileEntries) {
            try { $declaredBytes += [int64]$probe.Length } catch { }
        }
        if ($declaredBytes -gt $MaxTotalBytes) {
            throw ('更新包解压后体积过大（' + $declaredBytes + ' 字节，上限 ' + $MaxTotalBytes + '），已取消更新（原文件未修改）')
        }
        $total = [Math]::Max(1, $fileEntries.Count)
        $done = 0
        $extractedBytes = 0
        $sep = [System.IO.Path]::DirectorySeparatorChar
        Set-UpdateStatus $Window ('正在解压到暂存目录（0/{0}）…' -f $total) 0
        foreach ($entry in $fileEntries) {
            if ($script:CancelRequested) {
                throw '用户取消了更新（原文件未修改）'
            }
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
            Assert-SafeParents $StageDir $relative
            $parent = [System.IO.Path]::GetDirectoryName($target)
            if ($parent -and -not (Test-Path -LiteralPath $parent)) {
                New-Item -ItemType Directory -Path $parent -Force | Out-Null
            }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
            try { $extractedBytes += [int64](Get-Item -LiteralPath $target -Force).Length } catch { }
            if ($extractedBytes -gt $MaxTotalBytes) {
                throw ('解压体积超过上限（' + $MaxTotalBytes + ' 字节），已取消更新（原文件未修改）')
            }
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
            if ($script:CancelRequested) {
                throw '用户关闭了更新窗口，已取消更新'
            }
            Assert-SafeParents $AppDir $relative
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
    $script:AllowClose = $true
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
        ValueError: 源码运行（未冻结）没有可替换的程序目录，或 ``wait_pid`` 不是正整数
    """
    upd = _updater_module()
    del stage_dir  # 兼容旧签名；暂存目录固定用 <AppDir>\tmp\updater-stage
    if not upd.auto_update_supported():
        raise upd.UpdateError(upd.AUTO_UPDATE_UNSUPPORTED_MESSAGE)
    if build_info.is_source:
        raise ValueError('源码运行不支持自动更新')
    try:
        pid = int(wait_pid)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'wait_pid 必须是正整数: {wait_pid!r}') from exc
    if pid <= 0:
        raise ValueError(f'wait_pid 必须大于 0: {pid}')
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
        WAIT_PID=pid,
        WAIT_TIMEOUT=int(UPDATER_WAIT_TIMEOUT_SECONDS),
        INSTALL_TIMEOUT=int(UPDATER_INSTALL_TIMEOUT_SECONDS),
        MAX_ENTRIES=int(UPDATER_MAX_ENTRIES),
        MAX_TOTAL_BYTES=int(UPDATER_MAX_EXTRACT_BYTES),
        LOG_PATH=_ps_quote(log_path),
        EXECUTABLE=_ps_quote(executable),
        EXPECTED_SHA=_ps_quote(upd.normalize_sha256(expected_sha256)),
        BODY=body,
    )


def _powershell_executable() -> str:
    """定位系统自带的 Windows PowerShell 绝对路径（不依赖 PATH 搜索顺序）。

    ``powershell.exe`` 裸名在 Windows 进程搜索顺序里「父进程当前目录」优先于
    System32；旧实现又把 cwd 设为可被低权限用户写入的 ``tmp/updates``（脚本与
    更新包都在那里），应用以管理员运行时可被本地提权。这里改为：

    1. 优先 ``%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe``；
    2. 再试 ``Sysnative``（32 位进程在 64 位系统上）；
    3. 以上都没有时只用 PATH 解析出的**绝对路径**，绝不回退裸名。

    Raises:
        UpdateError: 找不到可用的 PowerShell 绝对路径（fail-closed）。
    """
    upd = _updater_module()
    candidates = []
    for env_name in ('SystemRoot', 'WINDIR'):
        root = os.environ.get(env_name, '').strip()
        if not root:
            continue
        base = Path(root)
        candidates.append(
            base / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
        candidates.append(
            base / 'Sysnative' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    for name in ('powershell.exe', 'powershell'):
        try:
            found = shutil.which(name)
        except OSError:
            found = None
        if found and Path(found).is_absolute():
            return found
    raise upd.UpdateError(
        '无法定位系统 PowerShell（powershell.exe），已取消更新；'
        '请手动从 Release 页面下载更新包')


def apply_update(
    package_path: Path,
    build_info: 'BuildInfo',
    wait_pid: int,
    stage_dir: Optional[Path] = None,
    expected_sha256: Optional[str] = None,
    verify_hash: bool = True,
) -> Path:
    """写出更新脚本并启动独立更新进程，返回脚本路径。

    调用方（GUI / TUI）应在调用后立即退出程序：脚本会等待 ``wait_pid``
    对应的进程结束，再安装 / 解压覆盖并重启新版本。

    Args:
        expected_sha256: 下载时记录的更新包 SHA256。必填：为空或格式非法一律
            拒绝安装（fail-closed）。
        verify_hash: 是否在写脚本**之前**由 Python 侧再校验一次文件内容
            （默认 True，纵深防御：防止缓存文件在下载与安装之间被替换）。
            GUI / TUI 在 UI 线程调用时可传 False，把这次复核交给更新器脚本
            （脚本在解压 / 启动安装包前用 ``Get-FileHash`` 对同一期望值复核，
            缺失或不匹配都会中止并保留原版本），避免整包读盘冻结界面。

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
    try:
        pid = int(wait_pid)
    except (TypeError, ValueError):
        pid = 0
    if pid <= 0:
        raise upd.UpdateError('主进程 PID 无效，已取消更新')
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
        if verify_hash:
            try:
                actual = upd.file_sha256(package)
            except OSError as exc:
                raise upd.UpdateError(f'无法读取更新包：{exc}') from exc
            if actual != expected:
                raise upd.UpdateError('更新包校验失败（SHA256 不匹配），已拒绝安装')
    else:
        raise upd.UpdateError('缺少更新包校验值，请重新下载更新包')

    # 先解析 PowerShell 绝对路径（失败时不写 .ps1、不启动任何进程）
    powershell = _powershell_executable()
    script_text = build_update_script(package, build_info, pid, stage_dir,
                                      expected_sha256=expected_sha256)
    script_path = upd.updates_dir() / 'apply_update.ps1'
    try:
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(script_text, encoding='utf-8-sig')
    except OSError as exc:
        raise upd.UpdateError(f'无法写入更新脚本：{exc}') from exc

    # 关键：不能带 DETACHED_PROCESS（PowerShell 会静默退出，见
    # platform_compat.updater_launch_kwargs 的说明），但也不能与调用方共用控制台。
    # 可执行文件用绝对路径、cwd 设为 PowerShell 自己所在的系统目录：
    # 不再把「父进程当前目录」（tmp/updates，脚本与更新包所在处）放入搜索路径。
    try:
        process = subprocess.Popen(
            [powershell, '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-File', str(script_path)],
            cwd=str(Path(powershell).parent),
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
