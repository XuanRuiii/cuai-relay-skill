import contextlib
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/cuai-relay-deploy/scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy = load("deploy")
onboard = load("onboard")


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.archive = self.base / "sample.zip"
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("release/compose.yaml", "services: {}\n")
        self.release = {"sha256": deploy.digest(self.archive), "archive_root": "release"}
        self.target = self.base / "site"

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self, **kw):
        return deploy.prepare(self.target, "owner@example.com", None, None,
                              self.release, self.archive, **kw)

    def test_repeat_preserves_private_credentials(self):
        _, values = self.prepare()
        original = (self.target / ".env").read_bytes()
        self.prepare()
        self.assertEqual(original, (self.target / ".env").read_bytes())
        self.assertEqual((self.target / ".env").stat().st_mode & 0o777, 0o600)
        self.assertEqual(len({values[k] for k in ["ADMIN_PASSWORD", "POSTGRES_PASSWORD",
                                                  "JWT_SECRET", "TOTP_ENCRYPTION_KEY"]}), 4)

    def test_foreign_directory_is_untouched(self):
        self.target.mkdir()
        sentinel = self.target / "existing.txt"
        sentinel.write_text("keep")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertEqual(list(self.target.iterdir()), [sentinel])

    def test_checksum_mismatch_leaves_no_site(self):
        self.release["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.target.exists())

    def test_traversal_cannot_escape_staging(self):
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("release/../../escaped.txt", "bad")
        self.release["sha256"] = deploy.digest(self.archive)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.target.exists())
        self.assertFalse((self.base / "escaped.txt").exists())

    def test_changed_identity_preserves_existing_site(self):
        self.prepare()
        original = (self.target / ".env").read_bytes()
        with self.assertRaises(ValueError):
            deploy.prepare(self.target, "different@example.com", None, None,
                           self.release, self.archive)
        self.assertEqual(original, (self.target / ".env").read_bytes())

    def test_arm_engine_is_not_reported_supported(self):
        with patch.object(deploy.shutil, "which", return_value="/test/docker"):
            with patch.object(deploy.subprocess, "run") as run:
                run.return_value.stdout = "linux/aarch64\n"
                with self.assertRaises(ValueError):
                    deploy.docker_environment()


class FakeAPI:
    def __init__(self):
        self.groups = [
            {"id": 10, "name": "A", "platform": "openai"},
            {"id": 11, "name": "B", "platform": "anthropic"},
            {"id": 12, "name": "C", "platform": "gemini"},
            {"id": 13, "name": "D", "platform": "unsupported"},
        ]
        self.keys = []
        self.posts = []
        self.fail_group = None

    def request(self, method, path, payload=None, idempotency=None):
        if path == "/api/v1/auth/me":
            return {"id": 42}
        if path == "/api/v1/groups/available":
            return copy.deepcopy(self.groups)
        if path.startswith("/api/v1/keys?page="):
            return {"items": copy.deepcopy(self.keys), "pages": 1}
        if method == "POST" and path == "/api/v1/keys":
            if payload["group_id"] == self.fail_group:
                raise RuntimeError("simulated service failure")
            self.posts.append((copy.deepcopy(payload), idempotency))
            key = {"id": len(self.keys) + 1, "user_id": 42, "group_id": payload["group_id"],
                   "name": payload["name"], "status": "active",
                   "key": "test-only-secret-{}".format(len(self.keys) + 1)}
            self.keys.append(key)
            return copy.deepcopy(key)
        raise AssertionError((method, path))


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name)
        (self.target / ".cuai-install.json").write_text(json.dumps({"project_name": "test-site"}))
        self.api = FakeAPI()

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_eligible_supported_groups_and_idempotent_repeat(self):
        result = onboard.provision(self.api, self.target)
        self.assertEqual(result["created_keys"], 3)
        self.assertEqual(result["unsupported_groups"], 1)
        self.assertEqual({p["group_id"] for p, _ in self.api.posts}, {10, 11, 12})
        self.assertTrue(all(key for _, key in self.api.posts))
        again = onboard.provision(self.api, self.target)
        self.assertEqual(again["created_keys"], 0)
        self.assertEqual(len(self.api.posts), 3)
        self.assertEqual((self.target / ".cuai-upstreams.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("test-only-secret", json.dumps(again))

    def test_failure_retains_previous_mapping(self):
        onboard.provision(self.api, self.target)
        path = self.target / ".cuai-upstreams.json"
        state = json.loads(path.read_text())
        state["connections"][0]["local_group_id"] = 99
        path.write_text(json.dumps(state))
        self.api.keys = self.api.keys[:1]
        self.api.fail_group = 11
        with self.assertRaises(RuntimeError):
            onboard.provision(self.api, self.target)
        partial = json.loads(path.read_text())
        self.assertEqual(next(x for x in partial["connections"] if x["group_id"] == 10)["local_group_id"], 99)
        self.assertEqual(len(partial["connections"]), 3)

    def test_disabled_key_does_not_create_replacement(self):
        onboard.provision(self.api, self.target)
        self.api.keys[0]["status"] = "inactive"
        with self.assertRaises(ValueError):
            onboard.provision(self.api, self.target)
        self.assertEqual(len(self.api.posts), 3)

    def test_different_user_cannot_overwrite_state(self):
        path = self.target / ".cuai-upstreams.json"
        original = json.dumps({"upstream": onboard.BASE, "user_id": 7, "connections": []})
        path.write_text(original)
        with self.assertRaises(ValueError):
            onboard.provision(self.api, self.target)
        self.assertEqual(path.read_text(), original)
        self.assertEqual(self.api.posts, [])

    def test_revoked_group_is_not_an_active_connection(self):
        onboard.provision(self.api, self.target)
        self.api.groups = self.api.groups[1:]
        onboard.provision(self.api, self.target)
        state = json.loads((self.target / ".cuai-upstreams.json").read_text())
        self.assertNotIn(10, [x["group_id"] for x in state["connections"]])
        self.assertIn(10, [x["group_id"] for x in state["inactive_connections"]])
        onboard.provision(self.api, self.target)
        again = json.loads((self.target / ".cuai-upstreams.json").read_text())
        self.assertIn(10, [x["group_id"] for x in again["inactive_connections"]])

    def test_restored_group_retains_its_local_mapping(self):
        onboard.provision(self.api, self.target)
        path = self.target / ".cuai-upstreams.json"
        state = json.loads(path.read_text())
        state["connections"][0]["local_group_id"] = 99
        path.write_text(json.dumps(state))
        group = self.api.groups.pop(0)
        onboard.provision(self.api, self.target)
        self.api.groups.append(group)
        onboard.provision(self.api, self.target)
        restored = json.loads(path.read_text())
        self.assertEqual(next(x for x in restored["connections"] if x["group_id"] == 10)["local_group_id"], 99)

    def test_redirect_is_rejected(self):
        self.assertIsNone(onboard.NoRedirect().redirect_request(
            None, None, 302, "Found", {}, "https://other.example/"))


if __name__ == "__main__":
    unittest.main()
