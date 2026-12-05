# Media Studio v0.7.11 — bootstrap loading screen visual alignment

Normal native-window close requests are intercepted and presented as a full-screen shutdown page. The backend publishes cleanup status, stops every managed child process, cleans temporary B2 authorization sessions, restores power policy, and only then signals the WebView host that it may close. The Go supervisor verifies backend and host process exit before invoking the staged updater.

# Media Studio v0.7.8 — Episode ASS / SSA subtitle attachments

The companion website source update is supplied separately as `PressPlayAnime-Streaming-Site-v1.0.19-source.zip`. Deploy that website update before using this feature. It adds the authenticated Media Studio API routes, the `subtitle:write` permission, and additive schema support for Media Studio tokens and episode season numbers. After deployment, disconnect and pair Media Studio again to issue a token with the new permission.

In **Backblaze Upload**, select a series, season, and episode, then use the dedicated **Episode ASS / SSA subtitle** panel to browse for an original `.ass` or `.ssa` file and select its language. The desktop uploads the original bytes unchanged to the configured private Backblaze bucket. The website verifies the episode-specific object and saves its canonical private Backblaze B2 HTTPS URL into `episodes.subtitleUrl` — the exact Admin → Series & Episodes → **Timed ASS / SSA subtitle file (.ass / .ssa)** field — and updates `episodes.subtitleLanguage`. These are the values already consumed by the site's JASSUB playback integration.

This is separate from the encoder's external subtitle track workflow: no WebVTT conversion, timing changes, or style loss is introduced. Files must be between 1 byte and 25 MB; uploads use `text/plain` to match the site's existing admin uploader. If an upload succeeds but the website attachment step fails, retry the pending attachment for the same episode before starting another upload.

# PressPlayAnime Media Studio v0.6.9 — Website Integration

## Deploy in this order

1. Deploy the updated PressPlayAnime website project first. Its existing startup migration creates the `mediaStudioTokens` table and additively adds `episodes.seasonNumber` to existing episode rows.
2. Configure the website's existing private video storage settings (`B2_PRIVATE_BUCKET` and its private B2 endpoint/key environment settings). The website's credentials must be able to verify uploaded objects with `HeadObject`.
3. Build or run the updated Media Studio v0.6.9 app. The application key entered on the Backblaze page must be permitted to write to the exact private bucket configured by the website.
4. In Backblaze Upload, enter the HTTPS website origin and choose **Connect to PressPlayAnime**. Open the approval link and sign in with an Admin account or a Moderator account with Content permission. Approve the one-time device code.
5. Select Series → Season → Episode. Media Studio generates `episodes/<series-slug>/sNNeNN` (for example, `episodes/my-series/s01e02`). Select your encoded package folder, authorize Backblaze, preview the sync, then confirm the upload.
6. After B2 confirms success, Media Studio finds the HLS `.m3u8` and DASH `.mpd` entry manifests and asks the website to register them. The website independently checks the episode ID, expected destination, file extensions, and object existence in its configured private bucket before updating the episode's media fields.

## Notes

- The integration writes only the episode's HLS/DASH/fallback media source fields. It does not publish the episode or change premium, release, early-access, region, or other metadata.
- If Backblaze upload succeeds but the website registration step fails, use **Retry episode registration**. The files are not uploaded again.
- Do not use a public artwork bucket for linked episode publishing. The bucket must match the website's configured private video bucket.
- Existing records without a season value are treated as Season 1. Edit Season # under Admin → Series & Episodes when needed.
- Approved tokens expire after 60 days. Revoke them in Admin → Media Studio Connections. Media Studio also provides a Disconnect action.
- On Windows, the stored desktop token is protected with Windows DPAPI. The desktop token is scoped and is not the website password or full admin session.

## Windows executable build

The source archive contains the updated `launcher/payload` files. Run `Build-Windows-EXE.bat` on Windows to create the self-bootstrapping Windows x64 application. The build script automatically downloads and SHA-256 verifies the portable Go 1.27.4 Windows x64 toolchain on first build; no system-wide Go installation is required. Internet access is needed for that initial download (about 75 MB). The supplied executable in this v0.6.9 package is built from these updated embedded files.

## Creating a new episode from Media Studio

1. Select a series in Backblaze Upload.
2. Select **Add new episode** (available even if the series has no episodes yet).
3. Confirm or edit the season number, next episode number, and episode title.
4. Select **Create episode and select it**. The episode is created in the website's `episodes` table and immediately selected in Media Studio.
5. Upload the encoded package using the normal Backblaze preview and confirmation flow. The existing post-upload registration verifies the manifests and saves their paths on the newly created episode.

The new creation permission is separately scoped as `episode:create`. After deploying the backend update, disconnect and reconnect Media Studio once to receive this permission. Duplicate season/episode number combinations within the same series are rejected. Creating the catalog record does not publish media or alter release, premium, or licensing settings.


## Exact admin field mapping

The subtitle URL is saved to `episodes.subtitleUrl`, which is the exact field shown in Admin → Series & Episodes as **Timed ASS / SSA subtitle file (.ass / .ssa)**. Media Studio stores the canonical private B2 HTTPS file URL (matching the website admin upload control), rather than only a raw object key. `episodes.subtitleLanguage` is updated alongside it.
