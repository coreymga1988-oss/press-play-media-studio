# PressPlayAnime Media Studio v0.7.10 — responsive shutdown fix

- Fixed a WebView2 deadlock in the native title-bar close path: the pywebview closing event now returns immediately and dispatches the JavaScript shutdown request on a worker thread.
- Added a watchdog and fail-safe close if the WebView UI does not acknowledge the shutdown request.
- Applied the same non-blocking close behavior to direct Python/pywebview launches.
- Changed the in-app Close application action to display the shutdown page immediately instead of waiting for a Backblaze session-delete request. Temporary sessions are cleaned by the backend shutdown worker.
- Added two browser paint frames before the exit request, plus bounded request timeouts for shutdown and status polling. A client-side timeout is not treated as proof that shutdown was accepted.
- Synchronized the edited backend and UI files into the embedded Windows launcher payload.

## Validation

- Added regression coverage for non-blocking native close callbacks, visible shutdown startup, bounded shutdown requests, and embedded payload synchronization.
- Full automated suite: 175 tests passed plus 3 subtests. Python compilation, JavaScript syntax checks, Windows x64 Go cross-compilation, and Go vet passed.
- The actual WebView2 title-bar close interaction still requires final confirmation on Windows.
