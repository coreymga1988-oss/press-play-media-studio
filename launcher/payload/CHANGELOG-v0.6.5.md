# PressPlayAnime Media Studio v0.6.5

## Fix: application-wide native file and folder browsing

- Replaced the hidden-owner WinForms picker invocation with standard unowned Windows dialogs in a dedicated Windows PowerShell 5.1 STA process.
- Removed the transient browser HWND owner binding, which could refer to a stale or unrelated foreground window and cause the dialog to open invisibly or fail.
- Removed the `-NonInteractive` host flag from the GUI picker process. PowerShell remains isolated from the console, but is now run in normal interactive mode for WinForms dialogs.
- All folder, video, executable, external-audio and external-subtitle Browse actions use the same picker service.
- Picker calls now write requested/completed/failed diagnostics to `application-startup.log`; failures are returned as visible UI errors instead of silently leaving all Browse controls appearing dead.
- The native picker lock is always released in a `finally` block, and managed process supervision forcibly cleans a hung helper after five minutes or during application shutdown.

## Fix: closing the app releases its backend

- Added the same page-specific disconnect beacon to both `beforeunload` and `pagehide`. The one-shot guard prevents duplicate requests, and document IDs ensure a delayed disconnect cannot detach a refreshed page.
- Reduced the normal final-page close grace to six seconds while retaining the 150-second heartbeat lease to tolerate Chromium background-tab timer throttling.
- Explicit final-page closure still cancels all app-owned jobs and closes the local server; missed heartbeats during active work do not kill an encode.
- Existing Windows launcher/backend single-instance mutexes prevent a second copy from silently attaching to an existing server. The app does not kill unrelated Python, PowerShell, FFmpeg, or browser processes by executable name.

## Verification

- 88 Python backend/lifecycle/UI regression tests.
- External audio/subtitle regression tests, subtitle detection and HLS/DASH packaging assertions, and track metadata assertions.
- Python compilation, JavaScript syntax check, Windows x64 launcher cross-compilation, and source/installer ZIP integrity checks.
- Real Windows native-dialog visibility and browser-close process cleanup still require a run on the target Windows desktop; these cannot be exercised in the Linux build environment.
