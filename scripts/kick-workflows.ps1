# Backup trigger for the scheduled workflows, run by the Windows task "Sumivo kick workflows" every 30 minutes.
# GitHub delays or drops scheduled runs (7 Dec 2026: 2 of ~9 `jobs` runs in a day, `data` 9 h late, no `market`
# run by 14:40 UTC), so this PC starts a run itself when the last one, of any kind, is too old. All three workflows
# are safe to run twice: `jobs` and `market` post only what is new, and `concurrency` keeps runs from overlapping.
#   jobs    last run older than 3 h 10 min
#   market  weekdays 13:00-16:45 UTC (18:30-22:15 IST), last run older than 80 min
#   mandi   15:45-21:00 UTC (21:15 IST-02:30), no run yet since 15:30 UTC today (Telegram mandi digest)
#   data    after 03:15 UTC, no run yet since 02:30 UTC today
# Needs `gh` logged in for this Windows user. Log: %LOCALAPPDATA%\sumivo\kick-workflows.log
$ErrorActionPreference = "Continue"
$repo = "sumivo/sumivo-data"
$logDir = Join-Path $env:LOCALAPPDATA "sumivo"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir "kick-workflows.log"
function Write-Log($msg) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg" | Add-Content -Path $log -Encoding utf8 }

function Get-LastStart($workflow) {
    $t = gh run list -R $repo -w $workflow -L 1 --json createdAt -q ".[0].createdAt" 2>$null
    if ($LASTEXITCODE -ne 0) { throw "gh run list $workflow failed" }
    if (-not $t) { return [datetime]::MinValue }
    return ([datetimeoffset]::Parse($t)).UtcDateTime
}

function Start-Workflow($workflow, $why) {
    gh workflow run $workflow -R $repo --ref main 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { Write-Log "started $workflow ($why)" } else { Write-Log "ERROR: could not start $workflow" }
}

try {
    $now = (Get-Date).ToUniversalTime()

    $age = $now - (Get-LastStart "jobs.yml")
    if ($age.TotalMinutes -gt 190) { Start-Workflow "jobs.yml" ("last run {0:N0} min ago" -f $age.TotalMinutes) }

    $weekday = $now.DayOfWeek -ne "Saturday" -and $now.DayOfWeek -ne "Sunday"
    $minute = $now.Hour * 60 + $now.Minute
    if ($weekday -and $minute -ge 780 -and $minute -le 1005) {
        $age = $now - (Get-LastStart "market.yml")
        if ($age.TotalMinutes -gt 80) { Start-Workflow "market.yml" ("last run {0:N0} min ago" -f $age.TotalMinutes) }
    }

    if ($minute -ge 945 -and $minute -le 1260) {
        if ((Get-LastStart "mandi.yml") -lt $now.Date.AddMinutes(930)) { Start-Workflow "mandi.yml" "no digest run since 15:30 UTC" }
    }

    if ($minute -ge 195) {
        $due = $now.Date.AddMinutes(150)
        if ((Get-LastStart "data.yml") -lt $due) { Start-Workflow "data.yml" "no run since 02:30 UTC" }
    }
} catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    exit 1
} finally {
    if (Test-Path $log) { $lines = Get-Content $log -Tail 300; Set-Content -Path $log -Value $lines -Encoding utf8 }
}
