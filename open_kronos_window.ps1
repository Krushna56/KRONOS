# Waits for KRONOS server on port 8000, then opens Dashboard in standalone App Mode (no browser tabs/address bar)
$url = "http://127.0.0.1:8000/api/status"
for ($i = 0; $i -lt 60; $i++) {
    try {
        $resp = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) { break }
    } catch {}
    Start-Sleep -Seconds 1
}

$appUrl = "--app=http://127.0.0.1:8000/"
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$chrome86 = "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
$edge = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

if (Test-Path $chrome) {
    Start-Process $chrome -ArgumentList $appUrl, "--start-maximized"
} elseif (Test-Path $chrome86) {
    Start-Process $chrome86 -ArgumentList $appUrl, "--start-maximized"
} elseif (Test-Path $edge) {
    Start-Process $edge -ArgumentList $appUrl, "--start-maximized"
} else {
    Start-Process "http://127.0.0.1:8000/"
}
