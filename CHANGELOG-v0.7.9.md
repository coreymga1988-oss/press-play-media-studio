# PressPlayAnime Media Studio v0.7.9 — coordinated shutdown and reliable update handoff

- Added a full-window PressPlayAnime-styled shutdown page for normal application closure.
- The native WebView title-bar close request is intercepted and routed through the same shutdown sequence as the in-app Close application action.
- The shutdown page reports process cleanup, temporary-resource release, and completion before the native host closes.
- Added an authenticated `/api/shutdown/status` endpoint and made the backend stop managed child processes and clean temporary B2 sessions before reporting completion.
- The native host exposes a narrow `shutdown_complete` bridge and closes only after the UI confirms that backend cleanup has completed.
- Hardened Go child supervision: when a Windows Job Object cannot stop a child tree, the launcher uses `taskkill /T /F` against that exact PID, then a final targeted process termination, with bounded waits rather than an indefinite wait.
- The launcher does not start the pending updater unless it can confirm that backend and native-host processes have exited.
- The updater log now remains the place to diagnose a failed swap; the updated shutdown sequence keeps the installer handoff reachable on normal close.

## Validation

- Added regression tests for the shutdown status flow, native close interception, host-completion bridge, and bounded process-tree cleanup fallback.
- Python compilation and JavaScript syntax checks pass.
- Windows x64 Go cross-compilation and `go vet` pass in the source environment.
- Full Windows WebView2 close, OS title-bar behavior, real PowerShell executable swap, and GitHub Release installation still require a Windows run.
