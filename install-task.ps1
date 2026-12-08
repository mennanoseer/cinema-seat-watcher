# Registers a Windows scheduled task that runs the watcher every 30 minutes.
# The script itself skips the :30 runs until 5 Dec, so it's effectively hourly until then.
$py = "C:\Users\MENNA\AppData\Local\Programs\Python\Python312\python.exe"
$script = Join-Path $PSScriptRoot "watcher.py"

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$script`"" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddHours((Get-Date).Hour + 1) `
    -RepetitionInterval (New-TimeSpan -Minutes 30) -RepetitionDuration (New-TimeSpan -Days 31)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries

Register-ScheduledTask -TaskName "CinemaSeatWatcher" -Action $action -Trigger $trigger -Settings $settings -Force
Write-Host "Installed. Remove later with: Unregister-ScheduledTask -TaskName CinemaSeatWatcher"
