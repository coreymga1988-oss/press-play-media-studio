PRESSPLAYANIME MEDIA STUDIO - WINDOWS X64 v0.7.10

INSTALL / START
1. Extract the complete release ZIP to a folder you control.
2. Make sure the Microsoft Edge WebView2 Evergreen Runtime is installed. If it is missing, install it from https://developer.microsoft.com/microsoft-edge/webview2/.
3. Run PressPlayAnimeMediaStudio.exe. The application opens in a native Windows window with a title bar and no browser tabs or address bar.
4. First launch requires internet access while the app installs its private Python 3.13 runtime, application libraries, and FFmpeg/FFprobe. Shaka Packager and the Backblaze B2 CLI are bundled. End users do not need Python or Go.

PRESSPLAYANIME ADMIN DASHBOARD APPEARANCE
- Dark near-black dashboard surfaces, emerald primary states and actions, lime highlights, and subtle green borders.
- DM Sans body text, Bebas Neue display headings, and Orbitron section labels, matching the PressPlayAnime Admin and Business Portal dashboards.
- The supplied logo.ico is used for the Windows launcher and native WebView host.

WINDOWS PICKER
- All Browse controls use the native Windows Explorer Common Item Dialog (IFileOpenDialog) through windows_picker.py.
- Folder, video, executable, and multi-select audio/subtitle file dialogs share the same implementation.
- The extracted application directory is explicitly added to Python's module search path so the embedded Python runtime can import windows_picker.py.

DATA AND SETTINGS
Keep the PressPlayAnimeMediaStudio_Data folder alongside the executable (or in the configured per-user LocalAppData location). It contains the private Python runtime, installed dependencies, settings, application data, and extracted WebView host. Do not delete it when updating unless you intentionally want to reset the application.

IMPORTANT
- Close any older Media Studio window before launching this version.
- Windows SmartScreen may display an unknown-publisher notice because this executable is not code-signed.
- The Windows release executable must be rebuilt from this source using Build-Windows-EXE.bat on Windows.
