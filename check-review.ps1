$ErrorActionPreference = 'Stop'
$name = 'PianhuangKexing-Review'
function Get-ReviewLockHeld {
    $path = Join-Path $PSScriptRoot 'output\review.lock'
    if (-not (Test-Path -LiteralPath $path)) { return $false }
    $stream = [IO.File]::Open($path,'Open','ReadWrite','ReadWrite')
    try {
        try { $stream.Lock(0,1) } catch [IO.IOException] {
            if (($_.Exception.HResult -band 65535) -eq 33) { return $true }
            throw
        }
        $stream.Unlock(0,1)
        return $false
    } finally { $stream.Dispose() }
}
$task = Get-ScheduledTask -TaskName $name
if ($task.State -eq 'Running' -and (Get-ReviewLockHeld)) {
    Write-Output 'Review worker is already running.'
    return
}
Start-ScheduledTask -TaskName $name
for ($i=0; $i -lt 15; $i++) {
    Start-Sleep -Seconds 1
    if (((Get-ScheduledTask -TaskName $name).State -eq 'Running') -and (Get-ReviewLockHeld)) {
        Write-Output 'Running: review worker holds the queue lock.'
        return
    }
}
Get-ScheduledTaskInfo -TaskName $name | Format-List LastRunTime,LastTaskResult
$task.Actions | Format-List Execute,Arguments,WorkingDirectory
throw 'Review worker did not acquire the queue lock.'
