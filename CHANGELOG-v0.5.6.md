# PressPlayAnime Media Studio v0.5.6

## Complete application process cleanup

- Closing the final browser tab now stops active encoding, packaging, upload, and dependency tasks rather than leaving them running in the background.
- Windows Job Objects with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` supervise the Python backend and each task process tree. Descendants such as FFmpeg, Shaka Packager, and the B2 CLI are terminated when the app closes, even if an intermediate parent process has already exited.
- The launcher job object is a final safety net if the launcher or backend is unexpectedly terminated.
- Explicit task cancellation and application Exit use process-tree termination, not just termination of the PowerShell parent.
- Shutdown cleanup includes cancelled jobs and closes any remaining process-tree guards before removing temporary B2 authorization data.
- The browser-close watchdog no longer waits for tasks to finish after the final app tab closes; closing the app cancels its work.

## Scope and safety

Only process trees launched and tracked by PressPlayAnime Media Studio are terminated. The user's general browser process and unrelated Python, FFmpeg, PowerShell, or other application processes are not searched for or killed by executable name.

Windows x64 cross-compilation and automated lifecycle regression tests are run for this release. Real Windows task-manager verification remains necessary because the binary cannot be executed in the Linux build environment.
