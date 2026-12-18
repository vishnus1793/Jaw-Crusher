<#
  Jaw Crusher kiosk - complete setup from scratch (safe to run again).

  Before running, copy the project to C:\Crusher\Jaw-Crusher-Monitor :
      start.py, requirements.txt, .env, weights\best.pt
      launcher\launcher.py, config.json, operator_probe.py, this file
      launcher\assets\splash_bg.png, kbm_logo.png, nithil_logo.png

  Run in an ADMINISTRATOR PowerShell, signed in as Admin, with internet:
      Set-ExecutionPolicy -Scope Process Bypass -Force
      cd C:\Crusher\Jaw-Crusher-Monitor\launcher
      .\setup_kiosk.ps1

  Options:
      -RecreateVenv          delete the venv and build it again
      -TorchIndexUrl <url>   GPU build of torch (copy the URL from pytorch.org)
      -Undo                  turn off auto-login and kiosk mode
#>
#requires -RunAsAdministrator
param(
    [string]$Root = "C:\Crusher\Jaw-Crusher-Monitor",
    [string]$TorchIndexUrl = "",
    [switch]$RecreateVenv,
    [switch]$Undo
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root     = $Root.TrimEnd('\')
$pyVer    = "3.12.0"
$sysPy    = "$env:ProgramFiles\Python312\python.exe"
$venv     = Join-Path $Root "venv"
$venvPy   = Join-Path $venv "Scripts\python.exe"
$venvPyw  = Join-Path $venv "Scripts\pythonw.exe"
$launcher = Join-Path $Root "launcher\launcher.py"
$wl       = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"

function Step($t) { Write-Host ""; Write-Host "== $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "   OK   $t" -ForegroundColor Green }
function Warn($t) { Write-Host "   WARN $t" -ForegroundColor Yellow }
function Fail($t) { Write-Host "   FAIL $t" -ForegroundColor Red; exit 1 }
function Plain([securestring]$s) { (New-Object System.Net.NetworkCredential("", $s)).Password }
function Ensure-Key($k) { if (-not (Test-Path $k)) { New-Item -Path $k -Force | Out-Null } }

# Run a program and stop the setup if it fails
function Run($exe, [string[]]$a) {
    & $exe @a
    if ($LASTEXITCODE -ne 0) { Fail "command failed: $exe $($a -join ' ')" }
}

# Download a Microsoft / python.org installer, check its signature, run it silently
function Install-Download($url, $file, [string[]]$a) {
    $path = Join-Path $env:TEMP $file
    Invoke-WebRequest -Uri $url -OutFile $path -UseBasicParsing
    if ((Get-AuthenticodeSignature $path).Status -ne "Valid") { Fail "bad signature: $path" }
    $p = Start-Process $path -ArgumentList $a -Wait -PassThru
    if (@(0, 1638, 3010) -notcontains $p.ExitCode) { Fail "$file exit code $($p.ExitCode)" }
}

# Edit another user's registry (their "HKCU")
function Edit-UserHive($sid, [scriptblock]$action) {
    $loadedHere = $false
    $name = $sid
    if (-not (Test-Path "Registry::HKEY_USERS\$sid")) {
        $profileDir = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid").ProfileImagePath
        $name = "KioskHive"
        Run "reg.exe" @("load", "HKU\$name", (Join-Path $profileDir "NTUSER.DAT"))
        $loadedHere = $true
    }
    try { & $action "Registry::HKEY_USERS\$name\Software\Microsoft\Windows\CurrentVersion\Policies\System" }
    finally {
        if ($loadedHere) {
            [gc]::Collect(); [gc]::WaitForPendingFinalizers(); Start-Sleep 1
            & reg.exe unload "HKU\$name" | Out-Null
        }
    }
}

# ---------------------------------------------------------------- config
$cfgFile = Join-Path $Root "launcher\config.json"
if (-not (Test-Path $cfgFile)) { Fail "missing $cfgFile" }
$User = (Get-Content $cfgFile -Raw | ConvertFrom-Json).kiosk_user
if (-not $User) { Fail "kiosk_user is empty in config.json" }
if ($User -ieq $env:USERNAME) { Fail "run this as Admin, not as $User" }

# ---------------------------------------------------------------- undo
if ($Undo) {
    Step "Turning off kiosk mode"
    Set-ItemProperty $wl -Name AutoAdminLogon -Value "0"
    Set-ItemProperty $wl -Name Shell -Value "explorer.exe"
    Remove-ItemProperty $wl -Name DefaultPassword -ErrorAction SilentlyContinue
    $u = Get-LocalUser -Name $User -ErrorAction SilentlyContinue
    if ($u -and (Test-Path "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$($u.SID.Value)")) {
        Edit-UserHive $u.SID.Value { param($k) Remove-ItemProperty $k -Name Shell -ErrorAction SilentlyContinue }
    }
    Ok "auto-login and kiosk shell removed. Restart the PC."
    return
}

# ---------------------------------------------------------------- 1
Step "1. Check project files"
foreach ($rel in "start.py", "main.py", "requirements.txt", "launcher\launcher.py", "backend\cloud_sync.py", "backend\cloud_sender.py") {
    if (-not (Test-Path (Join-Path $Root $rel))) { Fail "missing $Root\$rel" }
    Ok $rel
}
foreach ($rel in ".env", "backend\.env", "weights\best.pt", "launcher\assets\splash_bg.png",
                 "launcher\assets\kbm_logo.png", "launcher\assets\nithil_logo.png") {
    if (Test-Path (Join-Path $Root $rel)) { Ok $rel } else { Warn "missing $Root\$rel" }
}

# repair old locations in .env (a copy is kept as .env.bak)
$envFile = Join-Path $Root ".env"
if (Test-Path $envFile) {
    $text = [IO.File]::ReadAllText($envFile)
    $new  = $text
    foreach ($old in "C:\Users\Admin\Documents\Jaw\Jaw-Crusher-Monitor", "C:\Crusher\Jaw-Crusher-Monitor") {
        $new = $new.Replace($old, $Root)
    }
    # add a missing "\" after the project folder
    $new = [regex]::Replace($new, '(?i)(' + [regex]::Escape($Root) + ')(?=[^\\/"''\s])', '$1\')
    if ($new -cne $text) {
        Copy-Item $envFile "$envFile.bak" -Force
        [IO.File]::WriteAllText($envFile, $new, (New-Object System.Text.UTF8Encoding $false))
        Ok "fixed old paths in .env"
    }
}

# stop anything already running from this project
Get-Process python, pythonw -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -like "$Root\*" } |
    ForEach-Object { & taskkill.exe /PID $_.Id /T /F | Out-Null }

# ---------------------------------------------------------------- 2
Step "2. Python $pyVer (all users) and Visual C++ runtime"
$have = if (Test-Path $sysPy) { (& $sysPy --version) -replace "Python ", "" } else { "" }
if ($have -ne $pyVer) {
    if ($have) { Fail "Python $have is in Program Files. Uninstall it, then run again." }
    Install-Download "https://www.python.org/ftp/python/$pyVer/python-$pyVer-amd64.exe" "python-$pyVer.exe" `
        @("/quiet", "InstallAllUsers=1", "PrependPath=1", "Include_pip=1", "Include_tcltk=1")
    if (-not (Test-Path $sysPy)) { Fail "Python install did not create $sysPy. Remove any other 3.12 and retry." }
}
Ok "Python $pyVer"
Install-Download "https://aka.ms/vs/17/release/vc_redist.x64.exe" "vc_redist.x64.exe" @("/install", "/quiet", "/norestart")
Ok "Visual C++ runtime (needed by torch)"

# ---------------------------------------------------------------- 3
Step "3. Virtual environment and requirements"
if (Test-Path $venv) {
    # A venv built on Admin's personal Python cannot be used by the Operator
    $cfgText = Get-Content (Join-Path $venv "pyvenv.cfg") -Raw -ErrorAction SilentlyContinue
    $act = Get-Content (Join-Path $venv "Scripts\activate.bat") -Raw -ErrorAction SilentlyContinue
    $moved = $act -notmatch [regex]::Escape($venv)
    if ($RecreateVenv -or $moved -or $cfgText -notmatch [regex]::Escape((Split-Path $sysPy)) -or $cfgText -notmatch "3\.12\.0") {
        Warn "removing old venv"
        Remove-Item $venv -Recurse -Force
    }
}
if (-not (Test-Path $venvPy)) { Run $sysPy @("-m", "venv", $venv) }
Run $venvPy @("-m", "pip", "install", "--upgrade", "pip")
if ($TorchIndexUrl) { Run $venvPy @("-m", "pip", "install", "torch", "torchvision", "--index-url", $TorchIndexUrl) }
Run $venvPy @("-m", "pip", "install", "-r", (Join-Path $Root "requirements.txt"))
Run $venvPy @("-m", "pip", "install", "pillow", "pyserial")
Ok "packages installed"

do {
    $p1 = Read-Host "Password for '$User' (not empty)" -AsSecureString
    $p2 = Read-Host "Type it again" -AsSecureString

    $plain = [System.Net.NetworkCredential]::new("", $p1).Password
    $confirm = [System.Net.NetworkCredential]::new("", $p2).Password

    $valid = ($p1.Length -gt 0) -and ($plain -ceq $confirm)

    if (-not $valid) {
        Write-Host "Password empty or not matching. Try again." -ForegroundColor Yellow
    }
} until ($valid)

Remove-Variable confirm
if (Get-LocalUser -Name $User -ErrorAction SilentlyContinue) {
    Set-LocalUser -Name $User -Password $p1 -PasswordNeverExpires $true
    Enable-LocalUser -Name $User
} else {
    New-LocalUser -Name $User -Password $p1 -FullName "Kiosk Operator" -PasswordNeverExpires -AccountNeverExpires | Out-Null
}
Add-LocalGroupMember -SID "S-1-5-32-545" -Member $User -ErrorAction SilentlyContinue
Remove-LocalGroupMember -SID "S-1-5-32-544" -Member $User -ErrorAction SilentlyContinue
$sid = (Get-LocalUser -Name $User).SID.Value
Ok "$User is a standard (non-admin) user"

# first run as the user creates the Windows profile
$cred = New-Object System.Management.Automation.PSCredential("$env:COMPUTERNAME\$User", $p1)
Start-Process cmd.exe -ArgumentList "/c exit" -Credential $cred -LoadUserProfile -WorkingDirectory $env:SystemRoot -WindowStyle Hidden -Wait
Ok "profile created"

Run "icacls.exe" @($Root, "/grant", "${User}:(OI)(CI)M", "/C", "/Q")
Ok "$User can write to $Root"

# ---------------------------------------------------------------- 5
Step "5. Auto-login"
Set-ItemProperty $wl -Name AutoAdminLogon    -Value "1"
Set-ItemProperty $wl -Name DefaultUserName   -Value $User
Set-ItemProperty $wl -Name DefaultDomainName -Value $env:COMPUTERNAME
Set-ItemProperty $wl -Name DefaultPassword   -Value $plain
foreach ($n in "AutoLogonCount", "ForceAutoLogon", "AutoLogonSID") {
    Remove-ItemProperty $wl -Name $n -ErrorAction SilentlyContinue
}
$pl = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\PasswordLess\Device"
Ensure-Key $pl
Set-ItemProperty $pl -Name DevicePasswordLessBuildVersion -Value 0 -Type DWord
Set-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System" -Name DisableCAD -Value 1 -Type DWord
$plain = $null
Ok "auto-login set for $User"

# ---------------------------------------------------------------- 6
Step "6. Kiosk shell (only for $User) and power settings"
# Admin keeps the normal Windows desktop
Set-ItemProperty $wl -Name Shell -Value "explorer.exe"
$shell = "`"$venvPyw`" `"$launcher`""
Edit-UserHive $sid {
    param($k)
    Ensure-Key $k
    Set-ItemProperty $k -Name Shell -Value $shell -Type String
}
Ok "shell for $User = $shell"

$oobe = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\OOBE"
Ensure-Key $oobe
Set-ItemProperty $oobe -Name DisablePrivacyExperience -Value 1 -Type DWord
Set-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System" -Name EnableFirstLogonAnimation -Value 0 -Type DWord
foreach ($s in "monitor-timeout-ac", "standby-timeout-ac", "hibernate-timeout-ac") { & powercfg.exe /change $s 0 }
Remove-Item (Join-Path $Root "maintenance.flag") -ErrorAction SilentlyContinue
Ok "screen and sleep never turn off"

# ---------------------------------------------------------------- 7
Step "7. Test as $User (no window, backend not started)"
$probe = Join-Path $Root "launcher\operator_probe.py"
$out   = Join-Path $Root "logs\operator_probe.txt"
if (Test-Path $probe) {
    Remove-Item $out -ErrorAction SilentlyContinue
    Start-Process $venvPy -ArgumentList "`"$probe`"", "`"$Root`"" -Credential $cred -LoadUserProfile `
        -WorkingDirectory $env:SystemRoot -WindowStyle Hidden -Wait
    if (-not (Test-Path $out)) { Fail "$User could not run the venv Python" }
    Get-Content $out | ForEach-Object {
        if ($_ -like "*FAIL*") { Write-Host "   $_" -ForegroundColor Red } else { Write-Host "   $_" }
    }
} else { Warn "operator_probe.py not found - test skipped" }

Write-Host ""
Write-Host "Setup finished. Fix any red FAIL lines, then restart the PC." -ForegroundColor Cyan
