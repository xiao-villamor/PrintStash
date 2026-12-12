#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess) { throw 'Use 64-bit PowerShell.' }
$name = 'PrintStashConnect'
$root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'PrintStash Connect'
$exe = Join-Path $root 'printstash-connect.exe'
Set-Service -Name $name -StartupType Disabled
$record = Get-CimInstance -ClassName Win32_Service -Filter "Name='$name'"
$process = if ($record.ProcessId) { Get-Process -Id $record.ProcessId -ErrorAction SilentlyContinue }
Stop-Service -Name $name
# SCM can report Stopped while the dispatcher's process still maps the image.
if ($process -and -not $process.WaitForExit(15000)) { throw 'The service did not exit.' }
& "$env:SystemRoot\System32\sc.exe" delete $name
if ($LASTEXITCODE -ne 0) { throw "Service removal failed ($LASTEXITCODE)" }
Remove-Item -LiteralPath $exe
Write-Output "Configuration, credentials and receipts remain protected in $root. Revoke the device in PrintStash before retiring this lab."
