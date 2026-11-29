[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$ProjectRoot
)

$ErrorActionPreference = 'Stop'

# Pinned, official Go Windows x64 archive. The SHA-256 value is published at go.dev/dl.
$GoVersion = '1.27.4'
$ArchiveName = "go$GoVersion.windows-amd64.zip"
$DownloadUrl = "https://go.dev/dl/$ArchiveName"
$ExpectedSha256 = '178ab98950ac69ab25069307dc6ade79f3816e414cce95b4da166a115cde1e7e'

try {
    # Resolve the project root at runtime, not in the param() default expression.
    # In some Windows PowerShell invocation contexts $PSScriptRoot is empty while
    # parameter defaults are evaluated, which caused Split-Path to fail before
    # the try/catch block could provide useful diagnostics.
    if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
        $scriptFilePath = $PSCommandPath
        if ([string]::IsNullOrWhiteSpace($scriptFilePath)) {
            $scriptFilePath = $MyInvocation.MyCommand.Path
        }

        if (-not [string]::IsNullOrWhiteSpace($scriptFilePath)) {
            $scriptDirectory = [System.IO.Path]::GetDirectoryName($scriptFilePath)
        }
        elseif (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
            $scriptDirectory = $PSScriptRoot
        }
        else {
            throw 'Unable to determine the Ensure-Go.ps1 script location. Run this script with PowerShell -File or pass -ProjectRoot explicitly.'
        }

        if ([string]::IsNullOrWhiteSpace($scriptDirectory)) {
            throw 'PowerShell returned an empty directory for Ensure-Go.ps1.'
        }
        $ProjectRoot = Join-Path $scriptDirectory '..'
    }

    # Canonicalize the root before constructing any child paths.
    $ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot -ErrorAction Stop).ProviderPath
    $ToolsRoot = Join-Path $ProjectRoot '.build-tools'
    $GoRoot = Join-Path $ToolsRoot "go$GoVersion"
    $GoExe = Join-Path $GoRoot 'bin\go.exe'
    $DownloadRoot = Join-Path $ToolsRoot 'downloads'
    $DownloadedArchive = Join-Path $DownloadRoot $ArchiveName
    $BundledArchive = Join-Path $ProjectRoot "toolchains\$ArchiveName"
    $ExtractRoot = Join-Path $DownloadRoot 'go-extract'

    if (Test-Path -LiteralPath $GoExe) {
        $existingVersion = (& $GoExe version 2>$null | Out-String).Trim()
        if ($LASTEXITCODE -eq 0 -and $existingVersion -match [regex]::Escape("go$GoVersion")) {
            Write-Host "Portable Go already available: $existingVersion"
            exit 0
        }
        Remove-Item -LiteralPath $GoRoot -Recurse -Force -ErrorAction SilentlyContinue
    }

    New-Item -ItemType Directory -Path $ToolsRoot -Force | Out-Null
    New-Item -ItemType Directory -Path $DownloadRoot -Force | Out-Null

    if (Test-Path -LiteralPath $BundledArchive) {
        $ArchivePath = $BundledArchive
        Write-Host "Using the Go archive included in the source package: $ArchiveName"
    }
    else {
        $ArchivePath = $DownloadedArchive
        if (-not (Test-Path -LiteralPath $ArchivePath)) {
            Write-Host "Downloading the official portable Go $GoVersion Windows x64 toolchain..."
            Write-Host 'This happens automatically once; Go will not be installed system-wide.'
            # Windows PowerShell 5.1 may otherwise negotiate obsolete TLS defaults.
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri $DownloadUrl -OutFile $ArchivePath -UseBasicParsing
        }
    }

    $actualSha256 = (Get-FileHash -LiteralPath $ArchivePath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualSha256 -ne $ExpectedSha256 -and $ArchivePath -eq $DownloadedArchive) {
        # A prior interrupted download may have left a partial file. Retry cleanly once.
        Write-Host 'The cached Go archive is incomplete or invalid; downloading a fresh copy...'
        Remove-Item -LiteralPath $ArchivePath -Force -ErrorAction SilentlyContinue
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $DownloadUrl -OutFile $ArchivePath -UseBasicParsing
        $actualSha256 = (Get-FileHash -LiteralPath $ArchivePath -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    if ($actualSha256 -ne $ExpectedSha256) {
        if ($ArchivePath -eq $DownloadedArchive) {
            Remove-Item -LiteralPath $ArchivePath -Force -ErrorAction SilentlyContinue
        }
        throw "Go archive SHA-256 verification failed. Expected $ExpectedSha256 but received $actualSha256."
    }

    if (Test-Path -LiteralPath $ExtractRoot) {
        Remove-Item -LiteralPath $ExtractRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Path $ExtractRoot -Force | Out-Null
    Write-Host 'Verifying and extracting the portable Go toolchain...'
    Expand-Archive -LiteralPath $ArchivePath -DestinationPath $ExtractRoot -Force

    $ExtractedGoRoot = Join-Path $ExtractRoot 'go'
    if (-not (Test-Path -LiteralPath (Join-Path $ExtractedGoRoot 'bin\go.exe'))) {
        throw 'The downloaded Go archive did not contain the expected go\bin\go.exe file.'
    }

    if (Test-Path -LiteralPath $GoRoot) {
        Remove-Item -LiteralPath $GoRoot -Recurse -Force
    }
    Move-Item -LiteralPath $ExtractedGoRoot -Destination $GoRoot
    Remove-Item -LiteralPath $ExtractRoot -Recurse -Force -ErrorAction SilentlyContinue

    if ($ArchivePath -eq $DownloadedArchive) {
        Remove-Item -LiteralPath $DownloadedArchive -Force -ErrorAction SilentlyContinue
    }

    if (-not (Test-Path -LiteralPath $GoExe)) {
        throw 'Go extraction completed, but go.exe is missing.'
    }

    $installedVersion = (& $GoExe version 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $installedVersion -notmatch [regex]::Escape("go$GoVersion")) {
        throw "The extracted Go compiler failed its version check. Output: $installedVersion"
    }

    Write-Host "Portable Go ready: $installedVersion"
    Write-Host "Location: $GoRoot"
    exit 0
}
catch {
    $failure = $_
    Write-Host ''
    Write-Host 'Portable Go setup failed.' -ForegroundColor Red
    Write-Host ("{0}: {1}" -f $failure.Exception.GetType().FullName, $failure.Exception.Message) -ForegroundColor Red
    if ($failure.InvocationInfo -and $failure.InvocationInfo.PositionMessage) {
        Write-Host $failure.InvocationInfo.PositionMessage
    }
    if ($failure.ScriptStackTrace) {
        Write-Host ('PowerShell stack: ' + $failure.ScriptStackTrace)
    }
    exit 1
}
