<#
  Stop the kiosk (temporary or normal) cleanly. Run in PowerShell:
      .\stop_kiosk.ps1
  Works from any folder:
      powershell -ExecutionPolicy Bypass -File C:\Crusher\Jaw-Crusher-Monitor\launcher\stop_kiosk.ps1
#>
param([string]$Root = "C:\Crusher\Jaw-Crusher-Monitor")

$flag = Join-Path $Root "maintenance.flag"

# 1) polite stop: the launcher sees this file, closes the screen + backend and exits
New-Item $flag -ItemType File -Force | Out-Null
Write-Host "Stop signal sent. Waiting..." -ForegroundColor Cyan
Start-Sleep 8
Remove-Item $flag -ErrorAction SilentlyContinue

# 2) safety net: kill only what belongs to the kiosk
Get-CimInstance Win32_Process |
    Where-Object { $_.Name -in "msedge.exe", "chrome.exe" -and $_.CommandLine -like "*browser_profile*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Get-CimInstance Win32_Process |
    Where-Object { $_.Name -in "python.exe", "pythonw.exe" -and $_.CommandLine -match "launcher\.py|start\.py|main\.py|uvicorn|cloud_sync\.py|cloud_sender\.py" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Write-Host "Kiosk stopped." -ForegroundColor Green
