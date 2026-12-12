[CmdletBinding()]
param([ValidateSet("Demo","Live","Review")][string]$Mode="Demo", [switch]$Remove)
$ErrorActionPreference="Stop"
$name="PianhuangKexing-$Mode"
if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    return
}
$python=(Get-Command python -CommandType Application | Select-Object -First 1).Source
$script=Join-Path $PSScriptRoot workflow.py
$flag=if ($Mode -eq "Demo") {"--demo "} else {""}
$stage=if ($Mode -eq "Review") {" --stage review"} else {""}
$arguments='"'+$script+'" '+$flag+'run --watch'+$stage
if ($Mode -eq "Review") {
    $hiddenPython=Join-Path (Split-Path $python) pythonw.exe
    if (Test-Path -LiteralPath $hiddenPython) {$python=$hiddenPython}
}
$action=New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $PSScriptRoot
$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user
$settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -User $user -RunLevel Limited -Force
if ($Mode -eq "Review") {
    Start-ScheduledTask -TaskName $name
    Start-Sleep -Seconds 3
    if ((Get-ScheduledTask -TaskName $name).State -ne "Running") {throw "Review worker did not stay running. Check task history."}
}


