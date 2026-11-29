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
