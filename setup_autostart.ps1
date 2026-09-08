<#
.SYNOPSIS
    Install or remove the Windows login autostart for fir_commander.py.

.DESCRIPTION
    把 Fir Monitor 的遥控器设为开机自启：在当前用户的启动文件夹（Startup）里
    创建一个快捷方式，登录 Windows 时用 pythonw.exe 静默拉起 fir_commander.py。

    自启的是遥控器、不是守护进程 —— 遥控器从不发起 SSH 登录，所以永远不会
    触发 Duo 验证，开机常驻没有任何副作用；真正要连 Fir 的守护进程只在你主动
    发出「重启」指令时才启动，保证 Duo 推送发生在你清醒、手机在手边的时候。

    只影响当前用户，不需要管理员权限。

    注意：本文件必须保存为「带 BOM 的 UTF-8」。Windows PowerShell 5.1 在没有
    BOM 时会按系统 ANSI 编码读取，中文会乱码并导致语法错误。

.PARAMETER PythonW
    pythonw.exe 的完整路径。不传则自动查找：先看 PATH 里的 python，
    再试 %USERPROFILE%\anaconda3 和 miniconda3。

.PARAMETER Remove
    取消开机自启（删除快捷方式）。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup_autostart.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup_autostart.ps1 -Remove
#>

[CmdletBinding()]
param(
    [string]$PythonW,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

$ScriptDir    = Split-Path -Parent $MyInvocation.MyCommand.Definition
$StartupDir   = [Environment]::GetFolderPath('Startup')
$ShortcutPath = Join-Path $StartupDir 'FirMonitorCommander.lnk'

# ---------------------------------------------------------------
# 卸载
# ---------------------------------------------------------------
if ($Remove) {
    if (Test-Path $ShortcutPath) {
        Remove-Item $ShortcutPath -Force
        Write-Host "Autostart removed:" -ForegroundColor Green
        Write-Host ("  " + $ShortcutPath)
    }
    else {
        Write-Host "Autostart was not installed. Nothing to do."
    }
    return
}

# ---------------------------------------------------------------
# 找 pythonw.exe
# ---------------------------------------------------------------
if (-not $PythonW) {

    $candidates = @()

    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd) {
        $candidates += (Join-Path (Split-Path -Parent $pythonCmd.Source) 'pythonw.exe')
    }

    $candidates += (Join-Path $env:USERPROFILE 'anaconda3\pythonw.exe')
    $candidates += (Join-Path $env:USERPROFILE 'miniconda3\pythonw.exe')

    $PythonW = $candidates |
        Where-Object { $_ -and (Test-Path $_) } |
        Select-Object -First 1
}

if (-not $PythonW -or -not (Test-Path $PythonW)) {
    Write-Host "ERROR: pythonw.exe not found." -ForegroundColor Red
    Write-Host "Pass the path explicitly, for example:"
    Write-Host '  .\setup_autostart.ps1 -PythonW "C:\Users\<you>\anaconda3\pythonw.exe"'
    return
}

$CommanderScript = Join-Path $ScriptDir 'fir_commander.py'

if (-not (Test-Path $CommanderScript)) {
    Write-Host "ERROR: fir_commander.py not found in:" -ForegroundColor Red
    Write-Host ("  " + $ScriptDir)
    Write-Host "Run this script from the project directory."
    return
}

# ---------------------------------------------------------------
# 创建快捷方式
# ---------------------------------------------------------------
$shell    = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($ShortcutPath)

$shortcut.TargetPath       = $PythonW
$shortcut.Arguments        = 'fir_commander.py --background-log'
$shortcut.WorkingDirectory = $ScriptDir
$shortcut.WindowStyle      = 7
$shortcut.Description      = 'Fir Monitor commander - listens on QQ for restart commands'
$shortcut.Save()

Write-Host ""
Write-Host "Autostart installed." -ForegroundColor Green
Write-Host ""
Write-Host ("  Shortcut   : " + $ShortcutPath)
Write-Host ("  Interpreter: " + $PythonW)
Write-Host ("  Working dir: " + $ScriptDir)
Write-Host ""
Write-Host "The commander will start silently at your next Windows login."
Write-Host "It holds a single-instance lock, so a duplicate launch just exits."
Write-Host ""
Write-Host "To start it right now:"
Write-Host ("  Start-Process `"" + $PythonW + "`" -ArgumentList 'fir_commander.py','--background-log' -WorkingDirectory `"" + $ScriptDir + "`"") -ForegroundColor Cyan
Write-Host ""
Write-Host "To undo:  .\setup_autostart.ps1 -Remove"
Write-Host ""
