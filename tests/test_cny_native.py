import copy
import datetime as dt
import json
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cuai-relay-deploy/scripts"))
import sync
from test_sync import POOL, public_pool, model_key, reference_prices
from test_reference_prices import PriceAPI, TOKEN_PRICE


NATIVE_STATUS = {"cuai_only": True, "ledger_currency": "CNY", "ledger_epoch": "cny-v1"}


class NativeEpochClientTests(unittest.TestCase):
    def test_management_writes_declare_cny_epoch_and_reads_keep_contract(self):
        client = sync.Client("http://127.0.0.1:1", "synthetic-session")
        routes = [
            ("POST", "/api/v1/admin/channels", {"model_pricing": [{"input_price": 0.01}]}),
            ("PUT", "/api/v1/admin/accounts/1", {"extra": {"quota": 10}}),
            ("PUT", "/api/v1/admin/groups/1", {"daily_limit_usd": 10}),
            ("POST", "/api/v1/admin/redeem-codes", {"type": "balance", "value": 10}),
            ("POST", "/api/v1/api-keys", {"quota": 10}),
            ("GET", "/api/v1/status", None),
            ("GET", sync.REFERENCE_PRICES_ROUTE + "?currency=CNY", None),
            ("GET", sync.USAGE_ROUTE + "?currency=CNY", None),
        ]
        for method, path, payload in routes:
            with self.subTest(method=method, path=path):
                response = io.BytesIO(b'{"code":0,"data":{}}')
                with patch.object(client.opener, "open", return_value=response) as opened:
                    client.call(method, path, payload)
                request = opened.call_args.args[0]
                expected = None if method == "GET" else "cny-v1"
                self.assertEqual(request.get_header("X-cuai-ledger-epoch"), expected)
                self.assertEqual(request.get_header("X-cuai-relay-price-features"),
                                 "service-tiers-v1" if path.startswith(sync.REFERENCE_PRICES_ROUTE) else None)
                if payload is not None:
                    self.assertEqual(json.loads(request.data), payload)


class NativeAPI(PriceAPI):
    def __init__(self, profile=None):
        super().__init__()
        self.profile = copy.deepcopy(NATIVE_STATUS if profile is None else profile)

    def call(self, method, path, payload=None, idem=None):
        if method == "GET" and path == sync.STATUS_ROUTE:
            return copy.deepcopy(self.profile)
        return super().call(method, path, payload, idem)


class CNYNativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)
        self.catalog = {"schema_version": 2, "complete": True, "user_id": 42,
                        "revision": "catalog-cny", "groups": [public_pool()]}
        self.prices = reference_prices(self.catalog)
        self.prices["groups"][0]["models"][0]["reference_price"] = copy.deepcopy(TOKEN_PRICE)
        self.local = NativeAPI()
        self.calls = []
        self.remote = Mock()
        self.remote.call.side_effect = self.remote_call
        (self.target / sync.SELECTION).write_text(json.dumps({
            "enabled": [POOL],
            "price_modes": {POOL: "follow_cuai_reference"},
        }))

    def remote_call(self, method, path, payload=None):
        self.calls.append((method, path, copy.deepcopy(payload)))
        if path == sync.CAPABILITY_CATALOG_ROUTE:
            return copy.deepcopy(self.catalog)
        if path == sync.REFERENCE_PRICES_ROUTE + "?currency=CNY":
            return copy.deepcopy(self.prices)
        if path == sync.KEYS_ROUTE:
            return {"user_id": 42, "keys": [model_key()]}
        raise AssertionError("unexpected route " + path)

    def run_sync(self, local=None):
        with patch.object(sync, "relay_client", return_value=self.remote), \
                patch.object(sync, "initialize_public_catalog", return_value=set()):
            return sync.synchronize(self.target, local or self.local)

    def test_old_usd_runtime_stops_before_remote_key_reconcile_or_local_writes(self):
        for profile in ({"cuai_only": True},
                        {**NATIVE_STATUS, "ledger_currency": "USD"},
                        {"cuai_only": True, "ledger_currency": "CNY"}):
            with self.subTest(profile=profile):
                local = NativeAPI(profile)
                with self.assertRaisesRegex(ValueError, "旧 USD 运行版不能导入 CNY"):
                    self.run_sync(local)
                self.assertEqual(local.writes, [])
                self.assertEqual(self.calls, [])
                self.assertFalse((self.target / sync.STATE).exists())

    def test_declared_cny_is_not_a_symbol_override_or_silent_conversion(self):
        self.prices["groups"][0]["models"][0]["reference_price"]["currency"] = "USD"
        with self.assertRaisesRegex(ValueError, "未支持的字段或币种"):
            self.run_sync()
        self.assertEqual(self.local.writes, [])
        self.assertFalse(any(path == sync.KEYS_ROUTE for _, path, _ in self.calls))

    def test_reference_price_currency_metadata_is_explicit_and_whitelisted(self):
        marked = {**self.prices, "currency": "CNY", "ledger_currency": "CNY",
                  "ledger_epoch": "cny-v1"}
        self.assertEqual(sync.checked_reference_prices(marked, self.catalog), marked)
        for field, value in (("currency", "USD"), ("ledger_currency", "USD"),
                             ("ledger_epoch", "usd-v1"), ("source_url", "private")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                sync.checked_reference_prices({**marked, field: value}, self.catalog)

    def test_explicit_cny_requests_write_exact_prices_and_keep_new_pool_inactive(self):
        result = self.run_sync()
        group = self.local.groups[0]
        self.assertEqual(group["model_pricing"][0]["input_price"], 20 / 1_000_000)
        self.assertEqual(group["model_pricing"][0]["cache_write_1h_price"], 40 / 1_000_000)
        self.assertEqual(group["rate_multiplier"], 1)
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(result["waiting_for_local_activation"], [POOL])
        self.assertIn(("GET", sync.REFERENCE_PRICES_ROUTE + "?currency=CNY", None), self.calls)

    def test_price_refresh_preserves_owner_multiplier_and_manual_stop(self):
        self.run_sync()
        group = self.local.groups[0]
        group.update(rate_multiplier=1.8, image_rate_multiplier=2.1,
                     video_rate_multiplier=2.3, status="inactive")
        self.local.writes.clear()
        self.prices["revision"] = "cny-price-2"
        self.prices["groups"][0]["models"][0]["reference_price"]["token_tiers"][0]["input_price"] = 30
        self.run_sync()
        self.assertEqual(group["model_pricing"][0]["input_price"], 30 / 1_000_000)
        self.assertEqual((group["rate_multiplier"], group["image_rate_multiplier"],
                          group["video_rate_multiplier"], group["status"]), (1.8, 2.1, 2.3, "inactive"))
        price_payloads = [p for m, route, p in self.local.writes if route == sync.LOCAL_PRICING_ROUTE]
        self.assertTrue(price_payloads)
        for payload in price_payloads:
            self.assertTrue(payload.keys() <= {
                "group", "expected_version", "expected_updated_at", "model_pricing",
                "public_price_cards", "long_context_pricing_enabled",
            })
            self.assertNotIn("rate_multiplier", payload)
            self.assertNotIn("status", payload)

    def test_public_settings_whitelist_rejects_supplier_connection_fields(self):
        for field in ("api_key", "base_url", "credentials", "rate_multiplier", "status"):
            catalog = copy.deepcopy(self.catalog)
            catalog["groups"][0][field] = "https://supplier.example.invalid"
            with self.subTest(field=field), self.assertRaises(ValueError):
                sync.checked_catalog(catalog)
        with self.assertRaises(ValueError):
            bad = copy.deepcopy(self.prices)
            bad["groups"][0]["models"][0]["reference_price"]["api_key"] = "secret"
            sync.checked_reference_prices(bad, self.catalog)

    def test_usage_keeps_actual_cny_and_removes_unpublished_fields(self):
        remote = Mock()
        remote.call.return_value = {"currency": "CNY", "data": [{
            "request_id": "cny-native-test", "created_at": "2026-12-21T00:00:00Z",
            "actual_cost": 0.12345, "api_key": "private", "base_url": "https://supplier.example.invalid",
        }], "page": 1}
        with patch.object(sync, "relay_client", return_value=remote), \
                patch.object(sync, "bound_local_client", return_value=self.local):
            result = sync.usage(self.target, POOL)
        self.assertEqual(result, {"currency": "CNY", "data": [{
            "request_id": "cny-native-test", "created_at": "2026-12-21T00:00:00Z",
            "actual_cost": 0.12345,
        }], "page": 1})
        self.assertIn("currency=CNY", remote.call.call_args.args[1])

    def test_usage_rejects_usd_without_relabeling(self):
        remote = Mock()
        remote.call.return_value = {"currency": "USD", "data": []}
        with patch.object(sync, "relay_client", return_value=remote), \
                patch.object(sync, "bound_local_client", return_value=self.local), \
                self.assertRaisesRegex(ValueError, "未返回人民币"):
            sync.usage(self.target, POOL)

    def test_usage_accepts_only_consistent_public_ledger_metadata(self):
        remote = Mock()
        marked = {"currency": "CNY", "ledger_currency": "CNY", "ledger_epoch": "cny-v1", "data": []}
        remote.call.return_value = marked
        with patch.object(sync, "relay_client", return_value=remote), \
                patch.object(sync, "bound_local_client", return_value=self.local):
            self.assertEqual(sync.usage(self.target, POOL), {"currency": "CNY", "data": []})
            for field, value in (("ledger_currency", "USD"), ("ledger_epoch", "usd-v1")):
                remote.call.return_value = {**marked, field: value}
                with self.subTest(field=field), self.assertRaises(ValueError):
                    sync.usage(self.target, POOL)


if __name__ == "__main__":
    unittest.main()
