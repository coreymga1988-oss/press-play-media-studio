# Apply Media Studio v0.7.12

1. Extract this source overlay over your existing Media Studio repository. Preserve the `.git` directory.
2. Commit and push the changes.
3. Push the correctly formatted release tag `v0.7.12` to run the Windows GitHub Actions release build.
4. Download and manually install the new `PressPlayAnimeMediaStudio.exe` once. Subsequent startup updates will use the corrected updater.

This release fixes the updater's post-download handoff. It stops reading the HTTP body after the exact GitHub-published asset size rather than waiting for a possibly delayed connection EOF, verifies the completed staged file from disk, and reports the verification/staging stages in the bootstrap screen.
