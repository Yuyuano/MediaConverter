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
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from .constants import APP_VERSION

if TYPE_CHECKING:  # 仅类型检查：运行时 import core.updater 会循环导入
    from .updater import BuildInfo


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
$LogPath = @@LOG_PATH@@
$Executable = @@EXECUTABLE@@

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
    $form.TopMost = $true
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

$Window = New-UpdateWindow
Write-UpdateLog '更新器已启动，等待主程序退出'
try {
    while (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue) {
        Set-UpdateStatus $Window '等待主程序退出…' -1
        Start-Sleep -Milliseconds 200
    }
    Write-UpdateLog '主程序已退出'
@@BODY@@    Write-UpdateLog '更新完成'
} catch {
    Write-UpdateLog ('更新失败: ' + $_.Exception.Message)
    try {
        Set-UpdateStatus $Window ('更新失败: ' + $_.Exception.Message) 0
        $Window.Label.ForeColor = [System.Drawing.Color]::DarkRed
        Start-Sleep -Seconds 8
        $Window.Form.Close()
    } catch { }
}
"""

#: 安装版：显式拉起 Inno Setup 安装向导，由用户点击完成安装（不再静默）。
_INSTALLER_BODY = r"""    Set-UpdateStatus $Window '正在启动安装程序，请按向导完成安装…' 0
    $proc = Start-Process -FilePath $Package `
        -ArgumentList '/CLOSEAPPLICATIONS', '/NORESTART' -PassThru
    Set-UpdateStatus $Window '安装程序已启动，请在弹出的向导中完成安装…' -1
    while (-not $proc.HasExited) {
        Start-Sleep -Milliseconds 300
        [System.Windows.Forms.Application]::DoEvents()
    }
    Write-UpdateLog ('安装程序退出码: ' + $proc.ExitCode)
    if ($proc.ExitCode -ne 0) {
        throw ('安装程序返回码 ' + $proc.ExitCode)
    }
    Set-UpdateStatus $Window '安装完成，正在启动新版本…' 100
    Start-Sleep -Milliseconds 500
    Remove-Item -LiteralPath $Package -Force -ErrorAction SilentlyContinue
    $running = Get-Process -Name ([System.IO.Path]::GetFileNameWithoutExtension($Executable)) `
        -ErrorAction SilentlyContinue
    if (-not $running -and (Test-Path -LiteralPath $Executable)) {
        Start-Process -FilePath $Executable -WorkingDirectory $AppDir
    }
    $Window.Form.Close()
"""

#: 便携版：可见更新窗口内逐文件解压覆盖并显示进度（跳过 history / tmp）。
_PORTABLE_BODY = r"""    $zip = [System.IO.Compression.ZipFile]::OpenRead($Package)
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
        Set-UpdateStatus $Window ('正在更新（0/{0}）…' -f $total) 0
        foreach ($entry in $fileEntries) {
            $relative = $entry.FullName
            if ($prefix -and $relative.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                $relative = $relative.Substring($prefix.Length)
            }
            if (-not $relative) { continue }
            $relative = $relative.Replace('/', [System.IO.Path]::DirectorySeparatorChar)
            $lower = $relative.ToLowerInvariant()
            $sep = [System.IO.Path]::DirectorySeparatorChar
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
            $target = Join-Path $AppDir $relative
            # 双重确认：规范化后的目标必须仍在程序目录内，否则丢弃
            $rootFull = [System.IO.Path]::GetFullPath($AppDir).TrimEnd($sep) + $sep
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
            $done++
            $percent = [int](($done / $total) * 100)
            Set-UpdateStatus $Window ('正在更新（{0}/{1}）: {2}' -f $done, $total, $entry.Name) $percent
        }
    } finally {
        $zip.Dispose()
    }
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
) -> str:
    """生成 PowerShell 更新脚本（纯字符串，便于单测）。

    * 安装版：等待主进程退出后**可见地**拉起 setup.exe，由用户在安装向导中
      完成安装；
    * 便携版：等待主进程退出 → 在可见的进度窗口中逐文件解压覆盖
      （排除 ``history/`` 与 ``tmp/``）→ 启动新程序 → 清理。

    Args:
        package_path: 已下载的更新包
        build_info: 当前构建形态
        wait_pid: 需要等待退出的主进程 PID
        stage_dir: 兼容旧调用保留；新实现不再使用暂存目录

    Raises:
        UpdateError: 当前平台不支持应用内自动更新（非 Windows）
        ValueError: 源码运行（未冻结）没有可替换的程序目录
    """
    upd = _updater_module()
    del stage_dir  # 新实现直接在可见窗口中覆盖，不再需要暂存目录
    if not upd.auto_update_supported():
        raise upd.UpdateError(upd.AUTO_UPDATE_UNSUPPORTED_MESSAGE)
    if build_info.is_source:
        raise ValueError('源码运行不支持自动更新')
    package = Path(package_path)
    app_dir = Path(build_info.program_dir)
    executable = Path(build_info.exe_path) if build_info.exe_path else (
        app_dir / ('MediaConverterTUI.exe' if build_info.ui == 'tui' else 'MediaConverter.exe')
    )
    log_path = upd.updates_dir() / 'apply_update.log'
    body = _INSTALLER_BODY if build_info.installed else _PORTABLE_BODY
    return _render_script(
        _UPDATE_SCRIPT_TEMPLATE,
        VERSION=APP_VERSION,
        APP_DIR=_ps_quote(app_dir),
        PACKAGE=_ps_quote(package),
        WAIT_PID=int(wait_pid),
        LOG_PATH=_ps_quote(log_path),
        EXECUTABLE=_ps_quote(executable),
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

    Raises:
        UpdateError: 平台不支持、更新包缺失 / 不匹配 / 校验失败或无法启动更新进程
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

    script_text = build_update_script(package, build_info, wait_pid, stage_dir)
    script_path = upd.updates_dir() / 'apply_update.ps1'
    try:
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(script_text, encoding='utf-8-sig')
    except OSError as exc:
        raise upd.UpdateError(f'无法写入更新脚本：{exc}') from exc

    flags = 0
    for name in ('CREATE_NO_WINDOW', 'DETACHED_PROCESS', 'CREATE_NEW_PROCESS_GROUP'):
        flags |= getattr(subprocess, name, 0)
    try:
        subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-File', str(script_path)],
            cwd=str(upd.updates_dir()),
            creationflags=flags,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise upd.UpdateError(f'无法启动更新程序：{exc}') from exc
    return script_path
