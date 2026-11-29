# PressPlayAnime Media Studio v0.6.7

## PressPlayAnime streaming integration
- Added secure device-code pairing with the PressPlayAnime website.
- Added live series, season, and episode selectors to Backblaze Upload.
- Added automatic episode-specific destination generation and required use of the website-configured private B2 bucket for linked publishing.
- Added post-upload HLS/DASH manifest registration with server-side object verification.
- Added retry registration for cases where a B2 upload succeeds but website registration does not.
- Added local credential protection using Windows DPAPI and a disconnect/revoke flow.
- Preserved the existing standalone Backblaze workflow, dry-run preview, and manual upload confirmation.
