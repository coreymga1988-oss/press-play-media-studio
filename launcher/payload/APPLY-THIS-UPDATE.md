# Applying PressPlayAnime Media Studio v0.7.7

This is a complete source overlay containing the v0.7.3 native Windows picker import-path repair, the v0.7.4 supplied application icon, the v0.7.5 styling alignment with the PressPlayAnime Admin and Business Portal dashboards, the v0.7.6 PyInstaller icon-path repair, and the v0.7.7 episode-level ASS/SSA subtitle upload integration.

## Apply the update

1. Close PressPlayAnime Media Studio and any build windows using this project.
2. Back up or commit any local source changes you want to keep.
3. Extract this ZIP into the existing Media Studio repository's top-level folder (the folder containing `app.py` and `Build-Windows-EXE.bat`). Allow matching files to be overwritten.
4. Do not delete `.git`; this overlay excludes repository metadata so your remote and commit history stay intact.
5. Run `Build-Windows-EXE.bat` on Windows to rebuild the PyInstaller WebView host and the Go launcher.
6. Launch the newly built `PressPlayAnimeMediaStudio.exe`. The previously installed executable is not changed until you replace it with the rebuilt one.

## What changed in v0.7.7

- Added a separate episode ASS/SSA attachment workflow that uploads original subtitle bytes into the website private Backblaze bucket and saves the object key in `subtitleUrl` with the selected language in `subtitleLanguage`.
- Added retry handling for uploaded-but-not-attached subtitles, plus a guard that prevents a pending attachment for one episode from being overwritten by another episode upload.
- The native Windows Explorer picker now has an ASS/SSA-only selection mode. Existing encoder subtitle tracks remain separate and unchanged.
- The companion PressPlayAnime website source update is supplied separately. Deploy it before using the new feature and re-pair Media Studio afterward to grant `subtitle:write`.

## What changed in v0.7.6

- Fixed the PyInstaller `FileNotFoundError` for `build\pyinstaller\spec\assets\logo.ico` by passing the repository-root icon as an absolute path. The same path is used to generate the Go launcher icon.
- Added an explicit missing-icon check in the local build script and an icon preflight check in GitHub Actions.
- Desktop UI styling now follows the actual admin dashboard design tokens and component treatment found in the attached PressPlayAnime source: near-black surfaces, emerald green active and primary states, lime accent highlights, subtle green borders, and DM Sans / Bebas Neue / Orbitron typography.
- The sidebar is now a compact rounded dashboard navigation card with Workspace, Delivery, and System section labels, following the site's grouped admin navigation.
- Overview hero, cards, buttons, form controls, badges, and notices were tuned to the site's `neon-card` and dashboard style.
- All original element IDs, `data-page` hooks, button IDs, and JS event targets are retained.
- The supplied `logo.ico` remains embedded in both Windows executable layers.
- The native Windows Explorer `IFileOpenDialog` picker and v0.7.3 import-path fix are retained.

## Verification notes

The source update can be validated on non-Windows hosts with Python tests, JavaScript syntax checks, and Go cross-build / vet. The actual Explorer COM picker and WebView2 desktop window still require final interaction testing on Windows.
