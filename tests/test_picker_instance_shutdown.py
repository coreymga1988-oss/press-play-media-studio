import asyncio
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

import app

ROOT = Path(__file__).resolve().parents[1]


class NativeWindowsDialogTests(unittest.TestCase):
    def test_folder_and_file_modes_share_windows_common_item_dialog(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        picker = (ROOT / "windows_picker.py").read_text(encoding="utf-8")
        self.assertIn("from windows_picker import PickerError, select_files, select_path", source)
        self.assertIn("_CLSID_FILE_OPEN_DIALOG", picker)
        self.assertIn("CoCreateInstance(", picker)
        self.assertNotIn("SHBrowseForFolderW", source)
        self.assertNotIn("GetOpenFileNameW", source)
        self.assertNotIn("def _powershell_picker", source)
        self.assertNotIn("NativePicker.ps1", source)

    def test_external_tracks_use_common_item_dialog_multiselect(self):
        picker = (ROOT / "windows_picker.py").read_text(encoding="utf-8")
        self.assertIn("_FOS_ALLOWMULTISELECT", picker)
        self.assertIn('"Choose external audio track(s)"', picker)
        self.assertIn('"Choose external subtitle file(s)"', picker)
        self.assertIn("select_files", picker)

    def test_picker_routes_are_unique_and_logger_is_not_an_api_route(self):
        browse_routes = [route for route in app.app.routes if getattr(route, "path", None) == "/api/browse"]
        track_routes = [route for route in app.app.routes if getattr(route, "path", None) == "/api/browse/tracks"]
        self.assertEqual(len(browse_routes), 1)
        self.assertEqual(len(track_routes), 1)
        self.assertEqual(browse_routes[0].endpoint.__name__, "browse")
        self.assertEqual(track_routes[0].endpoint.__name__, "browse_tracks")
        self.assertTrue(callable(app._log_picker_event))

    def test_folder_picker_route_returns_primitive_path(self):
        with patch.object(app, "_native_dialog", return_value=r"C:\Media\Output") as dialog:
            result = app.browse("folder")
        self.assertEqual(result, {"path": r"C:\Media\Output"})
        self.assertIsInstance(result["path"], str)
        dialog.assert_called_once_with("folder", None)

    def test_video_picker_route_returns_primitive_path(self):
        with patch.object(app, "_native_dialog", return_value=r"C:\Media\episode.mkv"):
            result = app.browse("video")
        self.assertEqual(result, {"path": r"C:\Media\episode.mkv"})
        self.assertIsInstance(result["path"], str)

    def test_external_track_picker_route_returns_string_array(self):
        expected = [r"C:\Tracks\Japanese.m4a", r"C:\Tracks\English.m4a"]
        with patch.object(app, "_native_multi_file_dialog", return_value=expected) as dialog:
            result = app.browse_tracks("audio")
        self.assertEqual(result, {"paths": expected})
        self.assertTrue(all(isinstance(path, str) for path in result["paths"]))
        dialog.assert_called_once_with("audio", None)

    def test_picker_lock_is_released_after_failure_and_then_reusable(self):
        with patch.object(app, "_native_dialog", side_effect=HTTPException(500, "test failure")):
            with self.assertRaises(HTTPException):
                app.browse("folder")
        self.assertFalse(app.NATIVE_PICKER_LOCK.locked())
        with patch.object(app, "_native_dialog", return_value=r"C:\Media"):
            self.assertEqual(app.browse("folder")["path"], r"C:\Media")

    def test_parallel_picker_request_is_rejected(self):
        self.assertTrue(app.NATIVE_PICKER_LOCK.acquire(blocking=False))
        try:
            with patch.object(app, "_native_dialog") as dialog:
                with self.assertRaises(HTTPException) as caught:
                    app.browse("folder")
            self.assertEqual(caught.exception.status_code, 409)
            dialog.assert_not_called()
        finally:
            app.NATIVE_PICKER_LOCK.release()

    def test_no_duplicate_browse_route_decorator_is_left_in_source(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        logger_start = source.index("def _log_picker_event")
        logger_body_end = source.index('@app.get("/api/browse")', logger_start)
        logger_body = source[logger_start:logger_body_end]
        self.assertNotIn("@app.get", logger_body)
        self.assertEqual(source.count('@app.get("/api/browse")'), 1)
        self.assertEqual(source.count('@app.get("/api/browse/tracks")'), 1)

    def test_frontend_formats_structured_validation_errors(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function readableApiError(value)", js)
        self.assertIn("Array.isArray(value)", js)
        self.assertIn("item.msg", js)
        self.assertNotIn("new Error(data.detail ||", js)
        self.assertIn("typeof result?.path !== 'string'", js)
        self.assertIn("Array.isArray(result?.paths)", js)

    def test_all_picker_buttons_use_the_global_guard_and_timeout_wrapper(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        for button in ("browseInput", "browseWork", "browseOutput", "browseSettingsWork", "browseSettingsOutput", "browseB2Source", "browseInstallRoot"):
            self.assertIn(button, js)
        self.assertIn("async function pickerApi(path)", js)
        self.assertIn("if (nativePickerBusy)", js)
        self.assertIn("button.textContent = 'Opening…'", js)
        self.assertIn("await withNativePicker(button, async () =>", js)

    def test_launcher_enforces_single_instance_and_nonce_health_check(self):
        launcher = (ROOT / "launcher" / "launcher.go").read_text(encoding="utf-8")
        self.assertIn("CreateMutexW", launcher)
        self.assertIn("PressPlayAnimeMediaStudio_Launcher", launcher)
        self.assertIn("PPA_ENFORCE_SINGLE_INSTANCE=1", launcher)
        self.assertIn("health.InstanceID == instanceID", launcher)
        self.assertIn("health.Version == appVersion", launcher)

    def test_python_backend_has_its_own_mutex_guard(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("PressPlayAnimeMediaStudio_Backend", source)
        self.assertIn("ERROR_ALREADY_EXISTS", source)
        self.assertIn("No existing Python or browser processes were terminated", source)


class BrowserCloseBeaconTests(unittest.TestCase):
    def setUp(self):
        self.old_heartbeats = dict(app.CLIENT_HEARTBEATS)
        self.old_empty_since = app.CLIENT_EMPTY_SINCE
        self.old_seen = app.CLIENTS_EVER_SEEN
        self.old_reason = app.CLIENT_EMPTY_REASON
        app.CLIENT_HEARTBEATS.clear()
        app.CLIENT_EMPTY_SINCE = None
        app.CLIENT_EMPTY_REASON = None
        app.CLIENTS_EVER_SEEN = False

    def tearDown(self):
        app.CLIENT_HEARTBEATS.clear()
        app.CLIENT_HEARTBEATS.update(self.old_heartbeats)
        app.CLIENT_EMPTY_SINCE = self.old_empty_since
        app.CLIENT_EMPTY_REASON = self.old_reason
        app.CLIENTS_EVER_SEEN = self.old_seen

    def test_text_plain_send_beacon_is_parsed_and_releases_final_page(self):
        client_id = "client_tab_identifier_123"
        page_id = "page_document_current_123456"
        app.browser_client_heartbeat(app.BrowserClientPayload(client_id=client_id, page_id=page_id))
        body = json.dumps({"client_id": client_id, "page_id": page_id}).encode()
        messages = [{"type": "http.request", "body": body, "more_body": False}]

        async def receive():
            return messages.pop(0)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": "/api/client/disconnect",
            "raw_path": b"/api/client/disconnect", "query_string": b"token=ignored",
            "headers": [(b"content-type", b"text/plain;charset=UTF-8")],
            "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8000),
        }
        request = Request(scope, receive)
        result = asyncio.run(app.browser_client_disconnect(request))
        self.assertEqual(result["remaining_clients"], 0)
        self.assertEqual(app.CLIENT_EMPTY_REASON, "explicit")
        self.assertIsNotNone(app.CLIENT_EMPTY_SINCE)


if __name__ == "__main__":
    unittest.main()
