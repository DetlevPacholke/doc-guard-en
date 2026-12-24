# Starts the MCP server for an AI program. The access key is stored in the user profile, encrypted with Windows DPAPI,
# and can only be read with the same Windows account on this computer.
#   Save the key: .\mcp-start.ps1 -Save
param([switch]$Save, [string]$Name = 'default')
$ErrorActionPreference = 'Stop'
if ($Name -notmatch '^[\w-]{1,40}$') { throw 'Name: letters, digits, underscore and hyphen only.' }
$file = Join-Path $env:LOCALAPPDATA "doc-guard-en\mcp-$Name.xml"
if ($Save) {
    New-Item -ItemType Directory -Force (Split-Path $file) | Out-Null
    Read-Host 'Access key' -AsSecureString | Export-Clixml $file
    "Saved: $file"
    return
}
if (-not (Test-Path $file)) { [Console]::Error.WriteLine("No key saved. First run: mcp-start.ps1 -Save -Name $Name"); exit 1 }
$env:DOCGUARD_TOKEN = [Net.NetworkCredential]::new('', (Import-Clixml $file)).Password
$env:PYTHONPATH = $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\python.exe" -m docguard mcp
exit $LASTEXITCODE
