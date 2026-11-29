# PressPlayAnime Media Studio v0.5.5

## External tracks

- Added multi-select Windows file pickers for external audio and subtitle files.
- External audio tracks are re-encoded to AAC-LC stereo 48 kHz / 128 kbps and exposed as additional selectable tracks in HLS and DASH.
- External SRT, ASS/SSA, and WebVTT subtitles are normalized to WebVTT, then packaged as HLS WebVTT and DASH `wvtt`. Subtitle cue timestamps are retained during conversion.
- External track display names and language codes can be edited before encoding.
- External audio is assumed to start on the same timeline origin as the video; select already-synchronized audio files.
- Bitmap subtitle formats such as PGS/DVD subtitles remain unsupported without OCR.

## Language handling

- Removed `und` language tags from the encoder path. Shaka Packager rejects this value in stream language metadata.
- Embedded and external audio/subtitle tracks must have an actual language code. Missing/undefined language is caught before the encode begins with a clear prompt to choose a code. Common two-letter aliases are normalized to ISO 639-2/T codes (for example `en` to `eng` and `ja` to `jpn`).

## Retained from v0.5.4

- Live FFmpeg progress bars and Backblaze transfer progress.
- Multi-job Activity panel.
- HLS/DASH Encoder naming throughout the front end.
- Direct output into the selected empty output folder, with intermediates isolated in the work folder.
- Long-running job heartbeat and polling fixes.

## Verification caveat

Python, JavaScript, static PowerShell contract, and FFmpeg conversion smoke tests were run in the build environment. A Windows PowerShell + Shaka end-to-end encode is still required on a Windows PC to verify actual package manifests and player playback.
