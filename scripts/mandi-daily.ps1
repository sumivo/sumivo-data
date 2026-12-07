# Mandi price download, run by the Windows task "Sumivo mandi prices" on a PC in India (api.data.gov.in refuses
# GitHub's servers). Fetches the last few days of AGMARKNET prices with the DATAGOV_API_KEY user environment variable
# and commits and pushes history/mandi/days/ when anything changed. The daily `data` workflow builds the pages from it;
# a push after 20:30 IST also starts the `mandi` workflow (Telegram digest).
# The task starts at logon and every 3 hours while the PC is on; a run within 150 minutes of the last success exits.
#   -Days N    days back to re-fetch (default 3; use 30 or more once to backfill)
#   -NoPush    commit nothing, only write the files (testing)
# Log and state: %LOCALAPPDATA%\sumivo\mandi-daily.log and mandi-last-ok.txt
param([int]$Days = 3, [switch]$NoPush, [switch]$Force)
$ErrorActionPreference = "Continue"   # native tools write progress to stderr; exit codes are checked instead
$repo = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $env:LOCALAPPDATA "sumivo"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir "mandi-daily.log"
$stamp = Join-Path $logDir "mandi-last-ok.txt"
if ((Test-Path $stamp) -and -not $Force) {
    $last = [datetime]::ParseExact((Get-Content $stamp -Raw).Trim(), "yyyy-MM-dd HH:mm:ss", $null)
    if (((Get-Date) - $last).TotalMinutes -lt 150) { exit 0 }
}
function Write-Log($msg) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg" | Add-Content -Path $log -Encoding utf8 }

try {
    if (-not $env:DATAGOV_API_KEY) {
        $env:DATAGOV_API_KEY = [Environment]::GetEnvironmentVariable("DATAGOV_API_KEY", "User")
    }
    if (-not $env:DATAGOV_API_KEY) { throw "DATAGOV_API_KEY is not set (user environment variable)" }
    Set-Location $repo
    if (-not $NoPush) {
        git pull -q --rebase origin main 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "git pull failed" }
    }
    $out = & python -m mandi.fetch --days $Days 2>&1 | Out-String
    $code = $LASTEXITCODE
    Write-Log ($out.Trim() -replace "`r?`n", " | ")
    if ($code -ne 0) { throw "mandi.fetch failed (exit $code)" }
    if ($NoPush) { exit 0 }
    git add history/mandi
    git diff --cached --quiet
    if ($LASTEXITCODE -ne 0) {
        git -c user.name="sumivo-data-bot" -c user.email="64914962+Pritam-Patra@users.noreply.github.com" commit -q -m "Mandi: prices to $(Get-Date -Format 'yyyy-MM-dd HH:mm') IST"
        git push -q origin HEAD:main 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "git push failed" }
        Write-Log "pushed"
        # Evening: start the Telegram digest now instead of waiting for its 21:07 IST schedule.
        $t = Get-Date
        if ($t.Hour -gt 20 -or ($t.Hour -eq 20 -and $t.Minute -ge 30)) {
            gh workflow run mandi.yml -R sumivo/sumivo-data --ref main 2>&1 | Out-Null
            if ($LASTEXITCODE -eq 0) { Write-Log "started mandi digest" }
        }
    } else { Write-Log "no change" }
    Set-Content -Path $stamp -Value (Get-Date -Format "yyyy-MM-dd HH:mm:ss")
} catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    exit 1
} finally {
    if (Test-Path $log) { $lines = Get-Content $log -Tail 200; Set-Content -Path $log -Value $lines -Encoding utf8 }
}
