# Parse using the exact Windows PowerShell 5.1 engine that drives the native
# Shell dialog. Suppress source text and source paths from parse diagnostics.
$ErrorActionPreference='Stop'
$tokens=$null
$errors=$null
$script=Join-Path $PSScriptRoot 'hosted_select_service_backup_folder.ps1'
$null=[System.Management.Automation.Language.Parser]::ParseFile($script,[ref]$tokens,[ref]$errors)
$categories=@($errors | ForEach-Object { @{ id=$_.ErrorId; line=$_.Extent.StartLineNumber } })
@{ powershell_major=$PSVersionTable.PSVersion.Major; parser_error_count=$categories.Count; errors=$categories } | ConvertTo-Json -Compress
if ($categories.Count -gt 0) { exit 1 }
