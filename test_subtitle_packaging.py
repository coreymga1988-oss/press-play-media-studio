"""Static regression checks for DASH/HLS subtitle packaging contracts."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = (ROOT / "scripts" / "PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")


def main() -> None:
    checks = {
        "all supported subtitle streams are converted with FFmpeg WebVTT encoder": "'-c:s','webvtt'" in SCRIPT,
        "DASH uses WebVTT carried in ISO-BMFF (wvtt)": "format=vtt+mp4" in SCRIPT,
        "DASH subtitle role is explicit": "dash_roles=subtitle" in SCRIPT,
        "HLS uses standalone WebVTT segments": "segment_template=text/$textSlug/`$Number`$.vtt" in SCRIPT,
        "HLS subtitle playlist is created for each track": "playlist_name=text/$textSlug/main.m3u8" in SCRIPT,
        "DASH and HLS share normalized WebVTT input and language": "input_format=webvtt,format=vtt+mp4,language=$($s.Language)" in SCRIPT and "input_format=webvtt,language=$($s.Language)" in SCRIPT,
        "one shared segment-duration constant drives GOP and packaging": "$segmentDurationSeconds = 6.0" in SCRIPT
        and "n_forced*' + $segmentDurationText" in SCRIPT
        and "'--segment_duration',$segmentDurationText" in SCRIPT,
        "HLS subtitle playlists and individual VTT segments are validated": "HLS subtitle playlist" in SCRIPT and "valid WebVTT" in SCRIPT,
        "DASH wvtt AdaptationSet, role, language, init and media segments are validated": "WebVTT-in-MP4 (wvtt)" in SCRIPT and "DASH subtitle initialization segment" in SCRIPT,
        "subtitle group is linked from HLS video variants": "-Name 'SUBTITLES' -Value 'subtitles'" in SCRIPT,
    }
    for label, ok in checks.items():
        print(("PASS" if ok else "FAIL") + "  " + label)
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
