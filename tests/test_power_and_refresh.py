import unittest
from pathlib import Path

import app


class BrowserRefreshLeaseTests(unittest.TestCase):
    def setUp(self):
        self.old_heartbeats = dict(app.CLIENT_HEARTBEATS)
        self.old_empty_since = app.CLIENT_EMPTY_SINCE
        self.old_seen = app.CLIENTS_EVER_SEEN
        app.CLIENT_HEARTBEATS.clear()
        app.CLIENT_EMPTY_SINCE = None
        app.CLIENTS_EVER_SEEN = False

    def tearDown(self):
        app.CLIENT_HEARTBEATS.clear()
        app.CLIENT_HEARTBEATS.update(self.old_heartbeats)
        app.CLIENT_EMPTY_SINCE = self.old_empty_since
        app.CLIENTS_EVER_SEEN = self.old_seen

    def test_old_document_disconnect_cannot_remove_refreshed_document(self):
        client_id = "client_tab_identifier_123"
        old_page = "page_document_old_123456"
        new_page = "page_document_new_654321"
        app.browser_client_heartbeat(app.BrowserClientPayload(client_id=client_id, page_id=old_page))
        app.browser_client_heartbeat(app.BrowserClientPayload(client_id=client_id, page_id=new_page))

        result = app._release_browser_client(client_id, old_page)

        self.assertEqual(result["remaining_clients"], 1)
        self.assertEqual(app.CLIENT_HEARTBEATS[client_id][1], new_page)
        self.assertIsNone(app.CLIENT_EMPTY_SINCE)

    def test_current_document_disconnect_starts_close_grace(self):
        client_id = "client_tab_identifier_456"
        page_id = "page_document_current_abcdef"
        app.browser_client_heartbeat(app.BrowserClientPayload(client_id=client_id, page_id=page_id))
        result = app._release_browser_client(client_id, page_id)
        self.assertEqual(result["remaining_clients"], 0)
        self.assertIsNotNone(app.CLIENT_EMPTY_SINCE)

    def test_page_instance_is_required_in_browser_lease_payload(self):
        with self.assertRaises(Exception):
            app.BrowserClientPayload(client_id="client_tab_identifier_789")

    def test_root_page_disables_html_caching_for_fresh_session_and_assets(self):
        response = app.index()
        self.assertIn("no-store", response.headers.get("cache-control", ""))
        self.assertIn("no-cache", response.headers.get("cache-control", ""))

    def test_frontend_generates_new_page_id_on_each_load_and_sends_it(self):
        source = Path("web/app.js").read_text(encoding="utf-8")
        self.assertIn("const pageId =", source)
        self.assertIn("client_id: clientId, page_id: pageId", source)
        self.assertIn("window.addEventListener('pagehide', sendClientDisconnect", source)


class WindowsPowerRequestTests(unittest.TestCase):
    def test_active_work_requests_system_awake_but_not_display_awake(self):
        flags = app._windows_execution_state_flags(True)
        self.assertEqual(flags, 0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        self.assertEqual(flags & 0x00000002, 0)  # ES_DISPLAY_REQUIRED not set

    def test_idle_state_clears_execution_requirement(self):
        self.assertEqual(app._windows_execution_state_flags(False), 0x80000000)

    def test_tracked_short_cli_process_counts_as_active_work(self):
        class RunningProcess:
            @staticmethod
            def poll():
                return None
        pid = 987654
        app.PROCESS_OBJECTS[pid] = RunningProcess()
        try:
            self.assertTrue(app._has_active_jobs())
        finally:
            app.PROCESS_OBJECTS.pop(pid, None)

    def test_completed_tracked_process_does_not_hold_sleep_request(self):
        class CompletedProcess:
            @staticmethod
            def poll():
                return 0
        pid = 987655
        app.PROCESS_OBJECTS[pid] = CompletedProcess()
        try:
            self.assertFalse(app._has_active_jobs())
        finally:
            app.PROCESS_OBJECTS.pop(pid, None)


if __name__ == "__main__":
    unittest.main()
