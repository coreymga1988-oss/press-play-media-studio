# PressPlayAnime Media Studio v0.6.6

## Restore the known-good v0.6.2 native picker implementation

- Restored v0.6.2's direct Windows Shell folder picker (`SHBrowseForFolderW`) and common file picker (`GetOpenFileNameW`).
- Restored native multi-select for external audio and subtitle files using `OFN_ALLOWMULTISELECT`; no PowerShell/WinForms helper process is required.
- Removed the unused `NativePicker.ps1` helper and the dedicated PowerShell dialog path introduced in v0.6.5.
- Fixed an accidental duplicate `GET /api/browse` route that had been attached to the internal picker logger. The logger is now an ordinary helper; only the actual browse and browse-tracks endpoints are registered.
- Added strict frontend response-shape checks for `path` and `paths`, and readable formatting for structured FastAPI validation errors so `[object Object]` is never shown to the user.
- Kept the app-wide picker lock, single-flight frontend guard, all existing encoder/track/B2/progress/power/process cleanup features, and single-instance protection.

## Verification

- Regression tests confirm exactly one `/api/browse` route and one `/api/browse/tracks` route are registered.
- Tests confirm folder/video/executable selections return a string path and multi-select returns a list of strings.
- Tests confirm the v0.6.2 Win32 APIs are restored, empty/cancelled selections remain safe, and structured API errors render as readable text.
- Python and JavaScript syntax checks, the complete project regression suite, Windows x64 cross-compilation, and ZIP integrity checks are run in the build environment.
- Native dialogs still require a real Windows desktop run; this Linux build environment cannot display or interact with Windows dialogs.
