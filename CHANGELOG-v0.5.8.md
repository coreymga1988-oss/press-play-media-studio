# PressPlayAnime Media Studio v0.5.8

## Fixes
- Fixed external audio/subtitle path resolution in the PowerShell encoder.
- Avoids the opaque .NET `Path.GetFullPath()` failure on selected external track paths by resolving existing files through PowerShell's FileSystem provider using `Get-Item -LiteralPath`.
- Adds track-specific, actionable validation for missing, empty, invalid, or unresolvable external file paths.
- Logs the resolved external track filename before probing/encoding, making path failures easier to diagnose.
- Retains all v0.5.7 Backblaze restricted-bucket authorization, progress reporting, Activity panel, external audio/subtitle, and process cleanup behavior.

## Verification
- Static regression tests cover audio and subtitle path resolution and diagnostic errors.
- Python/JavaScript syntax and source package integrity checks are run for this release.
- Windows PowerShell execution and full Shaka packaging still require a test on Windows.
