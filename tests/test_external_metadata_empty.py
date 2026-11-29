import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as studio

ROOT = Path(__file__).resolve().parents[1]

class EmptyExternalMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ps = (ROOT / "scripts" / "PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")
        cls.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        cls.app = (ROOT / "app.py").read_text(encoding="utf-8")
        cls.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")

    def test_all_track_metadata_uses_powershell_51_safe_reader(self):
        for variable, path, label in [
            ("audioMetadata", "AudioMetadataPath", "embedded audio"),
            ("subtitleMetadata", "SubtitleMetadataPath", "embedded subtitle"),
            ("externalAudioMetadata", "ExternalAudioMetadataPath", "external audio"),
            ("externalSubtitleMetadata", "ExternalSubtitleMetadataPath", "external subtitle"),
        ]:
            self.assertIn(f"${variable} = @(Read-JsonArrayMetadata -Path ${path} -Label '{label}')", self.ps)
        self.assertNotIn("@(Get-Content -LiteralPath $ExternalAudioMetadataPath -Raw -Encoding UTF8 | ConvertFrom-Json)", self.ps)
        self.assertIn("$parsed = ConvertFrom-Json -InputObject $jsonText -ErrorAction Stop", self.ps)
        self.assertIn("foreach ($entry in $parsed)", self.ps)

    def test_zero_external_tracks_are_explicitly_logged_and_skipped(self):
        self.assertIn("if ($externalAudioMetadata.Count -eq 0)", self.ps)
        self.assertIn("No external audio add-ons selected; using the video file audio tracks only.", self.ps)
        self.assertIn("if ($externalSubtitleMetadata.Count -eq 0)", self.ps)
        self.assertIn("No external subtitle add-ons selected; using the video file subtitle tracks only.", self.ps)
        self.assertIn("$audioProgressTotal = $audioStreams.Count + $externalAudioMetadata.Count", self.ps)

    def test_external_track_files_only_enter_payload_when_a_nonempty_path_exists(self):
        self.assertIn("state.externalAudioTracks.filter(track => typeof track?.path === 'string' && track.path.trim())", self.js)
        self.assertIn("state.externalSubtitleTracks.filter(track => typeof track?.path === 'string' && track.path.trim())", self.js)
        self.assertIn("filter(path => typeof path === 'string' && path.trim())", self.js)

    def test_external_additions_are_cleared_when_source_video_changes(self):
        self.assertIn("sourceInfoPath: ''", self.js)
        self.assertIn("function updateInputSource(path)", self.js)
        self.assertIn("state.externalAudioTracks = []", self.js)
        self.assertIn("state.externalSubtitleTracks = []", self.js)
        self.assertIn("updateInputSource(input)", self.js)


    def test_encode_api_writes_true_empty_external_lists_when_none_were_selected(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "source.mkv"
            source.write_bytes(b"test input placeholder")
            work = base / "work"
            output = base / "output"
            work.mkdir()
            output.mkdir()
            runtime = base / "runtime"
            old_jobs = studio.JOBS
            studio.JOBS = {}
            try:
                with patch.object(studio, "RUNTIME_ROOT", runtime), \
                     patch.object(studio, "load_settings", return_value={
                         "ffmpeg_path": "ffmpeg.exe", "ffprobe_path": "ffprobe.exe", "shaka_path": "shaka.exe"
                     }), \
                     patch.object(studio, "_require_file", side_effect=lambda value, label: value), \
                     patch.object(studio, "_start_thread"):
                    payload = studio.EncodePayload(
                        input_file=str(source),
                        work_root=str(work),
                        output_root=str(output),
                        audio_tracks=[{"index": 0, "language": "eng", "name": "Embedded English"}],
                        subtitle_tracks=[],
                        external_audio_tracks=[],
                        external_subtitle_tracks=[],
                    )
                    result = studio.start_encode(payload)
                    job_dir = runtime / f"encode-{result['job_id']}"
                    self.assertEqual(json.loads((job_dir / "external-audio-tracks.json").read_text()), [])
                    self.assertEqual(json.loads((job_dir / "external-subtitle-tracks.json").read_text()), [])
                    self.assertEqual(json.loads((job_dir / "audio-tracks.json").read_text())[0]["name"], "Embedded English")
            finally:
                studio.JOBS = old_jobs

    def test_release_version_is_consistent(self):
        self.assertIn("APP_VERSION = _load_app_version()", self.app)
        self.assertIn("Version __APP_VERSION__", self.html)
        self.assertIn("app.js?v=__APP_VERSION__", self.html)

if __name__ == "__main__":
    unittest.main(verbosity=2)
