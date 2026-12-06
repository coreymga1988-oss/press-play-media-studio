# Windows Setup installer

Each version tag (`vX.Y.Z`) triggers `.github/workflows/release-windows.yml`. The existing Go launcher build remains unchanged and continues to publish `PressPlayAnimeMediaStudio.exe` plus its `.sha256` file for the built-in updater. The workflow then installs Inno Setup 6, downloads and Authenticode-verifies Microsoft's WebView2 Evergreen Bootstrapper, compiles `installer/PressPlayAnimeMediaStudio.iss` using the tag version, and publishes the Setup EXE plus its own `.sha256` sidecar.

## Installer behavior

- Installs per-user under `%LOCALAPPDATA%\Programs\PressPlayAnime Media Studio` so the existing self-updater can replace its executable without administrator elevation.
- Uses `assets/logo.ico` for the Setup wizard and the launcher retains its embedded icon.
- Creates a Start menu shortcut and offers an optional desktop shortcut.
- Prompts to close the app during upgrades.
- Checks the documented WebView2 Evergreen Runtime registry keys and silently runs the bundled Microsoft bootstrapper only if the runtime is missing. The bootstrapper needs internet access to download the runtime.
- Does not remove `PressPlayAnimeMediaStudio_Data` when the app is uninstalled, preserving user settings, private Python, dependencies and application data.
- The in-app updater continues to update the raw `PressPlayAnimeMediaStudio.exe` asset; the Setup EXE is for first-time install and manual reinstall/upgrade.

The Setup project expects the CI-built launcher at the repository root and the downloaded WebView2 bootstrapper at `installer/resources/MicrosoftEdgeWebview2Setup.exe`. It is compiled by `ISCC.exe /DAppVersion=X.Y.Z installer/PressPlayAnimeMediaStudio.iss`.
