import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cuai-relay-deploy/scripts"
sys.path.insert(0, str(SCRIPTS))

import sync


class LocalSessionRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.target = Path(directory.name)
        self.origin = "http://127.0.0.1:8080"
        origin_patch = patch.object(sync, "local_url", return_value=self.origin)
        origin_patch.start()
        self.addCleanup(origin_patch.stop)
        self.owner = {"email": "owner@example.invalid", "role": "admin"}
        self.env = self.target / ".env"
        self.env.write_text("ADMIN_EMAIL=owner@example.invalid\nADMIN_PASSWORD=fixture\n")
        self.original = {"access_token": "original-access", "refresh_token": "original-refresh"}
        self.rotated = {"access_token": "rotated-access", "refresh_token": "rotated-refresh", "expires_in": 3600}
        self.supplied = self.target / "owner-session.json"
        sync.save_private(self.supplied, self.original)
        self.pending = self.target / sync.LOCAL_PENDING_SESSION
        self.verified = self.target / sync.LOCAL_SESSION

    def interrupt_import(self):
        client = Mock()
        client.call.side_effect = [self.owner, self.rotated, RuntimeError("profile unavailable")]
        with patch.object(sync, "Client", return_value=client), self.assertRaisesRegex(RuntimeError, "profile unavailable"):
            sync.local_login(self.target, self.supplied)
        client.call.assert_any_call("POST", "/api/v1/auth/refresh", {"refresh_token": "original-refresh"})
        self.assertEqual(self.pending.stat().st_mode & 0o777, 0o600)
        self.assertFalse(json.loads(self.pending.read_text())["identity_verified"])
        self.assertFalse(self.verified.exists())

    def test_retry_verifies_the_saved_rotation_without_using_the_consumed_pair(self):
        self.interrupt_import()
        client = Mock()
        client.call.return_value = self.owner
        with patch.object(sync, "Client", return_value=client) as client_factory:
            result = sync.local_login(self.target, self.supplied)
        client_factory.assert_called_once_with(self.origin, "rotated-access")
        client.call.assert_called_once_with("GET", "/api/v1/user/profile")
        session = json.loads(self.verified.read_text())
        self.assertTrue(session["identity_verified"])
        self.assertEqual(session["refresh_token"], "rotated-refresh")
        self.assertEqual(self.verified.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.pending.exists())
        self.assertEqual(set(result), {"private_file", "expires_at"})

    def test_retry_rejects_a_rotated_session_owned_by_another_user(self):
        self.interrupt_import()
        client = Mock()
        client.call.return_value = {"email": "other@example.invalid", "role": "admin"}
        with patch.object(sync, "Client", return_value=client) as client_factory, \
                self.assertRaisesRegex(ValueError, "当前配置"):
            sync.local_login(self.target, self.supplied)
        client_factory.assert_called_once_with(self.origin, "rotated-access")
        client.call.assert_called_once_with("GET", "/api/v1/user/profile")
        self.assertFalse(self.verified.exists())
        self.assertFalse(json.loads(self.pending.read_text())["identity_verified"])

    def test_a_different_input_cannot_resume_the_pending_rotation(self):
        self.interrupt_import()
        other = self.target / "other-session.json"
        sync.save_private(other, {**self.original, "access_token": "other-access"})
        original_pending = self.pending.read_bytes()
        client = Mock()
        client.call.return_value = {"email": "other@example.invalid", "role": "admin"}
        with patch.object(sync, "Client", return_value=client) as client_factory, \
                self.assertRaisesRegex(ValueError, "当前配置"):
            sync.local_login(self.target, other)
        client_factory.assert_called_once_with(self.origin, "other-access")
        self.assertEqual(self.pending.read_bytes(), original_pending)
        self.assertFalse(self.verified.exists())

    def test_original_input_cannot_resume_after_the_site_or_admin_changes(self):
        self.interrupt_import()
        original_pending = self.pending.read_bytes()
        with patch.object(sync, "local_url", return_value="https://other.example.invalid"), \
                patch.object(sync, "Client") as client_factory, self.assertRaises(ValueError):
            sync.local_login(self.target, self.supplied)
        client_factory.assert_not_called()
        self.env.write_text("ADMIN_EMAIL=other@example.invalid\nADMIN_PASSWORD=fixture\n")
        with patch.object(sync, "Client") as client_factory, self.assertRaises(ValueError):
            sync.local_login(self.target, self.supplied)
        client_factory.assert_not_called()
        self.assertEqual(self.pending.read_bytes(), original_pending)
        self.assertFalse(self.verified.exists())
