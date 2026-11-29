#requires -Version 5.1
<#
Backblaze B2 interactive uploader for Windows PowerShell 5.1.
Looks for the B2 CLI in D:\press-play-all\tools, authorizes the account,
checks for the pressplayanime bucket, previews a sync, then uploads on confirmation.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ToolsPath = 'D:\press-play-all\tools'
$BucketName = 'pressplayanime'

function Write-Header {
    param([string]$Message)
    Write-Host ''
    Write-Host ('=' * 72) -ForegroundColor DarkCyan
    Write-Host $Message -ForegroundColor Cyan
    Write-Host ('=' * 72) -ForegroundColor DarkCyan
}

function Get-B2Executable {
    if (-not (Test-Path -LiteralPath $ToolsPath -PathType Container)) {
        throw "The B2 tools folder was not found: $ToolsPath"
    }

    $preferredNames = @('b2.exe', 'b2-windows.exe', 'b2.cmd', 'b2.bat')
    foreach ($name in $preferredNames) {
        $candidate = Join-Path $ToolsPath $name
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return $candidate
        }
    }

    $matches = @(Get-ChildItem -LiteralPath $ToolsPath -File -Filter 'b2*.exe' -ErrorAction SilentlyContinue)
    if ($matches.Count -eq 1) {
        return $matches[0].FullName
    }
    elseif ($matches.Count -gt 1) {
        $names = ($matches | ForEach-Object { $_.Name }) -join ', '
        throw "More than one possible B2 executable was found in $ToolsPath ($names). Rename the intended CLI to b2.exe or edit the preferredNames list in this script."
    }

    throw "Could not find b2.exe in $ToolsPath. Place the Backblaze B2 CLI executable there (normally named b2.exe)."
}

function Read-PlainTextFromSecureString {
    param([System.Security.SecureString]$SecureValue)

    $pointer = [IntPtr]::Zero
    try {
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureValue)
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    }
    finally {
        if ($pointer -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        }
    }
}

function Normalize-LocalPath {
    param([string]$PathText)

    $value = [Environment]::ExpandEnvironmentVariables($PathText.Trim())
    if ($value.Length -ge 2 -and $value.StartsWith('"') -and $value.EndsWith('"')) {
        $value = $value.Substring(1, $value.Length - 2)
    }

    return [IO.Path]::GetFullPath($value)
}

function Get-B2Destination {
    param(
        [string]$DestinationText,
        [string]$Bucket
    )

    $value = $DestinationText.Trim()
    if ($value.Length -ge 2 -and $value.StartsWith('"') -and $value.EndsWith('"')) {
        $value = $value.Substring(1, $value.Length - 2)
    }
    $value = $value.Replace('\', '/')

    if ($value -match '(?i)^b2://') {
        $destinationMatch = [regex]::Match(
            $value,
            '(?i)^b2://' + [regex]::Escape($Bucket) + '(?:/(.*))?$'
        )
        if (-not $destinationMatch.Success) {
            throw "The B2 destination must be inside bucket '$Bucket'. Enter a folder path such as videos/anime, or b2://$Bucket/videos/anime."
        }
        $prefix = $destinationMatch.Groups[1].Value
    }
    else {
        $prefix = $value
    }

    $prefix = $prefix.Trim('/')
    if ($prefix -match '(^|/)\.\.?(/|$)') {
        throw 'The destination path cannot contain . or .. path segments.'
    }

    if ([string]::IsNullOrWhiteSpace($prefix)) {
        return "b2://$Bucket"
    }

    return "b2://$Bucket/$prefix"
}

try {
    Write-Header 'BACKBLAZE B2 - INTERACTIVE SYNC'
    Write-Host "B2 CLI folder : $ToolsPath"
    Write-Host "Target bucket : $BucketName"
    Write-Host 'Mode          : Local folder -> B2 (upload only; no destination deletes)'

    $B2Exe = Get-B2Executable
    Write-Host "B2 executable : $B2Exe" -ForegroundColor Green

    Write-Header '1. BACKBLAZE ACCOUNT AUTHORIZATION'
    Write-Host 'Enter an application key that can access the pressplayanime bucket.'
    Write-Host 'The application key is requested as a secure prompt and is not written into this script.'

    $keyId = (Read-Host 'Backblaze Application Key ID').Trim()
    if ([string]::IsNullOrWhiteSpace($keyId)) {
        throw 'Application Key ID cannot be blank.'
    }

    $secureKey = Read-Host 'Backblaze Application Key' -AsSecureString
    if ($secureKey.Length -eq 0) {
        throw 'Application Key cannot be blank.'
    }
    $plainKey = Read-PlainTextFromSecureString -SecureValue $secureKey

    # The B2 CLI supports these environment variables. This avoids placing the
    # secret key in the command-line arguments/process command line.
    $oldKeyId = [Environment]::GetEnvironmentVariable('B2_APPLICATION_KEY_ID', 'Process')
    $oldKey = [Environment]::GetEnvironmentVariable('B2_APPLICATION_KEY', 'Process')
    try {
        $env:B2_APPLICATION_KEY_ID = $keyId
        $env:B2_APPLICATION_KEY = $plainKey

        Write-Host 'Authorizing with Backblaze B2...' -ForegroundColor Yellow
        & $B2Exe account authorize
        $authExitCode = $LASTEXITCODE
        if ($authExitCode -ne 0) {
            throw "B2 account authorization failed (exit code $authExitCode). Check the key ID, key, and key permissions."
        }
    }
    finally {
        if ($null -eq $oldKeyId) { Remove-Item Env:\B2_APPLICATION_KEY_ID -ErrorAction SilentlyContinue }
        else { $env:B2_APPLICATION_KEY_ID = $oldKeyId }

        if ($null -eq $oldKey) { Remove-Item Env:\B2_APPLICATION_KEY -ErrorAction SilentlyContinue }
        else { $env:B2_APPLICATION_KEY = $oldKey }

        $plainKey = $null
        $secureKey.Dispose()
    }

    Write-Host 'Account authorization completed.' -ForegroundColor Green

    Write-Header '2. CHECKING THE pressplayanime BUCKET'
    Write-Host 'Requesting your bucket list from Backblaze...'
    $bucketLines = @(& $B2Exe bucket list 2>&1)
    $bucketExitCode = $LASTEXITCODE
    foreach ($line in $bucketLines) {
        Write-Host ([string]$line)
    }

    if ($bucketExitCode -ne 0) {
        throw "Could not list B2 buckets (exit code $bucketExitCode). Your application key needs permission to list/access the bucket."
    }

    $bucketText = ($bucketLines | ForEach-Object { [string]$_ }) -join "`n"
    if ($bucketText -notmatch ('(?im)(?:^|\s)' + [regex]::Escape($BucketName) + '\s*$')) {
        throw "The bucket '$BucketName' was not found in the bucket list returned by this account. Confirm the bucket name and that this key can access it."
    }
    Write-Host "Bucket '$BucketName' found." -ForegroundColor Green

    Write-Header '3. CHOOSE THE LOCAL SOURCE FOLDER'
    $SourcePath = $null
    do {
        $sourceInput = Read-Host 'Enter the full local folder path to upload'
        if ([string]::IsNullOrWhiteSpace($sourceInput)) {
            Write-Host 'Please enter a folder path.' -ForegroundColor Yellow
            continue
        }

        try {
            $SourcePath = Normalize-LocalPath -PathText $sourceInput
        }
        catch {
            Write-Host "That path could not be read: $($_.Exception.Message)" -ForegroundColor Yellow
            $SourcePath = $null
            continue
        }

        if (-not (Test-Path -LiteralPath $SourcePath -PathType Container)) {
            Write-Host "Folder not found: $SourcePath" -ForegroundColor Yellow
            $SourcePath = $null
        }
    } while ([string]::IsNullOrWhiteSpace($SourcePath))

    Write-Header '4. CHOOSE THE B2 DESTINATION PATH'
    Write-Host "Enter a folder/prefix inside bucket '$BucketName'."
    Write-Host 'Examples: anime/series, website-backup, or press Enter for the bucket root.'
    Write-Host "You may also paste a full path beginning with b2://$BucketName/ ."
    $destinationInput = Read-Host 'B2 destination folder/path'
    $B2Destination = Get-B2Destination -DestinationText $destinationInput -Bucket $BucketName

    Write-Host ''
    Write-Host 'Sync plan:' -ForegroundColor Cyan
    Write-Host "  Local source : $SourcePath"
    Write-Host "  B2 target    : $B2Destination"
    Write-Host '  Deletion     : Disabled (extra B2 files will be left alone)'
    Write-Host '  Comparison   : File name + modification time'
    Write-Host ''

    Write-Header '5. PREVIEW - NO FILES WILL BE UPLOADED YET'
    Write-Host 'Running B2 sync in dry-run mode...' -ForegroundColor Yellow
    & $B2Exe sync --threads 10 --compare-versions modTime --dry-run $SourcePath $B2Destination
    $dryRunExitCode = $LASTEXITCODE
    if ($dryRunExitCode -ne 0) {
        throw "The B2 dry-run preview failed (exit code $dryRunExitCode). No upload was started."
    }

    Write-Header '6. CONFIRM THE UPLOAD'
    Write-Host 'Review the preview above. No destination files will be deleted.' -ForegroundColor Yellow
    $confirmation = Read-Host 'Type UPLOAD to start the real upload (anything else cancels)'
    if ($confirmation -cne 'UPLOAD') {
        Write-Host 'Upload cancelled. No files were uploaded.' -ForegroundColor Yellow
        exit 0
    }

    Write-Header 'UPLOADING FILES TO BACKBLAZE B2'
    & $B2Exe sync --threads 10 --compare-versions modTime $SourcePath $B2Destination
    $syncExitCode = $LASTEXITCODE

    if ($syncExitCode -ne 0) {
        throw "The B2 sync operation reported an error (exit code $syncExitCode). Review the B2 output above."
    }

    Write-Host ''
    Write-Host 'B2 sync completed successfully.' -ForegroundColor Green
    Write-Host "Uploaded/synced from: $SourcePath"
    Write-Host "To B2 destination  : $B2Destination"
    exit 0
}
catch {
    Write-Host ''
    Write-Host ('ERROR: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
