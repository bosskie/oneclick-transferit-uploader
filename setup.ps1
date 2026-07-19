#Requires -Version 5.1
<#
  setup.ps1
  Interactive installer for the "Zip & Upload to Transferit -> Discord"
  right-click context menu tool. No admin rights required (installs
  per-user under HKCU).
#>

$ErrorActionPreference = "Stop"

function Section($t) {
    Write-Host ""
    Write-Host "==== $t ====" -ForegroundColor Cyan
}
function Ok($t)   { Write-Host $t -ForegroundColor Green }
function Warn($t) { Write-Host $t -ForegroundColor Yellow }
function Err($t)  { Write-Host $t -ForegroundColor Red }

Write-Host "Transferit Zip & Upload to Discord - Setup" -ForegroundColor Green
Write-Host "-------------------------------------------"

$PackageRoot = $PSScriptRoot
$SrcDir = Join-Path $PackageRoot "src"
$PayloadScript = Join-Path $SrcDir "zip_upload_discord.py"

if (-not (Test-Path $PayloadScript)) {
    Err "Could not find src\zip_upload_discord.py next to this script."
    Err "Make sure you extracted the FULL zip, not just setup.bat / setup.ps1."
    return
}

# ------------------------------------------------------------------
# 1. Find Python 3.11+
# ------------------------------------------------------------------
Section "Checking for Python"

function Get-WorkingPython {
    foreach ($cmd in @("python", "python3", "py")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        try {
            $verOut = & $cmd -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>$null
            if ($verOut) {
                $parts = $verOut.Trim() -split '\.'
                if ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11) {
                    return (Get-Command $cmd).Source
                }
            }
        } catch { continue }
    }
    return $null
}

$PythonExe = Get-WorkingPython

if (-not $PythonExe) {
    Warn "Python 3.11+ was not found on this system."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        $ans = Read-Host "Install Python automatically via winget now? (Y/n)"
        if ($ans -eq "" -or $ans -match '^[Yy]') {
            winget install -e --id Python.Python.3.12 --source winget
            Warn "Python was just installed. Close this window, open a NEW terminal, and run setup.bat again."
            return
        }
    }
    Err "Please install Python 3.11+ from https://python.org/downloads"
    Err "IMPORTANT: check 'Add python.exe to PATH' during install, then re-run setup.bat."
    return
}

Ok "Found Python: $PythonExe"

$PythonDir = Split-Path $PythonExe -Parent
$PythonwExe = Join-Path $PythonDir "pythonw.exe"
if (-not (Test-Path $PythonwExe)) {
    Warn "pythonw.exe not found next to python.exe - falling back to python.exe for silent mode."
    $PythonwExe = $PythonExe
}

# ------------------------------------------------------------------
# 2. Install required packages
# ------------------------------------------------------------------
Section "Installing required Python packages"
& $PythonExe -m pip install --upgrade pip --quiet
& $PythonExe -m pip install "transferit-py[cli]" httpx windows-toasts
if ($LASTEXITCODE -ne 0) {
    Err "pip install failed. See the errors above."
    return
}
Ok "Packages installed."

# ------------------------------------------------------------------
# 3. Ask install location
# ------------------------------------------------------------------
Section "Install location"
$DefaultInstallDir = "C:\Tools\TransferitUploader"
$InstallDir = Read-Host "Where should the backend files live? [Enter for default: $DefaultInstallDir]"
if ([string]::IsNullOrWhiteSpace($InstallDir)) { $InstallDir = $DefaultInstallDir }

if (-not (Test-Path $InstallDir)) {
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
}
Copy-Item -Path $PayloadScript -Destination $InstallDir -Force
$ScriptPath = Join-Path $InstallDir "zip_upload_discord.py"
Ok "Installed to: $InstallDir"

# ------------------------------------------------------------------
# 4. Discord + upload settings
# ------------------------------------------------------------------
Section "Discord configuration"
Write-Host "In Discord: Server Settings -> Integrations -> Webhooks -> New Webhook -> Copy URL"
$WebhookUrl = Read-Host "Paste your Discord webhook URL"
while ([string]::IsNullOrWhiteSpace($WebhookUrl)) {
    Warn "A webhook URL is required to receive links."
    $WebhookUrl = Read-Host "Paste your Discord webhook URL"
}

$SenderEmail = Read-Host "Sender email shown on transfer.it links [Enter for default: me@example.com]"
if ([string]::IsNullOrWhiteSpace($SenderEmail)) { $SenderEmail = "me@example.com" }

$ExpiryInput = Read-Host "Link expiry - e.g. 7d, 30d, 1y [Enter for default: 7d]"
if ([string]::IsNullOrWhiteSpace($ExpiryInput)) { $ExpiryInput = "7d" }

$delAns = Read-Host "Delete the original file/folder after a successful upload? (Y/n)"
$DeleteSource = -not ($delAns -match '^[Nn]')

Write-Host ""
Write-Host "Progress is shown via Windows notifications (Action Center, near the clock)."
Write-Host "The final 'done' notification can stay visible for:"
Write-Host "  1) Short  (~5 seconds)  [default]"
Write-Host "  2) Long   (~25 seconds)"
$ToastAns = Read-Host "Choose 1 or 2"
$ToastDuration = if ($ToastAns -eq "2") { "long" } else { "short" }

$config = [ordered]@{
    discord_webhook_url        = $WebhookUrl
    sender_email                = $SenderEmail
    expiry                       = $ExpiryInput
    delete_zip_after_upload     = $true
    delete_source_after_upload  = $DeleteSource
    zip_output_dir               = $env:TEMP
    toast_duration               = $ToastDuration
}
$configPath = Join-Path $InstallDir "config.json"
$configJson = $config | ConvertTo-Json
[System.IO.File]::WriteAllText($configPath, $configJson, (New-Object System.Text.UTF8Encoding($false)))
Ok "Config written to: $configPath"

# ------------------------------------------------------------------
# 5. Generate launcher scripts (paths baked in, no PATH dependency)
#    Built as plain string arrays joined with CRLF -- avoids here-string
#    parsing pitfalls entirely.
# ------------------------------------------------------------------
Section "Generating launchers"

$NL = "`r`n"

$vbsLines = @(
    'Dim objShell, targetFolder, cmd, q',
    'Set objShell = CreateObject("WScript.Shell")',
    'q = Chr(34)',
    'If WScript.Arguments.Count > 0 Then',
    '    targetFolder = WScript.Arguments(0)',
    'Else',
    '    targetFolder = objShell.CurrentDirectory',
    'End If',
    ('cmd = q & "' + $PythonwExe + '" & q & " " & q & "' + $ScriptPath + '" & q & " " & q & targetFolder & q'),
    'objShell.Run cmd, 0, False'
)
$VbsPath = Join-Path $InstallDir "run_silent.vbs"
Set-Content -Path $VbsPath -Value ($vbsLines -join $NL) -Encoding ASCII

$batLines = @(
    '@echo off',
    'setlocal',
    'set "TARGET=%~1"',
    'if "%TARGET%"=="" set "TARGET=%CD%"',
    'title Zip ^& Upload to Transferit',
    'echo Target folder: %TARGET%',
    'echo.',
    ('"' + $PythonExe + '" "' + $ScriptPath + '" "%TARGET%"'),
    'echo.',
    'echo Done. Closing...',
    'timeout /t 2 >nul'
)
$BatPath = Join-Path $InstallDir "run_upload_debug.bat"
Set-Content -Path $BatPath -Value ($batLines -join $NL) -Encoding ASCII

# --- Single-item launchers: right-click directly on one file/folder ---
$vbsItemLines = @(
    'Dim objShell, targetItem, cmd, q',
    'Set objShell = CreateObject("WScript.Shell")',
    'q = Chr(34)',
    'If WScript.Arguments.Count > 0 Then',
    '    targetItem = WScript.Arguments(0)',
    'Else',
    '    WScript.Quit',
    'End If',
    ('cmd = q & "' + $PythonwExe + '" & q & " " & q & "' + $ScriptPath + '" & q & " --item " & q & targetItem & q'),
    'objShell.Run cmd, 0, False'
)
$VbsItemPath = Join-Path $InstallDir "run_silent_item.vbs"
Set-Content -Path $VbsItemPath -Value ($vbsItemLines -join $NL) -Encoding ASCII

$batItemLines = @(
    '@echo off',
    'setlocal',
    'set "TARGET=%~1"',
    'if "%TARGET%"=="" (',
    '    echo No file or folder was passed in.',
    '    pause',
    '    exit /b 1',
    ')',
    'title Zip ^& Upload to Transferit',
    'echo Target: %TARGET%',
    'echo.',
    ('"' + $PythonExe + '" "' + $ScriptPath + '" --item "%TARGET%"'),
    'echo.',
    'echo Done. Closing...',
    'timeout /t 2 >nul'
)
$BatItemPath = Join-Path $InstallDir "run_upload_item_debug.bat"
Set-Content -Path $BatItemPath -Value ($batItemLines -join $NL) -Encoding ASCII

Ok "Launchers written."

# ------------------------------------------------------------------
# 6. Install right-click context menu (per-user, no admin needed)
#    Uses the .NET Microsoft.Win32.Registry API directly rather than
#    PowerShell's HKCU: provider -- the provider treats a literal "*"
#    in a path as a WILDCARD and tries to expand it against every
#    ProgID under Classes (tens of thousands of keys), which hangs.
#    The .NET API has no wildcard semantics: "*" is just a key name.
# ------------------------------------------------------------------
Section "Installing right-click context menu"

function Install-ContextMenuEntry {
    param(
        [string]$RelativePath,
        [string]$Label,
        [string]$IconValue,
        [string]$CommandLine
    )
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($RelativePath)
    $key.SetValue("", $Label)
    $key.SetValue("Icon", $IconValue)
    $cmdKey = $key.CreateSubKey("command")
    $cmdKey.SetValue("", $CommandLine)
    $cmdKey.Close()
    $key.Close()
}

$IconValue = "C:\Windows\System32\shell32.dll,-16766"

# Right-click EMPTY SPACE inside a folder -> bulk mode, processes every top-level item inside it
Install-ContextMenuEntry "Software\Classes\Directory\Background\shell\ZipUploadTransferit" "Zip && Upload to Transferit (this folder's contents)" $IconValue ('wscript.exe "' + $VbsPath + '" "%V"')

# Right-click ON a specific folder -> single-item mode, uploads just that folder
Install-ContextMenuEntry "Software\Classes\Directory\shell\ZipUploadTransferit" "Zip && Upload to Transferit" $IconValue ('wscript.exe "' + $VbsItemPath + '" "%1"')

# Right-click ON a specific file -> single-item mode, uploads just that file
Install-ContextMenuEntry "Software\Classes\*\shell\ZipUploadTransferit" "Zip && Upload to Transferit" $IconValue ('wscript.exe "' + $VbsItemPath + '" "%1"')

Ok "Context menu installed (per-user, no admin required) — one option per location."

# ------------------------------------------------------------------
# 7. Generate uninstaller inside the install folder
# ------------------------------------------------------------------
Section "Writing uninstaller"

$uninstallLines = @(
    '$ErrorActionPreference = "Stop"',
    'Write-Host "Removing Transferit Uploader context menu..." -ForegroundColor Cyan',
    '',
    '$relPaths = @(',
    '    "Software\Classes\Directory\Background\shell\ZipUploadTransferit",',
    '    "Software\Classes\Directory\Background\shell\ZipUploadTransferitDebug",',
    '    "Software\Classes\Directory\shell\ZipUploadTransferit",',
    '    "Software\Classes\Directory\shell\ZipUploadTransferitDebug",',
    '    "Software\Classes\*\shell\ZipUploadTransferit",',
    '    "Software\Classes\*\shell\ZipUploadTransferitDebug"',
    ')',
    'foreach ($p in $relPaths) {',
    '    try { [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($p, $false) } catch {}',
    '}',
    'Write-Host "Context menu removed." -ForegroundColor Green',
    '',
    ('$ans = Read-Host "Also delete the installed files at ' + $InstallDir + ' (including config)? (y/N)"'),
    'if ($ans -match "^[Yy]") {',
    '    Set-Location $env:TEMP',
    ('    Remove-Item -Path "' + $InstallDir + '" -Recurse -Force'),
    ('    Write-Host "Deleted ' + $InstallDir + '" -ForegroundColor Green'),
    '} else {',
    ('    Write-Host "Left files in place at ' + $InstallDir + '" -ForegroundColor Yellow'),
    '}'
)
$UninstallPs1 = Join-Path $InstallDir "uninstall.ps1"
Set-Content -Path $UninstallPs1 -Value ($uninstallLines -join $NL) -Encoding UTF8

$uninstallBatLines = @(
    '@echo off',
    'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1"',
    'pause'
)
$UninstallBat = Join-Path $InstallDir "uninstall.bat"
Set-Content -Path $UninstallBat -Value ($uninstallBatLines -join $NL) -Encoding ASCII

Ok "Uninstaller written to: $UninstallBat"

# ------------------------------------------------------------------
# Done
# ------------------------------------------------------------------
Section "All done"
Write-Host "Installed to:      $InstallDir"
Write-Host "Config file:       $configPath"
Write-Host "To uninstall:      run uninstall.bat inside that folder"
Write-Host ""
Ok "Right-click inside any folder and choose 'Zip & Upload to Transferit'."
