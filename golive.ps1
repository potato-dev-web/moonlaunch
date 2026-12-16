# YOU run this, when you decide to go live. Claude does not run it.
# Effect: DRY_RUN=false, MODE=approve (every launch needs your Telegram approval), MIN_SCORE as given. Spends real SOL.
# Undo: .\golive.ps1 -Undo   (back to DRY_RUN=true, MODE=shadow)
param([int]$MinScore = 40, [switch]$Undo)
$dir = $PSScriptRoot; $env_ = Join-Path $dir ".env"
function Set-Line($k, $v) {
    $t = Get-Content $env_; if ($t -match "^$k=") { $t = $t -replace "^$k=.*", "$k=$v" } else { $t += "$k=$v" }
    Set-Content $env_ $t -Encoding utf8
}
Copy-Item $env_ (Join-Path $dir "backups\env_before_golive_$(Get-Date -Format yyyyMMdd_HHmm).bak")
if ($Undo) { Set-Line DRY_RUN true; Set-Line MODE shadow; "Back to DRY_RUN=true, MODE=shadow." }
else {
    & "$dir\.venv\Scripts\python.exe" "$dir\preflight.py"
    $a = Read-Host "Go live in approve mode with MIN_SCORE=$MinScore? Real SOL will be spent on approved launches. Type YES"
    if ($a -ne "YES") { "Cancelled."; exit 1 }
    Set-Line DRY_RUN false; Set-Line MODE approve; Set-Line MIN_SCORE $MinScore; "Live (approve mode)."
}
Get-CimInstance Win32_Process -Filter "name like 'python%'" | Where-Object { $_.CommandLine -match 'main\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep 3; & "$dir\watchdog.ps1"; "Restarted main.py."
