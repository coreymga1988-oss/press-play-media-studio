# PressPlayAnime Media Studio v0.6.0

## Fixes

- Corrected the encoder-to-Backblaze folder handoff. The exact Output directory selected on the HLS/DASH Encoder page is now authoritative as the upload source after a successful encode.
- Replaced ambiguous `Output:` log parsing with a dedicated `OUTPUT_FOLDER:` marker. This prevents the FFmpeg codec description (`Output: H.264/AVC...`) from being mistaken for a filesystem path.
- Removed the duplicate Backblaze Browse click handler that opened two Windows folder-picker dialogs.
- Added an app-wide single-flight picker guard to prevent rapid clicks or multiple pages from opening overlapping native file/folder pickers.
- Added a backend lock so overlapping folder/file-picker requests are rejected with a clear message instead of launching another native dialog.
- Wrapped dependency executable and external audio/subtitle multi-file pickers with the same single-flight guard.
- Selecting an encode output folder for B2 upload invalidates any older dry-run preview, requiring a fresh preview for the new source.

## Verification

- Added regression tests for codec-log parsing, the explicit output-folder marker, selected output-root handoff, the duplicate B2 picker binding, and backend picker serialization.
- Windows executable cross-compilation and archive integrity checks are performed in the build environment. A native Windows GUI picker and full encode/upload test should still be performed on the target Windows computer.
