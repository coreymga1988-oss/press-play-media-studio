# Applying the PressPlayAnime Media Studio v0.7.2 source update

This ZIP is a **source overlay** for the current GitHub Desktop project you uploaded. It does not contain a replacement repository and does not include or modify `.git`.

## Apply it without losing your repository history

1. Close PressPlayAnime Media Studio and any build window using this project.
2. In GitHub Desktop, make sure you are on the intended repository and branch. Commit or back up any changes you already have before applying this overlay.
3. Extract this ZIP into the existing repository's top-level folder (the folder containing `app.py` and `Build-Windows-EXE.bat`). Allow the extractor to overwrite matching files.
4. Do **not** delete `.git`. This ZIP contains only the source files changed or added by this update; it does not contain your repository metadata, built EXE, `.build-tools`, `.build-venv`, or app data.
5. Open GitHub Desktop and review the changed files. Commit the update and push it to GitHub.

## What this update changes

- Checks GitHub Releases on every launch before opening the main Media Studio interface. The native startup screen displays check and download progress.
- Verifies the downloaded EXE's declared size and SHA-256 digest before installation.
- Shows a separate Windows installer progress window while it waits for the old process to exit, re-verifies the file, backs up the old EXE, installs the new EXE, and relaunches it. A rollback copy is retained if replacement fails.
- Adds **Settings → Check for updates**. A manual update is staged while the app remains open and is installed after the user closes the app.
- Adds the shared Windows Explorer picker module to the embedded payload and checks for its presence at startup.
- Uses the built release version throughout the app UI rather than hard-coded `0.6.9` labels.
- Keeps the Windows build on **PyInstaller** for the native WebView host.

## Publishing the first updater-enabled release

The workflow at `.github/workflows/release-windows.yml` runs when a `v*` tag is pushed. After pushing the source commit, create and push tag `v0.7.2` if that tag has not already been published. The workflow builds the Windows EXE and publishes it as `PressPlayAnimeMediaStudio.exe` on the GitHub Release.

**Important repository requirement:** the app's built-in updater uses GitHub's unauthenticated Releases API and asset download. The Releases repository must be **public**. If your current GitHub repository is still private, the release workflow can build and publish there, but the distributed app cannot anonymously check or download those private releases. Do not put a personal access token in the EXE. A private-repository updater would need a separate authenticated design.

The existing installed v0.6.9 EXE predates this updater and cannot update itself. Install the first updater-enabled v0.7.2 release manually once. Later releases can use the automatic updater. For every subsequent release, use a higher semantic version (for example `v0.7.3`) rather than reusing a published tag.

## Verification performed for this source overlay

- Python compile check passed.
- JavaScript syntax check passed.
- Go Windows x64 cross-build and `go vet` passed.
- Python test suite: **147 passed, 3 subtests passed**.
- `git diff --check` passed and the root/embedded payload copies were compared byte-for-byte.

The source was checked in a Linux environment. The PyInstaller Windows packaging run, Windows WebView2 startup, Windows Forms installer, and actual Windows Explorer dialogs still require testing on Windows.
