# SPDX-FileCopyrightText: Florian Wilhelm
# SPDX-License-Identifier: MIT

# Runs as SYSTEM during setup, before the user exists: everything that holds for the whole
# machine, and the defaults the user's profile is then created from. Uses supported policies
# wherever there is one. What it says over the serial port, windows-vm prints.

$ErrorActionPreference = "Stop"
$com = [System.IO.Ports.SerialPort]::new("COM1")
$com.Open()
# Setup restarts forever if this fails, so it never does; windows-vm gives up on "failed:".
trap { $com.WriteLine("failed: system.ps1: $_ (line $($_.InvocationInfo.ScriptLineNumber))"); $com.Close(); exit 0 }

function Set-Reg([string] $key, [string] $name, $value) {
    $type = if ($value -is [int]) { "REG_DWORD" } else { "REG_SZ" }
    reg.exe add $key /v $name /t $type /d "$value" /f | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "could not set $key $name" }
}

$policies = "HKLM\SOFTWARE\Policies\Microsoft"
$windows = "$policies\Windows"

$com.WriteLine("settings for the machine")
# Never activate, and never ask to.
Set-Reg "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SoftwareProtectionPlatform\Activation" Manual 1
Set-Reg "$policies\Windows NT\CurrentVersion\Software Protection Platform" NoGenTicket 1

# Advertising, suggestions and apps nobody asked for
Set-Reg "$windows\CloudContent" DisableWindowsConsumerFeatures 1
Set-Reg "$windows\CloudContent" DisableConsumerAccountStateContent 1
Set-Reg "$windows\CloudContent" DisableCloudOptimizedContent 1
Set-Reg "$windows\CloudContent" DisableSoftLanding 1
Set-Reg "$windows\AdvertisingInfo" DisabledByGroupPolicy 1
Set-Reg "$windows\Explorer" HideRecommendedSection 1
Set-Reg "$policies\WindowsStore" AutoDownload 2

# Telemetry. 0 is honoured by Education and Enterprise only.
Set-Reg "$windows\DataCollection" AllowTelemetry 0
Set-Reg "$windows\DataCollection" DoNotShowFeedbackNotifications 1
Set-Reg "$windows\System" EnableActivityFeed 0
Set-Reg "$windows\System" PublishUserActivities 0
Set-Reg "$windows\Windows Error Reporting" Disabled 1

# Cloud, assistants, news, games
Set-Reg "$windows\OneDrive" DisableFileSyncNGSC 1
Set-Reg "$windows\Windows Search" AllowCortana 0
Set-Reg "$windows\Windows Search" DisableWebSearch 1
Set-Reg "$windows\Windows Search" ConnectedSearchUseWeb 0
Set-Reg "$windows\Windows Search" EnableDynamicContentInWSB 0
Set-Reg "$windows\WindowsCopilot" TurnOffWindowsCopilot 1
Set-Reg "$windows\WindowsAI" DisableAIDataAnalysis 1
Set-Reg "$windows\WindowsAI" AllowRecallEnablement 0
Set-Reg "$windows\Windows Feeds" EnableFeeds 0
Set-Reg "$windows\Windows Chat" ChatIcon 3
Set-Reg "$policies\Dsh" AllowNewsAndInterests 0
Set-Reg "$windows\GameDVR" AllowGameDVR 0

# Updates: a base is replaced, not updated. Defender and SmartScreen stay as they are.
Set-Reg "$windows\WindowsUpdate\AU" NoAutoUpdate 1

# No questions after logging on, no lock screen, no encryption of a throwaway disk
Set-Reg "$windows\OOBE" DisablePrivacyExperience 1
Set-Reg "$windows\Personalization" NoLockScreen 1
Set-Reg "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System" EnableFirstLogonAnimation 0
Set-Reg "HKLM\SYSTEM\CurrentControlSet\Control\BitLocker" PreventDeviceEncryption 1
reg.exe add "HKLM\SYSTEM\CurrentControlSet\Control\Network\NewNetworkWindowOff" /f | Out-Null

# Edge stays, since parts of Windows and other programs use it, but keeps quiet.
Set-Reg "$policies\Edge" HideFirstRunExperience 1
Set-Reg "$policies\Edge" StartupBoostEnabled 0
Set-Reg "$policies\Edge" BackgroundModeEnabled 0
Set-Reg "$policies\Edge" DefaultBrowserSettingEnabled 0
Set-Reg "$policies\EdgeUpdate" CreateDesktopShortcutDefault 0
Set-Reg "$policies\EdgeUpdate" RemoveDesktopShortcutDefault 1

$com.WriteLine("removing preinstalled apps")
$unwanted = "Xbox|Gaming|Solitaire|Zune|Bing|SkypeApp|MicrosoftOfficeHub|OutlookForWindows|" +
    "windowscommunicationsapps|Teams|Copilot|549981C3F5F10|Clipchamp|Todos|PowerAutomate|" +
    "YourPhone|CrossDevice|People|GetHelp|Getstarted|FeedbackHub|MixedReality|3DViewer|" +
    "OneConnect|Wallet|Maps|DevHome|MicrosoftFamily|QuickAssist|LinkedIn|OneDriveSync|Office\.OneNote"
foreach ($app in Get-AppxProvisionedPackage -Online | Where-Object DisplayName -Match $unwanted) {
    try { Remove-AppxProvisionedPackage -Online -PackageName $app.PackageName | Out-Null }
    catch { $com.WriteLine("kept $($app.DisplayName): $_") }
}

$com.WriteLine("installing Firefox")
$setup = Join-Path $PSScriptRoot "firefox.exe"
$signature = Get-AuthenticodeSignature $setup
if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notmatch "O=Mozilla Corporation") {
    throw "the Firefox installer is not signed by Mozilla: $($signature.Status)"
}
$done = Start-Process $setup -ArgumentList "/S" -Wait -PassThru
if ($done.ExitCode -ne 0) { throw "the Firefox installer ended with $($done.ExitCode)" }
$firefox = "$env:ProgramFiles\Mozilla Firefox"
New-Item -ItemType Directory -Force "$firefox\distribution" | Out-Null
Copy-Item "$PSScriptRoot\policies.json" "$firefox\distribution\policies.json"

# The supported way to preset the default browser, for users that do not exist yet. The name ends in a hash of the install folder.
$url = (Get-ChildItem HKLM:\SOFTWARE\Classes | Where-Object PSChildName -Like "FirefoxURL-*")[0].PSChildName
$html = (Get-ChildItem HKLM:\SOFTWARE\Classes | Where-Object PSChildName -Like "FirefoxHTML-*")[0].PSChildName
New-Item -ItemType Directory -Force C:\windows-vm | Out-Null
$associations = foreach ($pair in @(".htm", $html), @(".html", $html), @("http", $url), @("https", $url)) {
    "  <Association Identifier=`"$($pair[0])`" ProgId=`"$($pair[1])`" ApplicationName=`"Firefox`" />"
}
Set-Content -Encoding UTF8 C:\windows-vm\associations.xml (@(
    '<?xml version="1.0" encoding="UTF-8"?>', "<DefaultAssociations>") + $associations + "</DefaultAssociations>")
dism.exe /Online /Import-DefaultAppAssociations:C:\windows-vm\associations.xml | Out-Null
if ($LASTEXITCODE -ne 0) { throw "could not preset the default browser" }

$com.WriteLine("defaults for the user")
# Firefox and Explorer in the taskbar, instead of Edge, Store and Mail
Copy-Item "$PSScriptRoot\taskbar.xml" `
    C:\Users\Default\AppData\Local\Microsoft\Windows\Shell\LayoutModification.xml

reg.exe load HKU\new C:\Users\Default\NTUSER.DAT | Out-Null
if ($LASTEXITCODE -ne 0) { throw "could not load the default user's registry" }
$user = "HKU\new\Software\Microsoft\Windows\CurrentVersion"
reg.exe query "$user\Run" /v OneDriveSetup *> $null
if ($LASTEXITCODE -eq 0) { reg.exe delete "$user\Run" /v OneDriveSetup /f | Out-Null }
foreach ($name in "ContentDeliveryAllowed", "FeatureManagementEnabled", "OemPreInstalledAppsEnabled",
    "PreInstalledAppsEnabled", "PreInstalledAppsEverEnabled", "SilentInstalledAppsEnabled",
    "SoftLandingEnabled", "SystemPaneSuggestionsEnabled", "SubscribedContent-310093Enabled",
    "SubscribedContent-338387Enabled", "SubscribedContent-338388Enabled", "SubscribedContent-338389Enabled",
    "SubscribedContent-338393Enabled", "SubscribedContent-353694Enabled", "SubscribedContent-353696Enabled") {
    Set-Reg "$user\ContentDeliveryManager" $name 0
}
Set-Reg "$user\UserProfileEngagement" ScoobeSystemSettingEnabled 0
Set-Reg "$user\AdvertisingInfo" Enabled 0
Set-Reg "$user\PushNotifications" ToastEnabled 0
Set-Reg "$user\Search" SearchboxTaskbarMode 0
Set-Reg "$user\Search" BingSearchEnabled 0
Set-Reg "$user\GameDVR" AppCaptureEnabled 0
Set-Reg "$user\Explorer\Advanced" HideFileExt 0
Set-Reg "$user\Explorer\Advanced" ShowTaskViewButton 0
Set-Reg "$user\Explorer\Advanced" ShowSyncProviderNotifications 0
Set-Reg "$user\Explorer\Advanced" Start_IrisRecommendations 0
Set-Reg "HKU\new\Software\Policies\Microsoft\Windows\CloudContent" DisableWindowsSpotlightFeatures 1
Set-Reg "HKU\new\Software\Policies\Microsoft\Windows\CloudContent" DisableTailoredExperiencesWithDiagnosticData 1
Set-Reg "HKU\new\Software\Policies\Microsoft\Windows\Explorer" DisableSearchBoxSuggestions 1
[gc]::Collect()
reg.exe unload HKU\new | Out-Null
if ($LASTEXITCODE -ne 0) { throw "could not unload the default user's registry" }

$com.WriteLine("setting up the user")
$com.Close()
exit 0
