# PressPlayAnime Media Studio v0.5.7

## Backblaze bucket-restricted application keys

- Authorization now recognizes the B2 CLI response `Application key is restricted to bucket: <bucket-name>`.
- When a key is restricted to one bucket and cannot call `listBuckets`, the app uses the bucket named by Backblaze and selects it automatically. It does not require broader permissions or guess a bucket name.
- When the key is allowed to list multiple buckets, all returned buckets remain available in the chooser.
- When exactly one bucket is returned, it is preselected and the selector is locked to that one bucket.
- Structured JSON listing remains preferred, with legacy text listing retained for older B2 CLI versions.
- Added regression tests for restricted keys, multi-bucket keys, legacy CLI output, and missing/ambiguous restriction errors.

## Compatibility

All existing encoder, external audio/subtitle, progress, and process-cleanup features are retained.
