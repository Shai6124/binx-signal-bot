# Holiday reset (Jan 2): the Render deploy takes over, so the local bot
# is stopped and the laptop goes back to normal power behaviour.
# Runs from Task Scheduler: BinxBotHolidayReset.
# Log: tools/holiday_reset.log next to this script.

$log = Join-Path $PSScriptRoot "holiday_reset.log"
function Log($m) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $m" |
        Out-File $log -Append -Encoding utf8
}

Log "holiday reset: starting"

# 1) Stop the local bot (the Render instance takes over after deploy).
try {
    $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
        Where-Object { $_.CommandLine -match "main\.py" }
    if ($procs) {
        $procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
        Log "local bot stopped ($($procs.Count) process(es))"
    } else {
        Log "no local bot process found (already stopped?)"
    }
} catch {
    Log "bot stop failed: $_"
}

# 2) Restore normal sleep timeouts (screen timeout untouched).
powercfg /change standby-timeout-ac 30
powercfg /change standby-timeout-dc 15
Log "sleep restored: 30 min on AC / 15 min on battery"

# 3) Lid close back to Sleep (1 = sleep; 0 was "do nothing").
$SUB = "4f971e89-eebd-4455-a8de-9e59040e7347"
$LID = "5ca83367-6e45-459f-a27b-476b1d01c936"
powercfg /setacvalueindex SCHEME_CURRENT $SUB $LID 1
powercfg /setdcvalueindex SCHEME_CURRENT $SUB $LID 1
powercfg /setactive SCHEME_CURRENT
Log "lid close action restored to sleep"

Log "holiday reset: done. If Render is NOT deployed yet, restart the bot:"
Log "  cd 'C:\ии шляпки\glm_bingx_bot_v3\binx_bot_v2_fixed' && python main.py"
