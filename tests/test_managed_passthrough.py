import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_sync as fixtures


sync = fixtures.sync


class ManagedPassthroughTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        catalog = patch.object(sync, "initialize_public_catalog", return_value=set())
        catalog.start()
        self.addCleanup(catalog.stop)
        self.new_site("openai", "default")

    def new_site(self, platform, name):
        self.target = Path(self.tmp.name) / name
        self.target.mkdir()
        source = fixtures.public_pool()
        source["platform"] = platform
        self.snapshot = {
            "schema_version": 2, "complete": True, "user_id": 42,
            "revision": "rev-1", "groups": [source],
        }
        self.keys = {"user_id": 42, "keys": [fixtures.model_key()]}
        self.local = fixtures.LocalAPI()
        self.at = dt.datetime(2026, 12, 13, tzinfo=dt.timezone.utc)
        (self.target / sync.SELECTION).write_text(json.dumps({
            "mode": "all_authorized", "excluded": [], "price_modes": {},
        }))

    def run_sync(self):
        state, selected, sources, modes = sync.prepare_snapshot(self.target, self.snapshot)
        keys = sync.active_keys(self.keys, state["user_id"], sources, self.at) if sources else {}
        return sync.import_snapshot(
            self.target, self.snapshot, fixtures.reference_prices(self.snapshot),
            self.local, self.at, state, selected, sources, keys, modes,
        )

    def activate(self):
        self.local.groups[0].update(
            status="active",
            model_pricing=[{
                "models": ["model-a"], "input_price": .00003, "output_price": .00005,
            }],
        )
        self.run_sync()
        self.assertEqual(self.local.accounts[0]["status"], "active")

    def test_new_accounts_enable_only_their_native_passthrough(self):
        for platform, field in (
            ("openai", "openai_passthrough"),
            ("anthropic", "anthropic_passthrough"),
            ("gemini", None),
        ):
            with self.subTest(platform=platform):
                self.new_site(platform, platform)
                self.run_sync()
                account = self.local.accounts[0]
                flags = {
                    key: value for key, value in account["extra"].items()
                    if key in {"openai_passthrough", "anthropic_passthrough"}
                }
                self.assertEqual(flags, {field: True} if field else {})
                self.assertEqual(account["status"], "inactive")
                self.assertEqual(account["credentials"], {
                    "base_url": sync.BASE, "api_key": fixtures.MODEL_KEY,
                })

    def test_mixed_model_names_do_not_change_platform_or_force_a_protocol(self):
        self.snapshot["groups"][0]["models"] = [
            {"name": name} for name in ("gpt-example", "claude-example", "glm-example")
        ]
        self.run_sync()
        account = self.local.accounts[0]
        self.assertEqual(account["platform"], "openai")
        self.assertIs(account["extra"].get("openai_passthrough"), True)
        self.assertNotIn("anthropic_passthrough", account["extra"])
        self.assertNotIn("api_protocol", account["credentials"])
        self.assertNotIn("protocol_rules", account["credentials"])

    def test_missing_openai_flag_and_other_extra_are_preserved(self):
        for platform in ("openai", "anthropic"):
            with self.subTest(platform=platform):
                self.new_site(platform, "missing-" + platform)
                self.run_sync()
                account = self.local.accounts[0]
                field = platform + "_passthrough"
                account["extra"].pop(field, None)
                account["extra"]["operator_note"] = "keep"
                self.run_sync()
                self.assertIs(account["extra"].get(field), True if platform == "anthropic" else None)
                self.assertEqual(account["extra"]["operator_note"], "keep")
                self.assertEqual(account["status"], "inactive")

    def test_explicit_false_is_preserved_for_both_protocols(self):
        for platform in ("openai", "anthropic"):
            with self.subTest(platform=platform):
                self.new_site(platform, "false-" + platform)
                self.run_sync()
                account = self.local.accounts[0]
                field = platform + "_passthrough"
                account["extra"][field] = False
                self.local.writes.clear()
                self.run_sync()
                self.assertIs(account["extra"][field], False)
                self.assertEqual(self.local.writes, [])

    def test_legacy_openai_false_remains_effectively_disabled(self):
        self.run_sync()
        account = self.local.accounts[0]
        account["extra"].pop("openai_passthrough", None)
        account["extra"]["openai_oauth_passthrough"] = False
        self.run_sync()
        self.assertIs(account["extra"]["openai_oauth_passthrough"], False)
        self.assertIs(
            account["extra"].get("openai_passthrough", account["extra"]["openai_oauth_passthrough"]),
            False,
        )

    def test_explicit_openai_false_wins_over_legacy_true(self):
        self.run_sync()
        account = self.local.accounts[0]
        account["extra"].update(openai_passthrough=False, openai_oauth_passthrough=True)
        self.run_sync()
        self.assertIs(account["extra"]["openai_passthrough"], False)
        self.assertIs(account["extra"]["openai_oauth_passthrough"], True)

    def test_backfill_does_not_reactivate_manually_disabled_account(self):
        self.run_sync()
        self.activate()
        account = self.local.accounts[0]
        extra = copy.deepcopy(account["extra"])
        extra.pop("openai_passthrough", None)
        self.local.call(
            "PUT", f"/api/v1/admin/accounts/{account['id']}",
            {"status": "inactive", "extra": extra},
        )
        self.local.writes.clear()
        self.run_sync()
        self.assertNotIn("openai_passthrough", account["extra"])
        self.assertEqual(account["status"], "inactive")
        self.assertTrue(all(payload.get("status") != "active" for _, _, payload in self.local.writes))

    def test_credentials_refresh_preserves_configuration_and_replaces_masked_secrets(self):
        for trigger in ("key_rotation", "base_url_repair"):
            with self.subTest(trigger=trigger):
                self.new_site("openai", trigger)
                self.run_sync()
                account = self.local.accounts[0]
                configuration = {
                    "model_mapping": {"client-alias": "model-a"},
                    "api_protocol": "adaptive",
                    "protocol_rules": [{"pattern": "claude-*", "protocol": "anthropic"}],
                    "header_override": {"X-Project": "retained"},
                }
                account["credentials"].update(copy.deepcopy(configuration))
                account["credentials"].update(api_key="***", access_token="***", refresh_token="***")
                account["credentials_status"] = {
                    "has_api_key": True, "has_access_token": True, "has_refresh_token": True,
                }
                if trigger == "key_rotation":
                    self.keys["keys"][0]["key"] = fixtures.SECOND_KEY
                else:
                    account["credentials"]["base_url"] = "https://stale.example.invalid"
                expected_key = self.keys["keys"][0]["key"]
                self.local.writes.clear()
                self.run_sync()
                credential_updates = [
                    payload["credentials"] for method, path, payload in self.local.writes
                    if method == "PUT" and "/accounts/" in path and "credentials" in payload
                ]
                self.assertEqual(len(credential_updates), 1)
                saved = credential_updates[0]
                for key, value in configuration.items():
                    self.assertEqual(saved.get(key), value)
                self.assertEqual(saved["base_url"], sync.BASE)
                self.assertEqual(saved["api_key"], expected_key)
                self.assertNotIn("access_token", saved)
                self.assertNotIn("refresh_token", saved)
                self.assertNotIn("***", json.dumps(saved))
                self.assertEqual(account["credentials"], saved)
                self.assertNotIn(expected_key, (self.target / sync.STATE).read_text())

    def test_repeated_sync_is_idempotent(self):
        self.run_sync()
        self.local.writes.clear()
        self.run_sync()
        self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_unmanaged_account_is_not_modified(self):
        self.run_sync()
        unmanaged = {
            "id": 9000, "name": "operator-account", "status": "inactive",
            "platform": "anthropic", "type": "apikey",
            "credentials": {"base_url": "https://operator.example.invalid", "api_key": "***"},
            "extra": {"anthropic_passthrough": False}, "concurrency": 3,
        }
        expected = copy.deepcopy(unmanaged)
        self.local.accounts.append(unmanaged)
        self.run_sync()
        self.assertEqual(unmanaged, expected)
        self.assertTrue(all(
            not path.endswith("/9000") for _, path, _ in self.local.writes
        ))


if __name__ == "__main__":
    unittest.main()
