import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

import app

ROOT = Path(__file__).resolve().parents[1]


class EncoderOutputHandoffTests(unittest.TestCase):
    def setUp(self):
        self.old_jobs = app.JOBS
        app.JOBS = {}

    def tearDown(self):
        app.JOBS = self.old_jobs

    def test_codec_output_line_is_not_misread_as_a_folder(self):
        job_id = app._new_job("encode", "test encode")
        app._log_job(job_id, "Output: H.264/AVC 8-bit 4:2:0 + AAC-LC stereo 48 kHz.")
        self.assertEqual(app.JOBS[job_id]["output_path"], "")

    def test_unique_output_folder_marker_sets_the_exact_folder(self):
        job_id = app._new_job("encode", "test encode")
        app._log_job(job_id, r"OUTPUT_FOLDER: C:\Media\Encoded Output")
        self.assertEqual(app.JOBS[job_id]["output_path"], r"C:\Media\Encoded Output")

    def test_encoder_emits_machine_readable_output_marker(self):
        script = (ROOT / "scripts" / "PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")
        self.assertIn('Write-Host "OUTPUT_FOLDER: $packageDir"', script)
        self.assertIn("$packageDir = $outputRoot", script)

    def test_successful_encoder_uses_selected_output_root_as_authoritative_source(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("selected_output = os.path.abspath(os.path.expandvars(os.path.expanduser(output_root)))", source)
        self.assertIn("output = selected_output if os.path.isdir(selected_output) else reported_output", source)

    def test_use_output_button_invalidates_old_b2_preview(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("$('b2Source').value = job.output_path;\n      invalidateB2Preview();", js)


class NativePickerTests(unittest.TestCase):
    def setUp(self):
        # Ensure no picker lock leaks from another test.
        if app.NATIVE_PICKER_LOCK.locked():
            self.fail("Native picker lock was unexpectedly held at test start")

    def test_folder_picker_route_opens_one_native_dialog(self):
        with patch.object(app, "_native_dialog", return_value=r"C:\Media\Output") as dialog:
            result = app.browse("folder")
        self.assertEqual(result["path"], r"C:\Media\Output")
        dialog.assert_called_once_with("folder")

    def test_parallel_picker_request_is_rejected_instead_of_opening_another_window(self):
        self.assertTrue(app.NATIVE_PICKER_LOCK.acquire(blocking=False))
        try:
            with patch.object(app, "_native_dialog") as dialog:
                with self.assertRaises(HTTPException) as caught:
                    app.browse("folder")
            self.assertEqual(caught.exception.status_code, 409)
            dialog.assert_not_called()
        finally:
            app.NATIVE_PICKER_LOCK.release()

    def test_track_picker_uses_same_global_single_dialog_lock(self):
        self.assertTrue(app.NATIVE_PICKER_LOCK.acquire(blocking=False))
        try:
            with patch.object(app, "_native_multi_file_dialog") as dialog:
                with self.assertRaises(HTTPException) as caught:
                    app.browse_tracks("audio")
            self.assertEqual(caught.exception.status_code, 409)
            dialog.assert_not_called()
        finally:
            app.NATIVE_PICKER_LOCK.release()

    def test_b2_source_browse_has_exactly_one_frontend_click_binding(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertEqual(js.count("bindBrowse('browseB2Source'"), 1)
        self.assertNotIn("$('browseB2Source').addEventListener", js)
        self.assertIn("bindBrowse('browseB2Source', 'folder', 'b2Source', () => invalidateB2Preview(), () => $('b2Source').value.trim() || $('outputRoot').value.trim() || $('inputFile').value.trim())", js)

    def test_all_frontend_picker_calls_use_the_single_flight_guard(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("let nativePickerBusy = false", js)
        self.assertIn("if (nativePickerBusy)", js)
        self.assertIn("A file or folder selection window is already opening", js)
        self.assertIn("pickerApi(`/api/browse?${pickerQuery(kind, initialPath)}`)", js)
        self.assertIn("await withNativePicker(button, async () => {\n          const path = await browse('executable', button.dataset.depPath || '')", js)
        self.assertIn("state.externalAudioTracks[0]?.path || $('inputFile').value.trim()", js)
        self.assertIn("browseTrackFiles('audio', startPath)", js)


if __name__ == "__main__":
    unittest.main()
