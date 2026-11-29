# PressPlayAnime Media Studio v0.7.2

## Desktop updater

- Check for the latest stable GitHub Release on every startup before opening the main Media Studio interface.
- Show update-check and download progress in the native startup window.
- Validate the downloaded EXE's byte count and SHA-256 digest before staging it.
- Add a **Check for updates** button and live progress/status section to Settings.
- Replace the running executable using a separate Windows PowerShell installer with a visible progress window, rollback backup, and automatic relaunch.
- Keep manual updates staged until the user closes the app; do not close the app or interrupt tasks automatically.
- Inject the actual release version into the launcher, FastAPI health response, Settings, and static UI cache-busting.

## Windows Browse dialogs

- Use the same Windows Explorer Common Item Dialog (`IFileOpenDialog`) for folders, video files, executables, and external audio/subtitle multi-select.
- Package `windows_picker.py` into the Go embedded payload and fail early with a clear setup error if the extracted module is missing.
- Pass the currently configured path to the Browse dialog as its initial location.

## Build and verification

- Release workflow sets the version and public GitHub repository from the pushed semantic-version tag.
- The existing v0.6.9 desktop executable must be manually upgraded to the first updater-enabled release.
- GitHub automatic updates require a public release repository; no private access token is embedded in the app.
