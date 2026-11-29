# PressPlayAnime Media Studio v0.6.9

## Added
- Added **Add new episode** to Backblaze Upload when a PressPlayAnime series is selected.
- New episode form supports season number, episode number, and title, with suggested next episode numbering.
- New episodes are created in the website catalog through a dedicated scoped Media Studio API permission, then immediately added to the local catalog and selected for upload.
- The new episode automatically drives the expected private Backblaze episode destination.
- Duplicate season/episode numbers are rejected by the website rather than silently creating duplicate catalog entries.

## Notes
- Deploy the matching website/backend integration before using the feature.
- Disconnect and reconnect Media Studio once after deploying the backend so the desktop token receives the new `episode:create` scope.
- Creating an episode only creates its catalog record; it does not upload media or change the site's release/premium settings. Upload and register the media separately through the existing workflow.


## Native Windows desktop window (source build update)
- Replaced the default browser handoff with a native `pywebview` window backed by Microsoft Edge WebView2. The existing `web/` interface and FastAPI endpoints are retained.
- The Windows launcher displays its existing setup-progress page in that same WebView window, then navigates to the FastAPI UI when the backend is healthy.
- Added a PyInstaller `onedir` build for the WebView host and embedded its files into the Go bootstrapper. End users do not need Python or Go installed.
- Added direct `app.py` desktop startup through pywebview for development launches. The Go launcher suppresses that second window because it owns the early-starting WebView host.
- Microsoft Edge WebView2 Evergreen Runtime is a Windows prerequisite.

## Windows build-script hotfixes
- Fixed portable Go setup when the project is extracted under a Windows path containing spaces. The batch file no longer passes a quoted project-root argument ending in a backslash.
- Fixed project-root detection in `Ensure-Go.ps1`: the root is now resolved inside the protected script body from `$PSCommandPath` / `$MyInvocation.MyCommand.Path`, rather than evaluating `$PSScriptRoot` in a parameter default where it may be empty.
- Improved PowerShell failure diagnostics so dependency setup errors identify the exception and failing script location.
- Fixed the Windows packaging handoff by directing PyInstaller output straight into `launcher/payload/desktop_host`, eliminating the fragile post-build `xcopy` that could fail after PyInstaller succeeded.


## PyInstaller runtime embedding fix
- Changed the Go embed pattern from `payload` to `all:payload`, because Go's default embed matching skips underscore-prefixed directories such as PyInstaller 6's `desktop_host/_internal`.
- Added a launcher startup check for the bundled `python313.dll`, producing a clear diagnostic instead of a PyInstaller `LoadLibrary` failure if the packaged runtime is incomplete.
- Added a Windows build-time validation that confirms `_internal/python313.dll` exists before the Go launcher is compiled.

## GitHub desktop auto-update infrastructure (source build update)
- Added a GitHub Releases updater for updater-enabled builds. It checks for newer stable semantic versions in the background and downloads only the expected Windows x64 EXE asset.
- The updater requires GitHub's SHA-256 release-asset digest and verifies both asset size and content before staging the executable.
- A separate PowerShell helper replaces the launcher only after the application closes, keeps a rollback copy, and resumes a staged update after an interrupted shutdown.
- Added a GitHub Actions workflow that builds the Windows executable and publishes it for each pushed `vX.Y.Z` tag. The workflow embeds its own `OWNER/REPOSITORY` automatically.
- Added a requirements-file hash marker so an app update refreshes the private Python dependencies only when `requirements.txt` changes.
- The first updater-enabled release must be installed manually once; subsequent tagged stable releases are picked up automatically.

## Unified Browse windows and absolute path handoff

Every Browse action uses the same modern Windows Explorer Common Item Dialog (IFileOpenDialog). Folder mode, video selection, executable selection, and multi-select audio/subtitle selection share that one window implementation. Each action passes its current or relevant path; returned selections are validated absolute filesystem paths and are written to the matching UI field, saved dependency setting, B2 source, or external-track list.
