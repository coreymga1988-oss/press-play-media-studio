from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MediaStudioMarkupParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.page_keys = []
        self.group_labels = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if attrs.get("data-page"):
            self.page_keys.append(attrs["data-page"])

    def handle_data(self, data):
        text = data.strip()
        if text in {"Workspace", "Delivery", "System"}:
            self.group_labels.append(text)


def test_media_studio_uses_pressplay_admin_theme_tokens():
    css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
    expected = [
        "--bg: #07070d",
        "--panel: #0f1017",
        "--primary: #27df82",
        "--accent: #adf76b",
        "'DM Sans'",
        "'Bebas Neue'",
        "'Orbitron'",
        "border-radius: 14px",
    ]
    for token in expected:
        assert token in css


def test_admin_style_navigation_keeps_existing_page_hooks():
    parser = MediaStudioMarkupParser()
    parser.feed((ROOT / "web" / "index.html").read_text(encoding="utf-8"))
    assert parser.page_keys == ["home", "encoder", "backblaze", "settings"]
    assert parser.group_labels == ["Workspace", "Delivery", "System"]
    assert len(parser.ids) == len(set(parser.ids)), "HTML element IDs must remain unique"


def test_embedded_ui_and_release_versions_match_source():
    payload = ROOT / "launcher" / "payload"
    assert (ROOT / "VERSION").read_text().strip() == "0.7.10"
    assert (payload / "VERSION").read_text().strip() == "0.7.10"
    for relative in ("web/index.html", "web/styles.css", "web/app.js"):
        assert (ROOT / relative).read_bytes() == (payload / relative).read_bytes()
