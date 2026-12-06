# Weekly pincode refresh, run by a Windows scheduled task on a PC in India (api.data.gov.in refuses GitHub's servers).
# Downloads India Post's post office directory with the DATAGOV_API_KEY user environment variable, and commits and
# pushes history/pincode/records.json.gz only when the data changed. The daily `data` workflow builds the pages from it.
# The task starts at logon and every 3 hours while the PC is on; this script does the work only when the last
# successful run is 7 or more days old, so the PC need not be on at any fixed time.
# Log and state: %LOCALAPPDATA%\sumivo\pincode-weekly.log and pincode-last-ok.txt
$ErrorActionPreference = "Continue"   # native tools write progress to stderr; exit codes are checked instead
$repo = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $env:LOCALAPPDATA "sumivo"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir "pincode-weekly.log"
$stamp = Join-Path $logDir "pincode-last-ok.txt"
if (Test-Path $stamp) {
    $last = [datetime]::ParseExact((Get-Content $stamp -Raw).Trim(), "yyyy-MM-dd HH:mm:ss", $null)
    if (((Get-Date) - $last).TotalDays -lt 7) { exit 0 }      # done this week: nothing to do, nothing logged
}
function Write-Log($msg) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg" | Add-Content -Path $log -Encoding utf8 }

try {
    if (-not $env:DATAGOV_API_KEY) {
        # A task started before the variable was added may not have it yet: read it from the user's settings.
        $env:DATAGOV_API_KEY = [Environment]::GetEnvironmentVariable("DATAGOV_API_KEY", "User")
    }
    if (-not $env:DATAGOV_API_KEY) { throw "DATAGOV_API_KEY is not set (user environment variable)" }
    Set-Location $repo
    git pull -q --rebase origin main 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "git pull failed" }
    $out = & python -m pincode.fetch 2>&1 | Out-String
    $code = $LASTEXITCODE
    Write-Log ($out.Trim() -replace "`r?`n", " | ")
    if ($code -ne 0) { throw "pincode.fetch failed (exit $code)" }
    git add history/pincode
    git diff --cached --quiet
    if ($LASTEXITCODE -eq 0) { Write-Log "no change"; Set-Content -Path $stamp -Value (Get-Date -Format "yyyy-MM-dd HH:mm:ss"); exit 0 }
    git -c user.name="sumivo-data-bot" -c user.email="64914962+Pritam-Patra@users.noreply.github.com" commit -q -m "Pincode: weekly India Post directory refresh"
    git push -q origin HEAD:main 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "git push failed" }
    Write-Log "pushed"
    Set-Content -Path $stamp -Value (Get-Date -Format "yyyy-MM-dd HH:mm:ss")
} catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    exit 1
} finally {
    # Keep the log short.
    if (Test-Path $log) { $lines = Get-Content $log -Tail 200; Set-Content -Path $log -Value $lines -Encoding utf8 }
}
