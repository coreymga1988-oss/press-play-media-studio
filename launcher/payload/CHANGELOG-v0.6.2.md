# PressPlayAnime Media Studio v0.6.2

## Fix: empty external-track metadata on Windows PowerShell 5.1

- Fixed a Windows PowerShell 5.1 `ConvertFrom-Json` pipeline quirk that wrapped an empty JSON array (`[]`) as one array object when captured through `@(... | ConvertFrom-Json)`. This created a phantom external audio track and caused the misleading “External audio track 1 is missing its file path” error even when no external track had been selected.
- Added a shared JSON-array metadata reader that parses to a variable and enumerates entries safely. The fix applies to embedded audio, embedded subtitles, external audio, and external subtitles.
- Zero external tracks now remain a true zero-count list and are explicitly reported in the encode log. The embedded audio/subtitle tracks are processed normally.
- External file tracks are submitted only when an actual non-empty file path is present. File-picker responses are filtered for valid paths.
- External track additions are tied to the inspected source video and cleared when the input video changes, preventing stale files from being appended to a different source.
- The Activity/encoder log prints a compact metadata-count diagnostic for embedded and external tracks.

## Verification

- Added Windows PowerShell 5.1 regression assertions for all four metadata arrays and the exact empty-array case.
- Existing external-audio/subtitle, embedded-track, B2, progress, lifecycle, and picker regression tests are retained.
- Windows x64 launcher cross-compilation and ZIP integrity checks are performed; an actual Windows PowerShell + FFmpeg + Shaka end-to-end encode remains a target-machine test.
