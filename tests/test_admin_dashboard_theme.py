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
    assert (ROOT / "VERSION").read_text().strip() == "0.7.11"
    assert (payload / "VERSION").read_text().strip() == "0.7.11"
    for relative in ("web/index.html", "web/styles.css", "web/app.js"):
        assert (ROOT / relative).read_bytes() == (payload / relative).read_bytes()


def test_bootstrap_loading_screen_uses_the_shutdown_theme():
    launcher = (ROOT / "launcher" / "launcher.go").read_text(encoding="utf-8")
    status_html = launcher.split("const statusHTML = `", 1)[1].split("`\n\nfunc startStatusServer", 1)[0]
    css = status_html.split("<style>", 1)[1].split("</style>", 1)[0]
    for token in (
        "--ppa-bg:#07070d",
        "--ppa-primary:#27df82",
        "--ppa-accent:#adf76b",
        "border-radius:20px",
        "linear-gradient(145deg,#111a15,#0e1112 75%)",
        "data:image/png;base64,",
        "'Orbitron','Segoe UI'",
    ):
        assert token in css
    # Visual work must not alter the existing bootstrap status/handoff script.
    script = status_html.split("<script>", 1)[1].split("</script>", 1)[0]
    assert "fetch('/status'" in script
    assert "location.replace(s.app_url)" in script
