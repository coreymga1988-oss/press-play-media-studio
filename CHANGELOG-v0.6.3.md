# PressPlayAnime Media Studio v0.6.3

## HLS and DASH manifest metadata normalization and validation

- HLS audio and subtitle `EXT-X-MEDIA` entries are matched to their exact generated playlist URI, not a hard-coded display-group assumption.
- Track names and language codes are normalized to the user-selected metadata. Audio renditions share a canonical `audio` group; subtitle renditions share a canonical `subtitles` group, and every video variant is updated to reference the matching groups.
- Shaka Packager's valid default text group IDs (including `default-text-group`) no longer cause a false validation failure. The encoder normalizes the group ID and the variants' group reference together.
- HLS URI matching now tolerates relative `./` or `/` prefixes, escaped characters, slash variations, and query/fragment suffixes. It still requires the expected per-track playlist to exist.
- DASH audio and text AdaptationSets are located independently by their own `SegmentTemplate` media paths. This avoids relying on ordering or Shaka's chosen default labels/roles.
- DASH AdaptationSet language, Label, and Role metadata are normalized per track and then verified. Audio codec, text `wvtt` codec, initialization segments, and fragmented media segments remain required.
- Every HLS audio and subtitle rendition is checked for a complete VOD playlist and real segment files. Subtitle segments must still be valid WebVTT.
- These changes correct metadata mismatches without converting validation into count-only checks or suppressing missing/corrupt media errors.

## Verification

- Added HLS regression fixtures for Shaka's `default-text-group`, exact name/language values, audio/subtitle group references, and variant links.
- Added DASH regression assertions for path-based audio/text AdaptationSet matching, metadata normalization, codec/role checks, and initialization/media segment checks.
- 79 Python regression tests pass, plus the separate external-track, subtitle-detection, subtitle-packaging, and editable-track-metadata suites.
- Python compilation, JavaScript syntax checks, embedded-payload mirror checks, Windows x64 cross-compilation, and ZIP integrity checks pass.
- A real Windows encode using the user's specific Shaka Packager and media files remains necessary for end-to-end verification; Linux-side tests cannot execute Windows PowerShell or reproduce every installed Shaka build's exact output.
