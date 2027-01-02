# SPDX-FileCopyrightText: Florian Wilhelm
# SPDX-License-Identifier: MIT

# The installation's last step, at the first logon: a Windows that logs on by itself and runs the
# logon.ps1 of whatever CD is in it. What a start does is on that CD, so it needs no new base.

$ErrorActionPreference = "Stop"
$com = [System.IO.Ports.SerialPort]::new("COM1")
$com.Open()
trap { $com.WriteLine("failed: user.ps1: $_ (line $($_.InvocationInfo.ScriptLineNumber))"); $com.Close(); exit 1 }

# The host's time zone has an IANA name; Windows' own ICU knows what it calls that one.
Add-Type -Namespace Native -Name Icu -MemberDefinition @'
[DllImport("icu.dll", CharSet = CharSet.Unicode, CallingConvention = CallingConvention.Cdecl)]
public static extern int ucal_getWindowsTimeZoneID(string id, int len, System.Text.StringBuilder winid, int capacity, out int status);
'@
$zone = (Get-Content "$PSScriptRoot\timezone.txt").Trim()
$name = [System.Text.StringBuilder]::new(128)
$status = 0
[Native.Icu]::ucal_getWindowsTimeZoneID($zone, $zone.Length, $name, $name.Capacity, [ref] $status) | Out-Null
if ($status -le 0 -and $name.Length -gt 0) { Set-TimeZone -Id $name.ToString() }
else { $com.WriteLine("no Windows time zone for $zone, keeping $((Get-TimeZone).Id)") }

$com.WriteLine("installing the guest tools")
$setup = "$PSScriptRoot\guest-tools.exe"
$done = Start-Process $setup -ArgumentList "/install /quiet /norestart" -Wait -PassThru
if ($done.ExitCode -notin 0, 3010) { throw "the guest tools' installer ended with $($done.ExitCode)" }

$winlogon = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
Set-ItemProperty $winlogon AutoAdminLogon "1"
Set-ItemProperty $winlogon DefaultUserName "user"
Set-ItemProperty $winlogon DefaultPassword ""
Remove-ItemProperty $winlogon AutoLogonCount -ErrorAction SilentlyContinue
powercfg /change monitor-timeout-ac 0
powercfg /change standby-timeout-ac 0
powercfg /hibernate off

Set-Content C:\windows-vm\logon.ps1 @'
foreach ($drive in [System.IO.DriveInfo]::GetDrives()) {
    $script = Join-Path $drive.Name "logon.ps1"
    if ($drive.DriveType -eq "CDRom" -and (Test-Path $script)) { & $script }
}
'@
# Through a script host, since PowerShell shows its console before it can hide it.
Set-Content C:\windows-vm\logon.vbs 'CreateObject("WScript.Shell").Run "powershell -NoProfile -ExecutionPolicy Bypass -File C:\windows-vm\logon.ps1", 0'
$action = New-ScheduledTaskAction -Execute wscript.exe -Argument C:\windows-vm\logon.vbs
$person = New-ScheduledTaskPrincipal -UserId user -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName windows-vm -Action $action -Principal $person -Settings $settings `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn) | Out-Null

# What setup leaves behind would be in every VM.
Remove-Item "C:\Users\Public\Desktop\Microsoft Edge.lnk", "$HOME\Desktop\Microsoft Edge.lnk" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force C:\Windows\Panther\unattend.xml, C:\Windows.old -ErrorAction SilentlyContinue
Optimize-Volume -DriveLetter C -ReTrim

$com.WriteLine("finished")
$com.Close()
shutdown /s /t 0
