[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][int]$ParentProcessId,
    [Parameter(Mandatory = $true)][string]$TargetExe,
    [Parameter(Mandatory = $true)][string]$StagedExe,
    [Parameter(Mandatory = $true)][string]$ExpectedSha256,
    [Parameter(Mandatory = $true)][string]$LogPath,
    [bool]$RestartAfterUpdate = $false
)

$ErrorActionPreference = 'Stop'

function Write-UpdateLog([string]$Message) {
    try {
        $directory = Split-Path -Parent $LogPath
        if ($directory) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
        Add-Content -LiteralPath $LogPath -Value ("{0}  {1}" -f (Get-Date -Format o), $Message) -Encoding UTF8
    } catch { }
}

$target = [System.IO.Path]::GetFullPath($TargetExe)
$staged = [System.IO.Path]::GetFullPath($StagedExe)
$targetDirectory = [System.IO.Path]::GetDirectoryName($target)
$stagedDirectory = [System.IO.Path]::GetDirectoryName($staged)
$backup = $target + '.previous'
$dataDirectory = Split-Path -Parent $LogPath
$pendingMetadata = Join-Path $dataDirectory 'pending-update.json'
$updateMutex = $null
$ownsUpdateMutex = $false

try {
    # Keep the normal launcher from starting while the executable is being swapped.
    $updateMutex = [System.Threading.Mutex]::new($false, 'Local\PressPlayAnimeMediaStudio_Update')
    try {
        $ownsUpdateMutex = $updateMutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        # WaitOne grants ownership when it reports that the previous owner died.
        $ownsUpdateMutex = $true
    }
    if (-not $ownsUpdateMutex) {
        Write-UpdateLog 'Another desktop update helper already owns the update lock; leaving the staged update untouched.'
        return
    }

    if (-not [string]::Equals($targetDirectory, $stagedDirectory, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw 'The staged update must be in the same folder as the application executable.'
    }
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw 'The currently installed executable could not be found.' }
    if (-not (Test-Path -LiteralPath $staged -PathType Leaf)) { throw 'The staged update file could not be found.' }
    if ($ExpectedSha256 -notmatch '^[A-Fa-f0-9]{64}$') { throw 'The expected SHA-256 digest is invalid.' }

    Write-UpdateLog "Verified update helper started for $target; waiting for launcher PID $ParentProcessId to exit."
    while (Get-Process -Id $ParentProcessId -ErrorAction SilentlyContinue) {
        Start-Sleep -Milliseconds 750
    }

    $actualHash = (Get-FileHash -LiteralPath $staged -Algorithm SHA256).Hash
    if (-not [string]::Equals($actualHash, $ExpectedSha256, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw 'The staged update no longer matches its verified SHA-256 digest.'
    }

    if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Force }
    Move-Item -LiteralPath $target -Destination $backup
    try {
        Move-Item -LiteralPath $staged -Destination $target
    } catch {
        if (-not (Test-Path -LiteralPath $target) -and (Test-Path -LiteralPath $backup)) {
            Move-Item -LiteralPath $backup -Destination $target
        }
        throw
    }

    Remove-Item -LiteralPath $pendingMetadata -Force -ErrorAction SilentlyContinue
    Write-UpdateLog 'Update installed successfully. The new version will be used the next time the app is opened.'
    if ($RestartAfterUpdate) {
        Write-UpdateLog 'Restarting the application after recovery of a previously staged update.'
        Start-Process -FilePath $target -WorkingDirectory $targetDirectory
    }
} catch {
    Write-UpdateLog ("Update failed: " + $_.Exception.Message)
    if ($ownsUpdateMutex) {
        if (-not (Test-Path -LiteralPath $target) -and (Test-Path -LiteralPath $backup)) {
            try { Move-Item -LiteralPath $backup -Destination $target -Force; Write-UpdateLog 'Restored the previous executable.' } catch { Write-UpdateLog ("Rollback failed: " + $_.Exception.Message) }
        }
        # Let the next launch retry after an install failure.
        Remove-Item -LiteralPath $pendingMetadata -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $dataDirectory 'update-check.json') -Force -ErrorAction SilentlyContinue
        if ($RestartAfterUpdate -and (Test-Path -LiteralPath $target -PathType Leaf)) {
            try { Start-Process -FilePath $target -WorkingDirectory $targetDirectory } catch { Write-UpdateLog ("Could not restart the previous version: " + $_.Exception.Message) }
        }
    }
    exit 1
} finally {
    if ($null -ne $updateMutex) {
        if ($ownsUpdateMutex) { try { $updateMutex.ReleaseMutex() } catch { } }
        $updateMutex.Dispose()
    }
}
