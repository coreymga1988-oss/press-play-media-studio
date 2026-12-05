from __future__ import annotations

import inspect
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from desktop_host import ShutdownBridge

ROOT = Path(__file__).resolve().parents[1]


class FakeWindow:
    def __init__(self, result=True):
        self.result = result
        self.scripts = []
        self.destroyed = False

    def evaluate_js(self, script):
        self.scripts.append(script)
        return self.result

    def destroy(self):
        self.destroyed = True


class ShutdownScreenTests(unittest.TestCase):
    def test_native_close_is_cancelled_until_ui_reports_shutdown_complete(self):
        bridge = ShutdownBridge()
        window = FakeWindow(True)
        bridge.attach_window(window)

        self.assertFalse(bridge.on_closing())
        deadline = time.time() + 2
        while not window.scripts and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(any("window.PPA_BEGIN_SHUTDOWN('window-close')" in script for script in window.scripts))
        self.assertFalse(window.destroyed)

        self.assertEqual(bridge.shutdown_complete(), {"ok": True})
        deadline = time.time() + 2
        while not window.destroyed and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(window.destroyed)
        self.assertTrue(bridge.on_closing())

    def test_native_close_callback_returns_without_waiting_for_webview(self):
        class SlowWindow(FakeWindow):
            def __init__(self):
                super().__init__(True)
                self.entered = threading.Event()
                self.release = threading.Event()
                self.call_thread = None

            def evaluate_js(self, script):
                self.call_thread = threading.current_thread()
                self.entered.set()
                self.release.wait(2)
                self.scripts.append(script)
                return self.result

        bridge = ShutdownBridge()
        window = SlowWindow()
        bridge.attach_window(window)
        caller = threading.current_thread()
        started = time.monotonic()
        self.assertFalse(bridge.on_closing())
        self.assertLess(time.monotonic() - started, 0.15)
        self.assertTrue(window.entered.wait(1))
        self.assertIsNot(window.call_thread, caller)
        window.release.set()
        deadline = time.time() + 2
        while not bridge._shutdown_ui_started and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(bridge._shutdown_ui_started)
        self.assertIn("window.PPA_BEGIN_SHUTDOWN('window-close')", window.scripts[0])

    def test_native_close_fails_open_if_webview_dispatch_throws(self):
        class BrokenWindow(FakeWindow):
            def evaluate_js(self, script):
                raise RuntimeError('simulated WebView2 dispatch failure')

        bridge = ShutdownBridge()
        window = BrokenWindow()
        bridge.attach_window(window)
        self.assertFalse(bridge.on_closing())
        deadline = time.time() + 2
        while not window.destroyed and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(window.destroyed)
        self.assertTrue(bridge.on_closing())

    def test_native_close_callback_contains_no_synchronous_webview_call(self):
        source = inspect.getsource(ShutdownBridge.on_closing)
        self.assertNotIn('window.evaluate_js(', source)
        direct_source = inspect.getsource(app._DirectDesktopShutdownBridge.on_closing)
        self.assertNotIn('self.window.evaluate_js(', direct_source)

    def test_shutdown_status_endpoint_reports_process_cleanup(self):
        old = dict(app.SHUTDOWN_STATUS)
        try:
            app._set_shutdown_status("complete", "All app processes stopped.", 0)
            result = app.shutdown_status()
            self.assertEqual(result["phase"], "complete")
            self.assertEqual(result["active_processes"], 0)
        finally:
            with app.SHUTDOWN_STATUS_LOCK:
                app.SHUTDOWN_STATUS.clear()
                app.SHUTDOWN_STATUS.update(old)

    def test_shutdown_request_stops_processes_before_server_shutdown(self):
        source = inspect.getsource(app._request_server_shutdown)
        self.assertLess(source.index("_terminate_all_tracked_processes()"), source.index("SERVER.should_exit = True"))
        self.assertLess(source.index("_shutdown_cleanup()"), source.index("SERVER.should_exit = True"))
        self.assertIn('_set_shutdown_status("complete"', source)

    def test_frontend_has_shutdown_overlay_and_waits_for_backend_completion(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="shutdownOverlay"', html)
        self.assertIn(".shutdown-overlay.active", css)
        self.assertIn("window.PPA_BEGIN_SHUTDOWN = beginApplicationShutdown", js)
        self.assertIn("requestAnimationFrame(() => requestAnimationFrame(resolve))", js)
        self.assertIn("/api/shutdown/status", js)
        self.assertIn("window.pywebview?.api?.shutdown_complete", js)
        exit_handler = js[js.index("$('exitApp').addEventListener"):js.index("(async function init")]
        self.assertNotIn("window.close();", exit_handler)
        self.assertNotIn("await api(", exit_handler)
        self.assertIn("beginApplicationShutdown('exit-button')", exit_handler)

    def test_go_supervisor_has_bounded_job_object_and_pid_tree_fallback(self):
        launcher = (ROOT / "launcher" / "launcher.go").read_text(encoding="utf-8")
        self.assertIn("func waitForChildExit(", launcher)
        self.assertIn("func killWindowsProcessTree(", launcher)
        self.assertIn('exec.CommandContext(taskkillCtx, "taskkill.exe", "/PID", pid, "/T", "/F")', launcher)
        self.assertIn("if !allChildrenStopped", launcher)
        self.assertIn("startPendingDesktopUpdateAfterShutdown(dataDir)", launcher)
        self.assertIn("The update was not installed", launcher)

    def test_pywebview_direct_launch_uses_shutdown_bridge(self):
        source = inspect.getsource(app._run_native_desktop_window)
        self.assertIn("js_api=shutdown_bridge", source)
        self.assertIn("window.events.closing += shutdown_bridge.on_closing", source)
        self.assertIn("shutdown_bridge.close_allowed = True", source)

    def test_embedded_payload_is_synchronized(self):
        for relative in ("app.py", "desktop_host.py", "web/app.js", "web/index.html", "web/styles.css", "scripts/Apply-Desktop-Update.ps1"):
            self.assertEqual((ROOT / relative).read_bytes(), (ROOT / "launcher" / "payload" / relative).read_bytes())


if __name__ == "__main__":
    unittest.main()
