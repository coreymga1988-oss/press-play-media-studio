# PressPlayAnime Roku-compatible adaptive streaming encoder
# Windows PowerShell 5.1 compatible
# Produces ONE Roku-oriented H.264/AAC package with BOTH DASH and HLS.
# No Backblaze upload is performed.

[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [string]$InputFile,
    [string]$FFmpegPath,
    [string]$FFprobePath,
    [string]$ShakaPath,
    [string]$WorkRoot,
    [string]$OutputRoot,
    [string]$AudioMetadataPath,
    [string]$SubtitleMetadataPath,
    [string]$ExternalAudioMetadataPath,
    [string]$ExternalSubtitleMetadataPath,
    [switch]$NonInteractive
)

$ErrorActionPreference = 'Stop'

function Write-Section([string]$Title) {
    Write-Host ''
    Write-Host ('=' * 72) -ForegroundColor DarkCyan
    Write-Host $Title -ForegroundColor Cyan
    Write-Host ('=' * 72) -ForegroundColor DarkCyan
}

function Invoke-External {
    param(
        [Parameter(Mandatory=$true)][string]$Exe,
        [Parameter(Mandatory=$true)][string[]]$Arguments,
        [Parameter(Mandatory=$true)][string]$Description,
        [string]$ProgressPhase = '',
        [int]$ProgressIndex = 0,
        [int]$ProgressCount = 0
    )
    if ($ProgressPhase -and $ProgressCount -gt 0) {
        Write-Host ("PPA_TASK|{0}|{1}|{2}" -f $ProgressPhase,$ProgressIndex,$ProgressCount)
        # FFmpeg's machine-readable progress protocol emits out_time every ~0.5s.
        # Place global options before the final output path so they apply to this job.
        if ($Arguments.Count -gt 0) {
            $last = $Arguments[-1]
            if ($Arguments.Count -gt 1) { $Arguments = @($Arguments[0..($Arguments.Count - 2)]) + @('-progress','pipe:1','-nostats',$last) }
            else { $Arguments = @('-progress','pipe:1','-nostats',$last) }
        }
    }
    Write-Host "`n>>> $Description" -ForegroundColor Cyan
    & $Exe @Arguments
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        throw "$Description failed with exit code $exitCode."
    }
}

function Get-TagValue {
    param($Stream, [string]$Name)
    if ($null -ne $Stream.tags) {
        $property = $Stream.tags.PSObject.Properties[$Name]
        if ($null -ne $property -and -not [string]::IsNullOrWhiteSpace([string]$property.Value)) {
            return [string]$property.Value
        }
    }
    return ''
}

function Normalize-Language {
    param([string]$Language)
    if ($null -eq $Language) { $Language = '' }
    $value = $Language.Trim().ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($value) -or $value -eq 'und' -or $value -eq 'unknown' -or $value -eq 'n/a') { return '' }
    $map = @{
        'ja'='jpn'; 'jp'='jpn'; 'jpn'='jpn'
        'en'='eng'; 'eng'='eng'
        'es'='spa'; 'spa'='spa'
        'fr'='fra'; 'fre'='fra'; 'fra'='fra'
        'de'='deu'; 'ger'='deu'; 'deu'='deu'
        'it'='ita'; 'ita'='ita'
        'pt'='por'; 'por'='por'
        'zh'='zho'; 'chi'='zho'; 'zho'='zho'
        'ko'='kor'; 'kor'='kor'
        'ru'='rus'; 'rus'='rus'
    }
    if ($map.ContainsKey($value)) { return $map[$value] }
    if ($value.Length -eq 3) { return $value }
    return ''
}

function Get-LanguageName {
    param([string]$Code)
    switch ($Code) {
        'jpn' { return 'Japanese' }
        'eng' { return 'English' }
        'spa' { return 'Spanish' }
        'fra' { return 'French' }
        'deu' { return 'German' }
        'ita' { return 'Italian' }
        'por' { return 'Portuguese' }
        'zho' { return 'Chinese' }
        'kor' { return 'Korean' }
        'rus' { return 'Russian' }
        default { return 'Audio' }
    }
}


function Get-HlsAttributeValue {
    param([string]$Line, [string]$Name)
    if ([string]::IsNullOrWhiteSpace($Line) -or [string]::IsNullOrWhiteSpace($Name)) { return '' }
    # HLS attribute lists are comma-delimited, but quoted values may themselves
    # contain commas. Match the complete quoted value instead of substring tests.
    $pattern = '(?i)(?:^|,)\s*' + [regex]::Escape($Name) + '=(?:"((?:[^"]|"")*)"|([^,]*))'
    $match = [regex]::Match($Line, $pattern)
    if (-not $match.Success) { return '' }
    if ($match.Groups[1].Success) { return $match.Groups[1].Value.Replace('""','"') }
    return $match.Groups[2].Value.Trim()
}

function Set-HlsQuotedAttributeValue {
    param([string]$Line, [string]$Name, [string]$Value)
    if ([string]::IsNullOrWhiteSpace($Line)) { return $Line }
    # Names supplied by the UI are sanitized before this call. Strip quotes as
    # a final guard so a display label cannot break the HLS attribute list.
    $safeValue = ([string]$Value).Replace('"','')
    $replacement = $Name + '="' + $safeValue + '"'
    $pattern = '(?i)(?<=,)\s*' + [regex]::Escape($Name) + '=(?:"(?:[^"]|"")*"|[^,]*)'
    if ([regex]::IsMatch($Line, $pattern)) {
        return [regex]::Replace($Line, $pattern, $replacement, 1)
    }
    return $Line + ',' + $replacement
}


function Normalize-HlsUriPath {
    param([string]$Uri)
    $value = [string]$Uri
    if ([string]::IsNullOrWhiteSpace($value)) { return '' }
    $value = $value.Replace('\','/')
    # Manifest URIs may be escaped and may carry a query/fragment. The local
    # package path is the URI path only, decoded and normalized consistently.
    $value = ($value -split '[?#]',2)[0]
    try { $value = [System.Uri]::UnescapeDataString($value) } catch { }
    while ($value.StartsWith('./')) { $value = $value.Substring(2) }
    while ($value.StartsWith('/')) { $value = $value.Substring(1) }
    return $value
}

function Normalize-DashTemplatePath {
    param([string]$Path)
    $value = [string]$Path
    if ([string]::IsNullOrWhiteSpace($value)) { return '' }
    $value = $value.Replace('\','/')
    $value = ($value -split '[?#]',2)[0]
    try { $value = [System.Uri]::UnescapeDataString($value) } catch { }
    while ($value.StartsWith('./')) { $value = $value.Substring(2) }
    while ($value.StartsWith('/')) { $value = $value.Substring(1) }
    return $value
}

function Find-DashAdaptationSetByTemplate {
    param([System.Xml.XmlDocument]$Document, [string]$ContentType, [string]$PathToken)
    $sets = @($Document.SelectNodes("//*[local-name()='AdaptationSet'][translate(@contentType,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='$($ContentType.ToLowerInvariant())']"))
    $expectedToken = Normalize-DashTemplatePath $PathToken
    if ([string]::IsNullOrWhiteSpace($expectedToken)) { return $null }
    foreach ($set in $sets) {
        $representations = @($set.SelectNodes("./*[local-name()='Representation']"))
        $templates = New-Object 'System.Collections.Generic.List[System.Xml.XmlElement]'
        foreach ($rep in $representations) {
            $repTemplate = $rep.SelectSingleNode("./*[local-name()='SegmentTemplate']")
            if ($null -ne $repTemplate) { $templates.Add([System.Xml.XmlElement]$repTemplate) }
        }
        $setTemplate = $set.SelectSingleNode("./*[local-name()='SegmentTemplate']")
        if ($null -ne $setTemplate) { $templates.Add([System.Xml.XmlElement]$setTemplate) }
        foreach ($template in $templates) {
            $mediaPath = Normalize-DashTemplatePath $template.GetAttribute('media')
            if ($mediaPath.IndexOf($expectedToken,[System.StringComparison]::OrdinalIgnoreCase) -ge 0) { return $set }
        }
    }
    return $null
}


function Set-DashAdaptationMetadata {
    param(
        [System.Xml.XmlDocument]$Document,
        [System.Xml.XmlElement]$AdaptationSet,
        [string]$Language,
        [string]$DisplayName,
        [string]$Role
    )
    $AdaptationSet.SetAttribute('lang',$Language)
    $labelNodes = @($AdaptationSet.SelectNodes("./*[local-name()='Label']"))
    if ($labelNodes.Count -eq 0) {
        $labelNode = $Document.CreateElement('Label',$AdaptationSet.NamespaceURI)
        $labelNode.InnerText = $DisplayName
        [void]$AdaptationSet.AppendChild($labelNode)
    } else {
        $labelNodes[0].InnerText = $DisplayName
        for ($i = 1; $i -lt $labelNodes.Count; $i++) { [void]$AdaptationSet.RemoveChild($labelNodes[$i]) }
    }
    $roleNodes = @($AdaptationSet.SelectNodes("./*[local-name()='Role']"))
    if ($roleNodes.Count -eq 0) {
        $roleNode = $Document.CreateElement('Role',$AdaptationSet.NamespaceURI)
        $roleNode.SetAttribute('schemeIdUri','urn:mpeg:dash:role:2011')
        $roleNode.SetAttribute('value',$Role)
        [void]$AdaptationSet.AppendChild($roleNode)
    } else {
        $roleNodes[0].SetAttribute('schemeIdUri','urn:mpeg:dash:role:2011')
        $roleNodes[0].SetAttribute('value',$Role)
        for ($i = 1; $i -lt $roleNodes.Count; $i++) { [void]$AdaptationSet.RemoveChild($roleNodes[$i]) }
    }
}

function Convert-ToSlug {
    param([string]$Value)
    $slug = $Value.ToLowerInvariant() -replace '[^a-z0-9]+','-'
    $slug = $slug.Trim('-')
    if ([string]::IsNullOrWhiteSpace($slug)) { $slug = 'track' }
    return $slug
}

function Read-JsonArrayMetadata {
    param(
        [Parameter(Mandatory=$true)][string]$Path,
        [Parameter(Mandatory=$true)][string]$Label
    )

    if ([string]::IsNullOrWhiteSpace($Path) -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return
    }
    $jsonText = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    if ([string]::IsNullOrWhiteSpace($jsonText)) { return }

    try {
        # IMPORTANT: assign ConvertFrom-Json directly to a variable. In the
        # Windows PowerShell 5.1 pipeline, ConvertFrom-Json emits [] as one
        # empty-array object. Wrapping that pipeline in @() turns it into a
        # one-item array, which falsely creates an external track with no path.
        $parsed = ConvertFrom-Json -InputObject $jsonText -ErrorAction Stop
    } catch {
        throw ("Could not read {0} metadata JSON ({1}): {2}" -f $Label,$Path,$_.Exception.Message)
    }

    if ($null -eq $parsed) { return }
    if ($parsed -is [System.Array]) {
        foreach ($entry in $parsed) {
            if ($null -ne $entry) { Write-Output $entry }
        }
        return
    }
    Write-Output $parsed
}

function Resolve-ExternalTrackPath {
    param(
        [Parameter(Mandatory=$true)]$TrackMeta,
        [Parameter(Mandatory=$true)][ValidateSet('audio','subtitle')][string]$TrackKind,
        [Parameter(Mandatory=$true)][int]$TrackNumber
    )

    # The GUI/backend already validates that this is an existing file. Avoid
    # Path.GetFullPath here: .NET Framework on Windows PowerShell can throw the
    # opaque "path is not of a legal form" exception for otherwise resolvable
    # provider paths. Get-Item -LiteralPath returns the filesystem's resolved
    # FullName without interpreting wildcard characters in the selected name.
    $pathProperty = $null
    if ($null -ne $TrackMeta -and $null -ne $TrackMeta.PSObject) {
        $pathProperty = $TrackMeta.PSObject.Properties['path']
    }
    if ($null -eq $pathProperty -or $null -eq $pathProperty.Value) {
        throw ("External {0} track {1} is missing its file path. Remove the track and add the file again." -f $TrackKind,$TrackNumber)
    }

    $rawPath = ([string]$pathProperty.Value).Trim()
    if ($rawPath.Length -ge 2 -and $rawPath.StartsWith('"') -and $rawPath.EndsWith('"')) {
        $rawPath = $rawPath.Substring(1, $rawPath.Length - 2).Trim()
    }
    if ([string]::IsNullOrWhiteSpace($rawPath)) {
        throw ("External {0} track {1} has an empty file path. Remove the track and add the file again." -f $TrackKind,$TrackNumber)
    }
    if ($rawPath -match '[\x00-\x1F]') {
        throw ("External {0} track {1} path contains an unsupported control character. Remove the track and select the file again." -f $TrackKind,$TrackNumber)
    }

    $candidate = [Environment]::ExpandEnvironmentVariables($rawPath).Trim()
    if ([string]::IsNullOrWhiteSpace($candidate)) {
        throw ("External {0} track {1} path became empty after environment-variable expansion." -f $TrackKind,$TrackNumber)
    }

    try {
        $fileItem = Get-Item -LiteralPath $candidate -ErrorAction Stop
    } catch {
        throw ("Could not resolve external {0} track {1} file path '{2}': {3}" -f $TrackKind,$TrackNumber,$candidate,$_.Exception.Message)
    }
    if ($fileItem -isnot [System.IO.FileInfo] -or $fileItem.PSIsContainer) {
        throw ("External {0} track {1} is not a file: {2}" -f $TrackKind,$TrackNumber,$candidate)
    }

    $resolvedPath = [string]$fileItem.FullName
    if ([string]::IsNullOrWhiteSpace($resolvedPath)) {
        throw ("Windows could not produce a full path for external {0} track {1}: {2}" -f $TrackKind,$TrackNumber,$candidate)
    }
    return $resolvedPath
}

function Parse-Ratio {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value) -or $Value -eq 'N/A' -or $Value -eq '0:0' -or $Value -eq '0/0') { return 0.0 }
    if ($Value.Contains(':')) { $parts = $Value.Split(':') }
    elseif ($Value.Contains('/')) { $parts = $Value.Split('/') }
    else {
        $single = 0.0
        if ([double]::TryParse($Value, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$single)) { return $single }
        return 0.0
    }
    if ($parts.Count -ne 2) { return 0.0 }
    $a = 0.0; $b = 0.0
    $style = [Globalization.NumberStyles]::Float
    $culture = [Globalization.CultureInfo]::InvariantCulture
    if ([double]::TryParse($parts[0], $style, $culture, [ref]$a) -and [double]::TryParse($parts[1], $style, $culture, [ref]$b) -and $b -gt 0) { return ($a / $b) }
    return 0.0
}

function Resolve-Executable {
    param(
        [string]$Name,
        [string[]]$Candidates
    )
    $command = Get-Command $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $command -and -not [string]::IsNullOrWhiteSpace([string]$command.Source) -and (Test-Path -LiteralPath $command.Source -PathType Leaf)) {
        return [string]$command.Source
    }
    foreach ($candidate in $Candidates) {
        if (-not [string]::IsNullOrWhiteSpace($candidate) -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return $candidate
        }
    }
    return $null
}

function Read-ToolPath {
    param([string]$Prompt)
    while ($true) {
        $typed = (Read-Host $Prompt).Trim().Trim('"')
        if (-not [string]::IsNullOrWhiteSpace($typed) -and (Test-Path -LiteralPath $typed -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $typed).Path
        }
        Write-Host 'That file was not found. Enter the full path to the executable.' -ForegroundColor Yellow
    }
}

function Invoke-ProbeJson {
    param([string]$Exe, [string[]]$Arguments, [string]$Description)
    Write-Host "Inspecting: $Description" -ForegroundColor DarkGray
    $raw = & $Exe @Arguments
    $code = $LASTEXITCODE
    if ($code -ne 0) { throw "ffprobe failed while inspecting $Description (exit code $code)." }
    $json = ($raw -join [Environment]::NewLine)
    return ($json | ConvertFrom-Json)
}

try {
    Write-Section 'PRESSPLAYANIME - HLS/DASH ADAPTIVE ENCODER'
    Write-Host 'Output: H.264/AVC 8-bit 4:2:0 + AAC-LC stereo 48 kHz.' -ForegroundColor Green
    Write-Host 'Packaging: BOTH adaptive DASH and HLS, with 6-second aligned segments.'
    Write-Host 'No Backblaze upload is performed.' -ForegroundColor Yellow
    if ($NonInteractive) { Write-Host 'Controlled by PressPlayAnime Media Studio.' -ForegroundColor DarkGray }

    $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

    # GUI mode supplies every executable explicitly. The legacy interactive
    # fallback remains available when this script is run from its original BAT.
    $shaka = $null
    if (-not [string]::IsNullOrWhiteSpace($ShakaPath)) {
        $shaka = [Environment]::ExpandEnvironmentVariables($ShakaPath.Trim().Trim('"'))
        if (-not (Test-Path -LiteralPath $shaka -PathType Leaf)) { throw "Shaka Packager was not found: $shaka" }
        $shaka = (Resolve-Path -LiteralPath $shaka).Path
    } else {
        $shakaCandidates = @(
            (Join-Path $scriptDir 'tools\shaka.exe'),
            'D:\press-play-all\tools\shaka.exe',
            (Join-Path $scriptDir 'shaka.exe')
        )
        foreach ($candidate in $shakaCandidates) {
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { $shaka = $candidate; break }
        }
        if ($null -eq $shaka) {
            if ($NonInteractive) { throw 'Shaka Packager is not configured. Set its executable path in Settings.' }
            $shaka = Read-ToolPath 'Enter the full path to shaka.exe'
        }
    }

    # Find FFmpeg/FFprobe through explicit GUI settings, PATH, and common locations.
    $commonFfmpegDirs = @(
        'C:\ffmpeg\bin',
        'C:\FFmpeg\bin',
        'C:\tools\ffmpeg\bin',
        'C:\Program Files\FFmpeg\bin',
        'C:\Program Files (x86)\FFmpeg\bin',
        'C:\ProgramData\chocolatey\bin',
        (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'),
        (Join-Path $env:USERPROFILE 'scoop\apps\ffmpeg\current\bin')
    )
    $ffmpegCandidates = @()
    $ffprobeCandidates = @()
    foreach ($dir in $commonFfmpegDirs) {
        $ffmpegCandidates += (Join-Path $dir 'ffmpeg.exe')
        $ffprobeCandidates += (Join-Path $dir 'ffprobe.exe')
    }
    $ffmpeg = $null
    $ffprobe = $null
    if (-not [string]::IsNullOrWhiteSpace($FFmpegPath)) {
        $ffmpeg = [Environment]::ExpandEnvironmentVariables($FFmpegPath.Trim().Trim('"'))
        if (-not (Test-Path -LiteralPath $ffmpeg -PathType Leaf)) { throw "FFmpeg was not found: $ffmpeg" }
        $ffmpeg = (Resolve-Path -LiteralPath $ffmpeg).Path
    } else {
        $ffmpeg = Resolve-Executable 'ffmpeg.exe' $ffmpegCandidates
    }
    if (-not [string]::IsNullOrWhiteSpace($FFprobePath)) {
        $ffprobe = [Environment]::ExpandEnvironmentVariables($FFprobePath.Trim().Trim('"'))
        if (-not (Test-Path -LiteralPath $ffprobe -PathType Leaf)) { throw "FFprobe was not found: $ffprobe" }
        $ffprobe = (Resolve-Path -LiteralPath $ffprobe).Path
    } else {
        $ffprobe = Resolve-Executable 'ffprobe.exe' $ffprobeCandidates
    }

    # If FFmpeg was installed from WinGet, its package directory may not be on PATH.
    $wingetPackages = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (($null -eq $ffmpeg -or $null -eq $ffprobe) -and (Test-Path -LiteralPath $wingetPackages)) {
        $foundFfmpeg = Get-ChildItem -LiteralPath $wingetPackages -Filter 'ffmpeg.exe' -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        $foundFfprobe = Get-ChildItem -LiteralPath $wingetPackages -Filter 'ffprobe.exe' -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -eq $ffmpeg -and $null -ne $foundFfmpeg) { $ffmpeg = $foundFfmpeg.FullName }
        if ($null -eq $ffprobe -and $null -ne $foundFfprobe) { $ffprobe = $foundFfprobe.FullName }
    }

    if ($null -eq $ffmpeg) {
        if ($NonInteractive) { throw 'FFmpeg is not configured. Set its executable path in Settings.' }
        $ffmpeg = Read-ToolPath 'FFmpeg was not found automatically. Enter the full path to ffmpeg.exe (on C:)'
    }
    if ($null -eq $ffprobe) {
        $siblingProbe = Join-Path (Split-Path -Parent $ffmpeg) 'ffprobe.exe'
        if (Test-Path -LiteralPath $siblingProbe -PathType Leaf) { $ffprobe = $siblingProbe }
        elseif ($NonInteractive) { throw 'FFprobe is not configured. Set its executable path in Settings.' }
        else { $ffprobe = Read-ToolPath 'FFprobe was not found automatically. Enter the full path to ffprobe.exe (on C:)' }
    }

    if ([string]::IsNullOrWhiteSpace($InputFile)) {
        if ($NonInteractive) { throw 'Select an input video file before starting the encode.' }
        $defaultInput = 'D:\PPA-Test\Source\test.mkv'
        if (Test-Path -LiteralPath $defaultInput -PathType Leaf) {
            $typed = Read-Host "Source video path [$defaultInput]"
            if ([string]::IsNullOrWhiteSpace($typed)) { $InputFile = $defaultInput } else { $InputFile = $typed.Trim().Trim('"') }
        } else {
            $InputFile = (Read-Host 'Enter the full path to your source MKV/video').Trim().Trim('"')
        }
    } else {
        $InputFile = $InputFile.Trim().Trim('"')
    }

    if (-not (Test-Path -LiteralPath $InputFile -PathType Leaf)) { throw "Input file not found: $InputFile" }
    $InputFile = (Resolve-Path -LiteralPath $InputFile).Path
    if ($InputFile.Contains(',')) { throw 'The source path contains a comma. Rename the file/folder so the path has no commas; Shaka stream descriptors use commas as separators.' }

    Write-Host "`nSource:  $InputFile" -ForegroundColor Green
    Write-Host "FFmpeg:  $ffmpeg"
    Write-Host "FFprobe: $ffprobe"
    Write-Host "Shaka:   $shaka"

    Write-Section '1/6 - INSPECT SOURCE'
    $probe = Invoke-ProbeJson -Exe $ffprobe -Arguments @('-v','error','-show_streams','-show_format','-of','json',$InputFile) -Description 'source file'
    $videoStreams = @($probe.streams | Where-Object { $_.codec_type -eq 'video' -and ($null -eq $_.disposition -or [int]$_.disposition.attached_pic -ne 1) })
    $audioStreams = @($probe.streams | Where-Object { $_.codec_type -eq 'audio' })
    $subtitleStreams = @($probe.streams | Where-Object { $_.codec_type -eq 'subtitle' })
    if ($videoStreams.Count -lt 1) { throw 'No video stream was found in the source file.' }
    $video = $videoStreams[0]
    # Use FFprobe's decoded display raster dimensions. Prefer height/width, with
    # coded dimensions as a fallback for unusual container metadata.
    $sourceHeightValue = $video.height
    if ($null -eq $sourceHeightValue -or [int]$sourceHeightValue -le 0) { $sourceHeightValue = $video.coded_height }
    $sourceWidthValue = $video.width
    if ($null -eq $sourceWidthValue -or [int]$sourceWidthValue -le 0) { $sourceWidthValue = $video.coded_width }
    $sourceHeight = [int]$sourceHeightValue
    $sourceWidth = [int]$sourceWidthValue
    if ($sourceHeight -lt 1 -or $sourceWidth -lt 1) { throw 'Could not determine source video dimensions.' }

    $dar = Parse-Ratio ([string]$video.display_aspect_ratio)
    if ($dar -le 0) {
        $sar = Parse-Ratio ([string]$video.sample_aspect_ratio)
        if ($sar -gt 0) { $dar = ($sourceWidth / [double]$sourceHeight) * $sar }
        else { $dar = $sourceWidth / [double]$sourceHeight }
    }

    $fpsFraction = [string]$video.avg_frame_rate
    $fps = Parse-Ratio $fpsFraction
    if ($fps -le 0) { $fpsFraction = [string]$video.r_frame_rate; $fps = Parse-Ratio $fpsFraction }
    if ($fps -le 0) { $fps = 24.0; $fpsFraction = '24/1' }
    if ($fps -gt 60.0) {
        Write-Host 'Source frame rate exceeds 60 fps. Capping output at 60 fps for the H.264 profile.' -ForegroundColor Yellow
        $fps = 60.0
        $fpsFraction = '60/1'
    }
    if ($fps -lt 10.0) { throw "Source frame rate ($fps) is unusually low; refusing to guess an output frame rate." }

    # Keep video keyframes, audio/video packaging, and both subtitle outputs
    # on one shared segment target. Text tracks do not have a video resolution
    # or audio bitrate; their matching settings are presentation timestamps,
    # language/role metadata, and segment boundaries.
    $segmentDurationSeconds = 6.0
    $segmentDurationText = $segmentDurationSeconds.ToString([Globalization.CultureInfo]::InvariantCulture)
    $gop = [Math]::Max(1, [int][Math]::Round($fps * $segmentDurationSeconds, 0, [MidpointRounding]::AwayFromZero))
    $level = if ($fps -gt 30.0) { '4.2' } else { '4.1' }

    Write-Host ("Source video: {0}x{1}; display aspect ratio {2:N4}; {3:N3} fps" -f $sourceWidth,$sourceHeight,$dar,$fps) -ForegroundColor Green
    Write-Host ("Audio tracks: {0}; subtitle tracks: {1}" -f $audioStreams.Count,$subtitleStreams.Count)
    Write-Host ("H.264 AVC profile: High, Level {0}, 8-bit yuv420p; target GOP: {1} frames (~{2} seconds)" -f $level,$gop,$segmentDurationText)
    Write-Host 'The encoder will create standard rungs up to (but never above) the source height.' -ForegroundColor Green

    $sourceDir = Split-Path -Parent $InputFile
    if ((Split-Path -Leaf $sourceDir) -ieq 'Source') { $projectRoot = Split-Path -Parent $sourceDir } else { $projectRoot = $sourceDir }
    $baseName = [IO.Path]::GetFileNameWithoutExtension($InputFile)
    if ([string]::IsNullOrWhiteSpace($WorkRoot)) { $workRoot = Join-Path $projectRoot 'Work' }
    else { $workRoot = [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($WorkRoot)) }
    if ([string]::IsNullOrWhiteSpace($OutputRoot)) { $outputRoot = Join-Path $projectRoot 'Output' }
    else { $outputRoot = [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($OutputRoot)) }
    $workCompare = [IO.Path]::GetFullPath($workRoot).TrimEnd([char[]]@([IO.Path]::DirectorySeparatorChar,[IO.Path]::AltDirectorySeparatorChar))
    $outputCompare = [IO.Path]::GetFullPath($outputRoot).TrimEnd([char[]]@([IO.Path]::DirectorySeparatorChar,[IO.Path]::AltDirectorySeparatorChar))
    if ([StringComparer]::OrdinalIgnoreCase.Equals($workCompare,$outputCompare)) {
        throw 'Choose separate work and output folders. Intermediate files and the final HLS/DASH package must be kept apart.'
    }
    New-Item -ItemType Directory -Force -Path $workRoot,$outputRoot | Out-Null

    # Track metadata is supplied as JSON by the local GUI. The original defaults
    # are retained when a user leaves a name/language field unchanged or blank.
    $audioMetadata = @()
    $subtitleMetadata = @()
    $externalAudioMetadata = @()
    $externalSubtitleMetadata = @()
    # Read all four metadata files with a Windows PowerShell 5.1-safe helper.
    # Empty lists remain truly empty; only explicitly selected external files
    # can become external audio/subtitle tracks.
    $audioMetadata = @(Read-JsonArrayMetadata -Path $AudioMetadataPath -Label 'embedded audio')
    $subtitleMetadata = @(Read-JsonArrayMetadata -Path $SubtitleMetadataPath -Label 'embedded subtitle')
    $externalAudioMetadata = @(Read-JsonArrayMetadata -Path $ExternalAudioMetadataPath -Label 'external audio')
    $externalSubtitleMetadata = @(Read-JsonArrayMetadata -Path $ExternalSubtitleMetadataPath -Label 'external subtitle')
    Write-Host ("TRACK_METADATA_COUNTS|embedded_audio={0}|external_audio={1}|embedded_subtitles={2}|external_subtitles={3}" -f $audioMetadata.Count,$externalAudioMetadata.Count,$subtitleMetadata.Count,$externalSubtitleMetadata.Count) -ForegroundColor DarkGray
    if ($externalAudioMetadata.Count -eq 0) {
        Write-Host 'No external audio add-ons selected; using the video file audio tracks only.' -ForegroundColor DarkGray
    }
    if ($externalSubtitleMetadata.Count -eq 0) {
        Write-Host 'No external subtitle add-ons selected; using the video file subtitle tracks only.' -ForegroundColor DarkGray
    }
    $runStamp = Get-Date -Format 'yyyyMMdd_HHmmss'
    # Keep intermediates isolated per run beneath the selected work-root folder.
    $workDir = Join-Path $workRoot ("{0}_HlsDash_{1}" -f $baseName,$runStamp)
    # The final package is written directly into the exact output directory selected
    # in the GUI. Require an empty folder to prevent overwriting an existing package.
    if (Test-Path -LiteralPath $outputRoot -PathType Container) {
        $existingOutput = @(Get-ChildItem -LiteralPath $outputRoot -Force -ErrorAction Stop)
        if ($existingOutput.Count -gt 0) {
            throw "The selected output directory is not empty: $outputRoot. Choose or create an empty folder so an existing package is not overwritten."
        }
    }
    $packageDir = $outputRoot
    $encodedDir = Join-Path $workDir 'Video'
    $audioDir = Join-Path $workDir 'Audio'
    $subtitleDir = Join-Path $workDir 'Subtitles'
    New-Item -ItemType Directory -Force -Path $encodedDir,$audioDir,$subtitleDir,$packageDir | Out-Null

    Write-Section '2/6 - ENCODE H.264 VIDEO LADDER UP TO SOURCE RESOLUTION'
    # Average bitrates use a constrained-VBR ladder; maxrate is 1.5x average as Roku recommends.
    $ladder = @(
        @{ Height=360; Kbps=600 },
        @{ Height=480; Kbps=1200 },
        @{ Height=720; Kbps=2750 },
        @{ Height=1080; Kbps=5800 }
    )
    # Explicit rung selection avoids relying on display labels or rounded aspect
    # ratios: a 1080-pixel-high source must include 1080p; 720 includes through
    # 720p; 480 includes 360p + 480p. Never upscale.
    $selectedLadder = @()
    foreach ($rung in $ladder) {
        if ($sourceHeight -ge [int]$rung.Height) { $selectedLadder += $rung }
    }
    if ($selectedLadder.Count -eq 0) {
        throw ("Source height is {0}px, below the smallest 360p rung. No standard 360p rung can be generated without upscaling. Use a source at least 360 pixels high or add a custom low-resolution rung." -f $sourceHeight)
    }
    # Preserve the ascending order declared in $ladder above. Do not use
    # Sort-Object on hashtables here: Windows PowerShell 5.1 may retain their
    # original enumeration order instead of sorting numerically by Height.
    $selectedRungLabels = @($selectedLadder | ForEach-Object { "$($_.Height)p" })
    Write-Host ("SOURCE-LIMITED RUNG SELECTION: {0}" -f ($selectedRungLabels -join ', ')) -ForegroundColor Green
    if ($sourceHeight -ge 1080 -and @($selectedLadder | Where-Object { [int]$_.Height -eq 1080 }).Count -ne 1) {
        throw "1080p source detected ($sourceWidth x $sourceHeight), but the 1080p rung was not selected. Stopping before encoding."
    }

    $videoOutputs = @()
    $videoProgressIndex = 0
    foreach ($rendition in $selectedLadder) {
        $height = [int]$rendition.Height
        $width = [Math]::Max(2, [int]([Math]::Round((($height * $dar) / 2.0),0,[MidpointRounding]::AwayFromZero) * 2))
        $actualHeight = $height
        # Roku AVC renditions are capped at 1920x1080. Preserve aspect ratio for ultrawide sources.
        if ($width -gt 1920) {
            $width = 1920
            $actualHeight = [Math]::Max(2, [int]([Math]::Round(((1920.0 / $dar) / 2.0),0,[MidpointRounding]::AwayFromZero) * 2))
        }
        if ($actualHeight -gt 1080) { $actualHeight = 1080 }
        $kbps = [int]$rendition.Kbps
        $maxKbps = [int][Math]::Ceiling($kbps * 1.5)
        $bufferKbps = $kbps * 2
        $x264Params = ('keyint={0}:min-keyint={0}:scenecut=0:open-gop=0:repeat-headers=1' -f $gop)
        $outputVideo = Join-Path $encodedDir ("video_{0}p.mp4" -f $height)
        $vf = "scale=${width}:${actualHeight}:flags=lanczos,setsar=1"
        $encodeArgs = @(
            '-hide_banner','-y','-i',$InputFile,
            '-map',"0:$($video.index)",'-an','-sn','-dn',
            '-vf',$vf,
            '-c:v','libx264','-preset','slow','-tune','animation',
            '-profile:v','high','-level:v',$level,'-pix_fmt','yuv420p',
            '-b:v',("{0}k" -f $kbps),'-maxrate',("{0}k" -f $maxKbps),'-bufsize',("{0}k" -f $bufferKbps),
            '-r',$fpsFraction,
            '-g',([string]$gop),'-keyint_min',([string]$gop),'-sc_threshold','0',
            '-force_key_frames',('expr:gte(t,n_forced*' + $segmentDurationText + ')'),'-forced-idr','1',
            '-x264-params',$x264Params,'-flags','+cgop',
            '-video_track_timescale','90000','-movflags','+faststart',
            $outputVideo
        )
        $videoProgressIndex++
        Invoke-External -Exe $ffmpeg -Arguments $encodeArgs -Description ("Encode {0}p H.264 AVC ({1}x{2}, {3} kbps average / {4} kbps peak)" -f $height,$width,$actualHeight,$kbps,$maxKbps) -ProgressPhase 'video' -ProgressIndex $videoProgressIndex -ProgressCount $selectedLadder.Count
        if (-not (Test-Path -LiteralPath $outputVideo -PathType Leaf) -or (Get-Item -LiteralPath $outputVideo).Length -le 0) {
            throw ("FFmpeg reported success but the {0}p output file is missing or empty: {1}" -f $height,$outputVideo)
        }
        $encodedProbe = Invoke-ProbeJson -Exe $ffprobe -Arguments @('-v','error','-select_streams','v:0','-show_entries','stream=codec_name,width,height,profile,pix_fmt','-of','json',$outputVideo) -Description ("verify {0}p encoded video" -f $height)
        $encodedStream = @($encodedProbe.streams) | Select-Object -First 1
        if ($null -eq $encodedStream -or [int]$encodedStream.width -ne $width -or [int]$encodedStream.height -ne $actualHeight) {
            throw ("The {0}p encode did not produce the expected dimensions {1}x{2}." -f $height,$width,$actualHeight)
        }
        $videoOutputs += [pscustomobject]@{ Height=$height; Width=$width; ActualHeight=$actualHeight; Path=$outputVideo; Kbps=$kbps }
    }

    Write-Section '3/6 - CONVERT ALL AUDIO TO AAC-LC STEREO'
    $audioOutputs = @()
    $audioProgressTotal = $audioStreams.Count + $externalAudioMetadata.Count
    $englishAudioCount = @($audioStreams | Where-Object { (Normalize-Language (Get-TagValue $_ 'language')) -eq 'eng' }).Count
    for ($i = 0; $i -lt $audioStreams.Count; $i++) {
        $stream = $audioStreams[$i]
        $lang = Normalize-Language (Get-TagValue $stream 'language')
        $title = Get-TagValue $stream 'title'
        $display = $title
        if ([string]::IsNullOrWhiteSpace($display) -or $display -match '(?i)^(AC-?3|AAC|E-AC-3|DTS|FLAC|Opus).*(\d+\.\d+)?$') {
            $display = Get-LanguageName $lang
            if ($display -eq 'Audio') { $display = "Audio Track $($i+1)" }
        }
        if ($title -match '(?i)score|instrumental|music only') { $display = 'Isolated Score' }
        elseif ($lang -eq 'eng' -and $englishAudioCount -gt 1 -and $i -eq 2) { $display = 'Isolated Score' }
        elseif ($lang -eq 'eng' -and $englishAudioCount -gt 1 -and $display -eq 'English') { $display = "English Track $($i+1)" }

        if ($NonInteractive) {
            $trackMeta = $audioMetadata | Where-Object { [int]$_.index -eq $i } | Select-Object -First 1
            if ($null -ne $trackMeta) {
                if (-not [string]::IsNullOrWhiteSpace([string]$trackMeta.name)) { $display = ([string]$trackMeta.name).Trim() }
                if (-not [string]::IsNullOrWhiteSpace([string]$trackMeta.language)) { $lang = Normalize-Language ([string]$trackMeta.language) }
            }
        } else {
            $enteredName = Read-Host ("Audio track {0} display name [{1}]" -f ($i+1),$display)
            if (-not [string]::IsNullOrWhiteSpace($enteredName)) { $display = $enteredName.Trim() }
            if (-not $lang) {
                $enteredLang = Read-Host "Audio track $($i+1) language code (e.g. eng, jpn) [required]"
                if (-not [string]::IsNullOrWhiteSpace($enteredLang)) { $lang = Normalize-Language $enteredLang }
            }
        }
        if (-not $lang) { throw "Audio track $($i+1) has no valid language code. Set a three-letter language code in the HLS/DASH Encoder before starting." }

        $audioFile = Join-Path $audioDir ("audio_{0:D2}.mp4" -f ($i+1))
        $audioArgs = @(
            '-hide_banner','-y','-i',$InputFile,
            '-map',"0:$($stream.index)",'-vn','-sn','-dn',
            '-c:a','aac','-profile:a','aac_low','-b:a','128k','-ar','48000','-ac','2'
        )
        $audioArgs += @('-metadata:s:a:0',("language={0}" -f $lang),'-metadata:s:a:0',("title={0}" -f $display),'-movflags','+faststart',$audioFile)
        Invoke-External -Exe $ffmpeg -Arguments $audioArgs -Description ("Encode audio track {0}: {1} ({2}, AAC-LC stereo 128 kbps / 48 kHz)" -f ($i+1),$display,$lang) -ProgressPhase 'audio' -ProgressIndex ($i+1) -ProgressCount $audioProgressTotal
        $isDefaultAudio = ($null -ne $stream.disposition -and [int]$stream.disposition.default -eq 1)
        $audioOutputs += [pscustomobject]@{ Index=$audioOutputs.Count; Language=$lang; Name=$display; Path=$audioFile; IsDefault=$isDefaultAudio }
    }

    # External audio files are treated as additional soundtrack choices. Each
    # file contributes its first audio stream and is re-encoded to the same AAC
    # profile as embedded tracks. Their timestamps start at the media timeline
    # origin; users should select files already synchronized to the video.
    for ($i = 0; $i -lt $externalAudioMetadata.Count; $i++) {
        $trackMeta = $externalAudioMetadata[$i]
        $externalPath = Resolve-ExternalTrackPath -TrackMeta $trackMeta -TrackKind 'audio' -TrackNumber ($i+1)
        Write-Host ("Resolved external audio track {0}: {1}" -f ($i+1),(Split-Path -Leaf $externalPath)) -ForegroundColor DarkGray
        if (-not (Test-Path -LiteralPath $externalPath -PathType Leaf)) { throw "External audio file not found: $externalPath" }
        if ($externalPath.Contains(',')) { throw "External audio path contains a comma and cannot be used in a Shaka descriptor: $externalPath" }
        $lang = Normalize-Language ([string]$trackMeta.language)
        if (-not $lang) { throw "External audio track $($i+1) has no valid language code." }
        $display = ([string]$trackMeta.name).Trim()
        if ([string]::IsNullOrWhiteSpace($display)) { $display = [IO.Path]::GetFileNameWithoutExtension($externalPath) }
        $externalProbe = Invoke-ProbeJson -Exe $ffprobe -Arguments @('-v','error','-show_streams','-of','json',$externalPath) -Description ("external audio: {0}" -f $display)
        $externalStream = @($externalProbe.streams | Where-Object { $_.codec_type -eq 'audio' }) | Select-Object -First 1
        if ($null -eq $externalStream) { throw "No audio stream found in external file: $externalPath" }
        $audioFile = Join-Path $audioDir ("audio_{0:D2}.mp4" -f ($audioOutputs.Count+1))
        $audioArgs = @('-hide_banner','-y','-i',$externalPath,'-map',"0:$($externalStream.index)",'-vn','-sn','-dn','-c:a','aac','-profile:a','aac_low','-b:a','128k','-ar','48000','-ac','2','-metadata:s:a:0',("language={0}" -f $lang),'-metadata:s:a:0',("title={0}" -f $display),'-movflags','+faststart',$audioFile)
        Invoke-External -Exe $ffmpeg -Arguments $audioArgs -Description ("Encode external audio track {0}: {1} ({2})" -f ($i+1),$display,$lang) -ProgressPhase 'audio' -ProgressIndex ($audioStreams.Count+$i+1) -ProgressCount $audioProgressTotal
        if (-not (Test-Path -LiteralPath $audioFile -PathType Leaf) -or (Get-Item -LiteralPath $audioFile).Length -le 0) { throw "External audio track did not produce output: $display" }
        $audioOutputs += [pscustomobject]@{ Index=$audioOutputs.Count; Language=$lang; Name=$display; Path=$audioFile; IsDefault=($audioOutputs.Count -eq 0) }
    }

    Write-Section '4/6 - CONVERT SUBTITLES TO WEBVTT'
    $subtitleOutputs = @()
    $subtitleProgressTotal = @($subtitleStreams | Where-Object { [string]$_.codec_name -notmatch '^(hdmv_pgs_subtitle|dvd_subtitle|dvb_subtitle|xsub)$' }).Count + $externalSubtitleMetadata.Count
    $subtitleProgressIndex = 0
    for ($i = 0; $i -lt $subtitleStreams.Count; $i++) {
        $stream = $subtitleStreams[$i]
        $codec = [string]$stream.codec_name
        switch ($codec.ToLowerInvariant()) {
            { $_ -in @('subrip','srt') } { Write-Host "Detected SRT/SubRip text subtitle track $($i+1)." -ForegroundColor Green; break }
            { $_ -in @('ass','ssa') } { Write-Host "Detected ASS/SSA text subtitle track $($i+1). It will be converted to WebVTT; advanced styling may be simplified." -ForegroundColor Green; break }
            'mov_text' { Write-Host "Detected MP4 timed-text subtitle track $($i+1). Converting to WebVTT." -ForegroundColor Green; break }
        }
        if ($codec -match '^(hdmv_pgs_subtitle|dvd_subtitle|dvb_subtitle|xsub)$') {
            Write-Host "Skipping bitmap subtitle track $($i+1) ($codec): OCR is required before WebVTT conversion." -ForegroundColor Yellow
            continue
        }
        if ($i -eq 0) { $defaultName = 'English Song Lyrics (English Audio)' }
        elseif ($i -eq 1) { $defaultName = 'Full English Dialogue Translation (Japanese Audio)' }
        else { $defaultName = "Subtitle Track $($i+1)" }
        # The two known test tracks both contain English text. The subtitle language
        # describes the text itself, not the audio track that the subtitles accompany.
        $defaultTextLang = 'eng'
        $display = $defaultName
        $textLang = $defaultTextLang
        if ($NonInteractive) {
            $trackMeta = $subtitleMetadata | Where-Object { [int]$_.index -eq $i } | Select-Object -First 1
            if ($null -ne $trackMeta) {
                if (-not [string]::IsNullOrWhiteSpace([string]$trackMeta.name)) { $display = ([string]$trackMeta.name).Trim() }
                if (-not [string]::IsNullOrWhiteSpace([string]$trackMeta.language)) { $textLang = Normalize-Language ([string]$trackMeta.language) }
            }
        } else {
            $enteredDisplay = Read-Host ("Subtitle track {0} display name [{1}]" -f ($i+1),$defaultName)
            if (-not [string]::IsNullOrWhiteSpace($enteredDisplay)) { $display = $enteredDisplay.Trim() }
            $enteredLang = Read-Host ("Subtitle text language for '{0}' [eng]" -f $display)
            if (-not [string]::IsNullOrWhiteSpace($enteredLang)) { $textLang = Normalize-Language $enteredLang }
        }
        if (-not $textLang) { throw "Subtitle track $($i+1) has no valid language code. Set a three-letter language code in the HLS/DASH Encoder before starting." }

        # Normalize every supported text subtitle (SRT/SubRip, ASS/SSA,
        # mov_text/tx3g, WebVTT, and other FFmpeg-decodable text tracks) to a
        # standalone UTF-8 WebVTT file. Shaka then emits HLS WebVTT and DASH
        # WebVTT-in-ISO-BMFF (wvtt) from this same normalized source.
        $subtitleFile = Join-Path $subtitleDir ("subtitle_{0:D2}.vtt" -f ($i+1))
        $subArgs = @('-hide_banner','-y','-i',$InputFile,'-map',"0:$($stream.index)",'-c:s','webvtt','-f','webvtt',$subtitleFile)
        $subtitleProgressIndex++
        Invoke-External -Exe $ffmpeg -Arguments $subArgs -Description ("Convert subtitle track {0} ({1}) to WebVTT: {2}" -f ($i+1),$codec,$display) -ProgressPhase 'subtitle' -ProgressIndex $subtitleProgressIndex -ProgressCount $subtitleProgressTotal
        if (-not (Test-Path -LiteralPath $subtitleFile -PathType Leaf) -or (Get-Item -LiteralPath $subtitleFile).Length -le 0) {
            throw ("Subtitle track {0} did not produce a non-empty WebVTT file." -f ($i+1))
        }
        $vttHeader = [System.IO.File]::ReadAllText($subtitleFile)
        if ($vttHeader -notmatch '^\uFEFF?WEBVTT(?:[ \t\r\n]|$)') {
            throw ("Subtitle track {0} did not produce a valid WebVTT header." -f ($i+1))
        }
        $vttProbe = Invoke-ProbeJson -Exe $ffprobe -Arguments @('-v','error','-select_streams','s:0','-show_entries','stream=codec_name','-of','json',$subtitleFile) -Description ("verify normalized WebVTT: {0}" -f $display)
        $vttStream = @($vttProbe.streams) | Select-Object -First 1
        if ($null -eq $vttStream -or $vttStream.codec_name -ne 'webvtt') {
            throw ("Subtitle track {0} failed WebVTT codec verification." -f ($i+1))
        }
        $subtitleOutputs += [pscustomobject]@{ Index=$subtitleOutputs.Count; Language=$textLang; Name=$display; Path=$subtitleFile; SourceCodec=$codec }
    }

    # External SRT, ASS/SSA, and WebVTT are normalized with FFmpeg into the
    # same WebVTT representation used for embedded subtitle tracks.
    for ($i = 0; $i -lt $externalSubtitleMetadata.Count; $i++) {
        $trackMeta = $externalSubtitleMetadata[$i]
        $externalPath = Resolve-ExternalTrackPath -TrackMeta $trackMeta -TrackKind 'subtitle' -TrackNumber ($i+1)
        Write-Host ("Resolved external subtitle track {0}: {1}" -f ($i+1),(Split-Path -Leaf $externalPath)) -ForegroundColor DarkGray
        if (-not (Test-Path -LiteralPath $externalPath -PathType Leaf)) { throw "External subtitle file not found: $externalPath" }
        if ($externalPath.Contains(',')) { throw "External subtitle path contains a comma and cannot be used in a Shaka descriptor: $externalPath" }
        $extLang = Normalize-Language ([string]$trackMeta.language)
        if (-not $extLang) { throw "External subtitle track $($i+1) has no valid language code." }
        $display = ([string]$trackMeta.name).Trim()
        if ([string]::IsNullOrWhiteSpace($display)) { $display = [IO.Path]::GetFileNameWithoutExtension($externalPath) }
        $extProbe = Invoke-ProbeJson -Exe $ffprobe -Arguments @('-v','error','-show_streams','-of','json',$externalPath) -Description ("external subtitle: {0}" -f $display)
        $extStream = @($extProbe.streams | Where-Object { $_.codec_type -eq 'subtitle' }) | Select-Object -First 1
        if ($null -eq $extStream) { throw "No decodable text subtitle stream found in external file: $externalPath. Supported external formats are SRT, ASS/SSA, and WebVTT." }
        $extCodec = [string]$extStream.codec_name
        if ($extCodec -match '^(hdmv_pgs_subtitle|dvd_subtitle|dvb_subtitle|xsub)$') { throw "External subtitle '$display' is a bitmap format and cannot be converted to WebVTT without OCR." }
        $subtitleFile = Join-Path $subtitleDir ("subtitle_{0:D2}.vtt" -f ($subtitleOutputs.Count+1))
        $subArgs = @('-hide_banner','-y','-i',$externalPath,'-map',"0:$($extStream.index)",'-c:s','webvtt','-f','webvtt',$subtitleFile)
        $subtitleProgressIndex++
        Invoke-External -Exe $ffmpeg -Arguments $subArgs -Description ("Convert external subtitle track {0} ({1}) to WebVTT: {2}" -f ($i+1),$extCodec,$display) -ProgressPhase 'subtitle' -ProgressIndex $subtitleProgressIndex -ProgressCount $subtitleProgressTotal
        if (-not (Test-Path -LiteralPath $subtitleFile -PathType Leaf) -or (Get-Item -LiteralPath $subtitleFile).Length -le 0) { throw "External subtitle '$display' did not produce a non-empty WebVTT file." }
        $vttHeader = [System.IO.File]::ReadAllText($subtitleFile)
        if ($vttHeader -notmatch '^\uFEFF?WEBVTT(?:[ \t\r\n]|$)') { throw "External subtitle '$display' did not produce a valid WebVTT header." }
        $subtitleOutputs += [pscustomobject]@{ Index=$subtitleOutputs.Count; Language=$extLang; Name=$display; Path=$subtitleFile; SourceCodec=$extCodec }
    }

    Write-Section '5/6 - PACKAGE BOTH DASH AND HLS WITH SHAKA'
    $descriptors = New-Object 'System.Collections.Generic.List[string]'
    foreach ($v in $videoOutputs) {
        $h = [int]$v.Height
        $descriptor = "in=$($v.Path),stream=video,init_segment=video/${h}p/init.mp4,segment_template=video/${h}p/`$Number`$.m4s,playlist_name=video/${h}p/main.m3u8"
        $descriptors.Add($descriptor)
        New-Item -ItemType Directory -Force -Path (Join-Path $packageDir "video\${h}p") | Out-Null
    }

    $defaultAudio = $audioOutputs | Where-Object { $_.IsDefault } | Select-Object -First 1
    if ($null -eq $defaultAudio -and $audioOutputs.Count -gt 0) { $defaultAudio = $audioOutputs[0] }

    foreach ($a in $audioOutputs) {
        $audioSlug = 'track_{0:D2}_{1}' -f ($a.Index+1),(Convert-ToSlug $a.Name)
        $safeAudioName = $a.Name.Replace(',',' -').Replace('=','-').Replace('"','').Trim()
        # Each audio stream is an alternative soundtrack (including Isolated Score).
        # Mark only the selected default as DASH role=main.
        $dashRole = 'alternate'
        if ($null -ne $defaultAudio -and $a.Index -eq $defaultAudio.Index) { $dashRole = 'main' }
        if (-not $a.Language -or $a.Language -eq 'und') { throw "Audio track '$($a.Name)' has an unsupported undefined language. Choose a real language code." }
        $descriptor = "in=$($a.Path),stream=audio,language=$($a.Language),dash_roles=$dashRole,dash_label=$safeAudioName,init_segment=audio/$audioSlug/init.mp4,segment_template=audio/$audioSlug/`$Number`$.m4s,playlist_name=audio/$audioSlug/main.m3u8,hls_group_id=audio,hls_name=$safeAudioName"
        $descriptors.Add($descriptor)
        $a | Add-Member -NotePropertyName Slug -NotePropertyValue $audioSlug -Force
        New-Item -ItemType Directory -Force -Path (Join-Path $packageDir "audio\$audioSlug") | Out-Null
    }

    foreach ($s in $subtitleOutputs) {
        $textSlug = 'track_{0:D2}_{1}' -f ($s.Index+1),(Convert-ToSlug $s.Name)
        $safeTextName = $s.Name.Replace(',',' -').Replace('=','-').Replace('"','').Trim()
        # Shaka's documented dual-output pattern: DASH gets WebVTT in ISO-BMFF
        # (wvtt) segments; HLS gets ordinary WebVTT text segments. Both originate
        # from the exact same normalized VTT, language, and cue timestamps.
        if (-not $s.Language -or $s.Language -eq 'und') { throw "Subtitle track '$($s.Name)' has an unsupported undefined language. Choose a real language code." }
        $dashDescriptor = "in=$($s.Path),stream=text,input_format=webvtt,format=vtt+mp4,language=$($s.Language),dash_roles=subtitle,dash_label=$safeTextName,init_segment=text/$textSlug/init.mp4,segment_template=text/$textSlug/`$Number`$.m4s,dash_only=1"
        $hlsDescriptor = "in=$($s.Path),stream=text,input_format=webvtt,language=$($s.Language),segment_template=text/$textSlug/`$Number`$.vtt,playlist_name=text/$textSlug/main.m3u8,hls_group_id=subtitles,hls_name=$safeTextName,hls_only=1"
        $descriptors.Add($dashDescriptor)
        $descriptors.Add($hlsDescriptor)
        $s | Add-Member -NotePropertyName Slug -NotePropertyValue $textSlug -Force
        New-Item -ItemType Directory -Force -Path (Join-Path $packageDir "text\$textSlug") | Out-Null
    }

    if ($audioOutputs.Count -eq 0) { Write-Host 'WARNING: No audio tracks found; packaging video-only.' -ForegroundColor Yellow }
    if ($subtitleOutputs.Count -eq 0) { Write-Host 'WARNING: No compatible text subtitles found.' -ForegroundColor Yellow }

    Push-Location $packageDir
    try {
        # The single shared target applies to video, audio, DASH text (wvtt),
        # and HLS WebVTT. Forced IDR keyframes at the same timestamps align the
        # video variants; Shaka uses the same target for all media segmenters.
        $packagerArgs = @($descriptors.ToArray()) + @(
            '--segment_duration',$segmentDurationText,
            '--fragment_duration','1',
            '--generate_static_live_mpd',
            '--mpd_output','manifest.mpd',
            '--hls_master_playlist_output','master.m3u8',
            '--hls_playlist_type','VOD'
        )
        Invoke-External -Exe $shaka -Arguments $packagerArgs -Description 'Generate adaptive DASH MPD and HLS master playlist'

        # Canonicalize HLS metadata by matching each generated subtitle playlist
        # URI. Shaka versions may choose a default text group ID when writing
        # subtitle renditions; the group ID is not itself user-facing metadata.
        # Normalize it and every video variant's SUBTITLES reference together.
        $masterPath = Join-Path $packageDir 'master.m3u8'
        $masterLines = New-Object 'System.Collections.Generic.List[string]'
        $foundHlsSubtitleUris = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
        $foundHlsAudioUris = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
        foreach ($line in [System.IO.File]::ReadAllLines($masterPath)) {
            $updated = $line
            if ($line.StartsWith('#EXT-X-MEDIA:TYPE=AUDIO')) {
                $shouldDefault = $false
                $lineUri = Normalize-HlsUriPath (Get-HlsAttributeValue -Line $line -Name 'URI')
                foreach ($a in $audioOutputs) {
                    $expectedUri = 'audio/' + $a.Slug + '/main.m3u8'
                    if ($lineUri.EndsWith($expectedUri,[System.StringComparison]::OrdinalIgnoreCase)) {
                        $safeAudioName = ([string]$a.Name).Replace(',',' -').Replace('=','-').Replace('"','').Trim()
                        $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'GROUP-ID' -Value 'audio'
                        $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'LANGUAGE' -Value ([string]$a.Language)
                        $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'NAME' -Value $safeAudioName
                        [void]$foundHlsAudioUris.Add($expectedUri)
                        if ($null -ne $defaultAudio -and $a.Index -eq $defaultAudio.Index) { $shouldDefault = $true }
                        else { $shouldDefault = $false }
                        break
                    }
                }
                if ($updated -match 'DEFAULT=(YES|NO)') {
                    if ($shouldDefault) { $updated = $updated -replace 'DEFAULT=(YES|NO)','DEFAULT=YES' }
                    else { $updated = $updated -replace 'DEFAULT=(YES|NO)','DEFAULT=NO' }
                }
                if ($updated -notmatch 'AUTOSELECT=') { $updated += ',AUTOSELECT=YES' }
            }
            elseif ($line.StartsWith('#EXT-X-MEDIA:TYPE=SUBTITLES')) {
                $lineUri = Normalize-HlsUriPath (Get-HlsAttributeValue -Line $line -Name 'URI')
                foreach ($s in $subtitleOutputs) {
                    $expectedUri = 'text/' + $s.Slug + '/main.m3u8'
                    if ($lineUri.EndsWith($expectedUri,[System.StringComparison]::OrdinalIgnoreCase)) {
                        $safeTextName = ([string]$s.Name).Replace(',',' -').Replace('=','-').Replace('"','').Trim()
                        $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'GROUP-ID' -Value 'subtitles'
                        $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'LANGUAGE' -Value ([string]$s.Language)
                        $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'NAME' -Value $safeTextName
                        if ($updated -match 'DEFAULT=(YES|NO)') { $updated = $updated -replace 'DEFAULT=(YES|NO)','DEFAULT=NO' }
                        else { $updated += ',DEFAULT=NO' }
                        if ($updated -notmatch 'AUTOSELECT=') { $updated += ',AUTOSELECT=YES' }
                        [void]$foundHlsSubtitleUris.Add($expectedUri)
                        break
                    }
                }
            }
            elseif ($line.StartsWith('#EXT-X-STREAM-INF:')) {
                if ($audioOutputs.Count -gt 0) { $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'AUDIO' -Value 'audio' }
                if ($subtitleOutputs.Count -gt 0) { $updated = Set-HlsQuotedAttributeValue -Line $updated -Name 'SUBTITLES' -Value 'subtitles' }
            }
            $masterLines.Add($updated)
        }
        foreach ($s in $subtitleOutputs) {
            $expectedUri = 'text/' + $s.Slug + '/main.m3u8'
            if (-not $foundHlsSubtitleUris.Contains($expectedUri)) {
                throw ("Shaka master playlist has no subtitle rendition URI for '{0}': {1}" -f $s.Name,$expectedUri)
            }
        }
        foreach ($a in $audioOutputs) {
            $expectedUri = 'audio/' + $a.Slug + '/main.m3u8'
            if (-not $foundHlsAudioUris.Contains($expectedUri)) {
                throw ("Shaka master playlist has no audio rendition URI for '{0}': {1}" -f $a.Name,$expectedUri)
            }
        }
        [System.IO.File]::WriteAllLines($masterPath,$masterLines,[System.Text.UTF8Encoding]::new($false))
    }
    finally { Pop-Location }

    Write-Section '6/6 - VALIDATE HLS/DASH OUTPUT'
    $mpdPath = Join-Path $packageDir 'manifest.mpd'
    $masterPath = Join-Path $packageDir 'master.m3u8'
    if (-not (Test-Path -LiteralPath $mpdPath -PathType Leaf)) { throw 'Shaka Packager did not create manifest.mpd.' }
    if (-not (Test-Path -LiteralPath $masterPath -PathType Leaf)) { throw 'Shaka Packager did not create master.m3u8.' }

    $masterText = [System.IO.File]::ReadAllText($masterPath)
    $mpdText = [System.IO.File]::ReadAllText($mpdPath)
    $hlsVideoCount = [regex]::Matches($masterText,'(?m)^#EXT-X-STREAM-INF:').Count
    $hlsAudioCount = [regex]::Matches($masterText,'(?m)^#EXT-X-MEDIA:TYPE=AUDIO').Count
    $hlsTextCount = [regex]::Matches($masterText,'(?m)^#EXT-X-MEDIA:TYPE=SUBTITLES').Count
    $mpdAudioCount = [regex]::Matches($mpdText,'contentType="audio"').Count
    $mpdTextCount = [regex]::Matches($mpdText,'contentType="text"').Count
    $mpdVideoRepresentations = 0
    $videoAdaptations = [regex]::Matches($mpdText,'(?s)<AdaptationSet(?=[^>]*contentType="video")([^>]*)>(.*?)</AdaptationSet>')
    foreach ($videoAdaptation in $videoAdaptations) {
        $mpdVideoRepresentations += [regex]::Matches($videoAdaptation.Groups[2].Value,'<Representation\b').Count
    }

    $videoSegmentCount = @(Get-ChildItem -LiteralPath (Join-Path $packageDir 'video') -Filter '*.m4s' -Recurse -File -ErrorAction SilentlyContinue).Count
    $audioSegmentCount = @(Get-ChildItem -LiteralPath (Join-Path $packageDir 'audio') -Filter '*.m4s' -Recurse -File -ErrorAction SilentlyContinue).Count
    $dashTextSegmentCount = @(Get-ChildItem -LiteralPath (Join-Path $packageDir 'text') -Filter '*.m4s' -Recurse -File -ErrorAction SilentlyContinue).Count
    $hlsTextSegmentCount = @(Get-ChildItem -LiteralPath (Join-Path $packageDir 'text') -Filter '*.vtt' -Recurse -File -ErrorAction SilentlyContinue).Count

    Write-Host ("HLS video variants: {0} (expected {1})" -f $hlsVideoCount,$videoOutputs.Count)
    Write-Host ("HLS AAC audio tracks: {0} (expected {1})" -f $hlsAudioCount,$audioOutputs.Count)
    Write-Host ("HLS subtitle tracks: {0} (expected {1})" -f $hlsTextCount,$subtitleOutputs.Count)
    Write-Host ("DASH video representations: {0} (expected {1})" -f $mpdVideoRepresentations,$videoOutputs.Count)
    Write-Host ("DASH audio AdaptationSets: {0} (expected {1})" -f $mpdAudioCount,$audioOutputs.Count)
    Write-Host ("DASH text AdaptationSets: {0} (expected {1})" -f $mpdTextCount,$subtitleOutputs.Count)
    Write-Host ("Media segments: video={0}, audio={1}, DASH text={2}, HLS VTT={3}" -f $videoSegmentCount,$audioSegmentCount,$dashTextSegmentCount,$hlsTextSegmentCount)

    # Validate every subtitle rendition independently in both delivery formats.
    # A top-level count alone can hide a missing playlist or broken segment URI.
    $dashXml = New-Object System.Xml.XmlDocument
    $dashXml.PreserveWhitespace = $true
    $dashXml.Load($mpdPath)
    $dashTextSets = @($dashXml.SelectNodes("//*[local-name()='AdaptationSet'][@contentType='text']"))

    # DASH metadata is normalized per track-specific SegmentTemplate URI.
    # This binds language, human-readable label, and role to the exact media
    # files emitted for each track, for embedded and externally added tracks.
    foreach ($a in $audioOutputs) {
        $audioSlug = [string]$a.Slug
        $safeAudioName = ([string]$a.Name).Replace(',',' -').Replace('=','-').Replace('"','').Trim()
        $audioRole = 'alternate'
        if ($null -ne $defaultAudio -and $a.Index -eq $defaultAudio.Index) { $audioRole = 'main' }
        $matchingSet = Find-DashAdaptationSetByTemplate -Document $dashXml -ContentType 'audio' -PathToken ("audio/{0}/" -f $audioSlug)
        if ($null -eq $matchingSet) { throw ("DASH MPD is missing the audio AdaptationSet for '{0}' (expected audio/{1}/)." -f $a.Name,$audioSlug) }
        Set-DashAdaptationMetadata -Document $dashXml -AdaptationSet $matchingSet -Language ([string]$a.Language) -DisplayName $safeAudioName -Role $audioRole
    }
    foreach ($a in $audioOutputs) {
        $audioSlug = [string]$a.Slug
        $safeAudioName = ([string]$a.Name).Replace(',',' -').Replace('=','-').Replace('"','').Trim()
        $audioPlaylistPath = Join-Path $packageDir ("audio\{0}\main.m3u8" -f $audioSlug)
        if (-not (Test-Path -LiteralPath $audioPlaylistPath -PathType Leaf)) { throw ("HLS audio playlist is missing for '{0}': {1}" -f $a.Name,$audioPlaylistPath) }
        $audioPlaylistLines = [System.IO.File]::ReadAllLines($audioPlaylistPath)
        if ($audioPlaylistLines.Count -eq 0 -or $audioPlaylistLines[0].Trim() -ne '#EXTM3U' -or ($audioPlaylistLines -notcontains '#EXT-X-ENDLIST')) { throw ("HLS audio playlist for '{0}' is not a complete VOD playlist." -f $a.Name) }
        $audioUris = @($audioPlaylistLines | Where-Object { -not [string]::IsNullOrWhiteSpace($_) -and -not $_.StartsWith('#') })
        if ($audioUris.Count -eq 0) { throw ("HLS audio playlist for '{0}' contains no media segments." -f $a.Name) }
        foreach ($uri in $audioUris) {
            $segmentPath = Join-Path (Split-Path -Parent $audioPlaylistPath) $uri
            if (-not (Test-Path -LiteralPath $segmentPath -PathType Leaf)) { throw ("HLS audio segment is missing for '{0}': {1}" -f $a.Name,$segmentPath) }
        }
        $expectedAudioReference = 'audio/' + $audioSlug + '/main.m3u8'
        $hlsAudioLine = @($masterText -split "`r?`n" | Where-Object {
            $_.StartsWith('#EXT-X-MEDIA:TYPE=AUDIO') -and (Normalize-HlsUriPath (Get-HlsAttributeValue -Line $_ -Name 'URI')).EndsWith($expectedAudioReference,[System.StringComparison]::OrdinalIgnoreCase)
        }) | Select-Object -First 1
        if ([string]::IsNullOrWhiteSpace([string]$hlsAudioLine)) { throw ("HLS master playlist does not expose audio track '{0}' at URI '{1}'." -f $a.Name,$expectedAudioReference) }
        $actualAudioLanguage = Get-HlsAttributeValue -Line $hlsAudioLine -Name 'LANGUAGE'
        $actualAudioName = Get-HlsAttributeValue -Line $hlsAudioLine -Name 'NAME'
        $actualAudioGroup = Get-HlsAttributeValue -Line $hlsAudioLine -Name 'GROUP-ID'
        if ($actualAudioLanguage -ne [string]$a.Language -or $actualAudioName -ne $safeAudioName -or $actualAudioGroup -ne 'audio') {
            throw ("HLS audio metadata mismatch for '{0}'. Expected NAME='{1}', LANGUAGE='{2}', GROUP-ID='audio'; actual NAME='{3}', LANGUAGE='{4}', GROUP-ID='{5}'. HLS tag: {6}" -f $a.Name,$safeAudioName,$a.Language,$actualAudioName,$actualAudioLanguage,$actualAudioGroup,$hlsAudioLine)
        }
        $audioVariantLines = @($masterText -split "`r?`n" | Where-Object { $_.StartsWith('#EXT-X-STREAM-INF:') })
        foreach ($variantLine in $audioVariantLines) {
            if ((Get-HlsAttributeValue -Line $variantLine -Name 'AUDIO') -ne 'audio') { throw ("HLS video variant does not reference the audio group for '{0}'. Actual variant tag: {1}" -f $a.Name,$variantLine) }
        }
    }

    foreach ($a in $audioOutputs) {
        $audioSlug = [string]$a.Slug
        $safeAudioName = ([string]$a.Name).Replace(',',' -').Replace('=','-').Replace('"','').Trim()
        $matchingDashAudioSet = Find-DashAdaptationSetByTemplate -Document $dashXml -ContentType 'audio' -PathToken ("audio/{0}/" -f $audioSlug)
        if ($null -eq $matchingDashAudioSet) { throw ("DASH MPD is missing the audio AdaptationSet for '{0}'." -f $a.Name) }
        if ($matchingDashAudioSet.GetAttribute('lang') -ne $a.Language) { throw ("DASH audio language does not match selected language for '{0}'. Expected '{1}', actual '{2}'." -f $a.Name,$a.Language,$matchingDashAudioSet.GetAttribute('lang')) }
        $audioDashLabel = $matchingDashAudioSet.SelectSingleNode("./*[local-name()='Label']")
        if ($null -eq $audioDashLabel -or $audioDashLabel.InnerText.Trim() -ne $safeAudioName) { throw ("DASH audio label does not match selected track name for '{0}'." -f $a.Name) }
        $audioDashRole = $matchingDashAudioSet.SelectSingleNode("./*[local-name()='Role']")
        $expectedAudioRole = 'alternate'
        if ($null -ne $defaultAudio -and $a.Index -eq $defaultAudio.Index) { $expectedAudioRole = 'main' }
        if ($null -eq $audioDashRole -or $audioDashRole.GetAttribute('value') -ne $expectedAudioRole) { throw ("DASH audio role does not match selected default/alternate status for '{0}'." -f $a.Name) }
        $audioDashRep = $matchingDashAudioSet.SelectSingleNode("./*[local-name()='Representation']")
        if ($null -eq $audioDashRep -or $audioDashRep.GetAttribute('codecs') -notmatch '(?i)mp4a\.40\.2') { throw ("DASH audio '{0}' is not advertised as AAC-LC." -f $a.Name) }
        $audioDashTemplate = $audioDashRep.SelectSingleNode("./*[local-name()='SegmentTemplate']")
        if ($null -eq $audioDashTemplate) { $audioDashTemplate = $matchingDashAudioSet.SelectSingleNode("./*[local-name()='SegmentTemplate']") }
        if ($null -eq $audioDashTemplate) { throw ("DASH audio '{0}' has no SegmentTemplate." -f $a.Name) }
        $audioInitRelative = $audioDashTemplate.GetAttribute('initialization').Replace('/',[string][IO.Path]::DirectorySeparatorChar)
        $audioInitPath = Join-Path $packageDir $audioInitRelative
        if (-not (Test-Path -LiteralPath $audioInitPath -PathType Leaf)) { throw ("DASH audio initialization segment is missing for '{0}': {1}" -f $a.Name,$audioInitPath) }
        $audioDashDir = Join-Path $packageDir ("audio\{0}" -f $audioSlug)
        $audioDashSegments = @(Get-ChildItem -LiteralPath $audioDashDir -Filter '*.m4s' -File -ErrorAction SilentlyContinue)
        if ($audioDashSegments.Count -eq 0) { throw ("DASH audio '{0}' has no fragmented MP4 media segments." -f $a.Name) }
    }

    foreach ($s in $subtitleOutputs) {
        $textSlug = [string]$s.Slug
        $safeTextName = ([string]$s.Name).Replace(',',' -').Replace('=','-').Replace('"','').Trim()
        $matchingSet = Find-DashAdaptationSetByTemplate -Document $dashXml -ContentType 'text' -PathToken ("text/{0}/" -f $textSlug)
        if ($null -eq $matchingSet) { throw ("DASH MPD is missing the text AdaptationSet for '{0}' (expected text/{1}/)." -f $s.Name,$textSlug) }
        Set-DashAdaptationMetadata -Document $dashXml -AdaptationSet $matchingSet -Language ([string]$s.Language) -DisplayName $safeTextName -Role 'subtitle'
    }
    $dashXml.Save($mpdPath)
    $mpdText = [System.IO.File]::ReadAllText($mpdPath)
    $dashTextSets = @($dashXml.SelectNodes("//*[local-name()='AdaptationSet'][@contentType='text']"))

    foreach ($s in $subtitleOutputs) {
        $textSlug = [string]$s.Slug
        $safeTextName = ([string]$s.Name).Replace(',',' -').Replace('=','-').Replace('"','').Trim()
        $hlsPlaylistPath = Join-Path $packageDir ("text\{0}\main.m3u8" -f $textSlug)
        if (-not (Test-Path -LiteralPath $hlsPlaylistPath -PathType Leaf)) {
            throw ("HLS subtitle playlist is missing for '{0}': {1}" -f $s.Name,$hlsPlaylistPath)
        }
        $hlsLines = [System.IO.File]::ReadAllLines($hlsPlaylistPath)
        if ($hlsLines.Count -eq 0 -or $hlsLines[0].Trim() -ne '#EXTM3U' -or ($hlsLines -notcontains '#EXT-X-ENDLIST')) {
            throw ("HLS subtitle playlist for '{0}' is not a complete VOD playlist." -f $s.Name)
        }
        $hlsUris = @($hlsLines | Where-Object { -not [string]::IsNullOrWhiteSpace($_) -and -not $_.StartsWith('#') })
        if ($hlsUris.Count -eq 0) { throw ("HLS subtitle playlist for '{0}' contains no WebVTT segments." -f $s.Name) }
        foreach ($uri in $hlsUris) {
            if ($uri -notmatch '(?i)\.vtt(?:\?.*)?$') { throw ("HLS subtitle playlist for '{0}' references a non-WebVTT segment: {1}" -f $s.Name,$uri) }
            $segmentPath = Join-Path (Split-Path -Parent $hlsPlaylistPath) $uri
            if (-not (Test-Path -LiteralPath $segmentPath -PathType Leaf)) { throw ("HLS subtitle segment is missing for '{0}': {1}" -f $s.Name,$segmentPath) }
            $segmentHeader = [System.IO.File]::ReadAllText($segmentPath)
            if ($segmentHeader -notmatch '^\uFEFF?WEBVTT(?:[ \t\r\n]|$)') { throw ("HLS subtitle segment is not valid WebVTT for '{0}': {1}" -f $s.Name,$segmentPath) }
        }
        $expectedHlsReference = 'text/' + $textSlug + '/main.m3u8'
        $hlsMediaLine = @($masterText -split "`r?`n" | Where-Object {
            $_.StartsWith('#EXT-X-MEDIA:TYPE=SUBTITLES') -and
            (Normalize-HlsUriPath (Get-HlsAttributeValue -Line $_ -Name 'URI')).EndsWith($expectedHlsReference,[System.StringComparison]::OrdinalIgnoreCase)
        }) | Select-Object -First 1
        if ([string]::IsNullOrWhiteSpace([string]$hlsMediaLine)) {
            throw ("HLS master playlist does not expose subtitle rendition '{0}' at URI '{1}'." -f $s.Name,$expectedHlsReference)
        }
        $actualHlsLanguage = Get-HlsAttributeValue -Line $hlsMediaLine -Name 'LANGUAGE'
        $actualHlsName = Get-HlsAttributeValue -Line $hlsMediaLine -Name 'NAME'
        $actualHlsGroup = Get-HlsAttributeValue -Line $hlsMediaLine -Name 'GROUP-ID'
        if ($actualHlsLanguage -ne [string]$s.Language -or $actualHlsName -ne $safeTextName -or [string]::IsNullOrWhiteSpace($actualHlsGroup)) {
            throw ("HLS subtitle metadata mismatch for '{0}'. Expected NAME='{1}', LANGUAGE='{2}', and a non-empty GROUP-ID; actual NAME='{3}', LANGUAGE='{4}', GROUP-ID='{5}'. HLS tag: {6}" -f $s.Name,$safeTextName,$s.Language,$actualHlsName,$actualHlsLanguage,$actualHlsGroup,$hlsMediaLine)
        }
        $subtitleVariantLines = @($masterText -split "`r?`n" | Where-Object { $_.StartsWith('#EXT-X-STREAM-INF:') })
        if ($subtitleVariantLines.Count -eq 0) { throw 'HLS master playlist has no video variant entries.' }
        foreach ($variantLine in $subtitleVariantLines) {
            $variantSubtitleGroup = Get-HlsAttributeValue -Line $variantLine -Name 'SUBTITLES'
            if ($variantSubtitleGroup -ne $actualHlsGroup) {
                throw ("HLS video variant does not reference subtitle group '{0}' for track '{1}'. Actual variant tag: {2}" -f $actualHlsGroup,$s.Name,$variantLine)
            }
        }

        $matchingDashSet = $null
        foreach ($set in $dashTextSets) {
            $rep = $set.SelectSingleNode("./*[local-name()='Representation']")
            $template = $null
            if ($null -ne $rep) { $template = $rep.SelectSingleNode("./*[local-name()='SegmentTemplate']") }
            if ($null -eq $template) { $template = $set.SelectSingleNode("./*[local-name()='SegmentTemplate']") }
            if ($null -ne $template -and $template.GetAttribute('media').Contains("text/$textSlug/")) {
                $matchingDashSet = $set
                break
            }
        }
        if ($null -eq $matchingDashSet) { throw ("DASH MPD is missing the text AdaptationSet for '{0}'." -f $s.Name) }
        if ($matchingDashSet.GetAttribute('lang') -ne $s.Language) {
            throw ("DASH subtitle language does not match the selected language for '{0}'. Expected '{1}', actual '{2}'." -f $s.Name,$s.Language,$matchingDashSet.GetAttribute('lang'))
        }
        $dashLabel = $matchingDashSet.SelectSingleNode("./*[local-name()='Label']")
        if ($null -eq $dashLabel -or $dashLabel.InnerText.Trim() -ne $safeTextName) {
            $actualDashLabel = ''
            if ($null -ne $dashLabel) { $actualDashLabel = $dashLabel.InnerText.Trim() }
            throw ("DASH subtitle label does not match the selected track name for '{0}'. Expected '{1}', actual '{2}'." -f $s.Name,$safeTextName,$actualDashLabel)
        }
        $dashRole = $matchingDashSet.SelectSingleNode("./*[local-name()='Role']")
        if ($null -eq $dashRole -or $dashRole.GetAttribute('value') -notmatch '(?i)^subtitle$') {
            throw ("DASH subtitle role is missing or incorrect for '{0}'." -f $s.Name)
        }
        $dashRep = $matchingDashSet.SelectSingleNode("./*[local-name()='Representation']")
        if ($null -eq $dashRep -or $dashRep.GetAttribute('codecs') -notmatch '(?i)wvtt') {
            throw ("DASH subtitle '{0}' is not packaged as WebVTT-in-MP4 (wvtt)." -f $s.Name)
        }
        $dashTemplate = $dashRep.SelectSingleNode("./*[local-name()='SegmentTemplate']")
        if ($null -eq $dashTemplate) { $dashTemplate = $matchingDashSet.SelectSingleNode("./*[local-name()='SegmentTemplate']") }
        if ($null -eq $dashTemplate) { throw ("DASH subtitle '{0}' has no SegmentTemplate." -f $s.Name) }
        $initRelative = $dashTemplate.GetAttribute('initialization').Replace('/',[string][IO.Path]::DirectorySeparatorChar)
        $initPath = Join-Path $packageDir $initRelative
        if (-not (Test-Path -LiteralPath $initPath -PathType Leaf)) { throw ("DASH subtitle initialization segment is missing for '{0}': {1}" -f $s.Name,$initPath) }
        $dashTrackDir = Join-Path $packageDir ("text\{0}" -f $textSlug)
        $trackDashSegments = @(Get-ChildItem -LiteralPath $dashTrackDir -Filter '*.m4s' -File -ErrorAction SilentlyContinue)
        if ($trackDashSegments.Count -eq 0) { throw ("DASH subtitle '{0}' has no fragmented-MP4 WebVTT media segments." -f $s.Name) }
        Write-Host ("Subtitle validated: {0} ({1}) -> HLS WebVTT: {2} segment(s); DASH wvtt: {3} segment(s); shared target: {4}s" -f $s.Name,$s.Language,$hlsUris.Count,$trackDashSegments.Count,$segmentDurationText) -ForegroundColor Green
    }

    $codecProblems = @()
    if ($masterText -notmatch '(?i)avc1') { $codecProblems += 'HLS master does not advertise AVC/H.264 (avc1).' }
    if ($mpdText -notmatch '(?i)avc1') { $codecProblems += 'DASH MPD does not advertise AVC/H.264 (avc1).' }
    if ($masterText -match '(?i)hvc1|hev1|ac-3|ec-3' -or $mpdText -match '(?i)hvc1|hev1|ac-3|ec-3') {
        $codecProblems += 'A HEVC or Dolby audio codec string was found; review the manifests because the generated output should be H.264/AAC only.'
    }
    if ($masterText -notmatch '(?i)mp4a\.40\.2' -or $mpdText -notmatch '(?i)mp4a\.40\.2') {
        Write-Host 'NOTE: AAC may be identified in audio AdaptationSets/playlist metadata rather than a top-level CODECS string. Verify codec metadata if this note appears.' -ForegroundColor Yellow
    }

    $expectedHeights = @($selectedLadder | ForEach-Object { [int]$_.Height })
    $actualHeights = @($videoOutputs | ForEach-Object { [int]$_.Height })
    if ($sourceHeight -ge 1080 -and @($videoOutputs | Where-Object { [int]$_.Height -eq 1080 }).Count -ne 1) {
        $codecProblems += 'The source is at least 1080 pixels high, but a 1080p encode was not produced.'
    }
    foreach ($expectedHeight in $expectedHeights) {
        if (@($videoOutputs | Where-Object { $_.Height -eq $expectedHeight }).Count -ne 1) {
            $codecProblems += ("Missing expected {0}p video rendition." -f $expectedHeight)
        }
    }
    foreach ($actualHeight in $actualHeights) {
        if ($actualHeight -gt $sourceHeight) {
            $codecProblems += ("Unexpected {0}p rendition exceeds source height {1}px." -f $actualHeight,$sourceHeight)
        }
    }
    if ($videoOutputs.Count -ne $expectedHeights.Count) {
        $codecProblems += ("Expected {0} source-limited video renditions ({1}), but encoded {2}." -f $expectedHeights.Count,($expectedHeights -join '/'),$videoOutputs.Count)
    }
    if ($hlsVideoCount -ne $videoOutputs.Count -or $hlsAudioCount -ne $audioOutputs.Count -or $hlsTextCount -ne $subtitleOutputs.Count -or $mpdVideoRepresentations -ne $videoOutputs.Count -or $mpdAudioCount -ne $audioOutputs.Count -or $mpdTextCount -ne $subtitleOutputs.Count) {
        $codecProblems += 'Manifest track counts do not match the prepared tracks.'
    }
    if ($sourceHeight -ge 1080) {
        # Shaka Packager places width/height on the video AdaptationSet, not
        # necessarily on each Representation. Inspect the AdaptationSet attrs.
        $has1080Dash = $false
        foreach ($videoAdaptation in $videoAdaptations) {
            $videoAttrs = $videoAdaptation.Groups[1].Value
            if ($videoAttrs -match '(?i)(?:^|\s)height="1080"(?:\s|$)') { $has1080Dash = $true }
        }
        if (-not $has1080Dash) {
            $codecProblems += 'The source is 1080p, but the DASH MPD does not contain a video AdaptationSet with height=1080.'
        }
    }
    if ($sourceHeight -ge 1080 -and $masterText -notmatch '(?i)video/1080p/main\.m3u8') {
        $codecProblems += 'The source is 1080p, but the HLS master does not reference the 1080p variant playlist.'
    }
    if ($videoSegmentCount -eq 0 -or ($audioOutputs.Count -gt 0 -and $audioSegmentCount -eq 0)) {
        throw 'Package validation failed: expected video or audio segments are missing.'
    }
    if ($subtitleOutputs.Count -gt 0 -and ($dashTextSegmentCount -eq 0 -or $hlsTextSegmentCount -eq 0)) {
        throw 'Package validation failed: expected DASH/HLS subtitle segments are missing.'
    }

    # Validate each encoded intermediate: H.264 8-bit 4:2:0 and AAC-LC stereo 48 kHz.
    foreach ($v in $videoOutputs) {
        $vProbe = Invoke-ProbeJson -Exe $ffprobe -Arguments @('-v','error','-select_streams','v:0','-show_entries','stream=codec_name,profile,pix_fmt,width,height','-of','json',$v.Path) -Description ("encoded {0}p video" -f $v.Height)
        $vs = @($vProbe.streams) | Select-Object -First 1
        if ($null -eq $vs -or $vs.codec_name -ne 'h264' -or $vs.pix_fmt -ne 'yuv420p' -or [int]$vs.width -ne [int]$v.Width -or [int]$vs.height -ne [int]$v.ActualHeight) {
            $codecProblems += ("{0}p intermediate is not the expected H.264 8-bit yuv420p at {1}x{2}." -f $v.Height,$v.Width,$v.ActualHeight)
        }
    }
    foreach ($a in $audioOutputs) {
        $aProbe = Invoke-ProbeJson -Exe $ffprobe -Arguments @('-v','error','-select_streams','a:0','-show_entries','stream=codec_name,profile,sample_rate,channels','-of','json',$a.Path) -Description ("AAC audio: {0}" -f $a.Name)
        $as = @($aProbe.streams) | Select-Object -First 1
        if ($null -eq $as -or $as.codec_name -ne 'aac' -or $as.profile -notmatch 'LC' -or [int]$as.sample_rate -ne 48000 -or [int]$as.channels -ne 2) {
            $codecProblems += ("Audio track '{0}' did not validate as AAC-LC stereo 48 kHz." -f $a.Name)
        }
    }

    if ($codecProblems.Count -gt 0) {
        Write-Host ''
        foreach ($problem in $codecProblems) { Write-Host ("WARNING: {0}" -f $problem) -ForegroundColor Yellow }
        Write-Host 'The package was created, but review these items before publishing.' -ForegroundColor Yellow
    } else {
        Write-Host ("Codec, source-limited resolution-rung ({0}) and manifest-count checks passed." -f (($expectedHeights | ForEach-Object { "$($_)p" }) -join ', ')) -ForegroundColor Green
    }

    Write-Section 'COMPLETE'
    Write-Host 'HLS/DASH adaptive package created.' -ForegroundColor Green
    Write-Host "Source:  $InputFile"
    Write-Host "Work:    $workDir"
    Write-Host "OUTPUT_FOLDER: $packageDir" -ForegroundColor Green
    Write-Host "Output:  $packageDir" -ForegroundColor Green
    Write-Host ''
    Write-Host ("Video renditions (source height: {0}px; no upscaling):" -f $sourceHeight) -ForegroundColor Cyan
    foreach ($v in $videoOutputs) { Write-Host ("  {0}p - {1}x{2} - H.264 High 8-bit - {3} kbps average" -f $v.Height,$v.Width,$v.ActualHeight,$v.Kbps) }
    Write-Host 'Audio tracks:' -ForegroundColor Cyan
    foreach ($a in $audioOutputs) { Write-Host ("  {0} ({1}) - AAC-LC stereo 128 kbps / 48 kHz" -f $a.Name,$a.Language) }
    Write-Host 'Subtitle tracks (normalized to WebVTT; HLS .vtt + DASH wvtt):' -ForegroundColor Cyan
    foreach ($s in $subtitleOutputs) { Write-Host ("  {0} ({1}) - source {2} -> HLS WebVTT / DASH WebVTT-in-MP4" -f $s.Name,$s.Language,$s.SourceCodec) }
    Write-Host ''
    Write-Host 'HLS master: ' (Join-Path $packageDir 'master.m3u8')
    Write-Host 'DASH MPD:   ' (Join-Path $packageDir 'manifest.mpd')
    Write-Host 'No Backblaze upload was performed.' -ForegroundColor Yellow
}
catch {
    Write-Host ''
    Write-Host ('ERROR: ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host 'The script stopped to avoid continuing with an incomplete package.' -ForegroundColor Yellow
    exit 1
}
