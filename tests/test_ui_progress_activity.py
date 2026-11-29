import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class UiProgressActivityTests(unittest.TestCase):
    def test_frontend_uses_hls_dash_encoder_label(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("HLS/DASH Encoder", html)
        self.assertIn("encoder: 'HLS/DASH Encoder'", js)
        self.assertNotIn("Roku Encoder", html + js)

    def test_activity_panel_renders_and_tracks_multiple_active_jobs(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="homeJob"', html)
        self.assertIn("function updateHomeActivity(job)", js)
        self.assertIn("state.homeJobs", js)
        self.assertIn("current.jobs", js)
        self.assertIn("state.pollTimers", js)

    def test_progress_bar_width_and_aria_value_follow_reported_percentage(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('style="width:${percent}%"', js)
        self.assertIn('aria-valuenow="${Math.round(percent)}"', js)
        self.assertIn(".progress-fill{height:100%;width:0", css)
        self.assertIn(".progress-track.is-active:after", css)

    def test_job_monitor_uses_incremental_logs_and_no_short_15_second_abort(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("jobLogCursors", js)
        self.assertIn("?after=${encodeURIComponent(cursor)}", js)
        self.assertIn("60000", js)
        poll = js.split("async function pollJob", 1)[1].split("function invalidateB2Preview", 1)[0]
        self.assertNotIn("controller.abort(), 15000", poll)
        self.assertIn("local job-status request exceeded 60 seconds", poll)

    def test_backend_job_api_uses_incremental_log_cursor(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("def get_job(job_id: str, after: int | None = None)", source)
        self.assertIn("def _public_job(job: dict[str, Any], logs_after: int | None = None)", source)

    def test_frontend_cache_buster_matches_release_version(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("Version __APP_VERSION__", html)
        self.assertIn("app.js?v=__APP_VERSION__", html)
        self.assertIn('page = page.replace("__APP_VERSION__", APP_VERSION)', app_source)
        self.assertIn('APP_VERSION = _load_app_version()', app_source)

if __name__ == "__main__":
    unittest.main()
