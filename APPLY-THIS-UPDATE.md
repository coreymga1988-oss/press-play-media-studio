# Applying the PressPlayAnime Media Studio v0.7.3 source update

This ZIP is a **complete source overlay** for the PressPlayAnime Media Studio project you uploaded. It includes the application source, launcher, embedded payload, web assets, scripts, tests, and bundled tools, but it deliberately excludes `.git` so your existing repository history and remote configuration remain untouched.

## Apply it without losing your repository history

1. Close PressPlayAnime Media Studio and any build window using this project.
2. In GitHub Desktop, make sure you are on the intended repository and branch. Commit or back up any changes you already have before applying this overlay.
3. Extract this ZIP into the existing repository's top-level folder (the folder containing `app.py` and `Build-Windows-EXE.bat`). Allow the extractor to overwrite matching files.
4. Do **not** delete `.git`. This ZIP does not contain repository metadata, a prebuilt Windows EXE, `.build-tools`, `.build-venv`, generated build output, or per-user app data.
5. Open GitHub Desktop and review the changed files. Commit the update and push it to GitHub.

## What this update changes

- Checks GitHub Releases on every launch before opening the main Media Studio interface. The native startup screen displays check and download progress.
- Verifies the downloaded EXE's declared size and SHA-256 digest before installation.
- Shows a separate Windows installer progress window while it waits for the old process to exit, re-verifies the file, backs up the old EXE, installs the new EXE, and relaunches it. A rollback copy is retained if replacement fails.
- Adds **Settings → Check for updates**. A manual update is staged while the app remains open and is installed after the user closes the app.
- Fixes the native picker import failure by adding the extracted app directory to `sys.path` before `windows_picker.py` is imported. The Python embeddable runtime uses `python313._pth`, which otherwise excludes the app directory from module lookup.
- Keeps the same Windows Explorer Common Item Dialog (`IFileOpenDialog`); no tkinter or alternate picker fallback is introduced.
- Uses the built release version throughout the app UI rather than hard-coded `0.6.9` labels.
- Keeps the Windows build on **PyInstaller** for the native WebView host.

## Publishing the v0.7.3 picker fix release

The workflow at `.github/workflows/release-windows.yml` runs when a `v*` tag is pushed. After pushing the source commit, create and push the new tag `v0.7.3`. The workflow builds the Windows EXE and publishes it as `PressPlayAnimeMediaStudio.exe` on the GitHub Release.

**Important repository requirement:** the app's built-in updater uses GitHub's unauthenticated Releases API and asset download. The Releases repository must be **public**. If your current GitHub repository is still private, the release workflow can build and publish there, but the distributed app cannot anonymously check or download those private releases. Do not put a personal access token in the EXE. A private-repository updater would need a separate authenticated design.

The existing installed v0.6.9 EXE predates this updater and cannot update itself. Install the first updater-enabled v0.7.2 release manually once. Later releases can use the automatic updater; this fix is version v0.7.3.

## Verification performed for this source overlay

- Python compile check passed.
- JavaScript syntax check passed.
- Go Windows x64 cross-build and `go vet` passed.
- Python test suite: **150 passed, 3 subtests passed**.
- Ran a startup simulation with the app directory deliberately removed from `sys.path`; `app.py` still imported the sibling `windows_picker` module successfully.
- Windows x64 GUI launcher cross-build and `go vet` passed; JavaScript syntax, Python compilation, and root/embedded payload parity checks passed.
- `git diff --check` passed.

The source was checked in a Linux environment. The native Windows Explorer COM dialog itself, PyInstaller WebView2 packaging, Windows WebView2 startup, installer window, and full Windows update/relaunch sequence still require testing on an actual Windows desktop. The EXE must be rebuilt with `Build-Windows-EXE.bat` on Windows before installing this fix.
