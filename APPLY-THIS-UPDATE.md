# Apply Media Studio v0.7.11

1. Extract this source overlay over your existing Media Studio repository. Preserve the `.git` directory.
2. Commit and push the changes.
3. Push the correctly formatted release tag `v0.7.11` to run the Windows GitHub Actions release build.
4. Download and install the newly published `PressPlayAnimeMediaStudio.exe` from the v0.7.11 GitHub Release.

This release changes only the visual styling of the initial bootstrap/loading page (plus release metadata and tests). It does not change application startup logic, status polling, dependency installation, shutdown behavior, or updater behavior.
