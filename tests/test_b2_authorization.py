import json
import subprocess
import unittest
from unittest.mock import patch

import app


class B2AuthorizationTests(unittest.TestCase):
    def test_extracts_bucket_from_restricted_key_error(self):
        text = "ERROR: Application key is restricted to bucket: pressplayanime"
        self.assertEqual(app._parse_restricted_bucket_name(text), "pressplayanime")

    def test_restricted_key_uses_single_permitted_bucket_without_list_buckets(self):
        denied = subprocess.CompletedProcess(
            args=["b2", "bucket", "list", "--json"],
            returncode=1,
            stdout="",
            stderr="ERROR: Application key is restricted to bucket: pressplayanime",
        )
        with patch.object(app, "_run_managed_command", return_value=denied) as run:
            buckets, restricted = app._list_b2_buckets("b2", {})
        self.assertEqual(buckets, [{"name": "pressplayanime", "type": "", "id": ""}])
        self.assertTrue(restricted)
        # Do not run the legacy listing command after the restriction was explicit.
        self.assertEqual(run.call_count, 1)

    def test_multi_bucket_key_keeps_every_listed_bucket(self):
        visible = [
            {"bucketName": "pressplayanime", "bucketType": "allPrivate", "bucketId": "0123456789ab"},
            {"bucketName": "pressplayanime-backups", "bucketType": "allPrivate", "bucketId": "abcdef012345"},
        ]
        result = subprocess.CompletedProcess(
            args=["b2", "bucket", "list", "--json"],
            returncode=0,
            stdout=json.dumps(visible),
            stderr="",
        )
        with patch.object(app, "_run_managed_command", return_value=result) as run:
            buckets, restricted = app._list_b2_buckets("b2", {})
        self.assertEqual([item["name"] for item in buckets], ["pressplayanime", "pressplayanime-backups"])
        self.assertFalse(restricted)
        self.assertEqual(run.call_count, 1)

    def test_authorize_endpoint_returns_restricted_bucket_as_available_bucket(self):
        auth = subprocess.CompletedProcess(
            args=["b2", "account", "authorize"], returncode=0,
            stdout="authorized", stderr="",
        )
        restricted = subprocess.CompletedProcess(
            args=["b2", "bucket", "list", "--json"], returncode=1,
            stdout="", stderr="ERROR: Application key is restricted to bucket: pressplayanime",
        )
        original_sessions = app.B2_SESSIONS
        app.B2_SESSIONS = {}
        session_id = None
        try:
            with patch.object(app, "_b2_executable", return_value="b2"):
                with patch.object(app, "_run_managed_command", side_effect=[auth, restricted]):
                    result = app.b2_authorize(app.B2AuthorizePayload(
                        key_id="test-key-id", application_key="test-application-key"
                    ))
            session_id = result["session_id"]
            self.assertTrue(result["restricted_bucket"])
            self.assertEqual([item["name"] for item in result["buckets"]], ["pressplayanime"])
            self.assertEqual(app._get_b2_session(session_id, "pressplayanime")["restricted_bucket"], True)
        finally:
            if session_id:
                app._cleanup_b2_session(session_id)
            app.B2_SESSIONS = original_sessions

    def test_legacy_cli_output_still_lists_multiple_buckets(self):
        unsupported_json = subprocess.CompletedProcess(
            args=["b2", "bucket", "list", "--json"], returncode=2,
            stdout="", stderr="unknown option --json",
        )
        legacy = subprocess.CompletedProcess(
            args=["b2", "bucket", "list"], returncode=0,
            stdout="0123456789ab allPrivate pressplayanime\nabcdef012345 allPrivate pressplayanime-backups\n",
            stderr="",
        )
        with patch.object(app, "_run_managed_command", side_effect=[unsupported_json, legacy]):
            buckets, restricted = app._list_b2_buckets("b2", {})
        self.assertEqual([item["name"] for item in buckets], ["pressplayanime", "pressplayanime-backups"])
        self.assertFalse(restricted)

    def test_ui_automatically_selects_single_bucket_but_keeps_multi_bucket_chooser(self):
        js = (app.APP_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("const hasSingleBucket = buckets.length === 1;", js)
        self.assertIn("if (hasSingleBucket) bucket.value = buckets[0].name;", js)
        self.assertIn("bucket.disabled = hasSingleBucket || Boolean(state.pressplay.connected && state.selectedEpisode);", js)

    def test_does_not_guess_bucket_when_restriction_message_is_absent(self):
        denied = subprocess.CompletedProcess(
            args=["b2", "bucket", "list"], returncode=1,
            stdout="", stderr="unauthorized: missing listBuckets capability",
        )
        with patch.object(app, "_run_managed_command", side_effect=[denied, denied]):
            with self.assertRaises(app.HTTPException) as error:
                app._list_b2_buckets("b2", {})
        self.assertIn("Could not list Backblaze buckets", error.exception.detail)


if __name__ == "__main__":
    unittest.main()
