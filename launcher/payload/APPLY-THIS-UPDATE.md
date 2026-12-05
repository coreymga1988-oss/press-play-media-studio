# Apply Media Studio v0.7.10

1. Extract this source overlay into the existing Media Studio repository and allow files to be overwritten. Keep `.git` and preserve your local configuration and user data.
2. Commit and push the source changes, then push the `v0.7.10` tag to run the Windows GitHub Actions release build.
3. Download and install the newly published `PressPlayAnimeMediaStudio.exe` from the v0.7.10 GitHub Release.
4. Test closing with both the title-bar **X** and the in-app **Close application** action. The shutdown page should appear immediately, remain responsive while cleanup runs, then close automatically.

## What changed

- The native pywebview closing callback no longer calls `evaluate_js` synchronously. It returns immediately and dispatches the shutdown request on a worker thread, avoiding a WebView2 UI-thread deadlock.
- A 10-second watchdog prevents a stuck UI bridge from leaving the window permanently intercepted.
- The direct Python/pywebview mode uses the same non-blocking flow.
- The in-app Exit button no longer waits on a Backblaze session-delete request before showing the shutdown page. The backend clears sessions as part of shutdown cleanup.
- The browser gets two animation frames to paint the overlay before network requests begin; shutdown API calls have explicit timeouts.
