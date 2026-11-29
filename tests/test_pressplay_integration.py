import tempfile
import unittest
from pathlib import Path
from fastapi import HTTPException
import app as studio


class PressPlayIntegrationTests(unittest.TestCase):
    def test_series_selector_calls_existing_season_episode_renderer(self):
        app_js = Path(__file__).parent.parent / "web" / "app.js"
        source = app_js.read_text(encoding="utf-8")
        self.assertIn("function renderPressPlayEpisodes(preferredSeason = null, preferredEpisodeId = '')", source)
        self.assertIn("$('pressSeries').addEventListener('change', () => { closeNewEpisodePanel(); renderPressPlayEpisodes(); updatePressAddEpisodeState(); });", source)
        self.assertNotIn("renderPressPlaySeasons", source)


    def test_create_episode_payload_validates_requested_fields(self):
        payload = studio.PressPlayCreateEpisodePayload(
            series_id="series-123", title="Episode 4", season_number=2, episode_number=4
        )
        self.assertEqual(payload.series_id, "series-123")
        self.assertEqual(payload.season_number, 2)
        with self.assertRaises(Exception):
            studio.PressPlayCreateEpisodePayload(
                series_id="", title="Episode 0", season_number=0, episode_number=0
            )

    def test_create_episode_forwards_to_secure_website_endpoint(self):
        from unittest.mock import patch
        payload = studio.PressPlayCreateEpisodePayload(
            series_id="series-123", title="  New episode  ", season_number=3, episode_number=9
        )
        with patch.object(studio, "_current_pressplay_connection", return_value={
            "api_url": "https://pressplayanime.example", "token": "a" * 43
        }), patch.object(studio, "_pressplay_request", return_value={"episode": {"id": "episode-789"}}) as request:
            result = studio.pressplay_create_episode(payload)
        self.assertTrue(result["created"])
        self.assertEqual(result["episode"]["id"], "episode-789")
        request.assert_called_once_with(
            "https://pressplayanime.example", "/api/media-studio/episodes/create", "POST",
            token="a" * 43,
            body={"seriesId": "series-123", "title": "New episode", "seasonNumber": 3, "episodeNumber": 9},
            timeout=45,
        )

    def test_create_episode_requires_saved_connection(self):
        from unittest.mock import patch
        payload = studio.PressPlayCreateEpisodePayload(
            series_id="series-123", title="New episode", season_number=1, episode_number=1
        )
        with patch.object(studio, "_current_pressplay_connection", return_value=None):
            with self.assertRaises(HTTPException) as raised:
                studio.pressplay_create_episode(payload)
        self.assertEqual(raised.exception.status_code, 401)

    def test_add_episode_ui_has_create_and_cancel_controls(self):
        root = Path(__file__).parent.parent
        html = (root / "web" / "index.html").read_text(encoding="utf-8")
        js = (root / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="pressAddEpisode"', html)
        self.assertIn('id="pressNewEpisodePanel"', html)
        self.assertIn("/api/pressplay/episodes/create", js)
        self.assertIn("renderPressPlayEpisodes(episode.seasonNumber, episode.id)", js)
        backend = Path(__file__).parents[2] / "work_backend" / "pressplayanime-main" / "server" / "app.ts"
        if backend.exists():
            backend_source = backend.read_text(encoding="utf-8")
            self.assertIn("/api/media-studio/episodes/create", backend_source)
            self.assertIn("scopes.has('episode:create')", backend_source)

    def test_normalize_https_website_origin(self):
        self.assertEqual(studio._normalize_pressplay_url("https://pressplayanime.example/"), "https://pressplayanime.example")

    def test_http_is_only_allowed_for_local_development(self):
        self.assertEqual(studio._normalize_pressplay_url("http://localhost:3000"), "http://localhost:3000")
        with self.assertRaises(HTTPException):
            studio._normalize_pressplay_url("http://pressplayanime.example")

    def test_website_url_rejects_paths_and_credentials(self):
        for value in ("https://pressplayanime.example/admin", "https://user:password@pressplayanime.example", "https://pressplayanime.example?token=x"):
            with self.subTest(value=value), self.assertRaises(HTTPException):
                studio._normalize_pressplay_url(value)

    def test_manifest_discovery_prefers_master_playlist_and_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "variants").mkdir()
            (root / "variants" / "720p.m3u8").write_text("#EXTM3U", encoding="utf-8")
            (root / "master.m3u8").write_text("#EXTM3U", encoding="utf-8")
            (root / "index.mpd").write_text("<MPD />", encoding="utf-8")
            self.assertEqual(studio._find_package_manifest(temp, ".m3u8"), "master.m3u8")
            self.assertEqual(studio._find_package_manifest(temp, ".mpd"), "index.mpd")

    def test_manifest_discovery_returns_empty_when_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(studio._find_package_manifest(temp, ".m3u8"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
