# Keeps main.py running. Run every 5 min by the "MOONLAUNCH watchdog" scheduled task.
# To stop the pipeline on purpose: create a file named STOP in this folder, then end the python processes.
# Delete STOP to let the watchdog start it again.
$dir = $PSScriptRoot
$log = Join-Path $dir "watchdog.log"
if (Test-Path (Join-Path $dir "STOP")) { exit 0 }
$running = Get-CimInstance Win32_Process -Filter "name like 'python%'" |
    Where-Object { $_.CommandLine -match 'main\.py' }
if ($running) { exit 0 }
Start-Process -FilePath "cmd.exe" -WorkingDirectory $dir -WindowStyle Hidden `
    -ArgumentList '/c set PYTHONIOENCODING=utf-8 && .venv\Scripts\python.exe main.py >> main.log 2>&1'
Add-Content -Path $log -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') main.py was not running: started it"
