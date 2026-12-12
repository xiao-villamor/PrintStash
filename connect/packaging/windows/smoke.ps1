#Requires -Version 5.1
#Requires -RunAsAdministrator
# Native SCM integration test for an empty, disposable Windows runner.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Binary)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$name = 'PrintStashConnect'
$root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'PrintStash Connect'
$lab = Join-Path $root 'lab'
$exe = Join-Path $root 'printstash-connect.exe'
$journal = Join-Path $lab 'receipts.db'
if ((Test-Path -LiteralPath $root) -or (Get-Service -Name $name -ErrorAction SilentlyContinue)) {
    throw 'Smoke testing requires a clean runner with no existing installation.'
}

function Read-Certificate {
    param([string]$Path)
    [Convert]::ToBase64String([IO.File]::ReadAllBytes($Path)).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

function Assert-ServiceAccess {
    param([string]$Path, [bool]$Writable)
    $rules = (Get-Acl -LiteralPath $Path).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
    $found = $false
    foreach ($rule in $rules) {
        $sid = $rule.IdentityReference.Value
        if ($sid -in @('S-1-5-18', 'S-1-5-32-544')) { continue }
        if ($sid -ne $serviceSid.Value) { throw "Unexpected principal $sid on $Path" }
        $writes = [bool]($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::WriteData)
        if ($writes -ne $Writable) { throw "Wrong service write permission on $Path" }
        $found = $true
    }
    if (-not $found) { throw "Missing service permissions on $Path" }
}

function Assert-UnpairedService {
    $record = Get-CimInstance -ClassName Win32_Service -Filter "Name='$name'"
    if ($record.StartName -ne 'NT AUTHORITY\LocalService') { throw 'Unexpected service account.' }
    $failed = $false
    try { Start-Service -Name $name } catch { $failed = $true }
    if (-not $failed) { throw 'The service accepted a missing device identity.' }
}

function Assert-OfflineService {
    Set-Service -Name $name -StartupType Automatic
    Start-Service -Name $name
    if ((Get-Item -LiteralPath $journal).Length -eq 0) { throw 'The service did not preserve the receipt journal.' }
    $locked = $false
    try {
        $exclusive = [IO.File]::Open((Join-Path $lab 'service.lock'), 'Open', 'ReadWrite', 'None')
        $exclusive.Dispose()
    } catch [IO.IOException] {
        $locked = $true
    }
    if (-not $locked) { throw 'The service did not acquire the lab lock.' }
    Restart-Service -Name $name
    if ((Get-Service -Name $name).Status -ne 'Running') { throw 'The service failed to restart.' }
}

function Assert-UninstalledService {
    & "$PSScriptRoot\uninstall.ps1"
    if ((Get-Service -Name $name -ErrorAction SilentlyContinue) -or (Test-Path -LiteralPath $exe)) {
        throw 'Service was not removed.'
    }
    if (-not (Test-Path -LiteralPath $journal)) { throw 'Uninstall discarded the receipt journal.' }
}

$config = [IO.Path]::GetTempFileName()
try {
    [IO.File]::WriteAllText($config, '{"printers":[]}')
    & "$PSScriptRoot\install.ps1" -Binary $Binary -Config $config -PrepareOnly
    $serviceSid = [Security.Principal.NTAccount]::new('NT SERVICE', $name).Translate(
        [Security.Principal.SecurityIdentifier]
    )
    Assert-ServiceAccess $exe $false
    Assert-ServiceAccess (Join-Path $root 'printers.json') $false
    Assert-ServiceAccess $lab $true
    Assert-UnpairedService
    & $exe prepare $lab
    if ($LASTEXITCODE -ne 0) { throw 'Failed to prepare the lab journal.' }

    # Use the CLI's disposable diagnostic certificate. No real gateway or
    # printer is contacted. The offline reconnect loop must remain stoppable.
    $fixture = Join-Path $root 'fixture'
    & $exe init $fixture
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create a diagnostic identity.' }
    $credentials = @{
        route = @{ direct = '127.0.0.1:1' }
        ca = Read-Certificate (Join-Path $fixture 'agent\ca.der')
        cert = Read-Certificate (Join-Path $fixture 'agent\agent.der')
    } | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $lab 'device.json'), $credentials)
    [IO.File]::Copy((Join-Path $fixture 'agent\identity.connect-key'), (Join-Path $lab 'device.connect-key'))
    Assert-OfflineService
    Assert-UninstalledService
} finally {
    if (Get-Service -Name $name -ErrorAction SilentlyContinue) { & "$PSScriptRoot\uninstall.ps1" }
    Remove-Item -LiteralPath $config -Force
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
