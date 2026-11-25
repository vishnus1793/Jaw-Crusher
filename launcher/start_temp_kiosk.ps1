<#
  Start a TEMPORARY fullscreen kiosk in the current Windows session (no restart, no user change).
  It stops by itself after -Minutes, or any time with  .\stop_kiosk.ps1

  Usage (normal PowerShell, no admin needed):
      .\start_temp_kiosk.ps1            # 10 minutes
      .\start_temp_kiosk.ps1 -Minutes 30
#>
param(
    [int]$Minutes = 10,
    [string]$Root = "C:\Crusher\Jaw-Crusher-Monitor"
)

$py       = Join-Path $Root "venv\Scripts\pythonw.exe"
$launcher = Join-Path $Root "launcher\launcher.py"
if (-not (Test-Path $py))       { throw "Not found: $py" }
if (-not (Test-Path $launcher)) { throw "Not found: $launcher" }

Remove-Item (Join-Path $Root "maintenance.flag") -ErrorAction SilentlyContinue

Write-Host "Starting TEMPORARY kiosk for $Minutes minutes..." -ForegroundColor Cyan
Write-Host "To stop: press Win+R (or Ctrl+Shift+Esc) and run stop_kiosk.ps1, or wait for the timer." -ForegroundColor Yellow
Start-Process -FilePath $py -ArgumentList "`"$launcher`"", "--temp", "--minutes=$Minutes"
