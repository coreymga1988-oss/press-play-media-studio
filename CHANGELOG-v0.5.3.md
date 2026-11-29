# PressPlayAnime Media Studio v0.5.3

## Long-running job reliability

- Closing or backgrounding the browser no longer lets the idle-browser watchdog terminate an active encode, package, dependency installation, or Backblaze operation.
- The browser heartbeat lease is 150 seconds to tolerate browser background-tab timer throttling.
- Job progress polling automatically retries after transient request failures, with a bounded backoff and a 15-second request guard. A polling error does not cancel the actual job.
- The Go launcher supervises the Python backend and remains alive until that backend exits, preventing a normal application close from leaving an orphaned Python process.
- No encoding-duration timeout was added. FFmpeg and the PowerShell wrapper remain unbounded by elapsed-time limits.

## Validation

- Python syntax compilation passed.
- Lifecycle unit tests cover queued/running jobs, tracked child processes, and the no-timeout process runner.
- JavaScript syntax check passed.
- Windows x64 launcher was cross-compiled from Go. It could not be executed in this Linux build environment; run a short sample encode on Windows before production use.
