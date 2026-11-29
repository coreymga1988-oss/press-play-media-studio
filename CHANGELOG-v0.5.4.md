# PressPlayAnime Media Studio v0.5.4

- Renamed the application front-end encoder navigation and page title to **HLS/DASH Encoder** and updated overview/description wording.
- Added machine-readable FFmpeg progress output and per-rendition / per-track progress calculation based on source duration.
- Added B2 SyncReport parsing for scan, comparison, file-count, and byte-transfer progress.
- Wired the Overview Activity panel to every encode, Backblaze preview/upload, and dependency job; restores the latest task after a page reload or new tab.
- Made progress bars more visible, added accessible progressbar attributes, and added an activity sweep while background work is running.
- Writes final HLS/DASH package files directly into the exact selected output directory. A non-empty output directory is rejected to avoid overwriting existing files.
- Keeps temporary intermediate files in a unique per-run subfolder under the selected work directory.
