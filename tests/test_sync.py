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
SECOND_KEY = "sk-" + "b" * 64
THIRD = "svc_" + "c" * 24
THIRD_KEY = "sk-" + "d" * 64
NATIVE_STATUS = {"cuai_only": True, "ledger_currency": "CNY", "ledger_epoch": "cny-v1"}
SYNC_TOKEN = "cuai_sync_" + "c" * 64
POOL = "svc_" + "a" * 24
SECOND = "svc_" + "b" * 24
PRIVATE_FIXTURE_URL = "https://vendor.example.invalid"


def public_pool(gid=POOL, models=("model-a",), **settings):
    return {"id": gid, "name": "Visible pool", "platform": "openai",
            "models": [{"name": name} for name in models], **settings}


def model_key(gid=POOL, value=MODEL_KEY):
    return {"group_id": gid, "key": value, "status": "active", "expires_at": None}


def reference_prices(snapshot):
    return {"schema_version": 2, "complete": True, "user_id": snapshot["user_id"],
            "catalog_revision": snapshot["revision"], "revision": "price-1", "groups": [
                {"id": group["id"], "models": [{"name": model["name"], "reference_price": None}
                                             for model in group["models"]]}
                for group in snapshot["groups"]]}


class LocalAPI:
    def __init__(self):
        self.groups = []
        self.accounts = []
        self.writes = []
        self.tick = 0

    def touch(self, group):
        self.tick += 1
        moment = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=self.tick)
        group["updated_at"] = moment.isoformat()

    def all(self, path):
        return copy.deepcopy(self.groups if path.endswith("groups") else self.accounts)

    def call(self, method, path, payload=None, idem=None):
        if method == "GET" and path == sync.STATUS_ROUTE:
            return copy.deepcopy(NATIVE_STATUS)
        if method == "PATCH" and path == sync.LOCAL_ROUTING_ROUTE:
            self.writes.append((method, path, copy.deepcopy(payload)))
            group = next(item for item in self.groups if item["id"] == payload["group_id"])
            if payload["expected_updated_at"] != group["updated_at"]:
                raise RuntimeError("PATCH group-routing: HTTP 409")
            group.update({key: copy.deepcopy(value) for key, value in payload.items()
                          if key in {"status", "model_allowlist"}})
            self.touch(group)
            return {"updated_at": group["updated_at"]}
        is_group = "/groups" in path
        objects = self.groups if is_group else self.accounts
        if method == "GET":
            record_id = int(path.rsplit("/", 1)[1])
            return copy.deepcopy(next(o for o in objects if o["id"] == record_id))
        self.writes.append((method, path, copy.deepcopy(payload)))
        if method == "POST":
            item = copy.deepcopy(payload)
            item.update(id=len(objects) + 1, status="active")
            self.touch(item)
            if not is_group:
                group = next(group for group in self.groups if group["id"] == item["group_ids"][0])
                assert item["expires_at"] == 1 and item["auto_pause_on_expired"] is True, \
                    "account must be unschedulable before its group binding is committed"
                item["expires_at"] = "1970-01-01T00:00:01Z"
                if group["status"] != "inactive":
                    assert group["model_allowlist"]["enabled"]
                    assert group.get("model_pricing"), "active connection before local price configuration"
            objects.append(item)
            if not is_group:
                return {k: copy.deepcopy(v) for k, v in item.items() if k != "group_ids"}
            return copy.deepcopy(item)
        if method == "PUT":
            record_id = int(path.rsplit("/", 1)[1])
            item = next(o for o in objects if o["id"] == record_id)
            item.update(copy.deepcopy(payload))
            if not is_group and payload.get("expires_at") == 0:
                assert payload.get("status") == "inactive", "temporary expiry must clear atomically with pausing"
                item["expires_at"] = None
            self.touch(item)
            return copy.deepcopy(item)
        raise AssertionError((method, path))


class PublicCatalogTests(unittest.TestCase):
    def test_catalog_snapshot_merges_public_group_settings(self):
        catalog = {"schema_version": 2, "complete": True, "user_id": 42,
                   "revision": "rev-1", "groups": [public_pool()]}
        settings = {
            "schema_version": 2, "complete": True, "user_id": 42,
            "catalog_revision": "rev-1", "revision": "settings-1",
            "groups": [{
                "id": POOL, "long_context_pricing_enabled": True,
                "allow_image_generation": False, "image_count_billing": False,
                "peak_enabled": False, "peak_timezone": "Asia/Shanghai",
                "subscription_type": "subscription",
            }],
        }
        client = sync.Client("https://relay.example.invalid", "cuai_sync_" + "a" * 64)
        with patch.object(client, "call", side_effect=[catalog, settings]):
            merged = sync.catalog_snapshot(client)
        self.assertTrue(merged["groups"][0]["long_context_pricing_enabled"])
        self.assertEqual(merged["groups"][0]["subscription_type"], "subscription")
        self.assertEqual(merged["groups"][0]["peak_timezone"], "Asia/Shanghai")

    def test_catalog_snapshot_keeps_old_main_without_settings_route(self):
        catalog = {"schema_version": 2, "complete": True, "user_id": 42,
                   "revision": "rev-1", "groups": [public_pool()]}
        client = sync.Client("https://relay.example.invalid", "cuai_sync_" + "a" * 64)
        with patch.object(client, "call",
                          side_effect=[catalog, RuntimeError("GET /api/v2/relay/group-settings: HTTP 404")]):
            self.assertEqual(sync.catalog_snapshot(client), catalog)

    def test_catalog_accepts_only_supported_public_group_settings(self):
        snapshot = {
            "schema_version": 2, "complete": True, "user_id": 42, "revision": "rev-1",
            "groups": [public_pool(
                long_context_pricing_enabled=True, allow_image_generation=True,
                image_count_billing=True, peak_enabled=True, peak_start="09:00",
                peak_end="18:00", peak_multiplier=1.5, peak_timezone="Asia/Shanghai",
            )],
        }
        self.assertIs(sync.checked_catalog(snapshot), snapshot)
        private = copy.deepcopy(snapshot)
        private["groups"][0]["supplier_key"] = "internal-only"
        with self.assertRaisesRegex(ValueError, "号池标识、字段或协议无效"):
            sync.checked_catalog(private)

    def test_catalog_rejects_invalid_public_group_setting(self):
        snapshot = {
            "schema_version": 2, "complete": True, "user_id": 42, "revision": "rev-1",
            "groups": [public_pool(peak_enabled=True, peak_start="09:00",
                                  peak_end="18:00", peak_multiplier=0)],
        }
        with self.assertRaisesRegex(ValueError, "高峰倍率"):
            sync.checked_catalog(snapshot)

    def test_manual_site_checks_existing_catalog_without_database_access(self):
        with tempfile.TemporaryDirectory() as target, \
                patch.object(sync, "local_client") as local, \
                patch.object(sync.subprocess, "run") as run:
            target = Path(target)
            local.return_value.call.return_value = {"items": [], "total": 0}
            self.assertEqual(sync.initialize_public_catalog(target, {1: {"name": "default"}},
                                                            {1: public_pool()}), set())
        local.assert_called_once_with(target)
        local.return_value.call.assert_called_once_with("GET", "/api/v1/keys?page=1&page_size=1")
        run.assert_not_called()

    def test_manual_site_with_unavailable_catalog_stops_with_operator_action(self):
        with tempfile.TemporaryDirectory() as target, \
                patch.object(sync, "local_client") as local, \
                patch.object(sync.subprocess, "run") as run:
            local.return_value.call.side_effect = RuntimeError("GET /api/v1/keys: HTTP 503")
            with self.assertRaisesRegex(RuntimeError, "保存公开名称和模型目录"):
                sync.initialize_public_catalog(Path(target), {1: {"name": "default"}}, {1: public_pool()})
        local.return_value.call.assert_called_once_with("GET", "/api/v1/keys?page=1&page_size=1")
        run.assert_not_called()


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)
        self.snapshot = {"schema_version": 2, "complete": True, "user_id": 42,
                         "revision": "rev-1", "groups": [public_pool()]}
        self.keys = {"user_id": 42, "keys": [model_key()]}
        self.local = LocalAPI()
        self.at = dt.datetime(2026, 12, 3, 3, tzinfo=dt.timezone.utc)
        public_catalog = patch.object(sync, "initialize_public_catalog", return_value=set())
        self.initialize_public_catalog = public_catalog.start()
        self.addCleanup(public_catalog.stop)
        self.select(POOL)

    def select(self, *ids):
        (self.target / sync.SELECTION).write_text(json.dumps({
            "enabled": list(ids), "price_modes": {gid: "manual" for gid in ids},
        }))

    def authorize_fixture(self):
        (self.target / sync.AUTHORIZATION).write_text(json.dumps({"token": SYNC_TOKEN}))

    def run_sync(self):
        state, selected, sources, modes = sync.prepare_snapshot(self.target, self.snapshot)
        keys = sync.active_keys(self.keys, state["user_id"], sources, self.at) if sources else {}
        return sync.import_snapshot(self.target, self.snapshot, reference_prices(self.snapshot),
                                    self.local, self.at, state, selected, sources, keys, modes)

    def auto_select(self, *excluded):
        (self.target / sync.SELECTION).write_text(json.dumps({
            "mode": "all_authorized", "excluded": list(excluded), "price_modes": {},
        }))

    def run_remote_sync(self, **kwargs):
        remote = Mock()
        remote.call.side_effect = [self.snapshot, reference_prices(self.snapshot), self.keys]
        with patch.object(sync, "relay_client", return_value=remote):
            result = sync.synchronize(self.target, self.local, **kwargs)
        return result, remote

    def activate_locally(self):
        group = self.local.groups[0]
        group.update(status="active", rate_multiplier=1.8, basis_ratio=1.2, daily_limit_usd=9,
                     model_pricing=[{"models": ["model-a"], "input_price": .00003, "output_price": .00005}])
        return group

    def test_v2_preflight_checks_both_sides_without_a_token(self):
        upstream, downstream = Mock(), Mock()
        upstream.status.return_value = downstream.status.return_value = 401
        with patch.object(sync, "Client", side_effect=[upstream, downstream]) as client, \
                patch.object(sync, "local_url", return_value="http://127.0.0.1:8080"):
            self.assertEqual(sync.preflight(self.target), {
                "upstream_route": 401, "downstream_route": 401, "authenticated_sync_verified": False,
            })
        self.assertEqual([args.args for args in client.call_args_list],
                         [(sync.BASE,), ("http://127.0.0.1:8080",)])
        upstream.status.assert_called_once_with("/api/v2/relay/catalog")
        downstream.status.assert_called_once_with("/api/v2/relay/status")

    def test_connect_checks_enforced_profile_before_authorizing(self):
        local = Mock()
        local.call.return_value = {"cuai_only": False}
        with patch.object(sync, "preflight"), patch.object(sync, "local_client", return_value=local), \
                patch.object(sync, "authorize") as authorize, patch.object(sync, "synchronize") as synchronize:
            with self.assertRaisesRegex(ValueError, "强制只连接 CUAI"):
                sync.connect(self.target, None, 365)
        authorize.assert_not_called()
        synchronize.assert_not_called()
        local.call.assert_called_once_with("GET", "/api/v2/relay/status")
        self.assertFalse((self.target / sync.AUTHORIZATION).exists())

    def test_connect_reuses_saved_authorization(self):
        self.authorize_fixture()
        local = Mock()
        local.call.return_value = copy.deepcopy(NATIVE_STATUS)
        with patch.object(sync, "preflight"), patch.object(sync, "local_client", return_value=local), \
                patch.object(sync, "authorize") as authorize, \
                patch.object(sync, "synchronize", return_value={"updated_groups": 0}) as synchronize:
            self.assertEqual(sync.connect(self.target, None, 365), {"updated_groups": 0})
        authorize.assert_not_called()
        synchronize.assert_called_once_with(self.target, local)

    def test_first_connect_persists_automatic_selection_without_exposing_authorization_id(self):
        self.authorize_fixture()
        (self.target / sync.SELECTION).unlink()
        with patch.object(sync, "preflight"), patch.object(sync, "bound_local_client", return_value=self.local), \
                patch.object(sync, "synchronize", return_value={"updated_groups": 0}):
            sync.connect(self.target, None, 365)
        self.assertEqual(json.loads((self.target / sync.SELECTION).read_text()), {
            "mode": "all_authorized", "excluded": [], "price_modes": {},
        })

    def test_automatic_selection_discovers_future_pool_and_never_duplicates_connections(self):
        self.auto_select()
        first, _ = self.run_remote_sync(all_authorized=True)
        self.assertEqual(first["selection_mode"], "all_authorized")
        self.assertEqual(first["changes"]["new_pools"], [POOL])
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.assertEqual(self.local.accounts[0]["concurrency"], 9999)
        self.assertEqual(self.local.accounts[0]["credentials"]["api_key"], MODEL_KEY)
        self.activate_locally()
        self.run_remote_sync()
        self.snapshot["groups"].append(public_pool(SECOND))
        second, remote = self.run_remote_sync()
        self.assertEqual(second["pending_pools"][SECOND]["reason"], "new")
        self.assertEqual(second["changes"]["new_pools"], [SECOND])
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": [POOL]})
        self.assertEqual(len(self.local.groups), 1)
        self.keys["keys"].append(model_key(SECOND, SECOND_KEY))
        second, remote = self.run_remote_sync(accept=SECOND)
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": sorted([POOL, SECOND])})
        self.assertEqual(second["pending_pools"], {})
        self.assertEqual(len(self.local.accounts), 2)
        self.assertEqual(self.local.accounts[1]["status"], "inactive")
        self.assertEqual(self.local.accounts[1]["concurrency"], 9999)
        self.assertEqual(self.local.accounts[1]["credentials"]["api_key"], SECOND_KEY)
        self.assertEqual(json.loads((self.target / sync.STATE).read_text())["groups"][SECOND]["price_mode"], "manual")
        self.local.writes.clear()
        unchanged, _ = self.run_remote_sync()
        self.assertEqual(len(self.local.accounts), 2)
        self.assertEqual(self.local.writes, [])
        self.assertTrue(all(not entries for entries in unchanged["changes"].values()))
        self.assertEqual(self.local.groups[0]["model_pricing"][0]["input_price"], .00003)
        self.assertEqual((self.local.groups[0]["rate_multiplier"], self.local.groups[0]["basis_ratio"]), (1.8, 1.2))

    def test_existing_managed_connection_concurrency_is_upgraded_without_changing_prices(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        account = self.local.accounts[0]
        account["concurrency"] = 1
        before_group = copy.deepcopy(group)
        writes_before = len(self.local.writes)
        self.run_sync()
        self.assertEqual(account["concurrency"], 9999)
        self.assertEqual(group, before_group)
        changed = self.local.writes[writes_before:]
        self.assertIn(("PUT", f"/api/v1/admin/accounts/{account['id']}", {"concurrency": 9999}), changed)
        writes_after = len(self.local.writes)
        self.run_sync()
        self.assertEqual(len(self.local.writes), writes_after)

    def test_concurrency_update_does_not_enable_manually_disabled_connection(self):
        self.run_sync()
        self.activate_locally()
        self.run_sync()
        account = self.local.accounts[0]
        self.local.call("PUT", f"/api/v1/admin/accounts/{account['id']}",
                        {"status": "inactive", "concurrency": 1})
        self.run_sync()
        self.assertEqual((account["concurrency"], account["status"]), (9999, "inactive"))

    def test_concurrency_update_does_not_touch_unmanaged_connections(self):
        self.run_sync()
        other = {"id": 1000, "name": "local-account", "concurrency": 1, "status": "active"}
        self.local.accounts.append(other)
        self.run_sync()
        self.assertEqual(other, {"id": 1000, "name": "local-account", "concurrency": 1, "status": "active"})

    def test_unconfirmed_concurrency_update_fails(self):
        self.run_sync()
        self.local.accounts[0]["concurrency"] = 1
        original_call = self.local.call

        def ignore_concurrency(method, path, payload=None, idem=None):
            if method == "PUT" and "/accounts/" in path and payload.get("concurrency") == 9999:
                payload = {name: value for name, value in payload.items() if name != "concurrency"}
            return original_call(method, path, payload, idem)

        self.local.call = ignore_concurrency
        with self.assertRaisesRegex(RuntimeError, "并发上限为 9999"):
            self.run_sync()

    def test_unix_expiry_and_new_openai_policy(self):
        (self.target / sync.SELECTION).write_text(json.dumps({"enabled": [POOL], "openai_passthrough_default": False}))
        call = self.local.call

        def runtime(method, path, payload=None, idem=None):
            data = call(method, path, payload, idem)
            if method == "GET" and "/accounts/" in path:
                data["expires_at"] = 1
            return data

        with patch.object(self.local, "call", side_effect=runtime):
            self.run_sync()
        self.assertIsNone(self.local.accounts[0]["expires_at"])
        self.assertIs(self.local.accounts[0]["extra"]["openai_passthrough"], False)
        self.run_remote_sync(follow_new=True)
        self.assertFalse(json.loads((self.target / sync.SELECTION).read_text())["openai_passthrough_default"])

    def test_other_expiry_values_never_clear_the_guard(self):
        call = self.local.call

        def edited(method, path, payload=None, idem=None):
            data = call(method, path, payload, idem)
            if method == "GET" and "/accounts/" in path:
                self.local.accounts[0]["expires_at"] = data["expires_at"] = True
            return data

        with patch.object(self.local, "call", side_effect=edited), self.assertRaises(ValueError):
            self.run_sync()
        for wrong in (2, 1.0, "1970-01-01T00:00:01.000000001Z", "1"):
            self.local.accounts[0]["expires_at"] = wrong
            with self.assertRaises(ValueError):
                self.run_sync()
            self.assertEqual(self.local.accounts[0]["expires_at"], wrong)

    def test_extra_native_group_keeps_owner_prices_and_remains_independent(self):
        self.run_sync()
        own = self.local.call("POST", "/api/v1/admin/groups", {"name": "own", "platform": "openai",
                              "model_pricing": [{"models": ["model-a"], "input_price": .123 / 1e6,
                                                 "output_price": 3.456 / 1e6}], "rate_multiplier": .123})
        account = self.local.accounts[0]
        account["group_ids"].insert(0, own["id"])
        self.run_sync()
        self.assertEqual(account["status"], "active")
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(account["group_ids"], [2, 1])
        self.assertEqual(self.run_sync()["updated_groups"], 0)
        self.select()
        self.run_sync()
        self.assertEqual(account["status"], "inactive")
        self.assertEqual(self.local.groups[1], own)

    def test_protocol_change_requires_target_and_preserves_local_group(self):
        self.run_remote_sync()
        self.activate_locally()
        self.run_remote_sync()
        self.snapshot["groups"][0]["platform"] = "gemini"
        result, _ = self.run_remote_sync()
        self.assertEqual(result["pending_pools"][POOL]["reason"], "protocol_changed")
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        with self.assertRaisesRegex(ValueError, "协议"):
            self.run_remote_sync(accept=POOL)
        own = self.local.call("POST", "/api/v1/admin/groups", {"name": "existing", "platform": "gemini",
                              "rate_multiplier": 1.123, "model_allowlist": {"enabled": True, "models": ["model-a"]},
                              "model_pricing": [{"models": ["model-a"], "input_price": .123e-6, "output_price": 3.456e-6}]})
        plan, _ = self.run_remote_sync(accept=POOL, adopt=own["id"])
        self.assertFalse(plan["confirmed"])
        self.assertEqual(len(self.local.accounts), 1)
        self.run_remote_sync(accept=POOL, adopt=own["id"], confirm=True)
        self.run_remote_sync()
        self.assertEqual(self.local.accounts[1]["group_ids"], [own["id"]])
        self.assertEqual(self.local.accounts[1]["status"], "active")
        self.assertEqual(self.local.groups[1], own)
        self.snapshot["groups"].clear()
        self.run_remote_sync()
        self.assertEqual(self.local.groups[1], own)
        self.assertEqual(self.local.accounts[1]["status"], "inactive")

    def test_deleted_key_renewal_uses_first_party_session_only_on_confirmation(self):
        self.run_remote_sync()
        self.keys["keys"] = [{"group_id": POOL, "status": "deleted", "expires_at": None}]
        self.run_remote_sync()
        sync.save_private(self.target / sync.AUTHORIZATION, {"id": 9, "token": SYNC_TOKEN})
        owner = Mock()
        owner.call.return_value = {"group_id": POOL, "renewed": True}
        with patch.object(sync, "owner_session", return_value=(owner, "/api/v1/relay/authorizations")):
            self.run_remote_sync()
            owner.call.assert_not_called()
            self.keys["keys"] = [model_key()]
            result, _ = self.run_remote_sync(accept=POOL, renew=(None, "native"))
        owner.call.assert_called_once_with("POST", "/api/v1/relay/authorizations/9/pools/" + POOL + "/renew", {})
        self.assertEqual(result["pending_pools"], {})

    def test_gemini_native_import_uses_published_base_and_separate_effort(self):
        base = "gemini-4-argon"
        self.snapshot["groups"] = [public_pool(models=(base, base + "-medium"), platform="gemini")]
        self.snapshot["groups"][0]["models"][0]["reasoning_efforts"] = ["medium", "high"]
        self.run_sync()
        source = self.initialize_public_catalog.call_args.args[2][1]
        self.assertEqual(source["models"], [{"name": base, "reasoning_efforts": ["medium", "high"]}])
        self.assertEqual(len(self.snapshot["groups"][0]["models"]), 2)

    def test_new_connection_is_born_expired_then_atomically_paused_before_expiry_clear(self):
        self.run_sync()
        account_writes = [(method, payload) for method, path, payload in self.local.writes
                          if "/accounts" in path]
        self.assertEqual(account_writes[0][0], "POST")
        self.assertEqual(account_writes[0][1]["expires_at"], 1)
        self.assertIs(account_writes[0][1]["auto_pause_on_expired"], True)
        self.assertEqual(account_writes[1], ("PUT", {"status": "inactive", "expires_at": 0}))
        self.assertIsNone(self.local.accounts[0]["expires_at"])
        self.assertEqual(self.local.accounts[0]["status"], "inactive")

    def test_failed_initial_pause_reuses_the_expired_account_on_retry(self):
        call = self.local.call

        def fail_pause(method, path, payload=None, idem=None):
            if method == "PUT" and "/accounts/" in path and payload.get("expires_at") == 0:
                raise RuntimeError("PUT account: HTTP 503")
            return call(method, path, payload, idem)

        with patch.object(self.local, "call", side_effect=fail_pause), self.assertRaisesRegex(RuntimeError, "503"):
            self.run_sync()
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertEqual(state["groups"][POOL]["account_id"], self.local.accounts[0]["id"])
        self.assertIs(state["groups"][POOL]["account_initializing"], True)
        self.assertIsNone(state["last_success"])
        self.assertEqual(self.local.accounts[0]["expires_at"], "1970-01-01T00:00:01Z")
        result = self.run_sync()
        self.assertEqual(len(self.local.accounts), 1)
        self.assertEqual(result["changes"]["new_pools"], [POOL])
        self.assertEqual(sum(method == "POST" and path.endswith("/accounts")
                             for method, path, _ in self.local.writes), 1)
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.assertIsNone(self.local.accounts[0]["expires_at"])
        self.assertNotIn("account_initializing", json.loads((self.target / sync.STATE).read_text())["groups"][POOL])

    def test_account_created_before_response_failure_is_reused_by_its_managed_name(self):
        call = self.local.call

        def fail_response(method, path, payload=None, idem=None):
            response = call(method, path, payload, idem)
            if method == "POST" and path.endswith("/accounts"):
                raise RuntimeError("connection dropped after commit")
            return response

        with patch.object(self.local, "call", side_effect=fail_response), self.assertRaisesRegex(RuntimeError, "dropped"):
            self.run_sync()
        self.assertEqual(self.local.accounts[0]["expires_at"], "1970-01-01T00:00:01Z")
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertIsNone(state["groups"][POOL]["account_id"])
        self.assertIs(state["groups"][POOL]["account_initializing"], True)
        self.run_sync()
        self.assertEqual(len(self.local.accounts), 1)
        self.assertEqual(sum(method == "POST" and path.endswith("/accounts")
                             for method, path, _ in self.local.writes), 1)
        self.assertEqual(self.local.accounts[0]["status"], "inactive")

    def test_committed_initial_pause_with_lost_response_can_recover_after_local_pricing(self):
        call = self.local.call

        def fail_response(method, path, payload=None, idem=None):
            response = call(method, path, payload, idem)
            if method == "PUT" and "/accounts/" in path and payload.get("expires_at") == 0:
                raise RuntimeError("connection dropped after pause commit")
            return response

        with patch.object(self.local, "call", side_effect=fail_response), self.assertRaisesRegex(RuntimeError, "dropped"):
            self.run_sync()
        account = self.local.accounts[0]
        self.assertEqual(account["status"], "inactive")
        self.assertIsNone(account["expires_at"])
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertIs(state["groups"][POOL]["account_initializing"], True)
        self.run_sync()
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertEqual(state["groups"][POOL]["account_disabled_at"], account["updated_at"])
        self.activate_locally()
        self.run_sync()
        self.assertEqual(account["status"], "active")
        self.assertEqual(len(self.local.accounts), 1)
        self.assertEqual(sum(method == "POST" and path.endswith("/accounts")
                             for method, path, _ in self.local.writes), 1)

    def test_initialization_does_not_clear_an_expiry_changed_by_the_operator(self):
        call = self.local.call

        def fail_pause(method, path, payload=None, idem=None):
            if method == "PUT" and "/accounts/" in path and payload.get("expires_at") == 0:
                raise RuntimeError("PUT account: HTTP 503")
            return call(method, path, payload, idem)

        with patch.object(self.local, "call", side_effect=fail_pause), self.assertRaises(RuntimeError):
            self.run_sync()
        self.local.accounts[0]["expires_at"] = "2028-01-01T00:00:00Z"
        self.local.writes.clear()
        with self.assertRaisesRegex(ValueError, "临时过期时间已被修改"):
            self.run_sync()
        self.assertEqual(self.local.accounts[0]["expires_at"], "2028-01-01T00:00:00Z")
        self.assertTrue(all("expires_at" not in payload for _, _, payload in self.local.writes))

    def test_automatic_selection_reports_model_removal_and_clears_removed_pool_catalog(self):
        self.auto_select()
        self.snapshot["groups"] = [public_pool(models=("model-a", "model-b")), public_pool(SECOND)]
        self.keys["keys"].append(model_key(SECOND, SECOND_KEY))
        self.run_remote_sync(all_authorized=True)
        group = self.activate_locally()
        second = self.local.groups[1]
        second.update(status="active", model_pricing=copy.deepcopy(group["model_pricing"]))
        self.run_remote_sync()
        self.snapshot["groups"] = [public_pool()]
        self.keys["keys"] = [model_key()]
        self.initialize_public_catalog.reset_mock()
        result, remote = self.run_remote_sync()
        self.assertEqual(result["changes"]["removed_pools"], [SECOND])
        self.assertEqual(result["changes"]["stopped_pools"], [SECOND])
        self.assertEqual(result["changes"]["models_removed"], [{"group_id": POOL, "models": ["model-b"]}])
        self.assertEqual(self.initialize_public_catalog.call_args.args[2], {
            group["id"]: public_pool(), second["id"]: None,
        })
        self.assertEqual((second["status"], self.local.accounts[1]["status"]), ("inactive", "inactive"))
        self.assertEqual(len(self.local.accounts), 2)
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": [POOL]})

    def test_complete_empty_catalog_stops_all_managed_pools_and_clears_their_directory(self):
        self.auto_select()
        self.run_remote_sync(all_authorized=True)
        group = self.activate_locally()
        self.run_remote_sync()
        self.snapshot["groups"] = []
        self.initialize_public_catalog.reset_mock()
        result, remote = self.run_remote_sync()
        self.assertEqual(result["selected_groups"], [])
        self.assertEqual(result["selection_mode"], "all_authorized")
        self.assertEqual(result["changes"]["removed_pools"], [POOL])
        self.assertEqual(result["changes"]["stopped_pools"], [POOL])
        self.assertEqual((group["status"], self.local.accounts[0]["status"]), ("inactive", "inactive"))
        self.assertEqual(self.initialize_public_catalog.call_args.args[2], {group["id"]: None})
        self.assertEqual([call.args for call in remote.call.call_args_list],
                         [("GET", sync.CAPABILITY_CATALOG_ROUTE), ("GET", sync.REFERENCE_PRICES_ROUTE + "?currency=CNY")])
        self.assertEqual(len(self.local.accounts), 1)

    def test_automatic_exclusion_stops_only_excluded_pool_before_upstream_failure(self):
        self.auto_select()
        self.snapshot["groups"].append(public_pool(SECOND))
        self.keys["keys"].append(model_key(SECOND, SECOND_KEY))
        self.run_remote_sync(all_authorized=True)
        group = self.activate_locally()
        second = self.local.groups[1]
        second.update(status="active", model_pricing=copy.deepcopy(group["model_pricing"]))
        self.run_remote_sync()
        previous = json.loads((self.target / sync.STATE).read_text())
        self.auto_select(SECOND)
        remote = Mock()
        remote.call.side_effect = RuntimeError("GET catalog: HTTP 503")
        with patch.object(sync, "relay_client", return_value=remote), self.assertRaisesRegex(RuntimeError, "503"):
            sync.synchronize(self.target, self.local)
        self.assertEqual((group["status"], self.local.accounts[0]["status"]), ("active", "active"))
        self.assertEqual((second["status"], self.local.accounts[1]["status"]), ("inactive", "inactive"))
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertEqual(state["last_success"], previous["last_success"])
        self.assertEqual(state["last_changes"], previous["last_changes"])
        self.assertEqual(state["upstream_observed"], previous["upstream_observed"])

    def test_automatic_selection_partial_or_failed_upstream_keeps_active_configuration(self):
        self.auto_select()
        self.run_remote_sync(all_authorized=True)
        self.activate_locally()
        self.run_remote_sync()
        saved = (self.target / sync.STATE).read_bytes()
        configuration = copy.deepcopy((self.local.groups, self.local.accounts))
        invalid_catalog = {**self.snapshot, "complete": False, "groups": []}
        invalid_prices = {**reference_prices(self.snapshot), "complete": False, "groups": []}
        failures = [
            [invalid_catalog],
            [self.snapshot, invalid_prices],
            RuntimeError("GET catalog: HTTP 503"),
            [self.snapshot, reference_prices(self.snapshot), RuntimeError("POST reconcile: HTTP 403")],
        ]
        self.local.writes.clear()
        for responses in failures:
            with self.subTest(responses=responses):
                remote = Mock()
                remote.call.side_effect = responses
                with patch.object(sync, "relay_client", return_value=remote), \
                        self.assertRaises((ValueError, RuntimeError)):
                    sync.synchronize(self.target, self.local)
                self.assertEqual((self.local.groups, self.local.accounts), configuration)
                self.assertEqual((self.target / sync.STATE).read_bytes(), saved)
                self.assertEqual(self.local.writes, [])

    def test_automatic_selection_rejects_mixed_modes_and_duplicate_exclusions(self):
        for selection in (
            {"mode": "all_authorized", "enabled": [], "excluded": []},
            {"mode": "all_authorized"},
            {"mode": "all_authorized", "excluded": [POOL, POOL]},
        ):
            with self.subTest(selection=selection):
                (self.target / sync.SELECTION).write_text(json.dumps(selection))
                with self.assertRaises(ValueError):
                    sync.prepare_snapshot(self.target, self.snapshot)

    def test_v1_response_is_rejected_before_reconciling_or_writing(self):
        self.authorize_fixture()
        remote = Mock()
        remote.call.return_value = {**self.snapshot, "schema_version": 1, "currency": "USD"}
        with patch.object(sync, "Client", return_value=remote), \
                patch.object(sync, "bound_local_client", return_value=self.local) as local:
            with self.assertRaisesRegex(ValueError, "v2 公开目录"):
                sync.synchronize(self.target)
        remote.call.assert_called_once_with("GET", sync.CAPABILITY_CATALOG_ROUTE)
        local.assert_called_once_with(self.target)
        self.assertEqual(self.local.writes, [])
        self.assertFalse((self.target / sync.STATE).exists())

    def test_manually_installed_site_needs_no_database_secrets(self):
        self.target.joinpath(".env").write_text("ADMIN_EMAIL=admin@example.invalid\nADMIN_PASSWORD=fixture\n")
        with patch.dict(sync.os.environ, {"CUAI_LOCAL_URL": "http://127.0.0.1:8080"}), \
                patch.object(sync, "Client") as client:
            client.return_value.call.side_effect = [
                {"access_token": "fixture", "refresh_token": "refresh", "expires_in": 3600,
                 "user": {"email": "admin@example.invalid", "role": "admin"}},
                {"required": False},
            ]
            self.assertIs(sync.local_client(self.target), client.return_value)
            self.assertEqual([call.args for call in client.call_args_list],
                             [("http://127.0.0.1:8080",), ("http://127.0.0.1:8080",)])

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
        self.assertNotIn("authorization_id", result)
        self.assertIs(result["authorized"], True)
        saved = self.target / sync.AUTHORIZATION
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
        self.authorize_fixture()
        with patch.object(sync.os, "geteuid", return_value=0), patch.object(sync.shutil, "which", return_value="systemctl"):
            with self.assertRaisesRegex(RuntimeError, "connect 或 once"):
                sync.install_service(self.target, 60)
        self.assertFalse((self.target / ".cuai-sync-runtime").exists())

    def test_fresh_site_defaults_to_no_pool_and_never_reconciles(self):
        self.authorize_fixture()
        (self.target / sync.SELECTION).unlink()
        remote = Mock()
        remote.call.side_effect = [self.snapshot, reference_prices(self.snapshot)]
        with patch.object(sync, "Client", return_value=remote), patch.object(sync, "bound_local_client", return_value=self.local):
            result = sync.synchronize(self.target)
        self.assertEqual([call.args for call in remote.call.call_args_list], [
            ("GET", sync.CAPABILITY_CATALOG_ROUTE), ("GET", sync.REFERENCE_PRICES_ROUTE + "?currency=CNY"),
        ])
        self.assertEqual(result["selected_groups"], [])
        self.assertEqual(result["selection_mode"], "enabled")
        self.assertEqual(self.local.writes, [])
        self.initialize_public_catalog.assert_not_called()

    def test_only_selected_group_is_requested_and_prepared(self):
        self.authorize_fixture()
        self.snapshot["groups"].append(public_pool(SECOND))
        remote = Mock()
        remote.call.side_effect = [self.snapshot, reference_prices(self.snapshot), self.keys]
        with patch.object(sync, "Client", return_value=remote), patch.object(sync, "bound_local_client", return_value=self.local):
            result = sync.synchronize(self.target)
        remote.call.assert_called_with("POST", "/api/v2/relay/keys/reconcile", {"group_ids": [POOL]})
        self.assertEqual(result["waiting_for_local_activation"], [POOL])
        self.assertEqual(len(self.local.groups), 1)
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(len(self.local.accounts), 1)
        self.assertEqual(self.local.accounts[0]["status"], "inactive")

    def test_prepares_hidden_default_and_selected_pool_catalog_inputs_before_model_binding(self):
        self.local.groups.append({"id": 1, "name": "default", "platform": "openai", "status": "active"})

        def initialize(target, groups, managed):
            self.assertEqual(target, self.target)
            self.assertEqual(groups[1]["name"], "default")
            self.assertEqual(groups[1]["status"], "active")
            self.assertEqual(groups[2]["status"], "inactive")
            self.assertEqual(managed, {2: public_pool()})
            self.assertEqual(self.local.accounts, [])
            return {1, 2}

        self.initialize_public_catalog.side_effect = initialize
        result = self.run_sync()
        self.initialize_public_catalog.assert_called_once()
        self.assertEqual(result["waiting_for_local_activation"], [POOL])
        self.assertEqual(result["updated_groups"], 1)

    def test_backfills_existing_managed_pool_without_overwriting_local_prices(self):
        self.run_sync()
        group = self.activate_locally()
        prices = copy.deepcopy(group["model_pricing"])
        self.run_sync()
        self.local.writes.clear()
        self.initialize_public_catalog.reset_mock()
        self.initialize_public_catalog.return_value = {group["id"]}

        result = self.run_sync()

        self.initialize_public_catalog.assert_called_once()
        target, groups, managed = self.initialize_public_catalog.call_args.args
        self.assertEqual(target, self.target)
        self.assertEqual(groups[group["id"]]["status"], "active")
        self.assertEqual(managed, {group["id"]: public_pool()})
        self.assertEqual(result["updated_groups"], 1)
        self.assertEqual(group["model_pricing"], prices)
        self.assertEqual(self.local.writes, [])
        self.assertEqual(len(self.local.accounts), 1)

    def test_domain_like_public_pool_name_is_preserved(self):
        name = "plus.team.高缓降智"
        self.snapshot["groups"][0]["name"] = name

        self.run_sync()

        self.assertEqual(self.local.groups[0]["description"], name)
        _, _, managed = self.initialize_public_catalog.call_args.args
        self.assertEqual(managed[self.local.groups[0]["id"]]["name"], name)
        self.activate_locally()
        self.run_sync()
        self.assertEqual(self.local.groups[0]["description"], name)
        _, _, managed = self.initialize_public_catalog.call_args.args
        self.assertEqual(managed[self.local.groups[0]["id"]]["name"], name)

    def test_invalid_public_pool_labels_fail_before_writes(self):
        for name in (None, "", " ", "pool\nname", "pool\x00name", "x" * 256):
            with self.subTest(name=name):
                self.snapshot["groups"][0]["name"] = name
                with self.assertRaises(ValueError):
                    self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_private_fields_in_public_pool_fail_before_import(self):
        for field in ("supplier_url", "api_key", "pricing"):
            with self.subTest(field=field):
                pool = public_pool()
                pool.update(name="plus.team.高缓降智")
                pool[field] = PRIVATE_FIXTURE_URL
                self.snapshot["groups"] = [pool]
                with self.assertRaises(ValueError) as error:
                    self.run_sync()
                self.assertNotIn(PRIVATE_FIXTURE_URL, str(error.exception))
        self.assertEqual(self.local.writes, [])
        self.initialize_public_catalog.assert_not_called()

    def test_prepares_identity_for_previously_managed_deselected_pool_without_listing_it(self):
        self.run_sync()
        first_group_id = self.local.groups[0]["id"]
        self.snapshot["groups"].append(public_pool(SECOND))
        self.keys["keys"] = [model_key(SECOND, SECOND_KEY)]
        self.select(SECOND)
        self.initialize_public_catalog.reset_mock()

        result = self.run_sync()

        _, groups, managed = self.initialize_public_catalog.call_args.args
        self.assertEqual(result["selected_groups"], [SECOND])
        self.assertEqual(managed, {first_group_id: None, self.local.groups[1]["id"]: public_pool(SECOND)})
        self.assertEqual(groups[first_group_id]["status"], "inactive")

    def test_catalog_failure_stops_before_binding_or_reporting_success(self):
        self.run_sync()
        group = self.activate_locally()
        previous_state = (self.target / sync.STATE).read_bytes()
        previous_accounts = copy.deepcopy(self.local.accounts)
        self.local.writes.clear()
        self.initialize_public_catalog.reset_mock()
        self.initialize_public_catalog.side_effect = RuntimeError("catalog update failed")
        self.snapshot["revision"] = "rev-2"

        with self.assertRaisesRegex(RuntimeError, "catalog update failed"):
            self.run_sync()

        self.initialize_public_catalog.assert_called_once()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(self.local.accounts, previous_accounts)
        self.assertEqual(group["status"], "active")
        self.assertEqual((self.target / sync.STATE).read_bytes(), previous_state)

    def test_price_and_activation_are_local_and_new_models_need_a_local_price(self):
        run = self.run_sync()
        self.assertEqual(run["waiting_for_local_activation"], [POOL])
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(len(self.local.accounts), 1)
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        group = self.activate_locally()
        own_prices = copy.deepcopy(group["model_pricing"])
        self.snapshot["groups"][0] = public_pool(models=("model-a", "model-b"))
        added = self.run_sync()
        self.assertEqual(added["changes"]["models_added"], [{"group_id": POOL, "models": ["model-b"]}])
        self.assertEqual(group["model_allowlist"], {"enabled": True, "models": ["model-a"]})
        self.assertEqual(group["model_pricing"], own_prices)
        self.assertEqual((group["rate_multiplier"], group["basis_ratio"], group["daily_limit_usd"]), (1.8, 1.2, 9))
        self.assertEqual(self.local.accounts[0]["credentials"], {"base_url": sync.BASE, "api_key": MODEL_KEY})
        self.assertEqual(self.local.accounts[0]["extra"]["cuai_models"], ["model-a"])
        self.assertNotIn("model_pricing", json.dumps(self.local.writes))
        self.assertNotIn("/pricing", json.dumps(self.local.writes))
        self.local.writes.clear()
        self.assertEqual(self.run_sync()["updated_groups"], 0)
        self.assertEqual(self.local.writes, [])

    def test_deselection_disables_managed_pool_and_preserves_price_for_reselection(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        account = self.local.accounts[0]
        self.select()
        self.run_sync()
        self.assertEqual((group["status"], account["status"]), ("inactive", "inactive"))
        self.assertEqual(group["model_pricing"][0]["input_price"], .00003)
        self.select(POOL)
        self.run_sync()
        self.assertEqual((group["status"], account["status"]), ("active", "active"))
        self.assertEqual((group["rate_multiplier"], group["basis_ratio"], group["daily_limit_usd"]), (1.8, 1.2, 9))
        self.assertEqual(len(self.local.accounts), 1)

    def test_manual_disable_is_not_restored(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        account = self.local.accounts[0]
        group["status"] = account["status"] = "inactive"
        self.select()
        self.run_sync()
        self.select(POOL)
        self.run_sync()
        self.assertEqual((group["status"], account["status"]), ("inactive", "inactive"))

    def test_manual_toggle_after_automatic_stop_clears_restore_authority(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        self.select()
        self.run_sync()
        route = f"/api/v1/admin/groups/{group['id']}"
        self.local.call("PUT", route, {"status": "active"})
        self.local.call("PUT", route, {"status": "inactive"})
        self.select(POOL)
        self.run_sync()
        self.assertEqual(group["status"], "inactive")
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertNotIn("group_disabled_at", state["groups"][POOL])

    def test_manually_disabled_connection_is_not_restored_after_reselection(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        account = self.local.accounts[0]
        self.select()
        self.run_sync()
        path = f"/api/v1/admin/accounts/{account['id']}"
        self.local.call("PUT", path, {"status": "active"})
        self.local.call("PUT", path, {"status": "inactive"})
        self.select(POOL)
        result = self.run_sync()
        self.assertEqual((group["status"], account["status"]), ("inactive", "inactive"))
        self.assertEqual(result["waiting_for_local_activation"], [POOL])

    def test_deselection_stops_local_pool_even_when_cuai_is_unavailable(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        previous = json.loads((self.target / sync.STATE).read_text())["last_success"]
        self.select()
        remote = Mock()
        remote.call.side_effect = RuntimeError("GET catalog: HTTP 503")
        with patch.object(sync, "relay_client", return_value=remote):
            with self.assertRaisesRegex(RuntimeError, "503"):
                sync.synchronize(self.target, self.local)
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertEqual(state["last_success"], previous)
        self.assertEqual(state["groups"][POOL]["group_disabled_at"], group["updated_at"])

    def test_deselection_does_not_stop_a_connection_reassigned_to_another_pool(self):
        self.snapshot["groups"].append(public_pool(SECOND))
        self.keys["keys"].append(model_key(SECOND, SECOND_KEY))
        self.select(POOL, SECOND)
        self.run_sync()
        group = self.activate_locally()
        second = self.local.groups[1]
        second.update(status="active", model_pricing=copy.deepcopy(group["model_pricing"]))
        self.run_sync()
        account = self.local.accounts[0]
        another = self.local.call("POST", "/api/v1/admin/groups",
                                  {"name": "local", "platform": "openai"})
        self.local.call("PUT", f"/api/v1/admin/accounts/{account['id']}", {"group_ids": [another["id"]]})
        self.select()
        with self.assertRaisesRegex(ValueError, "绑定发生变更"):
            self.run_sync()
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(account["status"], "active")
        self.assertEqual(self.local.groups[-1]["status"], "active")
        self.assertEqual(second["status"], "inactive")
        self.assertEqual(self.local.accounts[1]["status"], "inactive")

    def test_removed_eligible_model_stops_group_and_preserves_prices(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        self.snapshot["groups"][0] = public_pool(models=("model-b",))
        self.run_sync()
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.assertEqual(group["model_pricing"][0]["models"], ["model-a"])
        self.snapshot["groups"][0] = public_pool()
        self.run_sync()
        self.assertEqual(group["status"], "active")

    def test_incomplete_snapshot_and_removed_selection_file_preserve_active_pool(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        self.local.writes.clear()
        self.snapshot["complete"] = False
        with self.assertRaises(ValueError):
            self.run_sync()
        self.snapshot["complete"] = True
        (self.target / sync.SELECTION).unlink()
        with self.assertRaisesRegex(ValueError, "使用空列表"):
            self.run_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(group["status"], "active")

    def test_deleted_or_expired_key_stops_selected_pool(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        self.initialize_public_catalog.reset_mock()
        self.keys["keys"][0]["expires_at"] = "2025-01-01T00:00:00.123456789Z"
        self.run_sync()
        self.assertEqual((group["status"], self.local.accounts[0]["status"]), ("inactive", "inactive"))
        self.initialize_public_catalog.assert_called_once()
        self.assertEqual(self.initialize_public_catalog.call_args.args[2], {group["id"]: None})

    def test_unselected_key_and_other_account_are_rejected_before_writes(self):
        self.keys["keys"].append(model_key(SECOND, SECOND_KEY))
        with self.assertRaisesRegex(ValueError, "未经本站选择"):
            self.run_sync()
        self.keys = {"user_id": 77, "keys": [model_key()]}
        with self.assertRaisesRegex(ValueError, "账号"):
            self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_price_or_supplier_fields_in_public_catalog_fail_closed(self):
        model = self.snapshot["groups"][0]["models"][0]
        model["pricing"] = {"supplier_url": PRIVATE_FIXTURE_URL}
        with self.assertRaises(ValueError) as error:
            self.run_sync()
        self.assertNotIn(PRIVATE_FIXTURE_URL, str(error.exception))
        del model["pricing"]
        model["name"] = "vendor.example.invalid"
        with self.assertRaises(ValueError) as error:
            self.run_sync()
        self.assertNotIn("vendor.example.invalid", str(error.exception))
        self.assertEqual(self.local.writes, [])

    def test_exact_duplicate_in_public_catalog_fails_closed(self):
        self.snapshot["groups"][0] = public_pool(models=("Model-A", "model-a", "model-a"))
        with self.assertRaisesRegex(ValueError, "模型名无效或重复"):
            self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_numeric_legacy_state_stops_before_reassignment(self):
        (self.target / sync.STATE).write_text(json.dumps({"user_id": 42, "groups": {"7": {}}}))
        with self.assertRaisesRegex(ValueError, "旧号池使用数字 ID"):
            self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_public_legacy_state_discards_obsolete_cost_metadata_and_preserves_local_cards(self):
        self.run_sync()
        group = self.activate_locally()
        self.run_sync()
        extra = self.local.accounts[0]["extra"]
        extra.update(cuai_upstream_cost_pricing=["old"], cuai_upstream_cost_metadata={"old": 1}, operator_note="keep")
        self.run_sync()
        self.assertEqual(self.local.accounts[0]["extra"]["operator_note"], "keep")
        self.assertNotIn("cuai_upstream_cost_pricing", self.local.accounts[0]["extra"])
        self.assertNotIn("cuai_upstream_cost_metadata", self.local.accounts[0]["extra"])
        self.assertEqual(group["model_pricing"][0]["input_price"], .00003)
        state = self.target / sync.STATE
        self.assertNotIn(MODEL_KEY, state.read_text())
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)

    def test_usage_maps_only_real_charges_with_no_supplier_or_price_fields(self):
        self.authorize_fixture()
        remote = Mock()
        record = {"request_id": "client:req_17", "created_at": "2026-12-03T17:30:00Z", "actual_cost": .002}
        withheld = {"request_id": "", "created_at": "2026-12-03T17:31:00Z", "actual_cost": .003}
        remote.call.return_value = {"currency": "CNY", "data": [
            {**record, "source_url": PRIVATE_FIXTURE_URL, "unit_prices": {"input_price": .003}},
            withheld,
        ], "page": 2, "total": 26}
        with patch.object(sync, "Client", return_value=remote), \
                patch.object(sync, "bound_local_client", return_value=self.local):
            self.assertEqual(sync.usage(self.target, POOL, "client:req_17", 2),
                             {"currency": "CNY", "data": [record, withheld], "page": 2, "total": 26})
        remote.call.assert_called_once_with("GET", f"{sync.USAGE_ROUTE}?group_id={POOL}&page=2&currency=CNY&request_id=client%3Areq_17")

    def test_usage_adds_only_validated_cache_counts_when_requested(self):
        self.authorize_fixture()
        remote = Mock()
        row = {"request_id": "client:req_17", "created_at": "2026-12-03T17:30:00Z", "actual_cost": .002,
               "cache_read_tokens": 1024, "cache_creation_tokens": 0}
        remote.call.return_value = {
            "currency": "CNY", "data": [{**row, "source_url": PRIVATE_FIXTURE_URL, "output_tokens": 16}],
            "includes_cache_token_counts": True, "page": 1,
        }
        with patch.object(sync, "Client", return_value=remote), \
                patch.object(sync, "bound_local_client", return_value=self.local):
            self.assertEqual(sync.usage(self.target, POOL, "client:req_17", include_token_counts=True), {
                "currency": "CNY", "data": [row], "page": 1, "includes_cache_token_counts": True,
            })
            remote.call.assert_called_once_with(
                "GET", f"{sync.USAGE_ROUTE}?group_id={POOL}&page=1&currency=CNY&request_id=client%3Areq_17&include_token_counts=true")
            self.assertEqual(sync.usage(self.target, POOL), {
                "currency": "CNY", "data": [{key: row[key] for key in ("request_id", "created_at", "actual_cost")}],
                "page": 1,
            })

    def test_usage_cache_counts_require_server_confirmation_and_both_row_counts(self):
        self.authorize_fixture()
        remote = Mock()
        result = {"currency": "CNY", "data": []}
        with patch.object(sync, "Client", return_value=remote), \
                patch.object(sync, "bound_local_client", return_value=self.local):
            remote.call.return_value = result
            with self.assertRaisesRegex(ValueError, "未确认"):
                sync.usage(self.target, POOL, include_token_counts=True)
            result["includes_cache_token_counts"] = True
            self.assertEqual(sync.usage(self.target, POOL, include_token_counts=True), result)
            row = {"request_id": "client:req_17", "created_at": "2026-12-03T17:30:00Z", "actual_cost": .002,
                   "cache_read_tokens": 0}
            result["data"].append(row)
            with self.assertRaisesRegex(ValueError, "计数无效"):
                sync.usage(self.target, POOL, include_token_counts=True)
            for invalid in (True, -1, "0"):
                row["cache_creation_tokens"] = invalid
                with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "计数无效"):
                    sync.usage(self.target, POOL, include_token_counts=True)


if __name__ == "__main__":
    unittest.main()
