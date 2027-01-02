# SPDX-FileCopyrightText: Florian Wilhelm
# SPDX-License-Identifier: MIT

# On the CD of a start with --in or --out: copies what was handed in to the desktop, links the
# disk whose files go back to the host, and runs the logon.ps1 that was handed in, if there is one.

$ErrorActionPreference = "Stop"
$com = [System.IO.Ports.SerialPort]::new("COM1")
$com.Open()
try {
    while (-not (Get-Process explorer -ErrorAction SilentlyContinue)) { Start-Sleep -Milliseconds 200 }
    $desktop = [Environment]::GetFolderPath("Desktop")
    $arguments = @{}
    $volume = Get-Volume | Where-Object FileSystemLabel -EQ "OUT"
    if ($volume) {
        $arguments.Out = "$($volume.DriveLetter):\"
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut("$desktop\out.lnk")
        $link.TargetPath = $arguments.Out
        $link.Save()
    }
    if (Test-Path "$PSScriptRoot\in") {
        Copy-Item -Recurse -Force "$PSScriptRoot\in" $desktop
        Get-ChildItem -Recurse -File "$desktop\in" | ForEach-Object { $_.IsReadOnly = $false }
        if (Test-Path "$desktop\in\logon.ps1") {
            & "$desktop\in\logon.ps1" @arguments *>&1 | ForEach-Object { $com.WriteLine("$_") }
        }
    }
    $com.WriteLine("finished")
} catch {
    $com.WriteLine("failed: $_ $($_.ScriptStackTrace)")
}
$com.Close()
