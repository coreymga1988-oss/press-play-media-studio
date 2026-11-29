# PressPlayAnime Media Studio v0.6.1

## Long-running encode monitoring and false-reconnect fixes

- Removed the frontend's 15-second hard abort for job-status polling. The monitor now permits up to 60 seconds for a local status response and reports whether the failure was an abort, an HTTP response, or a local connection error.
- Replaced repeated transfer of up to 800 historical log lines on every one-second poll with cursor-based incremental log delivery. Initial/resume snapshots contain at most 120 recent lines; subsequent responses contain only newly added lines.
- Added monotonically increasing per-job log sequence numbers and recovery when a browser cursor falls behind the bounded in-memory log history.
- The browser watchdog now distinguishes an explicit final-tab close from an ambiguous heartbeat expiry. Explicit page close still cancels active jobs and shuts down all app-owned processes. A missed heartbeat while work is active no longer kills the encode; the monitor reconnects after browser/Windows throttling, and an orphaned server shuts down after the work finishes if no page returns.
- These changes address a real UI timeout and a separate false-shutdown path; there remains no maximum encoding duration in the FFmpeg/PowerShell job runner.

## Verification

- Python regression tests cover incremental log cursors, bounded response sizes, stale browser heartbeat during an active job, and explicit close termination behavior.
- JavaScript syntax and frontend assertions cover incremental polling, the 60-second request guard, and error classification.
- Windows x64 launcher cross-compilation and ZIP integrity checks are performed in the build environment. A real multi-hour Windows encode remains a target-machine verification step.
