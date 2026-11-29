"""Regression checks for external soundtrack/subtitle support and Shaka language safety."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent


class ExternalTrackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = (ROOT / "app.py").read_text(encoding="utf-8")
        cls.picker = (ROOT / "windows_picker.py").read_text(encoding="utf-8")
        cls.picker = (ROOT / "windows_picker.py").read_text(encoding="utf-8")
        cls.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        cls.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        cls.ps = (ROOT / "scripts" / "PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")

    def test_external_audio_and_subtitle_fields_in_encode_api(self):
        self.assertIn("external_audio_tracks: list[dict[str, Any]]", self.app)
        self.assertIn("external_subtitle_tracks: list[dict[str, Any]]", self.app)
        self.assertIn('"-ExternalAudioMetadataPath"', self.app)
        self.assertIn('"-ExternalSubtitleMetadataPath"', self.app)

    def test_native_multi_select_filters_exist(self):
        self.assertIn("def _native_multi_file_dialog", self.app)
        self.assertIn("_FOS_ALLOWMULTISELECT", self.picker)
        self.assertIn("*.m4a;*.aac;*.mp3;*.wav;*.flac;*.ogg;*.opus", self.picker)
        self.assertIn("*.srt;*.ass;*.ssa;*.vtt", self.picker)
        self.assertIn('@app.get("/api/browse/tracks")', self.app)

    def test_ui_exposes_external_track_controls_and_editable_metadata(self):
        self.assertIn('id="addExternalAudio"', self.html)
        self.assertIn('id="addExternalSubtitles"', self.html)
        self.assertIn('id="externalAudioTracks"', self.html)
        self.assertIn('id="externalSubtitleTracks"', self.html)
        self.assertIn("browseTrackFiles('audio', startPath)", self.js)
        self.assertIn("browseTrackFiles('subtitle', startPath)", self.js)
        self.assertIn("external_audio_tracks: tracks.externalAudio", self.js)
        self.assertIn("external_subtitle_tracks: tracks.externalSubtitles", self.js)

    def test_external_audio_is_reencoded_to_common_aac_profile(self):
        self.assertIn("$externalAudioMetadata.Count", self.ps)
        self.assertIn("-map", self.ps)
        self.assertIn("-profile:a','aac_low'", self.ps)
        self.assertIn("Encode external audio track", self.ps)
        self.assertIn("External audio track did not produce output", self.ps)


    def test_backend_rejects_empty_or_malformed_external_paths_before_powershell(self):
        self.assertIn("raw_track_path = item.get(\"path\")", self.app)
        self.assertIn("is missing its file path", self.app)
        self.assertIn("unsupported control character", self.app)
        self.assertIn("except (OSError, TypeError, ValueError) as exc", self.app)
        self.assertIn("track_exists = os.path.isfile(track_path)", self.app)

    def test_external_track_paths_are_safely_resolved_with_actionable_errors(self):
        self.assertIn("function Resolve-ExternalTrackPath", self.ps)
        self.assertIn("Get-Item -LiteralPath $candidate -ErrorAction Stop", self.ps)
        self.assertIn("External {0} track {1} has an empty file path", self.ps)
        self.assertIn("Could not resolve external {0} track {1} file path", self.ps)
        self.assertIn("Resolve-ExternalTrackPath -TrackMeta $trackMeta -TrackKind 'audio'", self.ps)
        self.assertIn("Resolve-ExternalTrackPath -TrackMeta $trackMeta -TrackKind 'subtitle'", self.ps)
        self.assertNotIn("GetFullPath([Environment]::ExpandEnvironmentVariables([string]$trackMeta.path))", self.ps)

    def test_external_text_subtitles_are_converted_and_packaged(self):
        self.assertIn("$externalSubtitleMetadata.Count", self.ps)
        self.assertIn("Convert external subtitle track", self.ps)
        self.assertIn("'-c:s','webvtt'", self.ps)
        self.assertIn("SourceCodec=$extCodec", self.ps)
        self.assertIn("format=vtt+mp4", self.ps)
        self.assertIn("playlist_name=text/$textSlug/main.m3u8", self.ps)

    def test_unknown_language_is_not_passed_as_und(self):
        self.assertIn('if not raw or raw in {"und", "unknown", "n/a"}:\n        return ""', self.app)
        self.assertIn("$value -eq 'und'", self.ps)
        self.assertIn("Set a valid language code for embedded audio track", self.app)
        self.assertIn("Set a valid language code for external {kind} track", self.app)
        self.assertIn("$a.Language -eq 'und'", self.ps)
        self.assertIn('APP_VERSION = "0.6.9"', self.app)

    def test_ui_rejects_undefined_language_before_encode_request(self):
        self.assertIn("['und', 'unknown', 'n/a'].includes(code)", self.js)
        self.assertIn("'und' is not accepted", self.js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
