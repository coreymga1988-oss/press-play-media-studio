import inspect
import unittest
from unittest.mock import patch

import app


class LongRunningJobLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.original_jobs = app.JOBS
        app.JOBS = {}

    def tearDown(self):
        app.JOBS = self.original_jobs

    def test_queued_job_prevents_idle_shutdown(self):
        app.JOBS["queued"] = {"status": "queued", "process": None}
        self.assertTrue(app._has_active_jobs())

    def test_running_job_prevents_idle_shutdown(self):
        app.JOBS["running"] = {"status": "running", "process": None}
        self.assertTrue(app._has_active_jobs())

    def test_live_child_prevents_idle_shutdown_even_if_job_marked_cancelled(self):
        class LiveProcess:
            @staticmethod
            def poll():
                return None
        app.JOBS["child"] = {"status": "cancelled", "process": LiveProcess()}
        self.assertTrue(app._has_active_jobs())

    def test_completed_job_does_not_prevent_idle_shutdown(self):
        app.JOBS["done"] = {"status": "succeeded", "process": None}
        self.assertFalse(app._has_active_jobs())


    def test_watchdog_shuts_down_and_cancels_active_job_after_last_tab_closes(self):
        app.CLIENTS_EVER_SEEN = True
        app.CLIENT_HEARTBEATS.clear()
        app.CLIENT_EMPTY_SINCE = app.time.time() - 30
        app.CLIENT_EMPTY_REASON = "explicit"
        app.JOBS["encoding"] = {"status": "running", "process": None}
        with patch.object(app.time, "sleep", return_value=None):
            with patch.object(app, "_request_server_shutdown") as shutdown:
                app._browser_client_watchdog()
                shutdown.assert_called_once()

    def test_heartbeat_expiry_does_not_stop_an_active_encode(self):
        self.assertFalse(app._should_shutdown_after_client_loss(300, "heartbeat-expired", True))

    def test_heartbeat_expiry_stops_orphaned_server_after_work_finishes(self):
        self.assertTrue(app._should_shutdown_after_client_loss(300, "heartbeat-expired", False))

    def test_explicit_final_tab_close_stops_even_when_encode_is_active(self):
        self.assertTrue(app._should_shutdown_after_client_loss(30, "explicit", True))

    def test_client_loss_grace_still_applies(self):
        self.assertFalse(app._should_shutdown_after_client_loss(2, "explicit", True))

    def test_encoding_process_runner_has_no_timeout(self):
        source = inspect.getsource(app._spawn_job_process)
        self.assertNotIn("timeout=", source)
        self.assertNotIn("wait(timeout", source)

    def test_powershell_external_runner_has_no_timeout(self):
        from pathlib import Path
        script = Path("scripts/PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")
        body = script.split("function Invoke-External", 1)[1].split("function Get-TagValue", 1)[0]
        self.assertNotIn("timeout", body.lower())

    def test_browser_heartbeat_ttl_tolerates_background_throttling(self):
        self.assertGreaterEqual(app.CLIENT_HEARTBEAT_TTL, 120.0)


if __name__ == "__main__":
    unittest.main()
