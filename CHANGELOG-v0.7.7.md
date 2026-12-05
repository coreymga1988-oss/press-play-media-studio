# PressPlayAnime Media Studio v0.7.7 — episode ASS/SSA subtitle upload

## Episode subtitle attachment

- Added a dedicated ASS / SSA upload panel in Backblaze Upload, separate from encoder subtitle tracks.
- Select an episode, browse with the native Windows Explorer picker, choose the three-letter subtitle language, and upload the original `.ass` / `.ssa` file to the website's configured private Backblaze bucket.
- The source subtitle bytes are uploaded unchanged; this workflow does not convert to WebVTT or alter styling, timing, positioning, or karaoke tags.
- The website verifies the uploaded object and attaches its private object key to `episodes.subtitleUrl`, saving `episodes.subtitleLanguage` for the JASSUB player.
- Added a retry path when the object upload succeeds but the episode metadata update cannot be completed. A pending retry is persisted locally without storing website credentials. A pending attachment for another episode blocks a new upload until the first is retried.
- Matched the website's existing `text/plain` content type for `.ass` / `.ssa` private uploads and made Media Studio folder slug generation match the site's slug rules.
- Added a single-file native Explorer picker filter for `.ass` and `.ssa`. The existing multi-select external subtitle encoder workflow remains unchanged.

## Website companion update required

Deploy the companion PressPlayAnime website source update before using this feature. It adds the scoped Media Studio API routes, the `subtitle:write` token permission, and additive database support for `mediaStudioTokens` and `episodes.seasonNumber`. After deploying the site, disconnect and pair Media Studio again to grant the new subtitle permission.

## Validation

- Python regression suite covers byte-preserving uploads, language metadata, extension rejection, pending-attachment retry safeguards, UI wiring, and native picker selection.
- JavaScript syntax and Python compilation checks are run as part of the source validation.
- Actual private B2 upload/playback requires the deployed website environment and its configured private bucket; the Windows Explorer COM dialog must be exercised on Windows.
