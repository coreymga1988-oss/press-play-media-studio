import unittest

import app


class ProgressReportingTests(unittest.TestCase):
    def setUp(self):
        self.original_jobs = app.JOBS
        app.JOBS = {}

    def tearDown(self):
        app.JOBS = self.original_jobs

    def _job(self, kind, duration=0):
        job_id = app._new_job(kind, "test task")
        app.JOBS[job_id]["duration_seconds"] = duration
        return job_id

    def test_ffmpeg_progress_updates_percentage_during_current_rendition(self):
        job_id = self._job("encode", 100)
        app._log_job(job_id, "PPA_TASK|video|1|2")
        app._log_job(job_id, "out_time=00:00:10.000000")
        first = app.JOBS[job_id]["progress"]
        app._log_job(job_id, "out_time=00:00:50.000000")
        second = app.JOBS[job_id]["progress"]
        self.assertGreater(first, 12)
        self.assertGreater(second, first)
        self.assertIn("50.0s / 100.0s", app.JOBS[job_id]["stage_progress"])

    def test_ffmpeg_task_advances_between_renditions(self):
        job_id = self._job("encode", 100)
        app._log_job(job_id, "PPA_TASK|video|1|2")
        app._log_job(job_id, "progress=end")
        first_task_complete = app.JOBS[job_id]["progress"]
        app._log_job(job_id, "PPA_TASK|video|2|2")
        app._log_job(job_id, "out_time=00:00:10.000000")
        self.assertGreater(app.JOBS[job_id]["progress"], first_task_complete)

    def test_ffmpeg_microsecond_progress_protocol_updates_bar_value(self):
        job_id = self._job("encode", 200)
        app._log_job(job_id, "PPA_TASK|video|1|1")
        app._log_job(job_id, "out_time_ms=20000000")
        first = app.JOBS[job_id]["progress"]
        app._log_job(job_id, "out_time_us=100000000")
        second = app.JOBS[job_id]["progress"]
        self.assertGreater(second, first)
        self.assertIn("100.0s / 200.0s", app.JOBS[job_id]["stage_progress"])

    def test_b2_sync_report_parses_comparison_and_byte_transfer_progress(self):
        job_id = self._job("b2-upload")
        app._log_job(job_id, "compare: 50/100 files updated: 0 files 0 B 0 B/s")
        compare_progress = app.JOBS[job_id]["progress"]
        self.assertEqual(app.JOBS[job_id]["stage"], "Comparing local and Backblaze files")
        app._log_job(job_id, "compare: 100/100 files updated: 1/4 files 250.00 / 1.00 GB 30.0 MB/s")
        transfer_progress = app.JOBS[job_id]["progress"]
        self.assertEqual(app.JOBS[job_id]["stage"], "Uploading files to Backblaze")
        self.assertGreater(transfer_progress, compare_progress)
        self.assertIn("250.00 / 1.00 GB", app.JOBS[job_id]["stage_progress"])

    def test_b2_legacy_percent_progress_is_supported(self):
        job_id = self._job("b2-upload")
        app._log_job(job_id, "upload progress 42%|########")
        self.assertEqual(app.JOBS[job_id]["progress"], 42)

    def test_b2_decimal_percentage_progress_is_supported(self):
        job_id = self._job("b2-upload")
        app._log_job(job_id, "transfer progress 37.5% complete")
        self.assertEqual(app.JOBS[job_id]["progress"], 37)
        self.assertIn("37.5%", app.JOBS[job_id]["stage_progress"])

    def test_activity_endpoint_returns_all_active_jobs(self):
        first = self._job("encode", 100)
        second = self._job("b2-upload")
        app.JOBS[first]["status"] = "running"
        app.JOBS[second]["status"] = "running"
        result = app.get_current_job()
        self.assertEqual({job["id"] for job in result["jobs"]}, {first, second})
        self.assertEqual(result["job"]["id"], second)

    def test_activity_endpoint_returns_last_task_when_no_job_is_active(self):
        finished = self._job("encode", 60)
        app.JOBS[finished]["status"] = "succeeded"
        app.JOBS[finished]["updated_at"] = 9999999999
        result = app.get_current_job()
        self.assertEqual(len(result["jobs"]), 1)
        self.assertEqual(result["jobs"][0]["id"], finished)

    def test_public_job_initial_log_snapshot_is_bounded_to_120_lines(self):
        job_id = self._job("encode")
        for index in range(180):
            app._log_job(job_id, f"ordinary encoder message {index}")
        public = app._public_job(app.JOBS[job_id])
        self.assertEqual(len(public["logs"]), 120)
        self.assertEqual(public["log_cursor"], 180)

    def test_public_job_returns_only_logs_after_cursor(self):
        job_id = self._job("encode")
        for index in range(10):
            app._log_job(job_id, f"message {index}")
        public = app._public_job(app.JOBS[job_id], logs_after=7)
        self.assertEqual([entry["seq"] for entry in public["logs"]], [8, 9, 10])
        self.assertEqual(public["log_cursor"], 10)
        self.assertFalse(public["logs_reset"])

    def test_get_job_endpoint_honors_after_query_cursor(self):
        job_id = self._job("encode")
        for index in range(6):
            app._log_job(job_id, f"api message {index}")
        public = app.get_job(job_id, after=4)
        self.assertEqual([entry["seq"] for entry in public["logs"]], [5, 6])
        self.assertEqual(public["log_cursor"], 6)

    def test_public_job_recovers_when_client_cursor_is_older_than_log_buffer(self):
        job_id = self._job("encode")
        for index in range(1700):
            app._log_job(job_id, f"message {index}")
        public = app._public_job(app.JOBS[job_id], logs_after=0)
        self.assertTrue(public["logs_reset"])
        self.assertEqual(len(public["logs"]), 120)

    def test_direct_output_folder_contract_is_explicit_and_safe(self):
        from pathlib import Path
        script = Path("scripts/PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("$packageDir = $outputRoot", script)
        self.assertIn("$existingOutput.Count -gt 0", script)
        self.assertNotIn('Get-UniqueOutputPath', script)
        self.assertIn('Choose separate work and output folders', script)


if __name__ == "__main__":
    unittest.main()
