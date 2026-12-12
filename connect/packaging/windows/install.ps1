#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding(DefaultParameterSetName = 'Pair')]
param(
    [Parameter(Mandatory)][string]$Binary,
    [Parameter(Mandatory)][string]$Config,
    [Parameter(ParameterSetName = 'Pair')][string]$InvitationFile,
    [Parameter(ParameterSetName = 'Prepare')][switch]$PrepareOnly
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$name = 'PrintStashConnect'
$root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'PrintStash Connect'
$lab = Join-Path $root 'lab'
$exe = Join-Path $root 'printstash-connect.exe'
$settings = Join-Path $root 'printers.json'

function Invoke-ServiceConfiguration {
    param([string[]]$Arguments)
    & "$env:SystemRoot\System32\sc.exe" @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Service configuration failed ($LASTEXITCODE)" }
}

function Set-AgentPermissions {
    param([string]$Path, [System.Security.AccessControl.FileSystemRights]$Rights)
    $acl = [System.Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @('S-1-5-18', 'S-1-5-32-544', $serviceSid.Value)) {
        $principal = [System.Security.Principal.SecurityIdentifier]::new($sid)
        $access = if ($sid -eq $serviceSid.Value) { $Rights } else { 'FullControl' }
        $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
            $principal, $access, 'ContainerInherit, ObjectInherit', 'None', 'Allow'
        ))
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

if (Get-Service -Name $name -ErrorAction SilentlyContinue) {
    throw 'Uninstall the existing service before upgrading. Pairing and receipts are retained.'
}
if (-not [Environment]::Is64BitProcess) { throw 'Use 64-bit PowerShell.' }
$binaryPath = (Get-Item -LiteralPath $Binary).FullName
$configPath = (Get-Item -LiteralPath $Config).FullName
foreach ($path in @($root, $lab)) {
    if (Test-Path -LiteralPath $path) {
        $item = Get-Item -LiteralPath $path -Force
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unsafe installation path $path"
        }
    } else {
        New-Item -ItemType Directory -Path $path | Out-Null
    }
}

# The disabled service has no runnable image until the account and per-service
# ACLs are established. Only this service receives the writable lab SID.
$image = '"{0}" service "{1}" --config "{2}"' -f $exe, $lab, $settings
New-Service -Name $name -DisplayName 'PrintStash Connect' -BinaryPathName $image -StartupType Disabled | Out-Null
try {
    Invoke-ServiceConfiguration @('config', $name, 'obj=', 'NT AUTHORITY\LocalService')
    Invoke-ServiceConfiguration @('sidtype', $name, 'unrestricted')
    Invoke-ServiceConfiguration @('privs', $name, 'SeChangeNotifyPrivilege')
    $serviceSid = [System.Security.Principal.NTAccount]::new('NT SERVICE', $name).Translate(
        [System.Security.Principal.SecurityIdentifier]
    )
    Set-AgentPermissions $root ReadAndExecute
    Set-AgentPermissions $lab Modify
    if ($binaryPath -ne $exe) { [IO.File]::Copy($binaryPath, $exe, $true) }
    if ($configPath -ne $settings) { [IO.File]::Copy($configPath, $settings, $true) }
    & $exe doctor --config $settings
    if ($LASTEXITCODE -ne 0) { throw 'Invalid printer configuration.' }
    Invoke-ServiceConfiguration @('failure', $name, 'reset=', '86400', 'actions=', 'restart/10000/restart/30000/restart/120000')
    if ($PrepareOnly) {
        Set-Service -Name $name -StartupType Manual
        Write-Output "Prepared $name. Pair the agent in $lab before enabling automatic startup."
        return
    }
    if (-not (Test-Path -LiteralPath (Join-Path $lab 'device.json'))) {
        if ($InvitationFile) {
            & $exe pair $lab --invitation $InvitationFile
        } else {
            & $exe pair $lab
        }
        if ($LASTEXITCODE -ne 0) { throw 'Pairing failed.' }
    } elseif ($InvitationFile) {
        throw 'This lab is already paired. Revoke and unpair the old device before pairing again.'
    }
    Set-Service -Name $name -StartupType Automatic
    Start-Service -Name $name
} catch {
    Invoke-ServiceConfiguration @('delete', $name)
    throw
}
