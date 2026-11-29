"""Regression checks for SRT, ASS/SSA, MP4 timed-text and data-track detection."""
import json
import tempfile
from pathlib import Path

import app


def run_probe_fixture(streams):
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "test.mp4"
        source.write_bytes(b"fixture")
        original_settings = app.load_settings
        original_require = app._require_file
        original_run = app._run_short_command
        try:
            app.load_settings = lambda: {"ffprobe_path": "ffprobe-fixture"}
            app._require_file = lambda path, label: path
            payload = {"streams": streams, "format": {"duration": "90"}}
            app._run_short_command = lambda *args, **kwargs: (0, json.dumps(payload))
            return app.probe_source(app.ProbePayload(input_file=str(source)))
        finally:
            app.load_settings = original_settings
            app._require_file = original_require
            app._run_short_command = original_run


def main():
    result = run_probe_fixture([
        {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "avg_frame_rate": "24/1"},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2, "tags": {"language": "eng"}},
        {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng", "title": "English SRT"}},
        {"index": 3, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "jpn", "title": "Japanese ASS"}},
        {"index": 4, "codec_type": "subtitle", "codec_name": "srt", "tags": {"language": "eng", "title": "SRT alias"}},
        {"index": 5, "codec_type": "subtitle", "codec_name": "ssa", "tags": {"language": "eng", "title": "SSA subtitles"}},
        {"index": 6, "codec_type": "subtitle", "codec_name": "mov_text", "codec_tag_string": "tx3g", "tags": {"language": "eng", "title": "MP4 timed text"}},
        {"index": 7, "codec_type": "data", "codec_name": "bin_data", "codec_tag_string": "tx3g", "tags": {"language": "eng", "handler_name": "SubtitleHandler"}},
        {"index": 8, "codec_type": "data", "codec_name": "bin_data", "codec_tag_string": "tmcd", "tags": {"handler_name": "TimeCodeHandler"}},
    ])
    assert result["audio_count"] == 1, result
    assert result["subtitle_count"] == 6, result
    tracks = result["subtitle_tracks"]
    assert [t["codec"] for t in tracks] == ["subrip", "ass", "srt", "ssa", "mov_text", "bin_data"]
    assert [t["format_name"] for t in tracks[:5]] == [
        "SRT / SubRip", "ASS / SSA", "SRT / SubRip", "ASS / SSA", "MP4 Timed Text"
    ]
    assert all(t["supported"] for t in tracks[:5])
    assert [t["encoder_index"] for t in tracks[:5]] == [0, 1, 2, 3, 4]
    assert tracks[5]["supported"] is False
    assert tracks[5]["codec_tag"] == "tx3g"
    assert tracks[5]["format_name"] == "MP4 Timed Text"
    assert len(result["unclassified_data_streams"]) == 1
    assert result["unclassified_data_streams"][0]["codec_tag"] == "tmcd"

    bitmap = run_probe_fixture([
        {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720},
        {"index": 1, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"},
    ])
    assert bitmap["subtitle_count"] == 1
    assert bitmap["subtitle_tracks"][0]["supported"] is False
    assert "Bitmap" in bitmap["subtitle_tracks"][0]["warning"]
    print("Subtitle detection regression checks passed (SubRip/SRT, ASS/SSA, MP4 timed text, data and bitmap).")


if __name__ == "__main__":
    main()
