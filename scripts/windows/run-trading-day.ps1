# Runs one trading day: `tradebot run --until-close`, with output appended to
# logs\run-YYYY-MM-DD.log. Started by the "Tradebot trading day" scheduled task
# (see install-task.ps1), but you can also run it by hand.
#
# If TWS isn't up yet (exit code 3), it retries every 2 minutes for up to an hour,
# so a slow TWS login in the morning doesn't cost the day.

$repo = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $repo
New-Item -ItemType Directory -Force -Path logs | Out-Null
$log = Join-Path $repo ("logs\run-{0}.log" -f (Get-Date -Format "yyyy-MM-dd"))
$exe = Join-Path $repo ".venv\Scripts\tradebot.exe"

$env:PYTHONUTF8 = "1"
$env:PYTHONUNBUFFERED = "1"

if (-not (Test-Path $exe)) {
    Add-Content -Path $log -Value "$(Get-Date -Format s) tradebot.exe not found at $exe; run 'pip install -e .' in the venv"
    exit 1
}
if (Test-Path (Join-Path $repo "KILL")) {
    Add-Content -Path $log -Value "$(Get-Date -Format s) WARNING: a KILL file exists; the bot will flatten and stop right away. Delete it to trade."
}

$maxAttempts = 30
for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
    Add-Content -Path $log -Value "$(Get-Date -Format s) starting tradebot run --until-close (attempt $attempt)"
    & $exe --log-file $log run --until-close
    $code = $LASTEXITCODE
    Add-Content -Path $log -Value "$(Get-Date -Format s) tradebot exited with code $code"
    if ($code -ne 3) { exit $code }
    if ($attempt -lt $maxAttempts) { Start-Sleep -Seconds 120 }
}
Add-Content -Path $log -Value "$(Get-Date -Format s) gave up: TWS never came up"
exit 3
