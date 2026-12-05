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

    def test_ass_upload_keeps_original_bytes_and_attaches_language(self):
        from unittest.mock import MagicMock, patch
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as temp:
            subtitle = Path(temp) / "episode.ass"
            original = b"[Script Info]\r\nTitle: original\r\n[V4+ Styles]\r\n"
            subtitle.write_bytes(original)
            pending_file = Path(temp) / "pending-subtitle.json"
            calls = []
            def site_request(api_url, path, method="GET", token="", body=None, timeout=25):
                calls.append((api_url, path, method, token, body, timeout))
                if path.endswith("/presign"):
                    return {
                        "key": "episodes/my-show/s01e01/subtitles.ass",
                        "uploadUrl": "https://upload.example/signed",
                        "fileUrl": "https://private-bucket.s3.us-west-004.backblazeb2.com/episodes/my-show/s01e01/subtitles.ass",
                    }
                return {
                    "attached": True,
                    "episodeId": "episode-1",
                    "subtitleUrl": "https://private-bucket.s3.us-west-004.backblazeb2.com/episodes/my-show/s01e01/subtitles.ass",
                    "subtitleLanguage": "jpn",
                }
            mock_response = MagicMock()
            mock_response.__enter__.return_value.status = 200
            headers = {"X-Local-App-Token": studio.APP_TOKEN}
            payload = {"episode_id": "episode-1", "file_path": str(subtitle), "language": "jpn"}
            with patch.object(studio, "_current_pressplay_connection", return_value={"api_url": "https://pressplayanime.example", "token": "a" * 43}), \
                 patch.object(studio, "_pressplay_request", side_effect=site_request), \
                 patch.object(studio.urllib.request, "urlopen", return_value=mock_response) as upload_request, \
                 patch.object(studio, "PENDING_SUBTITLE_FILE", pending_file):
                with TestClient(studio.app, base_url="http://127.0.0.1") as client:
                    response = client.post("/api/pressplay/subtitles/upload", json=payload, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["uploaded"])
                self.assertTrue(response.json()["attached"])
                request = upload_request.call_args.args[0]
                self.assertEqual(request.data, original)
                self.assertEqual(request.get_method(), "PUT")
                self.assertEqual(request.get_header("Content-type"), "text/plain")
                self.assertFalse(pending_file.exists())
            self.assertEqual(calls[0][1], "/api/media-studio/episodes/subtitle/presign")
            self.assertEqual(calls[0][4]["sizeBytes"], len(original))
            self.assertEqual(calls[0][4]["contentType"], "text/plain")
            self.assertEqual(calls[1][1], "/api/media-studio/episodes/subtitle/attach")
            expected_b2_url = "https://private-bucket.s3.us-west-004.backblazeb2.com/episodes/my-show/s01e01/subtitles.ass"
            self.assertEqual(calls[1][4], {
                "episodeId": "episode-1",
                "key": "episodes/my-show/s01e01/subtitles.ass",
                "fileUrl": expected_b2_url,
                "language": "jpn",
            })
            self.assertEqual(response.json()["subtitle_url"], expected_b2_url)

    def test_retry_attachment_forwards_canonical_b2_url_to_episode_field(self):
        from unittest.mock import patch
        pending = {
            "episode_id": "episode-1",
            "key": "episodes/my-show/s01e01/subtitles.ssa",
            "file_url": "https://private-bucket.s3.us-west-004.backblazeb2.com/episodes/my-show/s01e01/subtitles.ssa",
            "language": "eng",
        }
        connection = {"api_url": "https://pressplayanime.example", "token": "a" * 43}
        with patch.object(studio, "_pressplay_request", return_value={"attached": True}) as request, \
             patch.object(studio, "_save_pending_pressplay_subtitle"):
            studio._attach_pending_pressplay_subtitle(connection, pending)
        request.assert_called_once_with(
            "https://pressplayanime.example",
            "/api/media-studio/episodes/subtitle/attach",
            "POST",
            token="a" * 43,
            body={
                "episodeId": "episode-1",
                "key": "episodes/my-show/s01e01/subtitles.ssa",
                "fileUrl": "https://private-bucket.s3.us-west-004.backblazeb2.com/episodes/my-show/s01e01/subtitles.ssa",
                "language": "eng",
            },
            timeout=45,
        )

    def test_ass_upload_rejects_non_ass_extensions(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            subtitle = Path(temp) / "file.srt"
            subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\ntext\n", encoding="utf-8")
            payload = studio.PressPlaySubtitleUploadPayload(episode_id="episode-1", file_path=str(subtitle), language="eng")
            with patch("app._current_pressplay_connection", return_value={"api_url": "https://pressplayanime.example", "token": "a" * 43}):
                with self.assertRaises(HTTPException) as raised:
                    studio.pressplay_upload_subtitle(payload)
            self.assertEqual(raised.exception.status_code, 400)


    def test_ass_upload_does_not_overwrite_another_episode_pending_attachment(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            subtitle = Path(temp) / "episode.ass"
            subtitle.write_text("[Script Info]\n", encoding="utf-8")
            payload = studio.PressPlaySubtitleUploadPayload(
                episode_id="episode-new", file_path=str(subtitle), language="eng"
            )
            connection = {"api_url": "https://pressplayanime.example", "token": "a" * 43}
            pending = {"episode_id": "episode-previous", "key": "episodes/demo/s01e01/subtitles.ass"}
            with patch.object(studio, "_current_pressplay_connection", return_value=connection), \
                 patch.object(studio, "_load_pending_pressplay_subtitle", return_value=pending), \
                 patch.object(studio, "_pressplay_request") as site_request:
                with self.assertRaises(HTTPException) as raised:
                    studio.pressplay_upload_subtitle(payload)
            self.assertEqual(raised.exception.status_code, 409)
            site_request.assert_not_called()

    def test_ass_subtitle_controls_are_in_separate_episode_publish_panel(self):
        root = Path(__file__).parent.parent
        html = (root / "web" / "index.html").read_text(encoding="utf-8")
        js = (root / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="pressSubtitlePanel"', html)
        self.assertIn('id="pressBrowseAss"', html)
        self.assertIn("browse('ass-subtitle'", js)
        self.assertIn("/api/pressplay/subtitles/upload", js)
        self.assertIn("/api/pressplay/subtitles/attach", js)
        self.assertIn("episode.subtitleUrl", js)
        self.assertIn("subtitleLanguageEpisodeId", js)
        self.assertIn("episodeId !== state.subtitleLanguageEpisodeId", js)
        self.assertIn("reset the user's new selection when the language control fires change.", js)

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
