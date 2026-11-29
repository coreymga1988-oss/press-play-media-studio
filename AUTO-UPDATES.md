# Automatic desktop updates through GitHub Releases

PressPlayAnime Media Studio can check its public GitHub repository for stable Windows releases while the application is running. It checks on launch and then no more often than the configured interval (default: one hour). When a newer release is found, the launcher downloads the Windows executable in the background, verifies the SHA-256 digest published in GitHub's release-asset metadata, and stages the file beside the current executable.

Windows does not allow the running executable to be safely replaced while it is in use. A small PowerShell helper therefore waits until the PressPlayAnime launcher exits, swaps the verified executable in the same folder, keeps a `.previous` rollback copy, and leaves the new version ready for the next launch. If Windows shuts down before replacement finishes, the next launch resumes the staged update safely. Encoding, upload, and other active work are not interrupted. The update is downloaded while the app is open and applied after the user closes it; it is not a hot patch of a running process.

## One-time update bootstrap

The already-installed v0.6.9 executable was built before the updater existed, so it cannot update itself. After the source is pushed to a public GitHub repository, publish the first updater-enabled release (for example, `v0.7.0`) and install that release manually once. That first updater-enabled executable will then check for and install later stable tagged releases automatically.

## Publishing a release

The included `.github/workflows/release-windows.yml` workflow builds and publishes the Windows application whenever a semantic-version Git tag is pushed. It injects the repository name into `launcher/update-config.json` at build time, so the released executable knows which public repository to check.

Example release flow after pushing the project to a **public** GitHub repository:

```powershell
git tag v0.7.0
git push origin v0.7.0
```

GitHub Actions will build `PressPlayAnimeMediaStudio.exe` on Windows and attach it (plus a human-readable `.sha256` sidecar) to the published release. The updater consumes the exact `PressPlayAnimeMediaStudio.exe` asset name. Publish future versions using higher `X.Y.Z` tags such as `v0.7.1` or `v0.8.0`; do not reuse a previously published version number.

The `GET /repos/{owner}/{repo}/releases/latest` endpoint is used, so draft and prerelease releases are not installed. GitHub's asset metadata must include a valid `sha256:` digest; an asset without that digest is rejected rather than installed without verification.

## Requirements and limitations

- The GitHub repository must be public. A private-repository access token must never be embedded in a distributed desktop executable.
- The release must be a normal published stable GitHub Release, not just a commit pushed to the default branch.
- The asset must be named exactly `PressPlayAnimeMediaStudio.exe` and target Windows x64.
- The executable's folder must be writable by the current Windows user. If the app is in a protected folder such as `Program Files`, automatic replacement is skipped; use a user-writable installation folder or a signed installer/updater with elevation.
- Users need an internet connection for update checks and downloads. GitHub API/network failures do not prevent the existing application from starting.
- Updates are staged in the background and installed after the application closes. Users reopen the app normally to run the new release.

For a local developer build, `launcher/update-config.json` is intentionally disabled. The GitHub release workflow enables it automatically for the repository that receives the tag. If you want local builds to use updates too, set `enabled` to `true` and fill `repository` with `OWNER/REPOSITORY` before building.
