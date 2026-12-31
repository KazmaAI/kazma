<#
.SYNOPSIS
  Give Windows a stable way to open Kazma running inside WSL2.

.DESCRIPTION
  WSL2 virtual IPs (172.28.x.x) change after restarts. This script pins:

    http://127.0.0.1:<Port>/     → current WSL eth IP:<Port>
    http://localhost:<Port>/

  via Windows portproxy, and optionally:

    http://kazma.wsl:<Port>/

  via the Windows hosts file.

  Requires: PowerShell as Administrator (portproxy + hosts).

.PARAMETER Distro
  WSL distro name that runs Kazma (default: Hermes_API_1).

.PARAMETER Port
  Host and guest port (default: 9090).

.PARAMETER Hostname
  Optional hosts alias (default: kazma.wsl). Pass "" to skip hosts update.

.EXAMPLE
  # Admin PowerShell, repo or anywhere:
  .\scripts\wsl_fixed_access.ps1 -Distro Hermes_API_1 -Port 9090

  # Then in WSL (must listen on all interfaces):
  export KAZMA_HOST=0.0.0.0
  export KAZMA_SECRET='your-secret'
  export KAZMA_TRUST_LAN=1
  .venv/bin/kazma serve 9090

  # Browser (Windows):
  http://127.0.0.1:9090/
  http://localhost:9090/
  http://kazma.wsl:9090/
#>
[CmdletBinding()]
param(
    [string] $Distro = "Hermes_API_1",
    [int] $Port = 9090,
    [string] $Hostname = "kazma.wsl",
    [string] $ListenAddress = "127.0.0.1",
    # When invoked at boot (scheduled task), WSL networking may not be ready
    # yet. Wait up to this many seconds for a valid 172.x address before
    # giving up, so we never pin a stale/empty IP (the cause of 1033s).
    [int] $WaitForNetwork = 60
)

$ErrorActionPreference = "Stop"

# Windows PowerShell 5.1 turns a program's redirected stderr into error
# records, and under "Stop" the first one ends the script -- so a wsl call
# made before WSL is ready stopped the script instead of retrying. Programs
# run through Invoke-Native ("Continue" for the call; judged by
# $LASTEXITCODE, -1 when the program did not start).
# tests/test_powershell_scripts_start.py holds every shipped script to that.
function Invoke-Native {
    param([scriptblock]$Command, [switch]$StdoutOnly)
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $global:LASTEXITCODE = -1
    try {
        if ($StdoutOnly) { & $Command 2>$null }
        else { & $Command 2>&1 | ForEach-Object { "$_" } }
    } catch {
        # Not there at all (PowerShell throws even under "Continue").
        Write-Verbose "$_"
        $global:LASTEXITCODE = -1
    } finally {
        $ErrorActionPreference = $saved
    }
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# The hosts file's text with $Name at $Address and nowhere else. Every other name,
# comment and line stays as it is. The same text when it is right already.
# Only blanks and tabs part the words: the text holds one character for each byte.
function Get-KazmaHostsText {
    param([AllowEmptyString()][string]$Text, [string]$Name, [string]$Address)
    $own = "(?i)(?<=[^ \t\r\n])[ \t]+$([regex]::Escape($Name))(?=[ \t\r\n]|$)"
    $kept = New-Object System.Text.StringBuilder
    $found = 0
    $right = $false
    foreach ($m in [regex]::Matches($Text, '[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$')) {
        $code = ($m.Value -split '#', 2)[0]
        $left = [regex]::Replace($code, $own, '')
        if ($left -cne $code) {
            $found += 1
            $words = @($left.Trim(" `t`r`n".ToCharArray()) -split '[ \t]+')
            if ($words[0] -eq $Address) { $right = $true }
            if ($words.Count -eq 1) { continue }
        }
        [void]$kept.Append($left).Append($m.Value.Substring($code.Length))
    }
    if ($right -and $found -eq 1) { return $Text }
    $end = if ($Text.Contains("`n") -and -not $Text.Contains("`r`n")) { "`n" } else { "`r`n" }
    if ($kept.Length -and "`r`n".IndexOf($kept[$kept.Length - 1]) -lt 0) { [void]$kept.Append($end) }
    return "$kept$Address`t$Name`t# Kazma WSL (managed by wsl_fixed_access.ps1)$end"
}

# True when the file at $Path names $Name at $Address and nowhere else, read again after writing.
function Update-KazmaHostsFile {
    param([string]$Path, [string]$Name, [string]$Address)
    $bytes = [System.Text.Encoding]::GetEncoding(28591)  # one character for each byte, whatever the file's encoding
    $lastErr = $null
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        try {
            $old = $bytes.GetString([System.IO.File]::ReadAllBytes($Path))
            $new = Get-KazmaHostsText -Text $old -Name $Name -Address $Address
            if ($new -ceq $old) {
                Write-Host "  hosts:    $Name  ->  $Address (already there)" -ForegroundColor Green
                return $true
            }
            if (-not (Test-Path -LiteralPath "$Path.kazma-backup")) {
                [System.IO.File]::Copy($Path, "$Path.kazma-backup")
            }
            $tmp = "$Path.kazma-new"
            [System.IO.File]::WriteAllBytes($tmp, $bytes.GetBytes($new))
            # In one step where Windows allows it, so that a break leaves the old file or the new one.
            try { [System.IO.File]::Replace($tmp, $Path, [NullString]::Value) }
            catch { [System.IO.File]::Copy($tmp, $Path, $true) }
            if ($bytes.GetString([System.IO.File]::ReadAllBytes($Path)) -cne $new) { throw "the hosts file was not changed" }
            Write-Host "  hosts:    $Name  ->  $Address" -ForegroundColor Green
            return $true
        } catch {
            $lastErr = $_
            Start-Sleep -Milliseconds (200 * $attempt)
        } finally {
            Remove-Item -LiteralPath "$Path.kazma-new" -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Host "  hosts:    SKIPPED (file locked) - localhost still works via portproxy" -ForegroundColor Yellow
    Write-Host "            Close VPN/antivirus hosts editors, or edit hosts manually:" -ForegroundColor Yellow
    Write-Host "            $Address  $Name" -ForegroundColor Yellow
    Write-Host "            ($($lastErr.Exception.Message))" -ForegroundColor DarkYellow
    return $false
}

if (-not (Test-IsAdmin)) {
    Write-Host ""
    Write-Host "  [ERROR] Run this script in PowerShell AS ADMINISTRATOR." -ForegroundColor Red
    Write-Host "  Right-click PowerShell → Run as administrator, then re-run." -ForegroundColor Yellow
    Write-Host ""
    exit 1
}

# Resolve WSL IPv4 (first eth-like address, skip docker bridges when possible).
# RETRY: at boot WSL may be up but not yet have an IP. Loop until we get a
# valid 172.x address (or time out) so the portproxy is never pinned to a
# stale/empty IP -- that drift is exactly what causes Cloudflare tunnel 1033s.
$wslIp = $null
$deadline = (Get-Date).AddSeconds($WaitForNetwork)
$attempt = 0
while ((Get-Date) -lt $deadline) {
    $attempt++
    $raw = Invoke-Native -StdoutOnly { wsl -d $Distro -e bash -lc "hostname -I 2>/dev/null" }
    if ($raw) {
        $cands = ($raw -split "\s+") | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' }
        # Prefer 172.28.x (WSL Hyper-V) then 172.x (skip docker 172.17.x)
        $wslIp = $cands | Where-Object { $_ -like "172.28.*" } | Select-Object -First 1
        if (-not $wslIp) {
            $wslIp = $cands | Where-Object { $_ -like "172.*" -and $_ -notlike "172.17.*" } | Select-Object -First 1
        }
        if (-not $wslIp) { $wslIp = $cands | Select-Object -First 1 }
    }
    if ($wslIp) { break }
    Write-Host "  [wait] WSL '$Distro' has no 172.x IP yet (attempt $attempt) -- retrying in 3s..." -ForegroundColor DarkGray
    Start-Sleep -Seconds 3
}

if (-not $wslIp) {
    Write-Host "  [ERROR] Distro '$Distro' not reachable or has no IPv4 after ${WaitForNetwork}s." -ForegroundColor Red
    Write-Host "         Check: wsl -l -v  (is it Running?)" -ForegroundColor Yellow
    exit 1
}

Write-Host ""
Write-Host "  Distro:  $Distro"
Write-Host "  WSL IP:  $wslIp"
Write-Host "  Port:    $Port"
Write-Host ""

# Refresh portproxy: localhost:Port → WSL_IP:Port
Invoke-Native -StdoutOnly { netsh interface portproxy delete v4tov4 listenaddress=$ListenAddress listenport=$Port } | Out-Null
netsh interface portproxy add v4tov4 listenaddress=$ListenAddress listenport=$Port connectaddress=$wslIp connectport=$Port
if ($LASTEXITCODE -ne 0) {
    Write-Host "  [ERROR] portproxy add failed (exit $LASTEXITCODE)." -ForegroundColor Red
    exit 1
}

Write-Host "  portproxy: ${ListenAddress}:${Port}  ->  ${wslIp}:${Port}" -ForegroundColor Green

# Optional hosts alias -> same WSL IP (browser uses kazma.wsl:Port).
# Non-fatal: antivirus / another tool often locks hosts; localhost still works via portproxy.
$hostsReady = $false
if ($Hostname) {
    $hostsPath = Join-Path $env:SystemRoot "System32\drivers\etc\hosts"
    $hostsReady = Update-KazmaHostsFile -Path $hostsPath -Name $Hostname -Address $wslIp
}

Write-Host ""
Write-Host "  Fixed URLs (Windows browser):" -ForegroundColor Cyan
Write-Host "    http://${ListenAddress}:${Port}/"
Write-Host "    http://localhost:${Port}/"
if ($hostsReady) {
    Write-Host "    http://${Hostname}:${Port}/"
}
Write-Host ""
Write-Host "  In WSL, Kazma MUST listen on 0.0.0.0 (not only 127.0.0.1):" -ForegroundColor Yellow
Write-Host "    export KAZMA_HOST=0.0.0.0"
Write-Host "    export KAZMA_SECRET='your-strong-secret'"
Write-Host "    export KAZMA_TRUST_LAN=1   # optional single-operator auto-cookie"
Write-Host "    .venv/bin/kazma serve $Port"
Write-Host ""
Write-Host "  Then open /login once if you skip TRUST_LAN, and enter KAZMA_SECRET."
Write-Host ""
Write-Host "  Re-run this script after every 'wsl --shutdown' / reboot (IP changes)." -ForegroundColor Yellow
Write-Host ""

# Quick probe
try {
    $r = Invoke-WebRequest -Uri "http://${ListenAddress}:${Port}/health" -UseBasicParsing -TimeoutSec 4
    Write-Host "  health check: $($r.StatusCode) OK" -ForegroundColor Green
} catch {
    Write-Host "  health check: not reachable yet (start Kazma in WSL first)" -ForegroundColor Yellow
    Write-Host "  $($_.Exception.Message)"
}
