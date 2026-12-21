# TAT scanner -- Windows Task Scheduler registration (single scan every 4h).
# Edit the three paths at the top, then run this script once as Administrator.
$PythonExe = 'C:\SecurePay\.venv\Scripts\python.exe'
$ManagePy  = 'C:\SecurePay\SecurePay\manage.py'
$LogFile   = 'C:\SecurePay\tat_timer.log'

$Action = New-ScheduledTaskAction -Execute $PythonExe `
  -Argument "manage.py process_due_releases" `
  -WorkingDirectory (Split-Path $ManagePy)
$Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
  -RepetitionInterval (New-TimeSpan -Hours 4) -RepetitionDuration ([TimeSpan]::MaxValue)
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
  -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName 'EscroSafe TAT scanner' `
  -Action $Action -Trigger $Trigger -Settings $Settings -Force
Write-Host 'Registered. Each run appends to' $LogFile
