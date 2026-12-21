import copy
import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

import test_sync as fixtures

sync = fixtures.sync


class ModelCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)
        self.snapshot = {
            "schema_version": 2, "complete": True, "user_id": 42,
            "revision": "base-revision", "capabilities_revision": "capabilities-1",
            "groups": [fixtures.public_pool()],
        }
        self.model = self.snapshot["groups"][0]["models"][0]
        self.model.update(
            reasoning=True, reasoning_efforts=["high", "persistent"],
            default_reasoning_effort="high", input_modalities=["text", "image"],
            context_window=200000, max_context_window=400000, max_output_tokens=32000,
            client_workflows=["ultra"],
        )
        self.local = fixtures.LocalAPI()
        (self.target / sync.SELECTION).write_text(json.dumps({
            "mode": "all_authorized", "excluded": [], "price_modes": {},
        }))
        init = patch.object(sync, "initialize_public_catalog", return_value=set())
        init.start()
        self.addCleanup(init.stop)

    def synchronize(self):
        sync.checked_catalog(self.snapshot)
        state, selected, sources, modes = sync.prepare_snapshot(self.target, self.snapshot)
        at = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
        keys = sync.active_keys({"user_id": 42, "keys": [fixtures.model_key()]}, 42, sources, at)
        return sync.import_snapshot(
            self.target, self.snapshot, fixtures.reference_prices(self.snapshot),
            self.local, at, state, selected, sources, keys, modes,
        )

    def activate(self):
        self.local.groups[0].update(
            status="active", model_pricing=[{"models": ["model-a"], "input_price": 1e-6}],
        )

    def test_public_capabilities_map_without_private_metadata_or_api_ultra(self):
        self.synchronize()
        self.activate()
        self.synchronize()
        account = self.local.accounts[0]
        model = account["extra"]["upstream_model_metadata"]["models"]["model-a"]
        self.assertEqual(model, {
            "id": "model-a", "reasoning": True,
            "supported_reasoning_levels": ["high", "persistent"],
            "default_reasoning_level": "high", "input_modalities": ["text", "image"],
            "context_window": 200000, "max_context_window": 400000, "max_output_tokens": 32000,
        })
        self.assertEqual(account["extra"]["cuai_relay_client_workflows"], {"model-a": ["ultra"]})
        self.assertEqual(account["credentials"], {"base_url": sync.BASE, "api_key": fixtures.MODEL_KEY})
        rendered = json.dumps(self.local.writes)
        for forbidden in ("supplier", "vendor.example.invalid", "procurement", "cost_ratio"):
            self.assertNotIn(forbidden, rendered)

    def test_unknown_fields_preserve_previous_values_and_manual_changes(self):
        self.synchronize()
        self.activate()
        self.synchronize()
        model = self.local.accounts[0]["extra"]["upstream_model_metadata"]["models"]["model-a"]
        model["max_output_tokens"] = 64000  # Explicit downstream owner edit.
        self.model["max_output_tokens"] = 48000
        self.model["context_window"] = 250000
        del self.model["input_modalities"]  # Upstream unknown does not remove support.
        self.synchronize()
        model = self.local.accounts[0]["extra"]["upstream_model_metadata"]["models"]["model-a"]
        self.assertEqual(model["max_output_tokens"], 64000)
        self.assertEqual(model["context_window"], 250000)
        self.assertEqual(model["input_modalities"], ["text", "image"])
        self.assertEqual(self.local.groups[0]["rate_multiplier"], 1)

    def test_capability_revision_does_not_break_reference_or_settings_binding(self):
        settings = {
            "schema_version": 2, "complete": True, "user_id": 42,
            "catalog_revision": "base-revision", "revision": "settings-1",
            "groups": [{"id": fixtures.POOL, "allow_image_generation": True}],
        }
        merged = sync.merge_group_settings(self.snapshot, settings)
        self.assertEqual(merged["capabilities_revision"], "capabilities-1")
        sync.checked_reference_prices(fixtures.reference_prices(self.snapshot), merged)
        old = copy.deepcopy(self.snapshot)
        old.pop("capabilities_revision")
        old["groups"][0]["models"] = [{"name": "model-a"}]
        sync.checked_catalog(old)

    def test_private_fields_and_invalid_capabilities_are_rejected(self):
        for field, value in (
            ("supplier_url", "https://vendor.example.invalid"),
            ("api_key", "private"),
            ("native_account_id", 7),
            ("source", "vendor"),
            ("reasoning_efforts", ["ultra"]),
            ("context_window", True),
            ("max_output_tokens", -1),
            ("client_workflows", ["provider-private-tool"]),
        ):
            with self.subTest(field=field):
                snapshot = copy.deepcopy(self.snapshot)
                snapshot["groups"][0]["models"][0][field] = value
                with self.assertRaises(ValueError):
                    sync.checked_catalog(snapshot)
        self.assertEqual(self.local.writes, [])

    def test_real_optional_404_is_compatible_with_old_main(self):
        client = sync.Client(sync.BASE, "fixture")
        error = urllib.error.HTTPError(sync.BASE + sync.GROUP_SETTINGS_ROUTE, 404, "", {}, io.BytesIO())
        with patch.object(client.opener, "open", side_effect=error):
            self.assertIsNone(client.call_optional("GET", sync.GROUP_SETTINGS_ROUTE))


if __name__ == "__main__":
    unittest.main()
