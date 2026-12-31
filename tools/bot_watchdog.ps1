# Bot watchdog: keep the signal bot alive in server mode (until Jan 1).
# Runs every 5 minutes from Task Scheduler (BinxBotWatchdog).
# - If the bot is not running, starts it HIDDEN (no console window to
#   close accidentally) with stdout/stderr redirected to files so a
#   fatal traceback is never lost.
# - Logs every action to tools/watchdog.log.
# NOTE: this file must stay ASCII-only - PowerShell 5.1 reads BOM-less
# .ps1 files as ANSI and Cyrillic literals turn into mojibake.  All
# paths are derived from $PSScriptRoot instead.

$dir = Split-Path -Parent $PSScriptRoot   # project root (tools\..)
$log = Join-Path $PSScriptRoot "watchdog.log"

function Log($m) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $m" |
        Out-File -FilePath $log -Append -Encoding utf8
}

$alive = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match "main\.py" }

if ($alive) {
    exit 0   # bot is running - stay silent
}

Log "bot not running -> starting hidden instance"

try {
    Start-Process -FilePath "python" -ArgumentList "main.py" `
        -WorkingDirectory $dir -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $dir "run_out.log") `
        -RedirectStandardError (Join-Path $dir "run_err.log")
    Log "started"
} catch {
    Log "start failed: $_"
}
