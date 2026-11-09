param(
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Cloudflared = Join-Path $Root "cloudflared.exe"
$RuntimeDir = Join-Path $Root ".runtime"
$BackendOut = Join-Path $RuntimeDir "backend.stdout.log"
$BackendErr = Join-Path $RuntimeDir "backend.stderr.log"
$TunnelOut = Join-Path $RuntimeDir "tunnel.stdout.log"
$TunnelErr = Join-Path $RuntimeDir "tunnel.stderr.log"
$LocalUrl = "http://127.0.0.1:8010"
$DesktopLocalShortcut = Join-Path `
    ([Environment]::GetFolderPath("Desktop")) `
    "MiniWorkBuddy 网页.url"
$DesktopPublicShortcut = Join-Path `
    ([Environment]::GetFolderPath("Desktop")) `
    "MiniWorkBuddy 公网网页.url"

Add-Type @"
using System;
using System.Runtime.InteropServices;

public static class MiniWorkBuddyJob
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    public static extern IntPtr CreateJobObject(IntPtr attributes, string name);

    [DllImport("kernel32.dll")]
    public static extern bool SetInformationJobObject(
        IntPtr job,
        int informationClass,
        IntPtr information,
        uint informationLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    [DllImport("kernel32.dll")]
    public static extern bool TerminateJobObject(IntPtr job, uint exitCode);

    [DllImport("kernel32.dll")]
    public static extern bool CloseHandle(IntPtr handle);

    [StructLayout(LayoutKind.Sequential)]
    public struct JobBasicLimitInformation
    {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct IoCounters
    {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct JobExtendedLimitInformation
    {
        public JobBasicLimitInformation BasicLimitInformation;
        public IoCounters IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }
}
"@

function Write-Step {
    param([string]$Message)
    Write-Host "[MiniWorkBuddy] $Message" -ForegroundColor Cyan
}

function Stop-LaunchedProcesses {
    param(
        [IntPtr]$JobHandle,
        [System.Diagnostics.Process]$Backend,
        [System.Diagnostics.Process]$Tunnel
    )

    if ($JobHandle -ne [IntPtr]::Zero) {
        [MiniWorkBuddyJob]::TerminateJobObject($JobHandle, 0) | Out-Null
    }

    foreach ($Process in @($Backend, $Tunnel)) {
        if ($null -ne $Process -and -not $Process.HasExited) {
            try {
                $Process.Kill()
                $Process.WaitForExit(3000) | Out-Null
            } catch {
                # The job object normally handles cleanup; this is a fallback.
            }
        }
    }
}

function Read-LogText {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        return ""
    }

    try {
        return Get-Content -LiteralPath $Path -Raw -ErrorAction Stop
    } catch {
        return ""
    }
}

function Test-PortInUse {
    param([int]$Port)

    try {
        return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop)
    } catch {
        $Output = netstat -ano | Select-String -Pattern ":$Port\s+.*LISTENING"
        return [bool]$Output
    }
}

function Get-LatestTunnelUrl {
    $TunnelText = (Read-LogText $TunnelOut) + "`n" + (Read-LogText $TunnelErr)
    $Matches = [regex]::Matches(
        $TunnelText,
        "https://[a-z0-9-]+\.trycloudflare\.com",
        [Text.RegularExpressions.RegexOptions]::IgnoreCase
    )
    if ($Matches.Count -eq 0) {
        return ""
    }
    return $Matches[$Matches.Count - 1].Value
}

function Update-DesktopUrlShortcut {
    param(
        [string]$Url,
        [string]$Path = $DesktopLocalShortcut
    )

    if (-not $Url) {
        return
    }

    try {
        $Content = "[InternetShortcut]`r`nURL=$Url`r`nIconFile=$Python`r`nIconIndex=0`r`n"
        [System.IO.File]::WriteAllText(
            $Path,
            $Content,
            [System.Text.Encoding]::ASCII
        )
    } catch {
        Write-Warning "无法更新桌面网页快捷方式：$($_.Exception.Message)"
    }
}

$JobHandle = [IntPtr]::Zero
$Backend = $null
$Tunnel = $null
$BackendStarted = $false

try {
    if (-not (Test-Path -LiteralPath $Python)) {
        throw "未找到虚拟环境 Python：$Python"
    }
    if (-not (Test-Path -LiteralPath $Cloudflared)) {
        throw "未找到 cloudflared：$Cloudflared"
    }
    if (Test-PortInUse -Port 8010) {
        $ExistingUrl = Get-LatestTunnelUrl
        Update-DesktopUrlShortcut -Url $LocalUrl -Path $DesktopLocalShortcut
        if ($ExistingUrl) {
            Update-DesktopUrlShortcut -Url $ExistingUrl -Path $DesktopPublicShortcut
        }
        Write-Host "[MiniWorkBuddy] 后端已经在运行，正在打开最新网页：" -ForegroundColor Cyan
        Write-Host "  $LocalUrl" -ForegroundColor Yellow
        if (-not $NoBrowser) {
            Start-Process $LocalUrl
        }
        return
    }

    New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null
    Remove-Item -LiteralPath $BackendOut, $BackendErr, $TunnelOut, $TunnelErr `
        -Force -ErrorAction SilentlyContinue

    $JobHandle = [MiniWorkBuddyJob]::CreateJobObject([IntPtr]::Zero, $null)
    if ($JobHandle -eq [IntPtr]::Zero) {
        throw "无法创建进程清理任务，后端未启动。"
    }

    $LimitInfo = New-Object MiniWorkBuddyJob+JobExtendedLimitInformation
    $LimitInfo.BasicLimitInformation.LimitFlags = 0x2000 # KILL_ON_JOB_CLOSE
    $LimitSize = [Runtime.InteropServices.Marshal]::SizeOf($LimitInfo)
    $LimitPtr = [Runtime.InteropServices.Marshal]::AllocHGlobal($LimitSize)
    try {
        [Runtime.InteropServices.Marshal]::StructureToPtr(
            $LimitInfo,
            $LimitPtr,
            $false
        )
        $Configured = [MiniWorkBuddyJob]::SetInformationJobObject(
            $JobHandle,
            9, # JobObjectExtendedLimitInformation
            $LimitPtr,
            [uint32]$LimitSize
        )
        if (-not $Configured) {
            throw "无法配置自动清理任务。"
        }
    } finally {
        [Runtime.InteropServices.Marshal]::FreeHGlobal($LimitPtr)
    }

    $env:LLM_MOCK = "0"
    Clear-Host
    Write-Host "============================================================" -ForegroundColor DarkCyan
    Write-Host "  MiniWorkBuddy Backend Console" -ForegroundColor White
    Write-Host "============================================================" -ForegroundColor DarkCyan
    Write-Step "正在启动 FastAPI..."

    $BackendArguments = @(
        "-m", "uvicorn", "backend.app:app",
        "--host", "127.0.0.1",
        "--port", "8010",
        "--log-level", "warning"
    )
    $Backend = Start-Process `
        -FilePath $Python `
        -ArgumentList $BackendArguments `
        -WorkingDirectory $Root `
        -NoNewWindow `
        -PassThru `
        -RedirectStandardOutput $BackendOut `
        -RedirectStandardError $BackendErr
    $BackendStarted = $true

    if (-not [MiniWorkBuddyJob]::AssignProcessToJobObject($JobHandle, $Backend.Handle)) {
        throw "无法把 FastAPI 加入自动清理任务。"
    }

    $Ready = $false
    for ($Attempt = 0; $Attempt -lt 30; $Attempt++) {
        if ($Backend.HasExited) {
            break
        }
        try {
            $Response = Invoke-WebRequest `
                -Uri "$LocalUrl/openapi.json" `
                -UseBasicParsing `
                -TimeoutSec 2
            if ($Response.StatusCode -eq 200) {
                $Ready = $true
                break
            }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }

    if (-not $Ready) {
        throw "FastAPI 启动失败。请查看日志：$BackendErr"
    }

    Write-Step "FastAPI 已启动：$LocalUrl"
    Write-Step "正在启动 Cloudflare 公网隧道..."

    $TunnelArguments = @(
        "tunnel",
        "--url", $LocalUrl,
        "--no-autoupdate"
    )
    $Tunnel = Start-Process `
        -FilePath $Cloudflared `
        -ArgumentList $TunnelArguments `
        -WorkingDirectory $Root `
        -NoNewWindow `
        -PassThru `
        -RedirectStandardOutput $TunnelOut `
        -RedirectStandardError $TunnelErr

    if (-not [MiniWorkBuddyJob]::AssignProcessToJobObject($JobHandle, $Tunnel.Handle)) {
        throw "无法把 Cloudflare 隧道加入自动清理任务。"
    }

    $PublicUrl = ""
    for ($Attempt = 0; $Attempt -lt 40; $Attempt++) {
        if ($Tunnel.HasExited) {
            break
        }

        $PublicUrl = Get-LatestTunnelUrl
        if ($PublicUrl) {
            break
        }
        Start-Sleep -Milliseconds 500
    }

    if (-not $PublicUrl) {
        Write-Warning "公网地址暂未生成；本地后端仍可使用。"
    }
    Update-DesktopUrlShortcut -Url $LocalUrl -Path $DesktopLocalShortcut
    if ($PublicUrl) {
        Update-DesktopUrlShortcut -Url $PublicUrl -Path $DesktopPublicShortcut
    }

    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Green
    Write-Host "  MiniWorkBuddy 已就绪" -ForegroundColor Green
    Write-Host "============================================================" -ForegroundColor Green
    Write-Host "  本地地址：$LocalUrl"
    Write-Host "  API 文档：$LocalUrl/docs"
    if ($PublicUrl) {
        Write-Host "  公网地址：$PublicUrl" -ForegroundColor Yellow
        Write-Host "  公网文档：$PublicUrl/docs" -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "  关闭此窗口或按 Ctrl+C 会同时停止后端和公网隧道。" -ForegroundColor White
    Write-Host "============================================================" -ForegroundColor Green

    if (-not $NoBrowser) {
        Start-Process $LocalUrl
    }

    while ($true) {
        Start-Sleep -Seconds 1
        $Backend.Refresh()
        $Tunnel.Refresh()

        if ($Backend.HasExited) {
            Write-Host ""
            Write-Warning "FastAPI 已退出，正在关闭公网隧道。"
            break
        }
        if ($Tunnel.HasExited) {
            Write-Host ""
            Write-Warning "公网隧道已退出，正在关闭 FastAPI。"
            break
        }
    }

    $BackendErrorText = Read-LogText $BackendErr
    $TunnelErrorText = Read-LogText $TunnelErr
    if ($BackendErrorText) {
        Write-Host ""
        Write-Host "FastAPI 日志：" -ForegroundColor DarkYellow
        Write-Host $BackendErrorText
    }
    if ($TunnelErrorText) {
        Write-Host ""
        Write-Host "Tunnel 日志：" -ForegroundColor DarkYellow
        Write-Host $TunnelErrorText
    }
} catch {
    Write-Host ""
    Write-Host "启动失败：$($_.Exception.Message)" -ForegroundColor Red
} finally {
    if ($BackendStarted) {
        Stop-LaunchedProcesses `
            -JobHandle $JobHandle `
            -Backend $Backend `
            -Tunnel $Tunnel

        if ($JobHandle -ne [IntPtr]::Zero) {
            [MiniWorkBuddyJob]::CloseHandle($JobHandle) | Out-Null
        }

        Write-Host ""
        Write-Host "MiniWorkBuddy 后端已停止，相关进程已清理。" -ForegroundColor DarkGray
    }
}
