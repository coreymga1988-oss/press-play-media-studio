# Automatic desktop updates through GitHub Releases

Updater-enabled Windows releases check the latest published stable GitHub Release **on every startup, before the main Media Studio interface opens**. The native startup window shows the update check and download progress. If a newer semantic version is available, the launcher downloads the expected Windows executable and verifies both its byte count and the SHA-256 digest supplied by GitHub before allowing installation.

The Settings page also includes **Check for updates**. A manual check displays its progress inside the app. When a newer version has been downloaded, it is staged beside the installed executable. The app is not closed automatically: finish any active work, then close Media Studio when ready. The coordinated shutdown screen confirms that managed processes have stopped before the standalone Windows installer rechecks the hash, backs up the existing executable, installs the new file, and relaunches Media Studio. A `.previous` backup is retained for rollback if the swap fails. If Windows interrupts the handoff, the next launch resumes a valid pending update.

Windows does not allow a running executable to replace itself safely. The separate PowerShell helper therefore performs the file swap after the launcher exits. The application never attempts to hot-patch a running process.

## One-time update bootstrap

The currently installed v0.6.9 executable predates this updater and cannot update itself. Install the first updater-enabled release (v0.7.2 or later) manually once. Later updater-enabled releases can then be checked and installed by the launcher.

## Publishing a release

The included `.github/workflows/release-windows.yml` workflow builds and publishes the Windows application whenever a semantic-version Git tag is pushed. It injects the GitHub repository name into `launcher/update-config.json` at build time and sets the app version from the tag.

For the first release from this source, after committing and pushing the source to a **public** GitHub repository, create and push the matching tag:

```text
git tag v0.7.2
git push origin v0.7.2
```

GitHub Actions builds `PressPlayAnimeMediaStudio.exe` on Windows and attaches it (plus a `.sha256` sidecar) to the published release. It also compiles an Inno Setup installer named `PressPlayAnimeMediaStudio-Setup-vX.Y.Z.exe`, with its own SHA-256 sidecar. The installer creates Start menu shortcuts, offers an optional desktop shortcut, installs the WebView2 Evergreen Runtime only when it is missing, and installs per-user under `%LOCALAPPDATA%\Programs` so the app can safely update its own executable. It preserves the adjacent `PressPlayAnimeMediaStudio_Data` folder on uninstall. The updater continues to consume the exact raw `PressPlayAnimeMediaStudio.exe` asset; it does not download or execute the Setup installer. Future releases must use higher `X.Y.Z` versions, such as `v0.8.0` or `v0.8.1`; do not reuse an already published version number.

The updater calls GitHub's `GET /repos/{owner}/{repo}/releases/latest` endpoint, so draft and prerelease releases are not installed. The asset must include GitHub's SHA-256 digest metadata. The updater rejects an asset without a valid SHA-256 digest rather than installing it without verification.

## Requirements and limitations

- The repository must be public for the built-in unauthenticated GitHub release check and asset download. Do not embed a personal access token or other private credential in the distributed EXE. A private repository needs a separate authenticated update service or an explicitly designed sign-in flow.
- A release must be a published stable GitHub Release, not just a commit pushed to the default branch.
- The release asset must be named exactly `PressPlayAnimeMediaStudio.exe` and target Windows x64.
- The installation folder must be writable by the current Windows user. Automatic replacement may fail in protected locations such as `Program Files`; use a user-writable folder or a properly signed/elevated installer for protected locations.
- Internet access is needed for release checks and downloads. A network or GitHub error does not block normal startup; the installed version opens and the failure is visible in Settings.
- Manual updates are staged without closing the app. Installation begins when the user closes it. Wait for active encoding/upload work to finish before closing if you do not want that work cancelled.
- Local developer builds have updater checks disabled in `launcher/update-config.json`. The GitHub release workflow enables them and configures the repository automatically.
