# Smart KRONOS Desktop App Launcher:
# - If backend is already running on :8000, opens standalone App Mode window immediately.
# - Otherwise starts KRONOS 24x7 backend hidden in background and opens App Mode window.
$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$serverUp = $false

try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/status" -UseBasicParsing -TimeoutSec 1
    if ($resp.StatusCode -eq 200) { $serverUp = $true }
} catch {}

if ($serverUp) {
    & (Join-Path $projectDir "open_kronos_window.ps1")
} else {
    $batPath = Join-Path $projectDir "run_kronos_24x7.bat"
    Start-Process -FilePath "cmd.exe" -ArgumentList "/c `"$batPath`"" -WorkingDirectory $projectDir -WindowStyle Hidden
}
