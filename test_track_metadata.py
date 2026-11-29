"""Regression checks for editable metadata and native Windows picker behavior."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = (ROOT / "app.py").read_text(encoding="utf-8")
JS = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
PS = (ROOT / "scripts" / "PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")


def main() -> None:
    checks = {
        "subtitle display name is an editable labelled field": 'data-sub-index="${track.index}" data-field="name"' in JS and "Display name" in JS,
        "subtitle language is an editable labelled field": 'data-sub-index="${track.index}" data-field="language"' in JS and "Language code" in JS,
        "common subtitle language suggestions are present": 'id="trackLanguageCodes"' in HTML and 'value="eng"' in HTML and 'value="jpn"' in HTML,
        "edited name and language values are included in the encode payload": "name: name?.value.trim() || track.name" in JS and "language: language?.value.trim() || track.language" in JS,
        "encode API maps GUI subtitle indexes to encoder stream indexes": 'item["index"] = track.get("encoder_index", track.get("index", 0))' in APP,
        "subtitle metadata JSON is passed to the PowerShell encoder": '"-SubtitleMetadataPath", str(subtitle_meta)' in APP,
        "PowerShell encoder consumes the selected subtitle display name": "$trackMeta.name" in PS,
        "PowerShell encoder consumes the selected subtitle language": "$trackMeta.language" in PS,
        "selected name and language populate both DASH and HLS descriptors": "dash_label=$safeTextName" in PS and "hls_name=$safeTextName" in PS and "language=$($s.Language)" in PS,
        "folder selection uses v0.6.2 native Shell folder dialog": "SHBrowseForFolderW" in APP and "SHGetPathFromIDListW" in APP,
        "file selection uses v0.6.2 native common file dialog": "GetOpenFileNameW" in APP and "OPENFILENAMEW" in APP,
        "external tracks support native multi-select": "OFN_ALLOWMULTISELECT" in APP and "0x00000200" in APP,
    }
    for label, ok in checks.items():
        print(("PASS" if ok else "FAIL") + "  " + label)
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
