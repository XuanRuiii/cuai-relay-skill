import copy
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cuai-relay-deploy/scripts"))
import sync


def fixture():
    return {
        "schema_version": 1, "complete": True, "user_id": 42, "currency": "USD",
        "revision": "rev-1", "generated_at": "2026-12-03T00:00:00Z",
        "groups": [{
            "id": 7, "name": "Visible pool", "platform": "openai",
            "peak_enabled": False, "peak_timezone": "Asia/Shanghai",
            "peak_start": "", "peak_end": "", "peak_multiplier": 1,
            "long_context_pricing_enabled": True, "allow_image_generation": False, "image_count_billing": False,
            "models": [{
                "name": "model-a", "pricing": {
                    "platform": "openai", "models": ["model-a"], "billing_mode": "token",
                    "input_price": 2e-6, "output_price": 8e-6, "cache_read_price": .2e-6,
                    "cache_write_price": 3e-6, "intervals": [],
                },
            }],
        }],
    }


class LocalAPI:
    def __init__(self):
        self.groups = []
        self.accounts = []
        self.writes = []

    def all(self, path):
        return copy.deepcopy(self.groups if path.endswith("groups") else self.accounts)

    def call(self, method, path, payload=None, idem=None):
        self.writes.append((method, path, copy.deepcopy(payload)))
        objects = self.groups if "/groups" in path else self.accounts
        if method == "POST":
            item = copy.deepcopy(payload)
            item.update(id=len(objects) + 1, status="active")
            objects.append(item)
            return copy.deepcopy(item)
        if method == "PUT" and path.endswith("/pricing"):
            key = int(path.split("/")[-2])
            item = next(o for o in self.groups if o["id"] == key)
            item["model_pricing"] = copy.deepcopy(payload["prices"])
            return {"group_id": key}
        if method == "PUT":
            key = int(path.rsplit("/", 1)[1])
            item = next(o for o in objects if o["id"] == key)
            item.update(copy.deepcopy(payload))
            return copy.deepcopy(item)
        raise AssertionError((method, path))


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name)
        self.snapshot = fixture()
        self.keys = {"user_id": 42, "keys": [{"group_id": 7, "key_id": 8, "key": "test-key",
                                             "status": "active", "expires_at": None}]}
        self.local = LocalAPI()
        self.at = dt.datetime(2026, 12, 3, 3, tzinfo=dt.timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def run_sync(self):
        return sync.import_snapshot(self.target, self.snapshot, self.keys, self.local, self.at)

    def test_initial_import_then_price_change_preserves_sales(self):
        self.run_sync()
        self.local.groups[0]["rate_multiplier"] = 1.7
        self.local.groups[0]["image_rate_independent"] = True
        self.local.groups[0]["image_rate_multiplier"] = 2.3
        self.local.accounts[0]["extra"]["operator_note"] = "preserve"
        self.snapshot["revision"] = "rev-2"
        self.snapshot["groups"][0]["models"][0]["pricing"]["input_price"] = 3e-6
        self.run_sync()
        self.assertEqual(len(self.local.groups), 1)
        self.assertEqual(len(self.local.accounts), 1)
        self.assertEqual(self.local.groups[0]["rate_multiplier"], 1.7)
        self.assertEqual(self.local.groups[0]["image_rate_multiplier"], 2.3)
        self.assertEqual(self.local.groups[0]["model_pricing"][0]["input_price"], 3e-6)
        self.assertEqual(self.local.accounts[0]["extra"]["operator_note"], "preserve")

    def test_removed_then_restored_pool_retains_key_and_sales(self):
        self.run_sync()
        original = copy.deepcopy(self.snapshot["groups"])
        self.snapshot["groups"] = []
        self.run_sync()
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.snapshot["groups"] = original
        self.run_sync()
        self.assertEqual(self.local.accounts[0]["status"], "active")
        self.assertEqual(len(self.local.accounts), 1)

    def test_incomplete_snapshot_cannot_disable_pools(self):
        self.run_sync()
        self.local.writes.clear()
        self.snapshot["complete"] = False
        with self.assertRaises(ValueError):
            self.run_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(self.local.accounts[0]["status"], "active")

    def test_model_delisting_replaces_allowlist(self):
        self.run_sync()
        self.snapshot["groups"][0]["models"] = []
        self.run_sync()
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.assertEqual(self.local.groups[0]["model_pricing"], [])

    def test_missing_reconciled_key_does_not_partially_write(self):
        self.keys["keys"] = []
        with self.assertRaises(ValueError):
            self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_other_user_rejected_without_mutation(self):
        self.keys["user_id"] = 9
        with self.assertRaises(ValueError):
            self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_cache_ladder_and_time_schedule(self):
        group = self.snapshot["groups"][0]
        group.update(peak_enabled=True, peak_start="09:00", peak_end="12:00", peak_multiplier=2)
        group["models"][0]["pricing"]["time_pricing"] = {
            "timezone": "Asia/Shanghai", "periods": [{"start_time": "10:00", "end_time": "12:00", "multiplier": .5}]}
        card = sync.materialize(group, self.at)[0]
        self.assertEqual(card["input_price"], 2e-6)
        self.assertEqual(card["cache_write_price"], 3e-6)
        later = self.at.replace(hour=5)
        self.assertEqual(sync.materialize(group, later)[0]["input_price"], 2e-6)
        peak_only = self.at.replace(hour=1, minute=30)
        self.assertEqual(sync.materialize(group, peak_only)[0]["input_price"], 4e-6)

    def test_model_card_identity_mismatch_is_rejected(self):
        self.snapshot["groups"][0]["models"][0]["pricing"]["models"] = ["different-model"]
        with self.assertRaises(ValueError):
            self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_native_json_null_intervals_are_supported(self):
        self.snapshot["groups"][0]["models"][0]["pricing"]["intervals"] = None
        result = self.run_sync()
        self.assertEqual(result["updated_groups"], 1)
        self.assertEqual(self.local.groups[0]["model_pricing"][0]["input_price"], 2e-6)

    def test_empty_time_periods_leave_prices_unchanged(self):
        group = self.snapshot["groups"][0]
        group["models"][0]["pricing"]["time_pricing"] = {"timezone": "", "periods": None}
        self.assertEqual(sync.materialize(group, self.at)[0]["input_price"], 2e-6)

    def test_expired_key_is_not_reactivated(self):
        self.run_sync()
        self.keys["keys"][0]["expires_at"] = "2025-01-01T00:00:00Z"
        self.run_sync()
        self.assertEqual(self.local.accounts[0]["status"], "inactive")

    def test_private_state_never_contains_model_key(self):
        self.run_sync()
        path = self.target / ".cuai-sync-state.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("test-key", path.read_text())


if __name__ == "__main__":
    unittest.main()
