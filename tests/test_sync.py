import copy
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cuai-relay-deploy/scripts"))
import sync


MODEL_KEY = "sk-" + "a" * 64
SECOND_MODEL_KEY = "sk-" + "b" * 64
SYNC_TOKEN = "cuai_sync_" + "c" * 64
PUBLIC_ID = "svc_" + "a" * 24
PRIVATE_FIXTURE_URL = "https://vendor.example.invalid"


def fixture():
    return {
        "schema_version": 1, "complete": True, "user_id": 42, "currency": "USD",
        "revision": "rev-1", "generated_at": "2026-12-03T00:00:00.123456789Z",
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
        self.keys = {"user_id": 42, "keys": [{"group_id": 7, "key_id": 8, "key": MODEL_KEY,
                                             "status": "active", "expires_at": None}]}
        self.local = LocalAPI()
        self.at = dt.datetime(2026, 12, 3, 3, tzinfo=dt.timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def run_sync(self):
        state, cards = sync.prepare_snapshot(self.target, self.snapshot, self.at)
        return sync.import_snapshot(self.target, self.snapshot, self.keys, self.local, self.at, state, cards)

    def test_connect_preflight_checks_both_sides_without_a_token(self):
        upstream, downstream = Mock(), Mock()
        upstream.status.return_value = downstream.status.return_value = 401
        with patch.object(sync, "Client", side_effect=[upstream, downstream]) as client, \
                patch.object(sync, "local_url", return_value="http://127.0.0.1:8080"):
            self.assertEqual(sync.preflight(self.target), {
                "upstream_route": 401, "downstream_route": 401, "authenticated_sync_verified": False,
            })
        self.assertEqual([args.args for args in client.call_args_list],
                         [(sync.BASE,), ("http://127.0.0.1:8080",)])
        upstream.status.assert_called_once_with("/api/v1/relay/catalog")
        downstream.status.assert_called_once_with("/api/v1/relay/authorizations")

    def test_connect_checks_upstream_before_opening_session_or_writing(self):
        upstream, downstream = Mock(), Mock()
        upstream.status.return_value = 404
        downstream.status.side_effect = ConnectionRefusedError("fixture link down")
        with patch.object(sync, "Client", side_effect=[upstream, downstream]), \
                patch.object(sync, "local_url", return_value="http://127.0.0.1:8080"), \
                patch.object(sync, "authorize") as authorize, patch.object(sync, "synchronize") as synchronize:
            with self.assertRaisesRegex(RuntimeError, "CUAI 主站.*404"):
                sync.connect(self.target, self.target / "absent.json", 365)
        authorize.assert_not_called()
        synchronize.assert_not_called()
        downstream.status.assert_called_once_with("/api/v1/relay/authorizations")
        self.assertEqual(list(self.target.iterdir()), [])

    def test_manually_installed_site_needs_no_database_secrets(self):
        self.target.joinpath(".env").write_text("ADMIN_EMAIL=admin@example.invalid\nADMIN_PASSWORD=fixture\n")
        with patch.dict(sync.os.environ, {"CUAI_LOCAL_URL": "http://127.0.0.1:8080"}), \
                patch.object(sync, "Client") as client:
            client.return_value.call.side_effect = [{"access_token": "fixture"}, {"required": False}]
            self.assertIs(sync.local_client(self.target), client.return_value)
            client.assert_called_once_with("http://127.0.0.1:8080")

    def test_connect_reuses_saved_authorization(self):
        (self.target / ".cuai-sync-authorization.json").write_text(json.dumps({"token": SYNC_TOKEN}))
        with patch.object(sync, "preflight"), patch.object(sync, "authorize") as authorize, \
                patch.object(sync, "synchronize", return_value={"updated_groups": 0}) as synchronize:
            self.assertEqual(sync.connect(self.target, None, 365), {"updated_groups": 0})
        authorize.assert_not_called()
        synchronize.assert_called_once_with(self.target)

    def test_authorize_accepts_private_browser_session_for_existing_site(self):
        private = self.target / "session.json"
        private.write_text('{"access_token":"fixture","kind":"browser"}')
        private.chmod(0o600)
        with patch.object(sync, "Client") as client:
            client.return_value.call.return_value = {"id": 3, "token": SYNC_TOKEN,
                                                     "expires_at": "2027-12-03T00:00:00Z",
                                                     "upstream_url": PRIVATE_FIXTURE_URL}
            result = sync.authorize(self.target, private, 365, installation_name="fixture-site")
        client.assert_called_once_with(sync.BASE, "fixture")
        client.return_value.call.assert_called_once_with("POST", "/api/user/relay/authorizations", {
            "name": "fixture-site", "manage_keys": True, "expires_in_days": 365,
        })
        self.assertNotIn("token", result)
        saved = self.target / ".cuai-sync-authorization.json"
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(saved.read_text()), {
            "id": 3, "token": SYNC_TOKEN, "expires_at": "2027-12-03T00:00:00Z",
        })

    def test_authorize_rejects_nonprivate_session_before_calling_cuai(self):
        session = self.target / "session.json"
        session.write_text('{"access_token":"fixture","kind":"browser"}')
        session.chmod(0o644)
        with patch.object(sync, "Client") as client:
            with self.assertRaisesRegex(ValueError, "仅本人可读"):
                sync.authorize(self.target, session, 365, installation_name="fixture-site")
        client.assert_not_called()

    def test_local_credentials_require_https_or_loopback(self):
        self.target.joinpath(".env").write_text("ADMIN_EMAIL=admin@example.invalid\nADMIN_PASSWORD=fixture\n")
        with patch.dict(sync.os.environ, {"CUAI_LOCAL_URL": "http://relay.example.invalid"}), \
                patch.object(sync, "Client") as client:
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                sync.local_client(self.target)
        client.assert_not_called()

    def test_background_requires_first_successful_sync(self):
        (self.target / ".cuai-sync-authorization.json").write_text('{"token":"fixture"}')
        with patch.object(sync.os, "geteuid", return_value=0), patch.object(sync.shutil, "which", return_value="systemctl"):
            with self.assertRaisesRegex(RuntimeError, "connect 或 once"):
                sync.install_service(self.target, 60)
        self.assertFalse((self.target / ".cuai-sync-runtime").exists())

    def test_local_admin_acknowledgement_required_before_key_creation(self):
        (self.target / ".cuai-sync-authorization.json").write_text(json.dumps({"token": SYNC_TOKEN}))
        with patch.object(sync, "Client") as client_cls, patch.object(sync, "read_env") as read_env:
            read_env.return_value = {"ADMIN_EMAIL": "admin@example.invalid", "ADMIN_PASSWORD": "fixture",
                                     "BIND_HOST": "127.0.0.1", "PORT": "8080"}
            remote, local = Mock(), Mock()
            client_cls.side_effect = [remote, local]
            remote.call.return_value = self.snapshot
            local.url = "http://127.0.0.1:8080"
            local.call.side_effect = [{"access_token": "fixture"}, {"required": True}]

            with self.assertRaisesRegex(RuntimeError, r"/native/admin/dashboard"):
                sync.synchronize(self.target)

            remote.call.assert_called_once_with("GET", "/api/v1/relay/catalog")
            local.call.assert_called_with("GET", "/api/v1/admin/compliance")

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

    def test_pool_category_changes_are_forwarded_with_pricing(self):
        self.run_sync()
        pricing_writes = [payload for _, path, payload in self.local.writes if path.endswith("/pricing")]
        self.assertEqual((pricing_writes[-1]["pool_type"], pricing_writes[-1]["pool_types"]), ("", []))

        source = self.snapshot["groups"][0]
        source.update(pool_type="stable", pool_types=["stable", "discount"])
        self.local.writes.clear()
        self.run_sync()
        pricing_writes = [payload for _, path, payload in self.local.writes if path.endswith("/pricing")]
        self.assertEqual(len(pricing_writes), 1)
        self.assertEqual((pricing_writes[0]["pool_type"], pricing_writes[0]["pool_types"]),
                         ("stable", ["stable", "discount"]))

    def test_removed_then_restored_pool_retains_key_and_sales(self):
        self.run_sync()
        group = self.local.groups[0]
        account = self.local.accounts[0]
        original_ids = group["id"], account["id"]
        group.update(rate_multiplier=1.7, basis_ratio=2, image_rate_multiplier=2.3)
        original = copy.deepcopy(self.snapshot["groups"])
        self.snapshot["groups"] = []
        self.run_sync()
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(account["status"], "inactive")
        self.assertEqual(group["model_pricing"][0]["input_price"], 2e-6)
        self.local.writes.clear()
        self.run_sync()
        self.assertEqual(self.local.writes, [])
        self.snapshot["groups"] = original
        self.run_sync()
        self.assertEqual(group["status"], "active")
        self.assertEqual(account["status"], "active")
        self.assertEqual((group["id"], account["id"]), original_ids)
        self.assertEqual(account["credentials"]["api_key"], MODEL_KEY)
        self.assertEqual((group["rate_multiplier"], group["basis_ratio"], group["image_rate_multiplier"]),
                         (1.7, 2, 2.3))
        self.assertEqual(len(self.local.groups), 1)
        self.assertEqual(len(self.local.accounts), 1)

    def test_restore_preserves_manually_inactive_group_and_account(self):
        self.run_sync()
        self.local.groups[0]["status"] = "inactive"
        self.local.accounts[0]["status"] = "inactive"
        original = self.snapshot["groups"]
        self.snapshot["groups"] = []
        self.run_sync()
        self.snapshot["groups"] = original
        self.run_sync()
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(self.local.accounts[0]["status"], "inactive")

    def test_incomplete_snapshot_cannot_disable_pools(self):
        self.run_sync()
        self.local.writes.clear()
        self.snapshot["complete"] = False
        with self.assertRaises(ValueError):
            self.run_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(self.local.groups[0]["status"], "active")
        self.assertEqual(self.local.accounts[0]["status"], "active")

    def test_model_delisting_replaces_allowlist(self):
        self.run_sync()
        self.snapshot["groups"][0]["models"] = []
        self.run_sync()
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.assertEqual(self.local.groups[0]["model_pricing"], [])
        self.local.writes.clear()
        self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_deleted_key_hides_its_pool_without_blocking_other_price_updates(self):
        second = copy.deepcopy(self.snapshot["groups"][0])
        second.update(id=8, name="Second pool")
        self.snapshot["groups"].append(second)
        self.keys["keys"].append({"group_id": 8, "key_id": 9, "key": SECOND_MODEL_KEY,
                                  "status": "active", "expires_at": None})
        self.run_sync()
        self.keys["keys"][0] = {"group_id": 7, "key_id": 8, "status": "deleted", "expires_at": None}
        second["models"][0]["pricing"]["input_price"] = 3e-6
        self.run_sync()
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.assertEqual(self.local.groups[1]["status"], "active")
        self.assertEqual(self.local.accounts[1]["status"], "active")
        self.assertEqual(self.local.groups[1]["model_pricing"][0]["input_price"], 3e-6)

    def test_missing_reconciled_key_does_not_partially_write(self):
        self.keys["keys"] = []
        with self.assertRaises(ValueError):
            self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_second_invalid_model_key_does_not_partially_write(self):
        second = copy.deepcopy(self.snapshot["groups"][0])
        second.update(id=8, name="Second pool")
        self.snapshot["groups"].append(second)
        self.keys["keys"].append({"group_id": 8, "key": PRIVATE_FIXTURE_URL,
                                  "status": "active", "expires_at": None})
        with self.assertRaisesRegex(ValueError, "托管模型 Key") as error:
            self.run_sync()
        self.assertNotIn(PRIVATE_FIXTURE_URL, str(error.exception))
        self.assertEqual(self.local.writes, [])

    def test_public_id_reuses_same_group_on_repeated_sync(self):
        self.snapshot["groups"][0]["id"] = PUBLIC_ID
        self.keys["keys"][0]["group_id"] = PUBLIC_ID
        self.run_sync()
        saved = json.loads((self.target / ".cuai-sync-state.json").read_text())
        self.assertEqual(list(saved["groups"]), [PUBLIC_ID])
        self.local.writes.clear()
        self.assertEqual(self.run_sync()["updated_groups"], 0)
        self.assertEqual(self.local.writes, [])

    def test_changed_id_format_keeps_existing_group_and_sales(self):
        self.run_sync()
        self.local.groups[0]["rate_multiplier"] = 1.7
        self.local.writes.clear()
        self.snapshot["groups"][0]["id"] = PUBLIC_ID
        self.keys["keys"][0]["group_id"] = PUBLIC_ID
        with self.assertRaisesRegex(ValueError, "迁移原有映射"):
            self.run_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(self.local.groups[0]["rate_multiplier"], 1.7)
        self.assertEqual(self.local.groups[0]["status"], "active")

    def test_projects_only_needed_catalog_fields_at_every_level(self):
        model = self.snapshot["groups"][0]["models"][0]
        model["settlement_rules"] = {"supplier_url": PRIVATE_FIXTURE_URL}
        model["pricing"].update(
            id=901, channel_id=902, cuai_token_pricing={"supplier_url": PRIVATE_FIXTURE_URL},
            created_at="2026-12-01T00:00:00Z", use_custom_intervals=True,
            intervals=[{"min_tokens": 0, "max_tokens": None, "tier_label": "",
                        "input_multiplier": 1.5, "pricing_id": 903, "supplier_url": PRIVATE_FIXTURE_URL}],
        )
        self.snapshot["groups"][0]["supplier_key"] = SECOND_MODEL_KEY
        self.keys["keys"][0].update(provider_key=SECOND_MODEL_KEY, provider_url=PRIVATE_FIXTURE_URL)
        result = self.run_sync()
        saved = (self.target / ".cuai-sync-state.json").read_text()
        writes = json.dumps(self.local.writes)
        for private in (PRIVATE_FIXTURE_URL, SECOND_MODEL_KEY, "settlement_rules",
                        "cuai_token_pricing", "channel_id", "pricing_id", "created_at"):
            self.assertNotIn(private, writes + saved + json.dumps(result))
        self.assertEqual(self.local.accounts[0]["credentials"], {"base_url": sync.BASE, "api_key": MODEL_KEY})
        price = self.local.groups[0]["model_pricing"][0]
        self.assertEqual(price["intervals"], [{"min_tokens": 0, "max_tokens": None, "tier_label": "",
                                               "input_multiplier": 1.5}])
        self.assertTrue(price["use_custom_intervals"])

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
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(self.local.accounts[0]["status"], "inactive")

    def test_private_state_never_contains_model_key(self):
        self.run_sync()
        path = self.target / ".cuai-sync-state.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(MODEL_KEY, path.read_text())


if __name__ == "__main__":
    unittest.main()
