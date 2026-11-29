PRESSPLAYANIME MEDIA STUDIO - WINDOWS X64 v0.6.9 (NATIVE WEBVIEW2 BUILD)

INSTALL / START
1. Extract the complete release ZIP to a folder you control.
2. Make sure the Microsoft Edge WebView2 Evergreen Runtime is installed. If it is missing, install it from https://developer.microsoft.com/microsoft-edge/webview2/.
3. Run PressPlayAnimeMediaStudio.exe. The application opens in a native Windows window with a title bar and no browser tabs or address bar.
4. First launch requires internet access while the app installs its private Python 3.13 runtime, application libraries, and FFmpeg/FFprobe. Shaka Packager and the Backblaze B2 CLI are bundled. End users do not need Python or Go.

PICKER RESTORATION
- Folder dialogs use the Windows Shell folder picker.
- Source video and executable dialogs use the standard Windows common file dialog.
- External audio and subtitle dialogs support multi-select.
- The duplicate /api/browse route remains removed.
- Structured API errors are shown as readable messages instead of [object Object].

DATA AND SETTINGS
Keep the PressPlayAnimeMediaStudio_Data folder alongside the executable (or in the configured per-user LocalAppData location). It contains the private Python runtime, installed dependencies, settings, application data, and the extracted PyInstaller WebView host. Do not delete it when updating unless you intentionally want to reset the application.

IMPORTANT
- Close any older PressPlayAnime Media Studio window before launching this version.
- If the program reports that another instance is already running, close the existing PressPlayAnime desktop window rather than ending unrelated Python processes.
- Closing the native window stops app-owned work and closes the local backend and its child processes.
- Windows SmartScreen may display an unknown-publisher notice because this executable is not code-signed.
- The Windows release executable must be rebuilt from this source using Build-Windows-EXE.bat on Windows; the build requires Python 3.13 x64. The build script automatically provisions the verified portable Go 1.27.4 SDK (about 75 MB on first build), so Go does not need to be installed system-wide. PyInstaller writes the WebView host in onedir mode directly into launcher\payload\desktop_host; the Go launcher embeds it from there without a separate copy step.

PressPlayAnime website linking is available in Backblaze Upload. Deploy the website integration first, then pair the desktop app with an Admin or Content-enabled Moderator account. See README.md and CHANGELOG-v0.6.9.md for configuration and workflow details.
AUTOMATIC UPDATES
- Updater-enabled GitHub builds check the configured public repository for a newer stable release about once per hour.
- The complete Windows executable is downloaded in the background and verified against GitHub's SHA-256 release-asset digest.
- The new executable is installed after you close Media Studio. Active encoding and upload work is not interrupted.
- Releases are published by pushing semantic-version tags such as v0.7.0. See AUTO-UPDATES.md for details.
- The existing v0.6.9 executable predates the updater. Install the first updater-enabled GitHub release manually once; later tagged releases update automatically.

UNIFIED WINDOWS BROWSE DIALOGS
- All Browse buttons use the same modern Windows Explorer Common Item Dialog (IFileOpenDialog).
- Folder mode, video/executable filters, and external-track multi-select use the same window.
- Each Browse action opens at its current or relevant path and returns a validated absolute path.
