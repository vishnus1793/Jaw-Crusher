<#
  One-time preparation so the kiosk works for the Operator user exactly like the Admin temp kiosk.
  Run in an ADMINISTRATOR PowerShell (safe to run again):

      Set-ExecutionPolicy -Scope Process Bypass
      cd C:\Crusher\Jaw-Crusher-Monitor\launcher
      .\prepare_operator.ps1

  Does:  1) stops leftover python/backend processes
         2) installs pyserial in the venv (VFD needs it)
         3) repairs paths in .env (missing "\" and old C:\Users\Admin\... paths)
         4) makes sure weights\best.pt is inside the project
         5) removes stale maintenance.flag, checks auto-login + shell
  Never prints passwords. A copy of .env is saved as .env.bak first.
#>
#requires -RunAsAdministrator
param([string]$Root = "C:\Crusher\Jaw-Crusher-Monitor")
$Root = $Root.TrimEnd('\')
$venvPy = Join-Path $Root "venv\Scripts\python.exe"
$envFile = Join-Path $Root ".env"
function Step($t) { Write-Host ""; Write-Host "== $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "   OK   $t" -ForegroundColor Green }
function Warn($t) { Write-Host "   WARN $t" -ForegroundColor Yellow }
function Bad($t)  { Write-Host "   FAIL $t" -ForegroundColor Red }

Step "1. Stop leftover backend processes"
Get-Process python, pythonw -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1
if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { Warn "port 8000 is still in use by another program" } else { Ok "port 8000 is free" }

Step "2. pyserial in the venv (VFD / Modbus RTU)"
if (-not (Test-Path $venvPy)) { Bad "venv not found: $venvPy"; return }
& $venvPy -c "import serial" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $venvPy -m pip install pyserial
    & $venvPy -c "import serial" 2>$null
}
if ($LASTEXITCODE -eq 0) { Ok "pyserial available" } else { Bad "pyserial could not be installed (check internet)" }
$req = Join-Path $Root "requirements.txt"
if ((Test-Path $req) -and -not (Select-String -Path $req -Pattern "pyserial" -Quiet)) {
    Add-Content -Path $req -Value "pyserial"
    Ok "added pyserial to requirements.txt"
}

Step "3. Repair paths in .env"
if (-not (Test-Path $envFile)) { Bad ".env not found"; }
else {
    Copy-Item $envFile "$envFile.bak" -Force
    $oldRoot = "C:\Users\Admin\Documents\Jaw\Jaw-Crusher-Monitor"
    $lines = [System.IO.File]::ReadAllLines($envFile)
    $changed = 0
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $l = $lines[$i]
        if ($l -match '^\s*#' -or $l -notmatch '=') { continue }
        $key = ($l -split '=', 2)[0].Trim()
        $new = $l
        if ($new.Contains($oldRoot)) { $new = $new.Replace($oldRoot, $Root) }
        # "C:\Crusher\Jaw-Crusher-Monitorweights" -> "C:\Crusher\Jaw-Crusher-Monitor\weights"
        $new = [regex]::Replace($new, '(?i)(' + [regex]::Escape($Root) + ')(?=[^\\"''\s])', '$1\')
        if ($new -ne $l) {
            $lines[$i] = $new
            $changed++
            Ok ("fixed {0}  ->  {1}" -f $key, (($new -split '=', 2)[1]))
        }
    }
    if ($changed -gt 0) { [System.IO.File]::WriteAllLines($envFile, $lines, (New-Object System.Text.UTF8Encoding $false)) }
    else { Ok "no path problems found in .env" }
    Get-Content $envFile | Where-Object { $_ -match '^\s*(DB|MODEL|WEIGHT)\w*\s*=' } | ForEach-Object { Write-Host "        $_" }
}

Step "4. YOLO weights inside the project"
$w = Join-Path $Root "weights\best.pt"
if (Test-Path $w) { Ok "found $w" }
else {
    $src = "C:\Users\Admin\Documents\Jaw\Jaw-Crusher-Monitor\weights\best.pt"
    New-Item -ItemType Directory -Force -Path (Join-Path $Root "weights") | Out-Null
    if (Test-Path $src) { Copy-Item $src $w -Force; Ok "copied best.pt from the old Admin folder" }
    else { Bad "best.pt missing - copy it to $w" }
}

Step "5. Kiosk start conditions"
Remove-Item (Join-Path $Root "maintenance.flag") -ErrorAction SilentlyContinue
$p = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
if ($p.AutoAdminLogon -eq "1" -and $p.DefaultUserName -ieq "Operator") { Ok "auto-login: Operator" } else { Bad "auto-login not set for Operator - run setup_kiosk.ps1" }
if ($p.Shell -like "*launcher.py*") { Ok "shell = launcher" } else { Bad "shell is '$($p.Shell)' - run setup_kiosk.ps1" }
if (Select-String -Path (Join-Path $Root "launcher\launcher.py") -Pattern "taskkill" -Quiet) { Ok "launcher.py is v6" } else { Bad "launcher.py is old - replace with v6" }
$stray = "C:\Crusher\Jaw-Crusher-Monitorcrusher_data.db"
if (Test-Path $stray) { Warn "stray DB file from the wrong path exists: $stray (you can delete it)" }

Write-Host ""
Write-Host "Done. Quick backend test (Ctrl+C to stop):" -ForegroundColor Cyan
Write-Host "   cd $Root ; .\venv\Scripts\python.exe start.py" -ForegroundColor Cyan
Write-Host "Then restart the PC." -ForegroundColor Cyan
