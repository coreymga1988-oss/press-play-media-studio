# PressPlayAnime Media Studio v0.7.6

## Windows build icon path fix

- Fixed the PyInstaller build failure: `FileNotFoundError: Icon input file ... build\pyinstaller\spec\assets\logo.ico not found`.
- Root cause: `--icon assets\logo.ico` was a relative path in the PyInstaller command. With `--specpath build\pyinstaller\spec`, the generated spec evaluated that relative path from its own directory instead of the repository root.
- The build script now resolves `assets\logo.ico` to an absolute path before invoking PyInstaller and validates that the source icon is present.
- The same resolved icon path is used by `Build-Windows-Icon.py` to embed the icon in the Go launcher, keeping both desktop executable layers in sync.
- GitHub Actions now checks out and verifies the icon asset before building, producing a clearer failure if it has not been committed.
- No UI, encoder, upload, updater, or native Windows picker behavior was changed.

## Build

Run `Build-Windows-EXE.bat` on Windows, or push a semantic version tag to trigger the GitHub Actions release workflow.
