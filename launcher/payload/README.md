# PressPlayAnime Media Studio v0.7.12 (Windows x64)

## v0.7.12 — updater download completion and staging repair

The initial launcher loading screen now matches the main Media Studio and shutdown screen visual system: near-black surfaces, emerald/lime accents, rounded card, branded logo, and coordinated progress styling. Startup and shutdown logic are unchanged.
A local-only Windows desktop app for the PressPlayAnime HLS/DASH encoder and Backblaze B2 uploader. The FastAPI backend binds to `127.0.0.1` only, and the interface is displayed in a native `pywebview` window using Microsoft Edge WebView2 (no browser tabs or address bar).

## v0.7.10 — responsive shutdown and WebView2 close fix

The native window close event now returns immediately and dispatches the JavaScript shutdown request on a worker thread, avoiding a GUI-thread deadlock. The in-app Close application action displays the shutdown screen before network work begins, and shutdown requests/status checks use bounded timeouts. A watchdog closes safely if the WebView bridge cannot acknowledge the request.

## v0.7.9 Coordinated shutdown and reliable update handoff

Closing Media Studio now shows a dedicated shutdown screen. Both the title-bar X and the in-app Close application command use the same sequence: the backend stops application-managed encoder/uploader processes, releases temporary Backblaze sessions, restores the normal power policy, and reports completion before the native window closes. The launcher supervises its backend and WebView host with bounded waits and targeted process-tree termination fallbacks, avoiding an indefinite wait when a Windows Job Object cannot be assigned. A staged GitHub update is handed to the installer only after the launcher confirms that its managed child processes have exited.

## v0.7.8 Episode ASS/SSA admin field URL

Media Studio now stores the canonical private Backblaze B2 HTTPS URL in the exact `episodes.subtitleUrl` field shown in Admin → Series & Episodes → Timed ASS / SSA subtitle file (.ass / .ssa). The website validates that the URL resolves to the uploaded object for the selected episode. The subtitle language remains in `episodes.subtitleLanguage`.

## v0.7.7 Episode ASS/SSA subtitle attachment

See `CHANGELOG-v0.7.7.md` for the new episode-level ASS/SSA upload workflow and required companion website update. Deploy the website changes first, then disconnect and reconnect Media Studio to grant the new `subtitle:write` permission. The existing encoder subtitle conversion workflow is unchanged.

## v0.7.6 Windows build icon path fix

The PyInstaller WebView host now receives the application icon as an absolute path derived from the repository root. Previously, the relative `assets\logo.ico` argument was stored in a generated spec file under `build\pyinstaller\spec`, where PyInstaller resolved it as `build\pyinstaller\spec\assets\logo.ico` and failed. The build script now validates `assets\logo.ico` before packaging and passes its absolute path to both PyInstaller and the Go icon-resource generator. The GitHub Actions workflow also verifies that the icon asset is present in the checkout before starting the build.

## v0.7.6 Admin dashboard visual alignment

The Media Studio desktop shell now follows the attached PressPlayAnime streaming Admin and Business Portal dashboard patterns more closely: the compact rounded navigation card and grouped labels, dark dashboard surfaces, emerald active states and primary actions, lime highlights, muted text, and DM Sans / Bebas Neue / Orbitron typography. The Overview hero and tool panels use the same restrained card treatment as the site admin area. All navigation hooks and media workflows remain unchanged.

## v0.7.4 PressPlayAnime admin theme and application icon

This release applies the same near-black / emerald / lime visual system and DM Sans, Bebas Neue, and Orbitron typography used by the PressPlayAnime streaming and Business Portal admin dashboards. The supplied `assets/logo.ico` is embedded into both the Go launcher and the PyInstaller WebView host, and the same mark is shown in the desktop interface. The native Windows Explorer picker and the existing v0.7.3 import-path repair are retained.

## v0.7.3 native Windows picker import-path fix

Updater-enabled releases check GitHub Releases before opening the main app. The startup window shows download progress, verifies the expected file size and GitHub SHA-256 digest, then hands the verified EXE to a separate Windows installer window. The installer displays progress as it backs up the current EXE, replaces it, and starts the updated version. Settings also includes **Check for updates**; a manual update is staged while the app remains open and installed when the user closes it. The app version shown in the interface is injected from the release tag.

All Browse controls share one Windows Explorer Common Item Dialog implementation (`windows_picker.py`) for folders, videos, executables, and multi-select external audio/subtitle files. The private Python runtime uses a `python313._pth` file that overrides normal module search-path discovery; the backend now explicitly adds the extracted application directory to `sys.path` before importing the native picker. This fixes the `No module named 'windows_picker'` failure without replacing the native Windows dialog. The Go launcher still embeds and verifies the module before starting the backend.

The current v0.6.9 installation must be manually upgraded to the first updater-enabled release. Automatic GitHub updates require a public repository; no private access token is embedded in the app. See [AUTO-UPDATES.md](AUTO-UPDATES.md).

## v0.6.9 create episodes from Backblaze Upload

Added **Add new episode** to the linked publishing panel. After choosing a series, create an episode by entering its season number, episode number, and title. Media Studio suggests the next episode number, asks the website to create the catalog record through the scoped `episode:create` permission, refreshes the local catalog, and selects the new episode automatically. The existing Backblaze publishing flow then uses the generated episode destination. Duplicate season/episode number pairs are rejected by the website. Deploy the matching website update and disconnect/reconnect Media Studio once to receive the new scope.

## v0.6.8 season and episode selector fix

Fixed a frontend event-handler typo that prevented the Season and Episode dropdowns from populating after a series was selected. The series selector now calls the existing season/episode renderer. The fix is included in both the editable interface and the Windows executable's embedded interface. A regression test verifies the event binding.

## Run

Launch `PressPlayAnimeMediaStudio.exe`. The app opens a normal Windows desktop window with a title bar, resize controls, and taskbar presence; it does not open Chrome or Edge as a separate browser. First launch requires internet access so the bootstrapper can install a private Python 3.13 runtime, application packages, and FFmpeg/FFprobe. Shaka Packager and the Backblaze B2 CLI are bundled. End users do not need Python or Go installed. The Microsoft Edge WebView2 Evergreen Runtime must be installed on Windows: https://developer.microsoft.com/microsoft-edge/webview2/.

## Embedded and external tracks

After choosing a video and selecting **Inspect source**, the HLS/DASH Encoder shows embedded audio and subtitle tracks. You can edit each track's display name and language code.

Use **Add external audio files** to select one or more separate soundtrack files. Supported containers/formats include M4A, AAC, MP3, WAV, FLAC, OGG/Opus, Matroska audio, AC-3/E-AC-3, DTS, AIFF, WMA, CAF, AMR, and audio streams in MP4/MKV/MOV. Each selected file contributes its first audio stream and is normalized to AAC-LC stereo 48 kHz / 128 kbps. External audio is assumed to begin in sync with the video's timeline; choose files whose start times already align.

Use **Add external subtitle files** for SRT, ASS, SSA, and WebVTT. Each file is converted to normalized WebVTT, which is packaged for HLS as `.vtt` segments and for DASH as WebVTT-in-ISO-BMFF (`wvtt`). Subtitle cue timestamps are preserved by FFmpeg during conversion. Some ASS/SSA styling may be simplified. Bitmap formats such as PGS and DVD subtitles are not supported without OCR.

You can select multiple external files in one Windows file-picker operation. Every included audio or text track needs a real language code (such as `eng`, `jpn`, `spa`, `fra`, or `deu`). The packager rejects an undefined `und` language, so the UI asks for a language before starting if the source track has none. Two-letter aliases for common languages are normalized (for example, `en` becomes `eng`).

## Output folders and long-running encoding

The final package is created directly inside the selected output folder. Select or create an empty folder before starting to prevent overwriting an existing package. Intermediate video, audio, and subtitle files remain isolated in a per-run subfolder under the selected work folder. There is no maximum encoding duration. After a successful encode, the app uses that exact selected Output directory as the Backblaze upload source; it does not infer the source from generic FFmpeg/codec log lines.

## Long-running job monitoring

The progress monitor uses incremental log cursors rather than repeatedly downloading the entire task log. Status requests are not aborted after 15 seconds; the UI allows up to 60 seconds and identifies timeout, HTTP, and connection errors separately. A missed browser heartbeat while a job is active does not shut down the server or terminate that job. An explicit final-tab close still stops active work and cleans up all app-owned child processes.

## Windows sleep and display behavior

While an encode, package, upload, dependency installation, or managed CLI task is active, the app requests that Windows keep the **system** awake so automatic idle sleep does not suspend the work. It deliberately does not request that the display stay on, so the monitor may turn off according to the user's normal power plan. Once all tracked tasks finish, the app clears its request and normal Windows sleep settings resume.

This request does not override the user explicitly pressing Sleep/Power, a laptop lid action configured to sleep, critical-battery safeguards, or administrator-enforced power policy. Windows may still suspend in those cases. The application does not use Away Mode.

## Native Windows window and shutdown

The native WebView window loads the same `web/` HTML, CSS, and JavaScript served by FastAPI. Refreshing the page no longer releases the local server lease belonging to the refreshed page. Each loaded page has its own identifier, so a delayed unload from the old document cannot disconnect the replacement page. Static UI assets are versioned to avoid stale cached JavaScript.

Closing the desktop window sends the existing page-specific disconnect beacon, allowing FastAPI to stop the backend and cancel app-owned child processes. The Go launcher supervises both the WebView host and backend in Windows Job Objects. Choosing Exit shuts down immediately. Closing the app during an encode or upload cancels that operation, and partial output must not be published. Cleanup is scoped to processes started by this application and does not terminate unrelated processes with the same executable names.

All file and folder Browse buttons use the same Windows Explorer Common Item Dialog (`IFileOpenDialog`) through `windows_picker.py`. Folder, video, executable, and multi-select external audio/subtitle modes share the same dialog component with different options and file filters. The backend and frontend serialize picker requests, pass the current field value as the initial location, and release the lock after selection, cancellation, or error.

The launcher has a per-user single-instance mutex, and the backend has a separate instance guard. A second launch is rejected instead of creating another local server. The launcher verifies the backend's version and per-launch nonce before navigating the native window to the app, so it will not attach to an older or unrelated local service that happens to answer on the selected port.

## Backblaze upload and Activity

The Backblaze uploader requires fresh authorization for each upload session, a preview, and explicit confirmation. The Overview Activity panel displays active encoding, upload, preview, and dependency tasks.

If Backblaze reports `Application key is restricted to bucket: <bucket-name>` because the key cannot list buckets, the uploader uses that exact permitted bucket automatically. When a key can list multiple buckets, all returned buckets remain available in the chooser.

## Build from source

Build the release on a 64-bit Windows computer with Python 3.13 x64 installed. Run `Build-Windows-EXE.bat` from the project root. The script automatically downloads and SHA-256 verifies the official portable Go 1.27.4 Windows x64 toolchain into `.build-tools` on the first build; it derives the project root from the script location (so paths containing spaces are supported), does not install Go system-wide, and does not require Go on PATH. The script then creates an isolated `.build-venv`, installs the pinned PyInstaller and pywebview build requirements, packages `desktop_host.py` with PyInstaller in `onedir` mode directly into `launcher/payload/desktop_host` (avoiding a separate Windows copy step), then embeds that bundle (including PyInstaller 6’s underscore-prefixed `_internal` runtime directory via Go’s `all:payload` pattern) into the Go launcher, and produces `PressPlayAnimeMediaStudio.exe`. The build checks for `_internal/python313.dll` before compiling. The first build needs internet access to download Go (about 75 MB). PyInstaller is not a cross-compiler, so this Windows build must be performed on Windows. End users do not need Python or Go installed.

For direct development launches, `Run-PressPlayAnime-Media-Studio.bat` installs `requirements.txt` plus `requirements-desktop.txt` and runs `app.py` in a native pywebview window. The Go-packaged release uses the separately frozen host to show setup progress before the private Python backend is installed. The backend requirements remain separate from the PyInstaller build requirements.

Every version tag pushed to GitHub also builds an Inno Setup installer (`PressPlayAnimeMediaStudio-Setup-vX.Y.Z.exe`) alongside the existing standalone launcher EXE. The installer is per-user, uses the project logo, offers an optional desktop shortcut, preserves `PressPlayAnimeMediaStudio_Data` when uninstalled, and installs the Microsoft WebView2 Evergreen Runtime bootstrapper only when that runtime is not already registered. The raw `PressPlayAnimeMediaStudio.exe` release asset remains available unchanged for the built-in automatic updater; users can choose the Setup installer for first-time installation or manual upgrades.

## Verification note

The regression suite covers the isolated Python module-search path used by the private runtime, shared Windows picker modes and filters, Browse routes and initial paths, picker lock release, text/plain disconnect beacons, duplicate-instance detection, launcher health nonces, updater startup ordering, verified install/relaunch handoff, and version injection. JavaScript syntax, Python compilation, Windows x64 GUI cross-compilation, and Go vet are checked in this source environment. The native Windows COM dialog, packaged WebView2 host, installer window, and full update/relaunch sequence still require a real Windows desktop build and test.


## HLS and DASH manifest validation

After packaging, the encoder maps each audio and subtitle rendition to its own generated playlist/segment path. HLS language and display-name metadata are normalized, and every video variant is checked to reference the audio and subtitle groups that actually exist in the master playlist. DASH audio and text AdaptationSets are matched by their own SegmentTemplate paths and receive normalized language, Label, and Role values. The validator still checks real playlist files, segment files, AAC-LC and `wvtt` codecs, initialization segments, and WebVTT headers. This prevents known Shaka metadata conventions from triggering false failures without allowing incomplete packages through.

## Embedded and optional external tracks

The encoder automatically uses all supported audio and subtitle tracks embedded in the source video. External audio/subtitle files are optional add-ons and are processed only when explicitly selected. If no external files are selected, both external track lists remain empty.


## v0.6.6 native picker restoration and shutdown reliability

- Folder, video, executable, external audio, and subtitle selection use the shared Windows Explorer Common Item Dialog (`IFileOpenDialog`).
- External audio and subtitle selection enable multi-select through the same dialog options.
- The internal picker logger is no longer registered as a duplicate `/api/browse` route; one route handles folders/single files and one route handles multiple external tracks.
- Both `pagehide` and `beforeunload` send the page-specific disconnect beacon. Duplicate delivery is safe because disconnects are scoped to a unique document ID.
- The idle backend heartbeat fallback remains 150 seconds; active work is still protected from ambiguous missed heartbeats and is not terminated just because a browser timer was throttled.
- The Windows launcher and backend single-instance mutexes continue to prevent a second copy from silently attaching to an existing server; unrelated Python and browser processes are never killed by name.


## v0.6.7 PressPlayAnime episode publishing integration

Media Studio can now pair with the PressPlayAnime website using a short-lived device code. The website issues a revocable, scoped 60-day token; on Windows it is protected with Windows DPAPI in the local application data directory. The token is not the user's website password or browser session.

On the Backblaze Upload page, choose a series, season, and episode from the live website catalog. Media Studio computes the matching `episodes/<series-slug>/sNNeNN` destination (for example, `episodes/my-series/s01e02`), requires the website's configured private video bucket, retains the existing dry-run preview and explicit upload confirmation, and registers detected HLS/DASH manifests after the B2 upload succeeds. The website verifies the target episode, destination, and B2 objects before updating the episode's `hlsUrl`, `dashUrl`, and/or `videoUrl` fields. It does not publish the episode or change premium/release/region settings.

If upload succeeds but the website registration step fails, Media Studio keeps the registration request and exposes a retry button so the video does not need to be uploaded again. Standalone B2 uploads remain available when no episode is selected.

The website must be deployed before using this feature. Configure its private video bucket and credentials (`B2_PRIVATE_BUCKET` and the existing private B2 endpoint/key settings); the website's credentials need permission to verify objects with `HeadObject`. The Backblaze key entered in Media Studio must be allowed to write to that exact private bucket. An Admin, or a Moderator with Content permission, approves the device code. Approved connections can be reviewed and revoked in Admin → Media Studio Connections.

Existing episodes are migrated additively with `seasonNumber` defaulting to Season 1 when unset; edit the season in Admin → Series & Episodes when needed. The website's normal startup migration adds the missing column automatically.

To rebuild the Windows executable from source, run `Build-Windows-EXE.bat` on Windows (Go 1.27.4 is provisioned automatically by the build script; no system installation required). The executable must be rebuilt after replacing the embedded `launcher/payload` files with this v0.7.4 source.

## Automatic updates

The Windows release workflow in `.github/workflows/release-windows.yml` publishes a Windows x64 executable for each `vX.Y.Z` tag. Released builds check the public GitHub repository periodically, verify the release asset SHA-256 digest, download updates in the background, and install the verified executable after the app closes. See [AUTO-UPDATES.md](AUTO-UPDATES.md) for the release process and limitations.

