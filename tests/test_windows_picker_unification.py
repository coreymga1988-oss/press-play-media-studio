from __future__ import annotations

import unittest
from pathlib import Path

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


class UnifiedWindowsPickerSettingsTests(unittest.TestCase):
    def test_every_mode_uses_the_same_file_open_dialog_class(self):
        self.assertEqual(_CLSID_FILE_OPEN_DIALOG, "DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
        source = (ROOT / "windows_picker.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("CoCreateInstance("), 1)

    def test_folder_mode_uses_same_dialog_with_folder_flag(self):
        settings = picker_settings("folder")
        self.assertTrue(settings.options & _FOS_PICKFOLDERS)
        self.assertTrue(settings.options & _FOS_FORCEFILESYSTEM)
        self.assertTrue(settings.options & _FOS_PATHMUSTEXIST)
        self.assertTrue(settings.options & _FOS_NOCHANGEDIR)
        self.assertEqual(settings.filters, ())

    def test_file_modes_use_same_dialog_and_keep_filters(self):
        video = picker_settings("video")
        executable = picker_settings("executable")
        self.assertFalse(video.options & _FOS_PICKFOLDERS)
        self.assertFalse(executable.options & _FOS_PICKFOLDERS)
        self.assertTrue(video.options & _FOS_FILEMUSTEXIST)
        self.assertIn("*.mkv", video.filters[0][1])
        self.assertIn("*.exe", executable.filters[0][1])

    def test_external_tracks_keep_multiselect_with_same_dialog(self):
        audio = picker_settings("audio", multi_select=True)
        subtitle = picker_settings("subtitle", multi_select=True)
        self.assertTrue(audio.options & _FOS_ALLOWMULTISELECT)
        self.assertTrue(subtitle.options & _FOS_ALLOWMULTISELECT)
        self.assertIn("*.m4a", audio.filters[0][1])
        self.assertIn("*.srt", subtitle.filters[0][1])

    def test_folder_path_opens_inside_that_existing_folder(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "Output Folder"
            folder.mkdir()
            self.assertEqual(resolve_initial_location("folder", str(folder)), (str(folder), None))

    def test_existing_file_path_opens_in_parent_and_prefills_filename(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp:
            file_path = Path(temp) / "Episode 01.mkv"
            file_path.write_bytes(b"video")
            self.assertEqual(
                resolve_initial_location("video", str(file_path)),
                (temp, "Episode 01.mkv"),
            )

    def test_nonexistent_destination_starts_at_nearest_existing_parent(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp:
            future = Path(temp) / "new" / "nested" / "Output"
            self.assertEqual(resolve_initial_location("folder", str(future)), (temp, None))

    def test_multi_select_starts_in_parent_without_prefilling_one_filename(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp:
            file_path = Path(temp) / "Japanese.m4a"
            file_path.write_bytes(b"audio")
            self.assertEqual(
                resolve_initial_location("audio", str(file_path), multi_select=True),
                (temp, None),
            )

    def test_picker_returns_only_absolute_existing_filesystem_paths(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        import windows_picker

        with tempfile.TemporaryDirectory() as temp:
            selected_file = Path(temp) / "Track 01.m4a"
            selected_file.write_bytes(b"audio")
            selected_folder = Path(temp) / "Media Folder"
            selected_folder.mkdir()
            with patch.object(windows_picker, "_run_in_sta", return_value=[str(selected_file)]):
                result = windows_picker.select_path("video")
            self.assertTrue(Path(result).is_absolute())
            self.assertTrue(Path(result).is_file())
            with patch.object(windows_picker, "_run_in_sta", return_value=[str(selected_folder)]):
                folder_result = windows_picker.select_path("folder")
            self.assertTrue(Path(folder_result).is_absolute())
            self.assertTrue(Path(folder_result).is_dir())
            with patch.object(windows_picker, "_run_in_sta", return_value=[str(selected_file), str(selected_file)]):
                multi = windows_picker.select_files("audio")
            self.assertEqual(multi, [str(selected_file)])

    def test_cancel_keeps_empty_single_and_multi_results(self):
        from unittest.mock import patch
        import windows_picker

        with patch.object(windows_picker, "_run_in_sta", return_value=[]):
            self.assertEqual(windows_picker.select_path("folder"), "")
            self.assertEqual(windows_picker.select_files("audio"), [])

    def test_payload_picker_module_is_identical_to_root_source(self):
        self.assertEqual(
            (ROOT / "windows_picker.py").read_bytes(),
            (ROOT / "launcher" / "payload" / "windows_picker.py").read_bytes(),
        )

    def test_multi_select_is_only_enabled_for_external_track_modes(self):
        with self.assertRaises(ValueError):
            picker_settings("folder", multi_select=True)
        with self.assertRaises(ValueError):
            picker_settings("video", multi_select=True)
        with self.assertRaises(ValueError):
            picker_settings("audio", multi_select=False)

    def test_every_html_browse_control_has_a_frontend_handler(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        button_ids = ("browseInput", "browseWork", "browseOutput", "browseB2Source", "browseInstallRoot", "browseSettingsWork", "browseSettingsOutput")
        for button_id in button_ids:
            self.assertIn(f'id="{button_id}"', html)
            self.assertIn(f"'{button_id}'", js)
        self.assertIn('type="button" class="btn btn-secondary" data-dep-browse=', js)
        self.assertIn("data-dep-path=\"${escapeHtml(dep.path || '')}\"", js)
        self.assertIn("container.querySelectorAll('[data-dep-browse]')", js)
        self.assertIn("$('addExternalAudio').addEventListener('click'", js)
        self.assertIn("$('addExternalSubtitles').addEventListener('click'", js)

    def test_encoder_and_settings_work_output_fields_stay_synchronized(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("bindBrowse('browseWork', 'folder', 'workRoot', (path) => { $('settingsWorkRoot').value = path; })", js)
        self.assertIn("bindBrowse('browseOutput', 'folder', 'outputRoot', (path) => { $('settingsOutputRoot').value = path; })", js)
        self.assertIn("bindBrowse('browseSettingsWork', 'folder', 'settingsWorkRoot', (path) => { $('workRoot').value = path; })", js)
        self.assertIn("bindBrowse('browseSettingsOutput', 'folder', 'settingsOutputRoot', (path) => { $('outputRoot').value = path; })", js)


    def test_all_browse_controls_map_to_the_expected_picker_mode_and_target(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        expected = {
            "browseInput": ("video", "inputFile"),
            "browseWork": ("folder", "workRoot"),
            "browseOutput": ("folder", "outputRoot"),
            "browseSettingsWork": ("folder", "settingsWorkRoot"),
            "browseSettingsOutput": ("folder", "settingsOutputRoot"),
            "browseB2Source": ("folder", "b2Source"),
        }
        for button_id, (kind, target) in expected.items():
            self.assertIn(f'id="{button_id}"', html)
            self.assertIn(f"bindBrowse('{button_id}', '{kind}', '{target}'", js)
        self.assertIn("browse('folder', $('installRoot').value)", js)
        self.assertIn("browse('executable', button.dataset.depPath || '')", js)
        self.assertIn("values[settingKeys[dep]] = path", js)
        self.assertIn("await api('/api/settings', { method: 'PUT', body: JSON.stringify(values) })", js)
        self.assertIn("browseTrackFiles('audio', startPath)", js)
        self.assertIn("browseTrackFiles('subtitle', startPath)", js)

    def test_browse_query_encodes_windows_paths_and_backend_accepts_initial_path(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        app_source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("new URLSearchParams({ kind })", js)
        self.assertIn("params.set('initial_path', initialPath.trim())", js)
        self.assertIn('def browse(kind: str = \"folder\", initial_path: str = \"\")', app_source)
        self.assertIn('def browse_tracks(kind: str = \"audio\", initial_path: str = \"\")', app_source)
        self.assertIn("_native_dialog(kind, initial_path)", app_source)
        self.assertIn("_native_multi_file_dialog(kind, initial_path)", app_source)

    def test_every_current_path_is_written_back_to_the_correct_field_or_list(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("$(targetId).value = path", js)
        self.assertIn("$('settingsWorkRoot').value = path", js)
        self.assertIn("$('settingsOutputRoot').value = path", js)
        self.assertIn("$('workRoot').value = path", js)
        self.assertIn("$('outputRoot').value = path", js)
        self.assertIn("$('installRoot').value = path", js)
        self.assertIn("state.externalAudioTracks.push({ path, name: fileStem(path), language: '' })", js)
        self.assertIn("state.externalSubtitleTracks.push({ path, name: fileStem(path), language: '' })", js)

    def test_all_browse_buttons_are_non_submit_buttons(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        button_ids = (
            "browseInput", "browseWork", "browseOutput", "browseB2Source",
            "browseInstallRoot", "browseSettingsWork", "browseSettingsOutput",
            "addExternalAudio", "addExternalSubtitles",
        )
        for button_id in button_ids:
            self.assertIn(f'<button type="button" class="btn btn-secondary" id="{button_id}">', html)

    def test_every_picker_event_calls_the_shared_picker_api_and_single_flight_guard(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("await withNativePicker(button, async () =>", js)
        self.assertIn("await withNativePicker(event.currentTarget, async () =>", js)
        self.assertIn("pickerApi(`/api/browse?${pickerQuery(kind, initialPath)}`)", js)
        self.assertIn("pickerApi(`/api/browse/tracks?${pickerQuery(kind, initialPath)}`)", js)
        self.assertIn("let nativePickerBusy = false", js)
        self.assertIn("PressPlayAnime could not reach its local Browse service", js)
        self.assertIn("/fetch|network|load failed/i", js)
        self.assertIn("headers.set('X-Local-App-Token', token)", js)

    def test_backend_logs_and_returns_clear_picker_errors_instead_of_losing_fetch(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("Native picker requested:", source)
        self.assertIn("Native picker failed:", source)
        self.assertIn("Native picker crashed:", source)
        self.assertIn("Native multi-file picker failed:", source)

    def test_executable_and_subtitle_routes_return_full_paths(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import app

        executable = r"C:\Tools\FFmpeg\bin\ffmpeg.exe"
        subtitle_paths = [r"C:\Media\English.srt", r"C:\Media\Japanese.ass"]
        headers = {"X-Local-App-Token": app.APP_TOKEN}
        with patch.object(app, "_native_dialog", return_value=executable) as executable_dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                executable_response = client.get(
                    "/api/browse",
                    params={"kind": "executable", "initial_path": executable},
                    headers=headers,
                )
        self.assertEqual(executable_response.status_code, 200, executable_response.text)
        self.assertEqual(executable_response.json(), {"path": executable})
        executable_dialog.assert_called_once_with("executable", executable)

        with patch.object(app, "_native_multi_file_dialog", return_value=subtitle_paths) as subtitle_dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                subtitle_response = client.get(
                    "/api/browse/tracks",
                    params={"kind": "subtitle", "initial_path": r"C:\Media\Episode 12.mkv"},
                    headers=headers,
                )
        self.assertEqual(subtitle_response.status_code, 200, subtitle_response.text)
        self.assertEqual(subtitle_response.json(), {"paths": subtitle_paths})
        subtitle_dialog.assert_called_once_with("subtitle", r"C:\Media\Episode 12.mkv")

    def test_http_file_browse_reaches_native_picker_and_returns_absolute_windows_path(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import app

        initial_path = r"C:\Media Library\Shows & Movies\Episode #12.mkv"
        selected_path = r"C:\Media Library\Shows & Movies\Episode #13.mkv"
        headers = {"X-Local-App-Token": app.APP_TOKEN}
        with patch.object(app, "_native_dialog", return_value=selected_path) as native_dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                response = client.get(
                    "/api/browse",
                    params={"kind": "video", "initial_path": initial_path},
                    headers=headers,
                )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"path": selected_path})
        native_dialog.assert_called_once_with("video", initial_path)

    def test_http_folder_browse_reaches_native_picker_and_preserves_full_path(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import app

        initial_path = r"D:\Press Play\Output Files"
        selected_path = r"D:\Press Play\Output Files\Season 2"
        headers = {"X-Local-App-Token": app.APP_TOKEN}
        with patch.object(app, "_native_dialog", return_value=selected_path) as native_dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                response = client.get(
                    "/api/browse",
                    params={"kind": "folder", "initial_path": initial_path},
                    headers=headers,
                )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"path": selected_path})
        native_dialog.assert_called_once_with("folder", initial_path)

    def test_http_multi_select_browse_returns_every_selected_absolute_path(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import app

        initial_path = r"C:\Media\Episode 12.mkv"
        selected_paths = [r"C:\Media\English Audio.m4a", r"C:\Media\Japanese Audio.m4a"]
        headers = {"X-Local-App-Token": app.APP_TOKEN}
        with patch.object(app, "_native_multi_file_dialog", return_value=selected_paths) as native_dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                response = client.get(
                    "/api/browse/tracks",
                    params={"kind": "audio", "initial_path": initial_path},
                    headers=headers,
                )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"paths": selected_paths})
        native_dialog.assert_called_once_with("audio", initial_path)

    def test_http_browse_rejects_missing_local_app_token_before_opening_dialog(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import app

        with patch.object(app, "_native_dialog") as native_dialog:
            with TestClient(app.app, base_url="http://127.0.0.1") as client:
                response = client.get("/api/browse", params={"kind": "folder"})
        self.assertEqual(response.status_code, 403)
        native_dialog.assert_not_called()

    def test_cancel_returns_empty_values_without_changing_any_frontend_field(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("if (path) {", js)
        self.assertIn("for (const path of paths)", js)
        self.assertIn("if (paths.length) toast", js)
        self.assertIn("return result.paths.filter(path => typeof path === 'string' && path.trim())", js)
        self.assertIn("const paths = (await browseTrackFiles('audio', startPath)).filter", js)
        self.assertIn("const paths = (await browseTrackFiles('subtitle', startPath)).filter", js)

    def test_folder_and_file_routes_reject_unknown_modes(self):
        from fastapi import HTTPException
        import app
        with self.assertRaises(HTTPException):
            app.browse("unknown")
        with self.assertRaises(HTTPException):
            app.browse_tracks("video")

    def test_go_launcher_embeds_all_payload_files_for_picker_and_webview_runtime(self):
        go_source = (ROOT / "launcher" / "launcher.go").read_text(encoding="utf-8")
        go_lines = go_source.splitlines()
        declarations = [i for i, line in enumerate(go_lines) if line.strip() == "var embedded embed.FS"]
        self.assertEqual(len(declarations), 1)
        index = declarations[0] - 1
        embed_block = []
        while index >= 0 and go_lines[index].strip().startswith("//"):
            embed_block.append(go_lines[index])
            index -= 1
        self.assertTrue(any("all:payload" in line for line in embed_block))
        self.assertTrue((ROOT / "launcher" / "payload" / "windows_picker.py").is_file())

    def test_root_and_embedded_backend_sources_match(self):
        self.assertEqual((ROOT / "app.py").read_bytes(), (ROOT / "launcher" / "payload" / "app.py").read_bytes())
        self.assertEqual((ROOT / "web" / "app.js").read_bytes(), (ROOT / "launcher" / "payload" / "web" / "app.js").read_bytes())
        self.assertEqual((ROOT / "web" / "index.html").read_bytes(), (ROOT / "launcher" / "payload" / "web" / "index.html").read_bytes())

    def test_app_wrappers_use_shared_picker_module(self):
        app_source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("from windows_picker import PickerError, select_path", app_source)
        self.assertIn("from windows_picker import PickerError, select_files", app_source)
        self.assertNotIn("SHBrowseForFolderW", app_source)
        self.assertNotIn("GetOpenFileNameW", app_source)


if __name__ == "__main__":
    unittest.main()
