# Registers KRONOS 24x7 launcher in Windows Startup folder (runs automatically when you log in)
$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$batPath = Join-Path $projectDir "run_kronos_24x7.bat"
$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "KRONOS_24x7.lnk"

$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $batPath
$shortcut.WorkingDirectory = $projectDir
$shortcut.WindowStyle = 7  # Minimized so it runs cleanly in background
$shortcut.Description = "KRONOS AI Clone 24/7 Background Service"
$shortcut.Save()

Write-Output "KRONOS Auto-Start installed at: $shortcutPath"
Write-Output "Also set Windows Power -> Sleep to 'Never' when plugged in for 24/7 availability."
