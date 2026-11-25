<#
  Makes the Operator user sign in AUTOMATICALLY at power-on and start the kiosk.

  Why: Windows 11 often refuses to auto-login an account with a BLANK password, so the PC stops at the
  sign-in screen (the log showed Admin signing in, Operator never did). This script gives Operator a
  password, stores it for auto-login, and tests the kiosk programs AS Operator.

  Run in an ADMINISTRATOR PowerShell:
      Set-ExecutionPolicy -Scope Process Bypass
      cd C:\Crusher\Jaw-Crusher-Monitor\launcher
      .\set_operator_autologon.ps1

  You type the password (hidden). It is never printed. Windows stores an auto-login password in the
  registry (normal for kiosks) - keep Operator a NON-admin account. This script removes Operator from
  Administrators if it was added.
#>
#requires -RunAsAdministrator
param(
    [string]$Root = "C:\Crusher\Jaw-Crusher-Monitor",
    [string]$User = "Operator"
)
$ErrorActionPreference = "Stop"
$Root = $Root.TrimEnd('\')
$wl = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
function Step($t) { Write-Host ""; Write-Host "== $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "   OK   $t" -ForegroundColor Green }
function Warn($t) { Write-Host "   WARN $t" -ForegroundColor Yellow }
function Bad($t)  { Write-Host "   FAIL $t" -ForegroundColor Red }
function Plain([securestring]$s) { (New-Object System.Net.NetworkCredential("", $s)).Password }

Step "1. Password for $User"
$p1 = Read-Host "New password for '$User' (not empty)" -AsSecureString
$p2 = Read-Host "Type it again" -AsSecureString
$plain = Plain $p1
if ([string]::IsNullOrEmpty($plain) -or $plain -ne (Plain $p2)) { Bad "empty or different - nothing changed. Run again."; return }

Step "2. Account"
$u = Get-LocalUser -Name $User -ErrorAction SilentlyContinue
if (-not $u) {
    New-LocalUser -Name $User -Password $p1 -FullName "Kiosk Operator" -PasswordNeverExpires -AccountNeverExpires -UserMayNotChangePassword | Out-Null
    Ok "created $User"
} else {
    Set-LocalUser -Name $User -Password $p1 -PasswordNeverExpires $true
    Enable-LocalUser -Name $User
    Ok "password set for existing $User"
}
Add-LocalGroupMember -SID "S-1-5-32-545" -Member $User -ErrorAction SilentlyContinue          # Users
Remove-LocalGroupMember -SID "S-1-5-32-544" -Member $User -ErrorAction SilentlyContinue       # NOT Administrators
Ok "$User is a standard (non-admin) user"

Step "3. Auto-login settings"
Set-ItemProperty $wl -Name AutoAdminLogon    -Value "1" -Type String
Set-ItemProperty $wl -Name DefaultUserName   -Value $User -Type String
Set-ItemProperty $wl -Name DefaultDomainName -Value $env:COMPUTERNAME -Type String
Set-ItemProperty $wl -Name DefaultPassword   -Value $plain -Type String
foreach ($n in "AutoLogonCount", "ForceAutoLogon", "AutoLogonSID") { Remove-ItemProperty $wl -Name $n -ErrorAction SilentlyContinue }
# "Require Windows Hello sign-in" setting blocks auto-login on some builds
$pl = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\PasswordLess\Device"
New-Item -Path $pl -Force | Out-Null
Set-ItemProperty $pl -Name DevicePasswordLessBuildVersion -Value 0 -Type DWord
# no Ctrl+Alt+Del screen before sign-in
$sys = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
Set-ItemProperty $sys -Name DisableCAD -Value 1 -Type DWord
Ok "AutoAdminLogon=1, user=$User, domain=$env:COMPUTERNAME"

Step "4. Kiosk shell and files"
$shell = (Get-ItemProperty $wl).Shell
if ($shell -like "*launcher.py*") { Ok "Shell = launcher" } else { Bad "Shell is '$shell' - run setup_kiosk.ps1 first" }
Remove-Item (Join-Path $Root "maintenance.flag") -ErrorAction SilentlyContinue
icacls "$Root" /grant "${User}:(OI)(CI)M" /C /Q | Out-Null
Ok "$User may write to $Root (logs, database, browser profile)"

Step "5. Test as $User (hidden, no window)"
$venvPy = Join-Path $Root "venv\Scripts\python.exe"
$probe  = Join-Path $Root "launcher\operator_probe.py"
$out    = Join-Path $Root "logs\operator_probe.txt"
if (-not (Test-Path $probe)) { Warn "operator_probe.py not found - skipping test" }
else {
    Remove-Item $out -ErrorAction SilentlyContinue
    $cred = New-Object System.Management.Automation.PSCredential("$env:COMPUTERNAME\$User", $p1)
    try {
        Start-Process -FilePath $venvPy -ArgumentList "`"$probe`"", "`"$Root`"" -Credential $cred -LoadUserProfile `
            -WorkingDirectory $env:SystemRoot -WindowStyle Hidden -Wait
    } catch { Bad "could not start a process as $User : $($_.Exception.Message)" }
    if (Test-Path $out) {
        Get-Content $out | ForEach-Object { if ($_ -like "*FAIL*") { Write-Host "   $_" -ForegroundColor Red } else { Write-Host "   $_" } }
    } else { Bad "no probe output - $User could not run the venv Python" }
}
$plain = $null

Write-Host ""
Write-Host "Done. RESTART the PC (do not hold Shift). Expected: auto-login $User -> splash -> app." -ForegroundColor Cyan
