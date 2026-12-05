# PressPlayAnime Media Studio v0.7.12 — updater completion and staging repair

- Fixed a startup update that could remain at 78% after all GitHub asset bytes had arrived.
- The download reader now stops at the exact asset byte count published by GitHub instead of waiting indefinitely for an additional HTTP response EOF from a CDN/proxy connection.
- Rejects a known HTTP Content-Length that disagrees with the GitHub release asset size.
- Adds explicit verification and staging states after download completion so the bootstrap screen shows what is happening after the transfer.
- Re-verifies the closed staged executable from disk against GitHub's SHA-256 digest before installation.
- Keeps the uniquely created staged filename instead of renaming to a fixed `.update.exe` path, avoiding collisions with stale files or scanners.
