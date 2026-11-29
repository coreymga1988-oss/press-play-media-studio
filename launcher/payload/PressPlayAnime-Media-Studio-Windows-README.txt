PRESSPLAYANIME MEDIA STUDIO - WINDOWS X64 v0.7.3 (NATIVE WEBVIEW2 BUILD)

INSTALL / START
1. Extract the complete release ZIP to a folder you control.
2. Make sure the Microsoft Edge WebView2 Evergreen Runtime is installed. If it is missing, install it from https://developer.microsoft.com/microsoft-edge/webview2/.
3. Run PressPlayAnimeMediaStudio.exe. The application opens in a native Windows window with a title bar and no browser tabs or address bar.
4. First launch requires internet access while the app installs its private Python 3.13 runtime, application libraries, and FFmpeg/FFprobe. Shaka Packager and the Backblaze B2 CLI are bundled. End users do not need Python or Go.

UPDATES
- Updater-enabled builds check GitHub Releases before the main interface opens.
- The native startup screen displays update check and download progress.
- The downloaded EXE is checked against GitHub's asset size and SHA-256 digest.
- Settings includes a manual Check for updates button and progress display.
- Manual updates are installed when the app closes; a separate installer window shows verification, backup, installation, and restart progress.
- The installer keeps a rollback copy and automatically launches the installed version.
- The existing v0.6.9 executable predates this updater. Upgrade to the first updater-enabled release manually once.
- Automatic checks require a public GitHub release repository. No private access token is built into the executable.
- See AUTO-UPDATES.md for the full release and limitation details.

WINDOWS EXPLORER BROWSE DIALOGS
- Folder, source video, executable, external audio, and external subtitle Browse actions all use the same Windows Explorer Common Item Dialog.
- External audio and subtitle selections support multi-select.
- Browse starts at the current field's folder when that location exists.
- The private Python runtime explicitly includes the extracted app directory in its module search path, so the bundled native picker module can be imported.

DATA AND SETTINGS
Keep the PressPlayAnimeMediaStudio_Data folder alongside the executable (or in the configured per-user LocalAppData location). It contains the private Python runtime, installed dependencies, settings, application data, and the extracted PyInstaller WebView host. Do not delete it when updating unless you intentionally want to reset the application.

IMPORTANT
- Close any older PressPlayAnime Media Studio window before launching this version.
- If the program reports that another instance is already running, close the existing PressPlayAnime desktop window rather than ending unrelated Python processes.
- Closing the native window stops app-owned work and closes the local backend and its child processes. Wait for active work to finish before closing to avoid cancelling it.
- Windows SmartScreen may display an unknown-publisher notice because this executable is not code-signed.
- The Windows release executable must be rebuilt from this source using Build-Windows-EXE.bat on Windows; the build requires Python 3.13 x64. The build script provisions the verified portable Go 1.27.4 SDK privately, so Go does not need to be installed system-wide. PyInstaller packages the native WebView2 host in onedir mode and the Go launcher embeds the complete payload.

PressPlayAnime website linking is available in Backblaze Upload. Deploy the matching website integration before pairing the app. See README.md and the applicable CHANGELOG for configuration and workflow details.
