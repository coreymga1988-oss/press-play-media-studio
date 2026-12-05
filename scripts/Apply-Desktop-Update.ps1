[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][int]$ParentProcessId,
    [Parameter(Mandatory = $true)][string]$TargetExe,
    [Parameter(Mandatory = $true)][string]$StagedExe,
    [Parameter(Mandatory = $true)][string]$ExpectedSha256,
    [Parameter(Mandatory = $true)][string]$LogPath,
    [bool]$RestartAfterUpdate = $true
)

$ErrorActionPreference = 'Stop'

function Move-FileWithRetry([string]$Source, [string]$Destination) {
    $lastError = $null
    for ($attempt = 1; $attempt -le 20; $attempt++) {
        try {
            [System.IO.File]::Move($Source, $Destination)
            return
        } catch {
            $lastError = $_
            if ($attempt -lt 20) { Start-Sleep -Milliseconds 400 }
        }
    }
    throw "Windows did not release an update file lock after 20 attempts: $($lastError.Exception.Message)"
}

function Write-UpdateLog([string]$Message) {
    try {
        $directory = Split-Path -Parent $LogPath
        if ($directory) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
        Add-Content -LiteralPath $LogPath -Value ("{0}  {1}" -f (Get-Date -Format o), $Message) -Encoding UTF8
    } catch { }
}

function Close-UpdateMutex {
    # The replacement launcher checks for this named mutex during startup.
    # Close the handle completely before relaunching; releasing ownership alone
    # would leave the mutex object visible to OpenMutex while this helper lives.
    if ($null -ne $script:updateMutex) {
        if ($script:ownsUpdateMutex) {
            try { $script:updateMutex.ReleaseMutex() } catch { }
        }
        $script:ownsUpdateMutex = $false
        $script:updateMutex.Dispose()
        $script:updateMutex = $null
    }
}

$target = [System.IO.Path]::GetFullPath($TargetExe)
$staged = [System.IO.Path]::GetFullPath($StagedExe)
$targetDirectory = [System.IO.Path]::GetDirectoryName($target)
$stagedDirectory = [System.IO.Path]::GetDirectoryName($staged)
$backup = $target + '.previous'
$dataDirectory = Split-Path -Parent $LogPath
$pendingMetadata = Join-Path $dataDirectory 'pending-update.json'
$script:updateMutex = $null
$script:ownsUpdateMutex = $false
$targetMovedToBackup = $false

try {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()

    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'PressPlayAnime Media Studio — Installing update'
    $form.StartPosition = 'CenterScreen'
    $form.Size = New-Object System.Drawing.Size(560, 245)
    $form.MinimumSize = $form.Size
    $form.MaximumSize = $form.Size
    $form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.ControlBox = $false
    $form.TopMost = $true
    $form.BackColor = [System.Drawing.Color]::FromArgb(17, 24, 39)
    $form.ForeColor = [System.Drawing.Color]::FromArgb(238, 242, 248)

    $title = New-Object System.Windows.Forms.Label
    $title.Text = 'Installing PressPlayAnime Media Studio'
    $title.Location = New-Object System.Drawing.Point(24, 22)
    $title.Size = New-Object System.Drawing.Size(500, 32)
    $title.Font = New-Object System.Drawing.Font('Segoe UI', 15, [System.Drawing.FontStyle]::Bold)
    $form.Controls.Add($title)

    $status = New-Object System.Windows.Forms.Label
    $status.Text = 'Preparing the verified update…'
    $status.Location = New-Object System.Drawing.Point(25, 73)
    $status.Size = New-Object System.Drawing.Size(500, 34)
    $status.Font = New-Object System.Drawing.Font('Segoe UI', 10)
    $form.Controls.Add($status)

    $progress = New-Object System.Windows.Forms.ProgressBar
    $progress.Location = New-Object System.Drawing.Point(25, 119)
    $progress.Size = New-Object System.Drawing.Size(494, 20)
    $progress.Minimum = 0
    $progress.Maximum = 100
    $progress.Style = [System.Windows.Forms.ProgressBarStyle]::Continuous
    $progress.Value = 12
    $form.Controls.Add($progress)

    $detail = New-Object System.Windows.Forms.Label
    $detail.Text = 'Your existing settings and media files will be kept.'
    $detail.Location = New-Object System.Drawing.Point(25, 153)
    $detail.Size = New-Object System.Drawing.Size(500, 30)
    $detail.ForeColor = [System.Drawing.Color]::FromArgb(165, 178, 198)
    $detail.Font = New-Object System.Drawing.Font('Segoe UI', 9)
    $form.Controls.Add($detail)

    $script:installerFinished = $false
    $script:installerCloseAt = $null
    $script:installerTimer = New-Object System.Windows.Forms.Timer
    $script:installerTimer.Interval = 450

    $script:showInstallerState = {
        param([string]$MainText, [string]$DetailText, [int]$Value)
        $status.Text = $MainText
        $detail.Text = $DetailText
        $progress.Value = [Math]::Max(0, [Math]::Min(100, $Value))
        $form.Refresh()
        [System.Windows.Forms.Application]::DoEvents()
    }

    # Keep a real native progress window visible while the launcher closes and
    # while Windows releases its executable-file lock.
    & $script:showInstallerState 'Waiting for PressPlayAnime to close…' 'The verified update is ready. The app will relaunch automatically.' 18

    $script:updateMutex = [System.Threading.Mutex]::new($false, 'Local\PressPlayAnimeMediaStudio_Update')
    try {
        $script:ownsUpdateMutex = $script:updateMutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        $script:ownsUpdateMutex = $true
    }
    if (-not $script:ownsUpdateMutex) {
        Write-UpdateLog 'Another desktop update helper already owns the update lock; leaving the staged update untouched.'
        $form.Dispose()
        return
    }

    if (-not [string]::Equals($targetDirectory, $stagedDirectory, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw 'The staged update must be in the same folder as the application executable.'
    }
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw 'The currently installed executable could not be found.' }
    if (-not (Test-Path -LiteralPath $staged -PathType Leaf)) { throw 'The staged update file could not be found.' }
    if ($ExpectedSha256 -notmatch '^[A-Fa-f0-9]{64}$') { throw 'The expected SHA-256 digest is invalid.' }

    Write-UpdateLog "Visible update installer started for $target; waiting for launcher PID $ParentProcessId to exit."
    $script:installerTimer.Add_Tick({
        if ($script:installerFinished) {
            if ($script:installerCloseAt -and (Get-Date) -ge $script:installerCloseAt) {
                $script:installerTimer.Stop()
                $form.Close()
            }
            return
        }

        $parent = Get-Process -Id $ParentProcessId -ErrorAction SilentlyContinue
        $sameLauncherStillRunning = $false
        if ($null -ne $parent) {
            try {
                $parentPath = $parent.Path
                $sameLauncherStillRunning = [string]::Equals(
                    [System.IO.Path]::GetFullPath($parentPath),
                    $target,
                    [System.StringComparison]::OrdinalIgnoreCase
                )
            } catch {
                # If the process path cannot be inspected, keep waiting rather
                # than risk replacing an executable that may still be running.
                $sameLauncherStillRunning = $true
            }
        }
        if ($sameLauncherStillRunning) {
            & $script:showInstallerState 'Waiting for PressPlayAnime to close…' 'Finishing shutdown safely before replacing the application file.' 24
            return
        }

        $script:installerTimer.Stop()
        try {
            & $script:showInstallerState 'Verifying the downloaded application…' 'Rechecking the staged file checksum before installation.' 43
            $actualHash = (Get-FileHash -LiteralPath $staged -Algorithm SHA256).Hash
            if (-not [string]::Equals($actualHash, $ExpectedSha256, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw 'The staged update no longer matches its verified SHA-256 digest.'
            }

            & $script:showInstallerState 'Backing up the current version…' 'Keeping a rollback copy until the new version starts.' 65
            if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Force }
            Move-FileWithRetry -Source $target -Destination $backup
            $targetMovedToBackup = $true

            & $script:showInstallerState 'Installing the new version…' 'Replacing the old executable with the verified release.' 82
            Move-FileWithRetry -Source $staged -Destination $target
            if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {
                throw 'The new application executable was not found after replacement.'
            }

            Remove-Item -LiteralPath $pendingMetadata -Force -ErrorAction SilentlyContinue
            Write-UpdateLog 'Update installed successfully.'
            if ($RestartAfterUpdate) {
                & $script:showInstallerState 'Update installed — restarting…' 'Launching the newly installed PressPlayAnime Media Studio.' 96
                Close-UpdateMutex
                Start-Process -FilePath $target -WorkingDirectory $targetDirectory
                Write-UpdateLog 'Started the newly installed application.'
            } else {
                & $script:showInstallerState 'Update installed' 'The new version is ready to open.' 100
            }
            $script:installerFinished = $true
            $script:installerCloseAt = (Get-Date).AddSeconds(1.6)
        } catch {
            Write-UpdateLog ("Update failed: " + $_.Exception.Message)
            if ($targetMovedToBackup -and (Test-Path -LiteralPath $backup)) {
                try {
                    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Force }
                    Move-Item -LiteralPath $backup -Destination $target -Force
                    Write-UpdateLog 'Restored the previous executable.'
                } catch {
                    Write-UpdateLog ("Rollback failed: " + $_.Exception.Message)
                }
            }
            Remove-Item -LiteralPath $pendingMetadata -Force -ErrorAction SilentlyContinue
            Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
            Remove-Item -LiteralPath (Join-Path $dataDirectory 'update-check.json') -Force -ErrorAction SilentlyContinue
            if ($RestartAfterUpdate -and (Test-Path -LiteralPath $target -PathType Leaf)) {
                try {
                    & $script:showInstallerState 'Update could not be installed' 'Restored the previous version. Restarting it now.' 100
                    Close-UpdateMutex
                    Start-Process -FilePath $target -WorkingDirectory $targetDirectory
                } catch {
                    Write-UpdateLog ("Could not restart the previous version: " + $_.Exception.Message)
                }
            }
            $status.Text = 'Update could not be installed'
            $detail.Text = $_.Exception.Message
            $progress.Value = 100
            $script:installerFinished = $true
            $script:installerCloseAt = (Get-Date).AddSeconds(7)
        }
    })

    $script:installerTimer.Start()
    [System.Windows.Forms.Application]::Run($form)
} catch {
    Write-UpdateLog ("Update helper failed: " + $_.Exception.Message)
    if ($script:ownsUpdateMutex) {
        if ($targetMovedToBackup -and -not (Test-Path -LiteralPath $target) -and (Test-Path -LiteralPath $backup)) {
            try { Move-Item -LiteralPath $backup -Destination $target -Force; Write-UpdateLog 'Restored the previous executable after installer failure.' } catch { Write-UpdateLog ("Rollback failed: " + $_.Exception.Message) }
        }
        Remove-Item -LiteralPath $pendingMetadata -Force -ErrorAction SilentlyContinue
        if ($RestartAfterUpdate -and (Test-Path -LiteralPath $target -PathType Leaf)) {
            try { Close-UpdateMutex; Start-Process -FilePath $target -WorkingDirectory $targetDirectory } catch { Write-UpdateLog ("Could not restart the current application: " + $_.Exception.Message) }
        }
    }
    try { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'PressPlayAnime Media Studio update', 'OK', 'Error') | Out-Null } catch { }
    exit 1
} finally {
    Close-UpdateMutex
}
