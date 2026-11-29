# PressPlayAnime Media Studio v0.7.4

## Visual identity and Windows application icon

- Updated the desktop interface to match the PressPlayAnime streaming and admin dashboards: near-black surfaces, emerald-green primary accent, lime highlight, subtle green borders, and matching DM Sans / Bebas Neue / Orbitron typography.
- Replaced the text brand mark with the supplied PressPlayAnime play-logo image and added it as the app favicon.
- Embedded the multi-resolution ICO into the Go launcher executable and the PyInstaller native WebView host executable.
- Added a standard-library-only icon-to-COFF resource generator so Windows builds do not require windres or a separate resource editor.
- Preserved all existing page structure, controls, encoder / uploader workflows, and the native Windows Explorer picker fix from v0.7.3.

## Build

Run `Build-Windows-EXE.bat` on Windows to rebuild both executable layers with the supplied icon.
