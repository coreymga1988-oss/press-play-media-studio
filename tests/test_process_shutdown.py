import inspect
import subprocess
import sys
import unittest
from unittest.mock import patch

import app


class ProcessShutdownTests(unittest.TestCase):
    def setUp(self):
        self.original_jobs = app.JOBS
        app.JOBS = {}

    def tearDown(self):
        app.JOBS = self.original_jobs

    def test_shutdown_cleanup_includes_cancelled_processes(self):
        class FakeProcess:
            pid = 24680
        fake_process = FakeProcess()
        app.JOBS["cancelled"] = {"status": "cancelled", "process": fake_process}
        with patch.object(app, "_terminate_process_tree") as terminate:
            with patch.object(app, "_cleanup_b2_session"):
                app._shutdown_cleanup()
        terminate.assert_called_once_with(fake_process)

    def test_terminate_process_tree_closes_guard_even_if_parent_has_exited(self):
        class ExitedProcess:
            pid = 12345
            def poll(self):
                return 0
            def wait(self, timeout=None):
                return 0
        with patch.object(app, "_close_process_tree_guard", return_value=True) as close_guard:
            app._terminate_process_tree(ExitedProcess())
        close_guard.assert_called_once_with(12345)

    def test_spawner_registers_process_tree_and_closes_guard(self):
        source = inspect.getsource(app._spawn_job_process)
        self.assertIn("_register_process_tree(proc)", source)
        self.assertIn("_unregister_managed_process(proc)", source)

    def test_managed_short_command_runs_and_unregisters_process(self):
        completed = app._run_managed_command(
            [sys.executable, "-c", "print('managed-ok')"],
            capture_output=True, text=True, errors="replace", timeout=10,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("managed-ok", completed.stdout)
        self.assertNotIn(completed.args[0], [str(proc.args[0]) for proc in app.PROCESS_OBJECTS.values()])

    def test_close_policy_terminates_active_jobs_on_final_tab(self):
        source = inspect.getsource(app._browser_client_watchdog)
        self.assertIn("if should_stop:", source)
        self.assertNotIn("if should_stop and not _has_active_jobs()", source)

    def test_short_cli_and_authorization_commands_use_managed_subprocesses(self):
        source = inspect.getsource(app._run_short_command) + inspect.getsource(app.b2_authorize)
        self.assertIn("_run_managed_command", source)
        self.assertNotIn("subprocess.run(", source)

    def test_process_runner_rejects_spawning_after_shutdown(self):
        source = inspect.getsource(app._spawn_job_process)
        self.assertIn("with SHUTDOWN_LOCK", source)
        self.assertIn("if SHUTDOWN_STARTED", source)
        self.assertIn('job.get("status") not in {"queued", "running"}', source)

    def test_windows_launcher_uses_kill_on_close_job_object(self):
        from pathlib import Path
        launcher = Path("launcher/launcher.go").read_text(encoding="utf-8")
        self.assertIn("CreateJobObjectW", launcher)
        self.assertIn("AssignProcessToJobObject", launcher)
        self.assertIn("JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE", launcher)


if __name__ == "__main__":
    unittest.main()
