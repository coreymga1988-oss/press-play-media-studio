# Apply Media Studio v0.7.9

1. Extract this source overlay into the existing Media Studio repository and allow files to be overwritten. Keep `.git` and preserve your local configuration and user data.
2. Commit and push the source changes, then push the `v0.7.9` tag to run the Windows GitHub Actions release build.
3. Download and install the newly published `PressPlayAnimeMediaStudio.exe` from the v0.7.9 GitHub Release.
4. Open **Settings → Software Updates** and check for an update. Once it is downloaded and staged, close Media Studio using either the title-bar **X** or **Close application**.
5. Keep the shutdown page open until it reports that application-managed processes have stopped. The separate Windows installer then replaces the old executable, verifies the new file, and relaunches Media Studio.

The update preserves `.git`, saved settings, Backblaze credentials, media files, and existing work/output folders. It does not modify user media or clear saved configuration.

## What changed

- Added a visible shutdown page for both the title-bar close button and the in-app Close application action.
- Added backend shutdown status and cleanup of managed encoder, packager, uploader, and other child processes before the server exits.
- Added a native WebView close bridge so the window stays visible until cleanup is confirmed.
- Replaced unbounded child-process waits with bounded waits, Windows Job Object cleanup, an exact-PID `taskkill /T /F` fallback, and a final targeted process termination.
- Prevented the updater from starting until the backend and native desktop host have exited.
- Hardened the PowerShell update helper with parent-process path verification, SHA-256 revalidation, retryable executable replacement, and rollback.

## Validation

The source suite passes 173 tests plus 3 subtests. Python compilation, JavaScript syntax checks, Windows x64 Go cross-compilation, and Go vet pass. The actual WebView2 title-bar interaction and PowerShell file replacement still require final testing on Windows.
