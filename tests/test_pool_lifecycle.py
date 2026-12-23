import copy
import contextlib
import io
import json
from unittest import TestCase
from unittest.mock import Mock, patch

import test_sync as fixtures
from test_sync import (
    POOL,
    SECOND,
    SECOND_KEY,
    THIRD,
    THIRD_KEY,
    model_key,
    public_pool,
    reference_prices,
    sync,
)


class PoolLifecycleTests(TestCase):
    # Reuse the fixture without inheriting and rerunning every SyncTests test.
    setUp = fixtures.SyncTests.setUp
    select = fixtures.SyncTests.select
    auto_select = fixtures.SyncTests.auto_select
    run_remote_sync = fixtures.SyncTests.run_remote_sync
    activate_locally = fixtures.SyncTests.activate_locally

    def prepare_active_pool(self):
        self.auto_select()
        self.run_remote_sync(all_authorized=True)
        group = self.activate_locally()
        self.run_remote_sync()
        account = self.local.accounts[0]
        self.saved_prices = copy.deepcopy(group["model_pricing"])
        self.saved_multipliers = (group["rate_multiplier"], group["basis_ratio"])
        self.customer_balances = {73: "123.45"}
        self.historical_usage = [{"id": 9001, "group_id": group["id"], "actual_cost": "0.25"}]
        self.saved_ledger = copy.deepcopy((self.customer_balances, self.historical_usage))
        self.initial_counts = (len(self.local.groups), len(self.local.accounts))
        return group, account

    def assert_local_data_preserved(self, group):
        self.assertEqual(group["model_pricing"], self.saved_prices)
        self.assertEqual((group["rate_multiplier"], group["basis_ratio"]), self.saved_multipliers)
        self.assertEqual((self.customer_balances, self.historical_usage), self.saved_ledger)
        self.assertEqual((len(self.local.groups), len(self.local.accounts)), self.initial_counts)
        # The fixture ledger is a sentinel; a real ledger is outside this unit
        # test. Reject calls that could mutate customer balances or history.
        for method, path, _ in self.local.writes:
            self.assertNotEqual(method, "DELETE")
            self.assertFalse(any(part in path for part in ("/users", "/balance", "/usage", "/billing")))

    def assert_stopped_and_empty(self, group, account):
        self.assertEqual((group["status"], account["status"]), ("inactive", "inactive"))
        self.assertIs(group["model_allowlist"]["enabled"], False)
        self.assertEqual(group["model_allowlist"].get("models") or [], [])
        self.assertEqual(account["extra"]["cuai_models"], [])
        self.assert_local_data_preserved(group)

    def test_withdrawn_pool_clears_routes_and_is_idempotent(self):
        group, account = self.prepare_active_pool()
        self.snapshot["groups"] = []
        result, _ = self.run_remote_sync()
        self.assert_stopped_and_empty(group, account)
        self.assertEqual(result["changes"]["removed_pools"], [POOL])
        self.assertEqual(result["changes"]["stopped_pools"], [POOL])
        self.assertEqual(self.initialize_public_catalog.call_args.args[2], {group["id"]: None})
        self.local.writes.clear()
        repeated, _ = self.run_remote_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(repeated["updated_groups"], 0)
        self.assertEqual(repeated["changes"]["removed_pools"], [])
        self.assertEqual(repeated["changes"]["stopped_pools"], [])
        self.assert_stopped_and_empty(group, account)

    def test_customer_catalog_discovers_gemini_then_rejects_legacy_omission(self):
        group, account = self.prepare_active_pool()
        self.snapshot.update(catalog_view="customer", capabilities_revision="caps-1")
        self.snapshot["groups"].append(public_pool(SECOND, name="Public Gemini", platform="gemini"))
        review, remote = self.run_remote_sync()
        self.assertEqual(review["pending_pools"][SECOND]["name"], "Public Gemini")
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": [POOL]})
        self.keys["keys"].append(model_key(SECOND, SECOND_KEY))
        result, remote = self.run_remote_sync(accept=SECOND)
        self.assertIn("catalog_view=customer", remote.call.call_args_list[0].args[1])
        self.assertEqual(result["catalog_view"], "customer")
        self.assertEqual(self.local.groups[1]["platform"], "gemini")
        self.assertEqual(self.local.accounts[1]["platform"], "gemini")
        self.assertEqual(result["waiting_for_local_activation"], [SECOND])
        self.local.writes.clear()
        self.snapshot["groups"] = []
        del self.snapshot["catalog_view"]
        with self.assertRaisesRegex(RuntimeError, "旧版目录"):
            self.run_remote_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual((group["status"], account["status"]), ("active", "active"))
        self.snapshot["catalog_view"] = "customer"
        result, _ = self.run_remote_sync()
        self.assertEqual(result["changes"]["removed_pools"], sorted([POOL, SECOND]))
        self.assertEqual((group["status"], account["status"]), ("inactive", "inactive"))

    def test_legacy_catalog_is_identified_and_unverified_source_rejected(self):
        self.auto_select()
        result, _ = self.run_remote_sync()
        self.assertEqual(result["catalog_view"], "legacy")
        self.local.writes.clear()
        for view in ("internal", "customer"):
            self.snapshot["catalog_view"] = view
            with self.assertRaisesRegex(ValueError, "目录来源"):
                self.run_remote_sync()
        self.assertEqual(self.local.writes, [])

    def test_first_auto_catalog_waits_before_keys_and_skip_survives_restart(self):
        self.auto_select()
        self.snapshot["groups"].append(public_pool(SECOND, name="Second pool"))
        for _ in range(2):
            result, remote = self.run_remote_sync()
            self.assertEqual(set(result["pending_pools"]), {POOL, SECOND})
            self.assertEqual(result["unavailable_selected_groups"], [])
            self.assertFalse(any(c.args[0] == "POST" for c in remote.call.call_args_list))
            self.assertFalse(self.local.writes)
        result, _ = self.run_remote_sync(decline=SECOND)
        self.assertEqual(set(result["pending_pools"]), {POOL})
        result, remote = self.run_remote_sync(accept=POOL)
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": [POOL]})
        self.assertEqual(result["waiting_for_local_activation"], [POOL])
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(self.run_remote_sync()[0]["pending_pools"], {})
        self.assertEqual(json.loads((self.target / sync.SELECTION).read_text())["excluded"], [SECOND])

    def test_deleted_key_stays_stopped_until_owner_confirms_even_after_reauthorization(self):
        group, account = self.prepare_active_pool()
        self.keys["keys"] = [{"group_id": POOL, "status": "deleted", "expires_at": None}]
        result, _ = self.run_remote_sync()
        self.assertEqual(result["pending_pools"][POOL]["reason"], "deleted")
        self.assert_stopped_and_empty(group, account)
        self.assertEqual(self.run_remote_sync(accept=POOL)[0]["pending_pools"][POOL]["reason"], "deleted")
        self.keys["keys"] = [model_key(POOL, SECOND_KEY)]
        repeat, remote = self.run_remote_sync()
        self.assertFalse(any(c.args[0] == "POST" for c in remote.call.call_args_list))
        self.assert_stopped_and_empty(group, account)
        self.assertEqual(repeat["pending_pools"][POOL]["reason"], "deleted")
        result, _ = self.run_remote_sync(accept=POOL)
        self.assertEqual(result["pending_pools"], {})
        self.assertEqual(account["credentials"]["api_key"], SECOND_KEY)
        self.assertNotIn(SECOND_KEY, json.dumps(result))
        self.assert_local_data_preserved(group)

    def test_review_retains_rename_settings_and_capability_notices_after_quiet_cycle(self):
        group, _ = self.prepare_active_pool()
        self.snapshot["groups"][0].update(name="New name", allow_image_generation=True)
        self.snapshot["groups"][0]["models"][0]["context_window"] = 128000
        result, _ = self.run_remote_sync()
        self.assertFalse(result["pending_pools"])
        self.assertTrue(group["allow_image_generation"])
        self.assertEqual(group["description"], "New name")
        self.assert_local_data_preserved(group)
        repeat, _ = self.run_remote_sync()
        self.assertFalse(any(repeat["changes"].values()))
        output = io.StringIO()
        with patch.object(sync.sys, "argv", ["sync.py", "review", "--target", str(self.target)]), \
                contextlib.redirect_stdout(output):
            self.assertEqual(sync.main(), 0)
        changes = json.loads(output.getvalue())["last_changes"]
        self.assertEqual(changes["renamed_pools"][0]["to"], "New name")
        self.assertEqual(changes["settings_changed"][0]["fields"], ["allow_image_generation"])
        self.assertEqual(changes["capabilities_changed"][0]["models"], ["model-a"])
        self.assertNotIn(fixtures.MODEL_KEY, output.getvalue())
        self.assertNotIn("credentials", output.getvalue())

    def test_stale_decision_cannot_create_key_for_withdrawn_pool(self):
        self.auto_select()
        self.run_remote_sync()
        self.snapshot["groups"] = []
        with self.assertRaisesRegex(ValueError, "已撤回"):
            self.run_remote_sync(accept=POOL)
        self.assertFalse(self.local.writes)
        self.assertEqual(self.run_remote_sync()[0]["pending_pools"], {})
        with self.assertRaisesRegex(ValueError, "review"):
            self.run_remote_sync(accept=POOL)

    def test_removing_last_model_clears_routes_and_is_idempotent(self):
        group, account = self.prepare_active_pool()
        self.snapshot["groups"] = [public_pool(models=())]
        result, _ = self.run_remote_sync()
        self.assert_stopped_and_empty(group, account)
        self.assertEqual(result["changes"]["models_removed"], [
            {"group_id": POOL, "models": ["model-a"]},
        ])
        self.local.writes.clear()
        repeated, _ = self.run_remote_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(repeated["updated_groups"], 0)
        self.assertEqual(repeated["changes"]["models_removed"], [])

    def test_inactive_key_clears_routes_and_is_idempotent(self):
        group, account = self.prepare_active_pool()
        self.keys["keys"][0]["status"] = "inactive"
        result, _ = self.run_remote_sync()
        self.assert_stopped_and_empty(group, account)
        self.assertEqual(result["unavailable_selected_groups"], [POOL])
        self.local.writes.clear()
        repeated, _ = self.run_remote_sync()
        self.assertEqual(self.local.writes, [])
        self.assertEqual(repeated["updated_groups"], 0)
        self.assert_stopped_and_empty(group, account)

    def test_withdrawal_uses_runtime_valid_empty_allowlist_and_accepts_null_models(self):
        group, account = self.prepare_active_pool()
        original = self.local.call

        def runtime_call(method, path, payload=None, idem=None):
            if method == "PATCH" and path == sync.LOCAL_ROUTING_ROUTE:
                allowlist = payload.get("model_allowlist")
                if allowlist and allowlist.get("enabled") and not allowlist.get("models"):
                    raise RuntimeError("400 INVALID_MODEL_ALLOWLIST")
                if allowlist and not allowlist.get("models"):
                    self.assertEqual(group["status"], "inactive")
            result = original(method, path, payload, idem)
            if method == "PATCH" and path == sync.LOCAL_ROUTING_ROUTE and "model_allowlist" in payload:
                saved = group["model_allowlist"]
                if not saved.get("models"):
                    # Runtime 2.2 normalizes disabled empty lists to null.
                    saved["models"] = None
            return result

        self.local.call = runtime_call
        self.snapshot["groups"] = []
        self.run_remote_sync()
        self.assert_stopped_and_empty(group, account)
        self.local.writes.clear()
        self.run_remote_sync()
        self.assertEqual(self.local.writes, [])
        self.snapshot["groups"] = [public_pool()]
        notice, calls = self.run_remote_sync()
        self.assertEqual(notice["pending_pools"][POOL]["reason"], "reopened")
        self.assertFalse(any(c.args[0] == "POST" for c in calls.call.call_args_list))
        self.run_remote_sync(accept=POOL)
        self.assertEqual((group["status"], account["status"]), ("active", "active"))
        self.assertEqual(group["model_allowlist"]["models"], ["model-a"])

    def test_reappearing_pool_restores_automatic_state_without_duplicate_resources(self):
        group, account = self.prepare_active_pool()
        self.snapshot["groups"] = []
        self.run_remote_sync()
        self.assert_stopped_and_empty(group, account)
        self.snapshot["groups"] = [public_pool()]
        notice, calls = self.run_remote_sync()
        self.assertEqual(notice["pending_pools"][POOL]["reason"], "reopened")
        self.assertFalse(any(c.args[0] == "POST" for c in calls.call.call_args_list))
        result, _ = self.run_remote_sync(accept=POOL)
        self.assertEqual((group["status"], account["status"]), ("active", "active"))
        self.assertEqual(group["model_allowlist"], {"enabled": True, "models": ["model-a"]})
        self.assertEqual(account["extra"]["cuai_models"], ["model-a"])
        self.assertEqual(result["waiting_for_local_activation"], [])
        self.assert_local_data_preserved(group)

    def test_renamed_pool_returns_with_changed_settings_after_legacy_withdrawal(self):
        group, account = self.prepare_active_pool()
        self.snapshot["groups"] = []
        self.run_remote_sync()
        state_file = self.target / sync.STATE
        state = json.loads(state_file.read_text())
        state["groups"][POOL].pop("source_name", None)
        sync.save_private(state_file, state)
        self.snapshot["groups"] = [public_pool(name="Claude cursor", allow_image_generation=True)]
        notice, calls = self.run_remote_sync()
        self.assertEqual(notice["pending_pools"][POOL]["reason"], "reopened")
        self.assertFalse(any(c.args[0] == "POST" for c in calls.call.call_args_list))
        result, _ = self.run_remote_sync(accept=POOL)
        self.assertEqual(result["waiting_for_local_activation"], [])
        self.assertEqual((group["status"], account["status"]), ("active", "active"))
        self.assertEqual(group["description"], "Claude cursor")
        self.assertTrue(group["allow_image_generation"])
        self.assert_local_data_preserved(group)
        self.local.writes.clear()
        self.run_remote_sync()
        self.assertEqual(self.local.writes, [])

    def test_renaming_does_not_reactivate_locally_edited_group(self):
        group, _ = self.prepare_active_pool()
        self.snapshot["groups"] = []
        self.run_remote_sync()
        self.local.call("PUT", f"/api/v1/admin/groups/{group['id']}", {"description": "Local label"})
        self.snapshot["groups"] = [public_pool(name="Claude cursor", allow_image_generation=True)]
        notice, calls = self.run_remote_sync()
        self.assertEqual(notice["pending_pools"][POOL]["reason"], "reopened")
        self.assertFalse(any(c.args[0] == "POST" for c in calls.call.call_args_list))
        result, _ = self.run_remote_sync(accept=POOL)
        self.assertEqual(result["waiting_for_local_activation"], [POOL])
        self.assertEqual((group["status"], group["description"]), ("inactive", "Local label"))
        self.assert_local_data_preserved(group)

    def test_manual_disable_survives_withdrawal_and_reappearance(self):
        for disabled in ("group", "account", "both"):
            with self.subTest(disabled=disabled):
                # Give each case its own mapping, timestamps and state file.
                fixture = type(self)("test_manual_disable_survives_withdrawal_and_reappearance")
                fixture.setUp()
                try:
                    group, account = fixture.prepare_active_pool()
                    if disabled in ("group", "both"):
                        fixture.local.call("PUT", f"/api/v1/admin/groups/{group['id']}",
                                           {"status": "inactive"})
                    if disabled in ("account", "both"):
                        fixture.local.call("PUT", f"/api/v1/admin/accounts/{account['id']}",
                                           {"status": "inactive"})
                    fixture.snapshot["groups"] = []
                    fixture.run_remote_sync()
                    fixture.assert_stopped_and_empty(group, account)
                    fixture.snapshot["groups"] = [public_pool()]
                    notice, calls = fixture.run_remote_sync()
                    self.assertEqual(notice["pending_pools"][POOL]["reason"], "reopened")
                    self.assertFalse(any(c.args[0] == "POST" for c in calls.call.call_args_list))
                    result, _ = fixture.run_remote_sync(accept=POOL)
                    self.assertEqual(group["status"], "inactive")
                    if disabled in ("account", "both"):
                        self.assertEqual(account["status"], "inactive")
                    self.assertEqual(result["waiting_for_local_activation"], [POOL])
                    fixture.assert_local_data_preserved(group)
                finally:
                    fixture.doCleanups()

    def run_follow_all(self):
        remote = Mock()
        remote.call.side_effect = [self.snapshot, reference_prices(self.snapshot), self.keys]
        with patch.object(sync, "relay_client", return_value=remote):
            return sync.synchronize(self.target, self.local, all_authorized=True), remote

    def test_follow_all_converts_enabled_under_lock_and_preserves_price_modes(self):
        self.snapshot["groups"].append(public_pool(SECOND))
        self.keys["keys"].append(model_key(SECOND, SECOND_KEY))
        modes = {POOL: "manual", SECOND: "manual"}
        (self.target / sync.SELECTION).write_text(json.dumps({
            "enabled": [POOL], "price_modes": modes,
        }))
        original_save = sync.save_private
        selection_writes = []

        def save_under_lock(path, value):
            if path == self.target / sync.SELECTION:
                with (self.target / ".cuai-sync.lock").open("a") as probe:
                    with self.assertRaises(BlockingIOError):
                        sync.fcntl.flock(probe, sync.fcntl.LOCK_EX | sync.fcntl.LOCK_NB)
                selection_writes.append(copy.deepcopy(value))
            return original_save(path, value)

        with patch.object(sync, "save_private", side_effect=save_under_lock):
            result, remote = self.run_follow_all()
        expected = {"mode": "all_authorized", "excluded": [], "price_modes": modes}
        self.assertEqual(json.loads((self.target / sync.SELECTION).read_text()), expected)
        self.assertEqual(selection_writes, [expected])
        self.assertEqual(result["selection_mode"], "all_authorized")
        self.assertEqual(result["selected_groups"], sorted((POOL, SECOND)))
        self.assertEqual(len(self.local.groups), 2)
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": sorted((POOL, SECOND))})

    def test_follow_all_preserves_existing_exclusions_and_is_idempotent(self):
        self.snapshot["groups"].append(public_pool(SECOND))
        selection = {"mode": "all_authorized", "excluded": [SECOND],
                     "price_modes": {POOL: "manual", SECOND: "follow_cuai_reference"}}
        (self.target / sync.SELECTION).write_text(json.dumps(selection))
        first, _ = self.run_follow_all()
        self.assertEqual(first["selected_groups"], [POOL])
        self.assertEqual(json.loads((self.target / sync.SELECTION).read_text()), selection)
        self.local.writes.clear()
        repeated, _ = self.run_follow_all()
        self.assertEqual(repeated["selected_groups"], [POOL])
        self.assertEqual(repeated["updated_groups"], 0)
        self.assertEqual(self.local.writes, [])
        self.assertEqual(len(self.local.groups), 1)

    def test_enabled_selection_does_not_expand_without_follow_all(self):
        self.snapshot["groups"].append(public_pool(SECOND))
        result, remote = self.run_remote_sync()
        self.assertEqual(result["selection_mode"], "enabled")
        self.assertEqual(result["selected_groups"], [POOL])
        self.assertEqual(len(self.local.groups), 1)
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": [POOL]})

    def test_follow_all_cli_dispatches_explicit_migration(self):
        result = {"selection_mode": "all_authorized", "updated_groups": 0}
        output = io.StringIO()
        with patch.object(sync.sys, "argv", ["sync.py", "follow-all", "--target", str(self.target)]), \
                patch.object(sync, "synchronize", return_value=result) as synchronize, \
                contextlib.redirect_stdout(output):
            self.assertEqual(sync.main(), 0)
        synchronize.assert_called_once_with(self.target.resolve(), all_authorized=True)
        self.assertEqual(json.loads(output.getvalue()), result)

    def test_follow_all_keeps_new_mode_but_preserves_pool_when_catalog_fails(self):
        group, account = self.prepare_active_pool()
        self.select(POOL)
        remote = Mock()
        remote.call.side_effect = RuntimeError("GET catalog: HTTP 503")
        self.local.writes.clear()
        with patch.object(sync, "relay_client", return_value=remote), self.assertRaisesRegex(RuntimeError, "503"):
            sync.synchronize(self.target, self.local, all_authorized=True)
        selection = json.loads((self.target / sync.SELECTION).read_text())
        self.assertEqual(selection["mode"], "all_authorized")
        self.assertEqual(selection["price_modes"], {POOL: "manual"})
        self.assertEqual((group["status"], account["status"]), ("active", "active"))
        self.assertEqual(self.local.writes, [])

    def run_follow_new(self):
        remote = Mock()
        remote.call.side_effect = [self.snapshot, reference_prices(self.snapshot), self.keys]
        with patch.object(sync, "relay_client", return_value=remote):
            return sync.synchronize(self.target, self.local, follow_new=True), remote

    def test_follow_new_migrates_enabled_without_adding_current_unselected_pool(self):
        self.snapshot["groups"].append(public_pool(SECOND))
        self.select(POOL)
        result, remote = self.run_follow_new()
        expected = {
            "mode": "all_authorized",
            "excluded": [SECOND],
            "price_modes": {POOL: "manual"},
        }
        self.assertEqual(json.loads((self.target / sync.SELECTION).read_text()), expected)
        self.assertEqual(result["selection_mode"], "all_authorized")
        self.assertEqual(result["selected_groups"], [POOL])
        self.assertEqual(len(self.local.groups), 1)
        self.assertEqual([call.args for call in remote.call.call_args_list], [
            ("GET", sync.CAPABILITY_CATALOG_ROUTE),
            ("GET", sync.REFERENCE_PRICES_ROUTE + "?currency=CNY"),
            ("POST", sync.KEYS_ROUTE, {"group_ids": [POOL]}),
        ])

    def test_follow_new_discovers_future_pool_and_keeps_pool_model_sync(self):
        self.snapshot["groups"].append(public_pool(SECOND))
        self.select(POOL)
        self.run_follow_new()
        self.snapshot["groups"][0] = public_pool(models=("model-a", "model-b"))
        self.snapshot["groups"].append(public_pool(THIRD))
        result, remote = self.run_remote_sync()
        self.assertEqual(result["selection_mode"], "all_authorized")
        self.assertEqual(result["selected_groups"], [POOL, THIRD])
        self.assertEqual(result["changes"]["new_pools"], [THIRD])
        self.assertEqual(result["changes"]["models_added"], [
            {"group_id": POOL, "models": ["model-b"]},
        ])
        self.assertEqual(result["pending_pools"][THIRD]["reason"], "new")
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": [POOL]})
        self.keys["keys"].append(model_key(THIRD, THIRD_KEY))
        result, remote = self.run_remote_sync(accept=THIRD)
        self.assertEqual(len(self.local.groups), 2)
        remote.call.assert_called_with("POST", sync.KEYS_ROUTE, {"group_ids": [POOL, THIRD]})

    def test_follow_new_does_not_write_selection_when_catalog_or_prices_fail(self):
        self.select(POOL)
        original = (self.target / sync.SELECTION).read_bytes()
        for responses in (
            [RuntimeError("GET catalog: HTTP 503")],
            [self.snapshot, RuntimeError("GET reference prices: HTTP 503")],
        ):
            with self.subTest(responses=responses):
                remote = Mock()
                remote.call.side_effect = responses
                with patch.object(sync, "relay_client", return_value=remote), \
                        self.assertRaisesRegex(RuntimeError, "503"):
                    sync.synchronize(self.target, self.local, follow_new=True)
                self.assertEqual((self.target / sync.SELECTION).read_bytes(), original)
                self.assertEqual(self.local.writes, [])

    def test_follow_new_cli_dispatches_explicit_migration(self):
        result = {"selection_mode": "all_authorized", "updated_groups": 0}
        output = io.StringIO()
        with patch.object(sync.sys, "argv", ["sync.py", "follow-new", "--target", str(self.target)]), \
                patch.object(sync, "synchronize", return_value=result) as synchronize, \
                contextlib.redirect_stdout(output):
            self.assertEqual(sync.main(), 0)
        synchronize.assert_called_once_with(self.target.resolve(), follow_new=True)
        self.assertEqual(json.loads(output.getvalue()), result)

    def test_public_group_settings_patch_supported_fields_without_touching_price_or_status(self):
        self.snapshot["groups"][0].update({
            "long_context_pricing_enabled": True,
            "allow_image_generation": True,
            "image_count_billing": True,
            "peak_enabled": True,
            "peak_start": "09:00",
            "peak_end": "18:00",
            "peak_multiplier": 1.5,
            "peak_timezone": "Asia/Shanghai",
        })
        result, _ = self.run_remote_sync()
        group = self.local.groups[0]
        self.assertTrue(group["long_context_pricing_enabled"])
        self.assertTrue(group["allow_image_generation"])
        self.assertTrue(group["image_count_billing"])
        self.assertTrue(group["peak_rate_enabled"])
        self.assertEqual((group["peak_start"], group["peak_end"], group["peak_rate_multiplier"]),
                         ("09:00", "18:00", 1.5))
        payload = next(payload for method, path, payload in self.local.writes
                       if method == "PUT" and path == "/api/v1/admin/groups/1")
        self.assertNotIn("rate_multiplier", payload)
        self.assertNotIn("status", payload)
        self.assertEqual(result["unsupported_public_settings"], [{
            "group_id": POOL, "field": "peak_timezone",
            "reason": "本站 Sub2API 分组 PUT 接口没有按组时区字段，沿用本站全局时区。",
        }])

    def test_removed_public_group_settings_clear_only_values_previously_synced(self):
        self.snapshot["groups"][0].update({
            "long_context_pricing_enabled": True,
            "allow_image_generation": True,
            "image_count_billing": True,
            "peak_enabled": True,
            "peak_start": "09:00",
            "peak_end": "18:00",
            "peak_multiplier": 1.5,
        })
        self.run_remote_sync()
        self.local.writes.clear()
        self.snapshot["groups"][0] = public_pool()
        self.run_remote_sync()
        group = self.local.groups[0]
        self.assertFalse(group["long_context_pricing_enabled"])
        self.assertFalse(group["allow_image_generation"])
        self.assertFalse(group["image_count_billing"])
        self.assertFalse(group["peak_rate_enabled"])
        self.assertEqual((group["peak_start"], group["peak_end"], group["peak_rate_multiplier"]),
                         ("", "", 1.0))
        payload = next(payload for method, path, payload in self.local.writes
                       if method == "PUT" and path == "/api/v1/admin/groups/1")
        self.assertEqual(payload, {
            "long_context_pricing_enabled": False,
            "allow_image_generation": False,
            "image_count_billing": False,
            "peak_rate_enabled": False,
            "peak_start": "",
            "peak_end": "",
            "peak_rate_multiplier": 1.0,
        })
