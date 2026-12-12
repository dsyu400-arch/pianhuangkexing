$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$n='PianhuangKexing-Review'
Stop-ScheduledTask -TaskName $n
for ($i=0; $i -lt 30 -and (Get-ScheduledTask -TaskName $n).State -eq 'Running'; $i++) {Start-Sleep -Seconds 1}
if ((Get-ScheduledTask -TaskName $n).State -eq 'Running') {throw 'Could not stop the review worker.'}
& "$PSScriptRoot\check-review.ps1"
python verify_live_summary.py
exit $LASTEXITCODE
