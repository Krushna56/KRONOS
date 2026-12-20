# Creates a custom KRONOS .ico (if Pillow available) and installs Desktop + Start Menu App shortcuts
$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$iconPath = Join-Path $projectDir "kronos_app.ico"
$pyExe = Join-Path $projectDir "venv\Scripts\python.exe"

if (Test-Path $pyExe) {
    & $pyExe -c @"
try:
    from PIL import Image, ImageDraw
    img = Image.new('RGBA', (256, 256), (6, 8, 16, 255))
    d = ImageDraw.Draw(img)
    d.ellipse((16, 16, 240, 240), outline=(0, 240, 255, 255), width=14, fill=(14, 19, 32, 255))
    d.ellipse((56, 56, 200, 200), outline=(138, 43, 226, 255), width=8)
    d.ellipse((94, 94, 162, 162), fill=(0, 240, 255, 255))
    img.save(r'$iconPath', format='ICO', sizes=[(256, 256), (64, 64), (32, 32)])
    print('ICON_CREATED')
except Exception as e:
    print('ICON_SKIP:', e)
"@
}

$launcherPs1 = Join-Path $projectDir "launch_kronos_app.ps1"
$desktopCandidates = @(
    (Join-Path $env:USERPROFILE "OneDrive\Desktop"),
    ([Environment]::GetFolderPath("Desktop"))
) | Where-Object { Test-Path $_ } | Select-Object -Unique

$startMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "KRONOS"
if (-not (Test-Path $startMenuDir)) { New-Item -ItemType Directory -Path $startMenuDir -Force | Out-Null }

$wsh = New-Object -ComObject WScript.Shell
$targets = @($desktopCandidates) + @($startMenuDir)
foreach ($dir in $targets) {
    $lnkPath = Join-Path $dir "KRONOS.lnk"
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = "powershell.exe"
    $sc.Arguments = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcherPs1`""
    $sc.WorkingDirectory = $projectDir
    $sc.WindowStyle = 7
    $sc.Description = "KRONOS AI Clone Desktop Application"
    if (Test-Path $iconPath) { $sc.IconLocation = $iconPath }
    $sc.Save()
    Write-Output "SHORTCUT_CREATED: $lnkPath"
}
