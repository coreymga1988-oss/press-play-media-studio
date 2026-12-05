from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import windows_picker
from windows_picker import (
    _CLSID_FILE_OPEN_DIALOG,
    _FOS_ALLOWMULTISELECT,
    _FOS_FILEMUSTEXIST,
    _FOS_FORCEFILESYSTEM,
    _FOS_NOCHANGEDIR,
    _FOS_PATHMUSTEXIST,
    _FOS_PICKFOLDERS,
    picker_settings,
    resolve_initial_location,
)

ROOT = Path(__file__).resolve().parents[1]


class UnifiedWindowsPickerTests(unittest.TestCase):
    def test_every_mode_uses_the_same_windows_common_item_dialog(self):
        self.assertEqual(_CLSID_FILE_OPEN_DIALOG, "DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
        source = (ROOT / "windows_picker.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("CoCreateInstance("), 1)

    def test_folder_mode_uses_filesystem_folder_flags(self):
        settings = picker_settings("folder")
        self.assertTrue(settings.options & _FOS_PICKFOLDERS)
        self.assertTrue(settings.options & _FOS_FORCEFILESYSTEM)
        self.assertTrue(settings.options & _FOS_PATHMUSTEXIST)
        self.assertTrue(settings.options & _FOS_NOCHANGEDIR)
        self.assertFalse(settings.options & _FOS_FILEMUSTEXIST)

    def test_video_and_executable_use_shared_file_dialog_with_filters(self):
        video = picker_settings("video")
        executable = picker_settings("executable")
        self.assertFalse(video.options & _FOS_PICKFOLDERS)
        self.assertTrue(video.options & _FOS_FILEMUSTEXIST)
        self.assertIn("*.mkv", video.filters[0][1])
        self.assertIn("*.exe", executable.filters[0][1])

    def test_external_audio_and_subtitle_use_shared_dialog_multiselect(self):
        audio = picker_settings("audio", multi_select=True)
        subtitle = picker_settings("subtitle", multi_select=True)
        self.assertTrue(audio.options & _FOS_ALLOWMULTISELECT)
        self.assertTrue(subtitle.options & _FOS_ALLOWMULTISELECT)
        self.assertIn("*.m4a", audio.filters[0][1])
        self.assertIn("*.srt", subtitle.filters[0][1])
        with self.assertRaises(ValueError):
            picker_settings("video", multi_select=True)

    def test_episode_ass_subtitle_uses_single_file_explorer_filter(self):
        settings = picker_settings("ass-subtitle")
        self.assertFalse(settings.options & _FOS_ALLOWMULTISELECT)
        self.assertTrue(settings.options & _FOS_FILEMUSTEXIST)
        self.assertIn("*.ass", settings.filters[0][1])
        self.assertIn("*.ssa", settings.filters[0][1])
        with self.assertRaises(ValueError):
            picker_settings("ass-subtitle", multi_select=True)

    def test_initial_folder_and_file_paths_are_resolved_safely(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "Output Folder"
            folder.mkdir()
            self.assertEqual(resolve_initial_location("folder", str(folder)), (str(folder), None))
            file_path = Path(temp) / "episode.mkv"
            file_path.write_bytes(b"video")
            self.assertEqual(resolve_initial_location("video", str(file_path)), (temp, "episode.mkv"))
            ass_file = Path(temp) / "episode.ass"
            ass_file.write_text("[Script Info]\n", encoding="utf-8")
            self.assertEqual(resolve_initial_location("ass-subtitle", str(ass_file)), (temp, "episode.ass"))
            future = Path(temp) / "not-yet-created" / "output"
            self.assertEqual(resolve_initial_location("folder", str(future)), (temp, None))

    def test_native_picker_returns_absolute_paths_and_preserves_cancel(self):
        with tempfile.TemporaryDirectory() as temp:
            selected = Path(temp) / "Track 01.m4a"
            selected.write_bytes(b"track")
            with patch.object(windows_picker, "_run_in_sta", return_value=[str(selected)]):
                self.assertEqual(windows_picker.select_files("audio"), [str(selected)])
            with patch.object(windows_picker, "_run_in_sta", return_value=[]):
                self.assertEqual(windows_picker.select_path("folder"), "")
                self.assertEqual(windows_picker.select_files("audio"), [])

    def test_root_and_embedded_picker_modules_are_identical(self):
        self.assertEqual(
            (ROOT / "windows_picker.py").read_bytes(),
            (ROOT / "launcher" / "payload" / "windows_picker.py").read_bytes(),
        )

    def test_backend_uses_the_shared_picker_for_both_routes(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("from windows_picker import PickerError, select_files, select_path", source)
        self.assertIn("APP_MODULE_DIR = _ensure_app_module_dir_on_path()", source)
        self.assertIn("_native_dialog(kind, initial_path.strip() or None)", source)
        self.assertIn("_native_multi_file_dialog(kind, initial_path.strip() or None)", source)
        self.assertEqual(source.count('@app.get("/api/browse")'), 1)
        self.assertEqual(source.count('@app.get("/api/browse/tracks")'), 1)

    def test_routes_pass_initial_paths_and_return_primitive_results(self):
        headers = {"X-Local-App-Token": app.APP_TOKEN}
        with patch.object(app, "_native_dialog", return_value=r"C:\Media\episode.mkv") as dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                response = client.get("/api/browse", params={"kind": "video", "initial_path": r"C:\Media\episode.mkv"}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"path": r"C:\Media\episode.mkv"})
        dialog.assert_called_once_with("video", r"C:\Media\episode.mkv")

        with patch.object(app, "_native_dialog", return_value=r"C:\Subtitles\Episode.ass") as dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                response = client.get("/api/browse", params={"kind": "ass-subtitle"}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"path": r"C:\Subtitles\Episode.ass"})
        dialog.assert_called_once_with("ass-subtitle", None)

        expected = [r"C:\Tracks\English.srt", r"C:\Tracks\Japanese.srt"]
        with patch.object(app, "_native_multi_file_dialog", return_value=expected) as dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                response = client.get("/api/browse/tracks", params={"kind": "subtitle"}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"paths": expected})
        dialog.assert_called_once_with("subtitle", None)

    def test_picker_lock_is_released_after_picker_failure(self):
        with patch.object(app, "_native_dialog", side_effect=RuntimeError("test failure")):
            with self.assertRaises(Exception):
                app.browse("folder")
        self.assertFalse(app.NATIVE_PICKER_LOCK.locked())

    def test_every_browse_control_is_bound_to_shared_frontend_picker(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        for button_id in ("browseInput", "browseWork", "browseOutput", "browseB2Source", "browseInstallRoot", "browseSettingsWork", "browseSettingsOutput"):
            self.assertIn(f'id="{button_id}"', html)
            self.assertIn(f"'{button_id}'", js)
        self.assertIn("let nativePickerBusy = false", js)
        self.assertIn("await withNativePicker(button, async () =>", js)
        self.assertIn("await withNativePicker(event.currentTarget, async () =>", js)
        self.assertIn("pickerApi(`/api/browse?${pickerQuery(kind, initialPath)}`)", js)
        self.assertIn("pickerApi(`/api/browse/tracks?${pickerQuery(kind, initialPath)}`)", js)
        self.assertIn("bindBrowse('browseB2Source', 'folder', 'b2Source'", js)

    def test_go_launcher_embeds_all_payload_files_and_checks_picker_module(self):
        launcher = (ROOT / "launcher" / "launcher.go").read_text(encoding="utf-8")
        self.assertIn("//go:embed all:payload", launcher)
        self.assertIn('filepath.Join(dataDir, "app", "windows_picker.py")', launcher)
        self.assertIn("the unified Windows Explorer picker module was not extracted", launcher)


if __name__ == "__main__":
    unittest.main()
