# Registers a Windows scheduled task that runs run-trading-day.ps1 every weekday.
#
#   powershell -ExecutionPolicy Bypass -File scripts\windows\install-task.ps1
#
# The start time is given in US Eastern time (default 9:00 am ET, half an hour before
# the open) and converted to this PC's time zone, e.g. 6:00 am on Pacific time.
# Holidays need no special handling: on a market holiday the bot exits right away.
#
# Remove the task with:
#   Unregister-ScheduledTask -TaskName "Tradebot trading day"

param(
    [string]$EasternStart = "09:00",
    [string]$TaskName = "Tradebot trading day"
)

$ErrorActionPreference = "Stop"
$repo = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$runner = Join-Path $PSScriptRoot "run-trading-day.ps1"

# Convert the Eastern start time to local time (ET and local DST rules match for US zones).
$eastern = [System.TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
$etToday = [datetime]::SpecifyKind(
    (Get-Date).Date.Add([TimeSpan]::Parse($EasternStart)), [DateTimeKind]::Unspecified)
$localStart = [System.TimeZoneInfo]::ConvertTime($etToday, $eastern, [System.TimeZoneInfo]::Local)

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$runner`"" `
    -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Weekly `
    -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $localStart
$settings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 12)
# Interactive: runs in your logged-in session, the same one TWS runs in.
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host "Registered '$TaskName': weekdays at $($localStart.ToString('h:mm tt')) local ($EasternStart ET)."
Write-Host "Logs go to $repo\logs\run-YYYY-MM-DD.log; reports to $repo\reports\."
Write-Host "Test it now with:  Start-ScheduledTask -TaskName '$TaskName'"
