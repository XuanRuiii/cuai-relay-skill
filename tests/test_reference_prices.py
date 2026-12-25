import copy
import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_sync import LocalAPI, MODEL_KEY, POOL, model_key, public_pool, reference_prices
import sync


TOKEN_PRICE = {
    "currency": "CNY", "billing_mode": "token", "price_unit": "million_tokens",
    "display_multiplier": 2,
    "token_tiers": [{"name": "standard", "input_price": 20, "output_price": 40,
                     "cache_read_price": 2, "cache_write_price": 25, "cache_write_1h_price": 40}],
}


class PriceAPI(LocalAPI):
    def __init__(self):
        super().__init__()
        self.tick = 0
        self.conflict = False
        self.public_cards = {}

    def touch(self, group):
        self.tick += 1
        group["updated_at"] = f"2026-12-04T00:00:{self.tick:02d}Z"

    def call(self, method, path, payload=None, idem=None):
        if path == sync.LOCAL_PRICING_ROUTE:
            if method == "GET":
                return {"groups": [
                    {"id": group["name"], "native_id": group["id"],
                     "version": "v" + group["updated_at"], "updated_at": group["updated_at"],
                     "pricing": {"public_price_cards": self.public_cards.get(group["id"], [])}}
                    for group in self.groups
                ]}
            if method == "PATCH":
                self.writes.append((method, path, copy.deepcopy(payload)))
                group = next(group for group in self.groups if group["name"] == payload["group"])
                if self.conflict:
                    group["rate_multiplier"] = 2.5
                    self.touch(group)
                    self.conflict = False
                if payload["expected_updated_at"] != group["updated_at"]:
                    raise RuntimeError("PATCH group-pricing: HTTP 409")
                group["model_pricing"] = copy.deepcopy(payload["model_pricing"])
                self.public_cards[group["id"]] = copy.deepcopy(payload["public_price_cards"])
                if "long_context_pricing_enabled" in payload:
                    group["long_context_pricing_enabled"] = payload["long_context_pricing_enabled"]
                self.touch(group)
                return None
        return super().call(method, path, payload, idem)


class ReferencePriceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)
        self.catalog = {"schema_version": 2, "complete": True, "user_id": 42,
                        "revision": "catalog-1", "groups": [public_pool()]}
        self.prices = reference_prices(self.catalog)
        self.prices["groups"][0]["models"][0]["reference_price"] = copy.deepcopy(TOKEN_PRICE)
        self.local = PriceAPI()
        self.at = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        self.select("follow_cuai_reference")
        catalog = patch.object(sync, "initialize_public_catalog", return_value=set())
        catalog.start()
        self.addCleanup(catalog.stop)

    def select(self, mode=None, enabled=True):
        selection = {"enabled": [POOL] if enabled else []}
        if mode is not None:
            selection["price_modes"] = {POOL: mode}
        (self.target / sync.SELECTION).write_text(json.dumps(selection))

    def run_sync(self):
        prices = sync.checked_reference_prices(self.prices, self.catalog)
        state, selected, sources, modes = sync.prepare_snapshot(self.target, self.catalog)
        keys = sync.active_keys({"user_id": 42, "keys": [model_key()]}, 42, sources, self.at) if sources else {}
        return sync.import_snapshot(self.target, self.catalog, prices, self.local, self.at,
                                    state, selected, sources, keys, modes)

    def test_same_connection_images_pricing_and_owner_override(self):
        models = ["gpt-text", "gpt-image-2"]
        self.catalog["groups"][0] = public_pool(models=models, allow_image_generation=True,
                                               image_count_billing=True)
        self.prices = reference_prices(self.catalog)
        text, image = self.prices["groups"][0]["models"]
        text["reference_price"] = TOKEN_PRICE
        image["reference_price"] = {"currency": "CNY", "billing_mode": "image",
                                    "price_unit": "image", "default_request_price": .01}
        result = self.run_sync()
        group, = self.local.groups
        account, = self.local.accounts
        self.assertEqual(account["extra"]["cuai_models"], models)
        self.assertEqual(group["model_allowlist"]["models"], models)
        self.assertTrue(group["image_rate_independent"])
        self.assertEqual(group["image_rate_multiplier"], 1)
        self.assertEqual(group["model_pricing"][1]["per_request_price"], .01)
        self.assertFalse(result["gpt_images"][0]["group_active"])
        self.assertNotIn(MODEL_KEY, json.dumps(result))
        group.update(status="active", rate_multiplier=2, image_rate_multiplier=1.5)
        self.local.writes.clear()
        report, = self.run_sync()["gpt_images"]
        self.assertEqual(self.local.writes, [])
        self.assertEqual(report["models_in_local_group"], models[1:])
        self.assertEqual(report["image_rate_multiplier"], 1.5)
        self.assertTrue(report["group_active"])
        self.assertEqual(sync.read_sync_state(self.target)["gpt_images"], [report])
        self.select("manual")
        group["model_pricing"].pop()
        group["image_rate_independent"] = False
        report, = self.run_sync()["gpt_images"]
        self.assertFalse(report["image_rate_independent"])
        self.assertEqual(report["models_not_in_local_group"], models[1:])
        self.assertEqual(group["model_allowlist"]["models"], models[:1])
        self.assertEqual(account["extra"]["cuai_models"], models[:1])
        self.catalog["groups"][0]["models"].pop()
        self.prices = reference_prices(self.catalog)
        self.assertEqual(self.run_sync()["gpt_images"], [])

    def test_no_image_pricing_default_from_names_or_input_modality(self):
        self.catalog["groups"][0] = public_pool(models=["gpt-image-2"], allow_image_generation=False,
                                               image_count_billing=False)
        self.prices = reference_prices(self.catalog)
        report, = self.run_sync()["gpt_images"]
        self.assertFalse(report["allow_image_generation"])
        self.assertIsNone(report["image_rate_independent"])
        self.assertFalse(report["models_in_local_group"])

    def test_claude_native_aliases_merge_and_conflict_without_touching_gpt(self):
        names = ["claude-sonnet-4.6", "claude-sonnet-4-6", "gpt-6.3", "gpt-6-3"]
        self.catalog["groups"][0] = public_pool(models=names, platform="anthropic")
        self.prices = reference_prices(self.catalog)
        for row in self.prices["groups"][0]["models"]:
            row["reference_price"] = copy.deepcopy(TOKEN_PRICE)
        self.run_sync()
        self.assertEqual(len(self.local.groups[0]["model_pricing"]), 3)
        self.assertEqual(self.run_sync()["updated_groups"], 0)
        self.prices["groups"][0]["models"][0]["reference_price"]["token_tiers"][0]["input_price"] = 1
        result = self.run_sync()
        self.assertEqual([m["model"] for m in result["unmapped_reference_models"]], names[:2])
        self.assertEqual(self.local.groups[0]["model_allowlist"]["models"], names[2:])

    def test_missing_or_null_one_hour_price_preserves_card_and_interval_zero_replaces(self):
        self.run_sync()
        tier = self.prices["groups"][0]["models"][0]["reference_price"]["token_tiers"][0]
        del tier["cache_write_1h_price"]
        for cards in [self.local.groups[0]["model_pricing"], self.local.public_cards[1]]:
            cards[0]["intervals"][0]["cache_write_1h_price"] = None
        self.run_sync()
        tier["input_price"] = 21
        tier["cache_write_1h_price"] = None
        self.run_sync()
        for cards in [self.local.groups[0]["model_pricing"], self.local.public_cards[1]]:
            self.assertEqual(cards[0]["cache_write_1h_price"], 40e-6)
            self.assertIsNone(cards[0]["intervals"][0]["cache_write_1h_price"])
        tier["cache_write_1h_price"] = 0
        self.run_sync()
        for cards in [self.local.groups[0]["model_pricing"], self.local.public_cards[1]]:
            self.assertEqual(cards[0]["cache_write_1h_price"], 0)
            self.assertEqual(cards[0]["intervals"][0]["cache_write_1h_price"], 0)
        self.assertEqual(self.run_sync()["updated_groups"], 0)

    def test_new_pool_follows_public_price_once_and_waits_for_owner_activation(self):
        result = self.run_sync()
        group = self.local.groups[0]
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(group["rate_multiplier"], 1)
        self.assertEqual(result["waiting_for_local_activation"], [POOL])
        self.assertEqual(sync.read_sync_state(self.target)["waiting_for_local_activation"], [POOL])
        self.assertEqual(group["model_pricing"][0]["input_price"], 20 / 1_000_000)
        self.assertEqual(group["model_pricing"][0]["cache_write_1h_price"], 40 / 1_000_000)
        self.assertTrue(group["long_context_pricing_enabled"])
        self.assertEqual(self.local.accounts[0]["credentials"]["api_key"], MODEL_KEY)
        self.local.writes.clear()
        self.run_sync()
        self.assertEqual(self.local.writes, [])

    def test_service_tiers_do_not_change_standard_price_or_owner_rate(self):
        self.run_sync()
        group = self.local.groups[0]
        group.update(status="active", rate_multiplier=1.7)
        quote = self.prices["groups"][0]["models"][0]["reference_price"]
        quote["service_tiers"] = {"fast_multiplier": 2, "flex_multiplier": .5}
        self.run_sync()
        native = group["model_pricing"][0]
        self.assertEqual((native["input_price"], native["fast_multiplier"], native["flex_multiplier"]),
                         (20 / 1_000_000, 2, .5))
        self.assertEqual((group["rate_multiplier"], group["status"]), (1.7, "active"))
        self.local.writes.clear()
        self.run_sync()
        self.assertFalse(self.local.writes)
        native["flex_multiplier"] = .75
        quote["service_tiers"] = {}
        self.run_sync()
        self.assertNotIn("fast_multiplier", group["model_pricing"][0])
        self.assertEqual(group["model_pricing"][0]["flex_multiplier"], .75)

    def test_reject_private_or_invalid_service_tier_fields_before_writes(self):
        for invalid in ({"key": "private"}, {"fast_multiplier": True}, {"flex_multiplier": -1}, None):
            self.prices["groups"][0]["models"][0]["reference_price"]["service_tiers"] = invalid
            with self.assertRaises(ValueError):
                self.run_sync()
        self.assertFalse(self.local.writes)

    def test_case_variant_with_unpublished_price_does_not_block_the_quoted_model(self):
        self.catalog["groups"][0]["models"].insert(0, {"name": "Model-A"})
        self.prices["groups"][0]["models"].insert(0, {"name": "Model-A", "reference_price": None})
        result = self.run_sync()
        group = self.local.groups[0]
        self.assertEqual(group["model_allowlist"]["models"], ["model-a"])
        self.assertEqual(group["model_pricing"][0]["models"], ["model-a"])
        self.assertEqual(self.local.accounts[0]["extra"]["cuai_models"], ["model-a"])
        self.assertIn({"group_id": POOL, "model": "Model-A", "dimensions": ["all"]},
                      result["unpublished_price_dimensions"])
        self.assertEqual(result["unmapped_reference_models"], [])

    def test_case_variants_at_same_price_preserve_existing_model_and_sync_without_writes(self):
        self.run_sync()
        case_variant_quote = copy.deepcopy(TOKEN_PRICE)
        case_variant_quote["display_multiplier"] = 3
        self.catalog["groups"][0]["models"].insert(0, {"name": "Model-A"})
        self.prices["groups"][0]["models"].insert(0, {
            "name": "Model-A", "reference_price": case_variant_quote,
        })
        self.local.writes.clear()
        self.run_sync()
        self.assertEqual(self.local.writes, [])
        group = self.local.groups[0]
        self.assertEqual(group["model_allowlist"]["models"], ["model-a"])
        self.assertEqual([card["models"] for card in group["model_pricing"]], [["model-a"]])
        self.assertEqual(self.local.accounts[0]["extra"]["cuai_models"], ["model-a"])

    def test_case_aliases_at_different_prices_skip_only_that_model_family(self):
        self.catalog["groups"][0] = public_pool(models=("Model-A", "model-a", "model-b"))
        self.prices = reference_prices(self.catalog)
        case_variant_quote = copy.deepcopy(TOKEN_PRICE)
        case_variant_quote["token_tiers"][0]["input_price"] = 30
        for item, price in zip(self.prices["groups"][0]["models"], (case_variant_quote, TOKEN_PRICE, TOKEN_PRICE)):
            item["reference_price"] = price
        result = self.run_sync()
        group = self.local.groups[0]
        self.assertEqual(group["model_allowlist"]["models"], ["model-b"])
        self.assertEqual([card["models"] for card in group["model_pricing"]], [["model-b"]])
        self.assertEqual(result["unmapped_reference_models"],
                         [{"group_id": POOL, "model": "Model-A"}, {"group_id": POOL, "model": "model-a"}])

    def test_manual_price_keeps_its_exact_spelling_when_case_variants_appear(self):
        self.select("manual")
        self.run_sync()
        group = self.local.groups[0]
        group["model_pricing"] = [{"models": ["model-a"], "input_price": .2, "output_price": .4}]
        self.catalog["groups"][0]["models"].insert(0, {"name": "Model-A"})
        self.prices["groups"][0]["models"].insert(0, {"name": "Model-A", "reference_price": None})
        self.run_sync()
        self.assertEqual(group["model_allowlist"]["models"], ["model-a"])
        self.assertEqual(group["model_pricing"][0]["input_price"], .2)

    def test_reference_changes_preserve_owner_multipliers_and_activation(self):
        self.run_sync()
        group = self.local.groups[0]
        group.update(status="active", rate_multiplier=1.8, image_rate_independent=True,
                     image_rate_multiplier=2.1, video_rate_independent=True, video_rate_multiplier=2.3)
        self.prices["groups"][0]["models"][0]["reference_price"]["token_tiers"][0]["input_price"] = 30
        self.prices["revision"] = "price-2"
        self.run_sync()
        self.assertEqual(group["model_pricing"][0]["input_price"], 30 / 1_000_000)
        self.assertEqual(group["status"], "active")
        self.assertEqual((group["rate_multiplier"], group["image_rate_multiplier"],
                          group["video_rate_multiplier"]), (1.8, 2.1, 2.3))
        update = next(payload for method, path, payload in reversed(self.local.writes)
                      if method == "PATCH" and path == sync.LOCAL_PRICING_ROUTE)
        self.assertNotIn("ratio", update)
        self.assertNotIn("basis_ratio", update)
        self.assertNotIn("rate_multiplier", update)

    def test_reference_change_is_reported_and_persisted_without_overwriting_manual_prices(self):
        self.select("manual")
        self.run_sync()
        group = self.local.groups[0]
        group.update(status="active", rate_multiplier=1.8, basis_ratio=1.3,
                     model_pricing=[{"models": ["model-a"], "input_price": .2, "output_price": .4}])
        self.run_sync()
        self.prices["groups"][0]["models"][0]["reference_price"]["token_tiers"][0]["input_price"] = 30
        self.prices["groups"][0]["models"][0]["reference_price"]["service_tiers"] = {"fast_multiplier": 2}
        result = self.run_sync()
        self.assertNotIn("fast_multiplier", group["model_pricing"][0])
        self.assertEqual(result["changes"]["reference_price_changes"],
                         [{"group_id": POOL, "models": ["model-a"]}])
        self.assertEqual(group["model_pricing"][0]["input_price"], .2)
        self.assertEqual((group["rate_multiplier"], group["basis_ratio"]), (1.8, 1.3))
        state = json.loads((self.target / sync.STATE).read_text())
        self.assertEqual(state["last_changes"], result["changes"])
        self.assertEqual(state["upstream_observed"][POOL]["reference_prices"]["model-a"],
                         self.prices["groups"][0]["models"][0]["reference_price"])
        self.assertEqual(self.run_sync()["changes"]["reference_price_changes"], [])

    def test_existing_pool_without_mode_preserves_its_manual_price(self):
        self.select("manual")
        self.run_sync()
        group = self.local.groups[0]
        group.update(status="active", rate_multiplier=1.4,
                     model_pricing=[{"models": ["model-a"], "input_price": .2, "output_price": .4}])
        state = json.loads((self.target / sync.STATE).read_text())
        state["groups"][POOL].pop("price_mode")
        sync.save_private(self.target / sync.STATE, state)
        self.select()
        self.run_sync()
        self.assertEqual(group["model_pricing"][0]["input_price"], .2)
        self.assertFalse(any(path == sync.LOCAL_PRICING_ROUTE for _, path, _ in self.local.writes))
        self.assertEqual(json.loads((self.target / sync.STATE).read_text())["groups"][POOL]["price_mode"], "manual")

    def test_owner_can_switch_manual_pool_to_follow_and_back(self):
        self.select("manual")
        self.run_sync()
        group = self.local.groups[0]
        group["model_pricing"] = [{"models": ["model-a"], "input_price": .2, "output_price": .4}]
        self.select("follow_cuai_reference")
        self.run_sync()
        self.assertEqual(group["model_pricing"][0]["input_price"], 20 / 1_000_000)
        self.select("manual")
        self.run_sync()
        group["model_pricing"][0]["input_price"] = .7
        self.run_sync()
        self.assertEqual(group["model_pricing"][0]["input_price"], .7)

    def test_concurrent_owner_change_returns_conflict_and_preserves_multiplier(self):
        self.run_sync()
        group = self.local.groups[0]
        old_prices = copy.deepcopy(group["model_pricing"])
        old_state = (self.target / sync.STATE).read_bytes()
        self.prices["groups"][0]["models"][0]["reference_price"]["token_tiers"][0]["input_price"] = 30
        self.local.conflict = True
        with self.assertRaisesRegex(RuntimeError, "409"):
            self.run_sync()
        self.assertEqual(group["rate_multiplier"], 2.5)
        self.assertEqual(group["model_pricing"], old_prices)
        self.assertEqual((self.target / sync.STATE).read_bytes(), old_state)
        self.run_sync()
        self.assertEqual(group["model_pricing"][0]["input_price"], 30 / 1_000_000)
        self.assertEqual(group["rate_multiplier"], 2.5)

    def test_removed_reference_stops_sale_and_reselection_keeps_mode(self):
        self.run_sync()
        group = self.local.groups[0]
        group["status"] = "active"
        self.prices["groups"][0]["models"][0]["reference_price"] = None
        self.run_sync()
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(sync.read_sync_state(self.target)["unpriced_reference_models"],
                         [{"group_id": POOL, "model": "model-a"}])
        self.assertEqual(group["model_pricing"][0]["input_price"], 20 / 1_000_000)
        self.assertEqual(self.local.public_cards[group["id"]][0]["input_price"], 20 / 1_000_000)
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.select(enabled=False)
        self.run_sync()
        self.select()
        self.prices["groups"][0]["models"][0]["reference_price"] = copy.deepcopy(TOKEN_PRICE)
        self.run_sync()
        self.assertEqual(json.loads((self.target / sync.STATE).read_text())["groups"][POOL]["price_mode"],
                         "follow_cuai_reference")
        self.assertEqual(group["status"], "active")

    def test_ownership_catalog_revision_and_private_fields_fail_before_writes(self):
        mutations = [
            lambda p: p.update(user_id=99),
            lambda p: p.update(catalog_revision="stale"),
            lambda p: p.update(complete=False),
            lambda p: p["groups"][0]["models"][0]["reference_price"].update(supplier_url="hidden"),
            lambda p: p["groups"].append(copy.deepcopy(p["groups"][0])),
        ]
        for mutate in mutations:
            candidate = copy.deepcopy(self.prices)
            mutate(candidate)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                sync.checked_reference_prices(candidate, self.catalog)
        self.assertEqual(self.local.writes, [])

    def test_money_validation_and_multiplier_not_applied_twice(self):
        for invalid in [True, -1, float("inf"), float("nan"), "2"]:
            price = copy.deepcopy(self.prices)
            price["groups"][0]["models"][0]["reference_price"]["token_tiers"][0]["input_price"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                sync.checked_reference_prices(price, self.catalog)
        for display in [.1, 1, 2, 10]:
            self.prices["groups"][0]["models"][0]["reference_price"]["display_multiplier"] = display
            sync.checked_reference_prices(self.prices, self.catalog)
            cards = sync.reference_price_cards(self.catalog["groups"][0], self.prices["groups"][0])
            self.assertEqual(cards[0]["input_price"], 20 / 1_000_000)

    def test_context_boundaries_and_media_units_are_preserved(self):
        price = copy.deepcopy(TOKEN_PRICE)
        price["token_tiers"] = [
            {"name": "standard", "max_context_inclusive": 200000, "input_price": 20, "output_price": 40},
            {"name": "high", "min_context_exclusive": 200000, "input_price": 40, "output_price": 60},
        ]
        model = self.prices["groups"][0]["models"][0]
        model["reference_price"] = price
        sync.checked_reference_prices(self.prices, self.catalog)
        card = sync.reference_price_cards(self.catalog["groups"][0], self.prices["groups"][0])[0]
        self.assertEqual(card["intervals"][0]["max_tokens"], 200000)
        self.assertEqual(card["intervals"][1]["min_tokens"], 200000)
        for mode, unit in [("image", "image"), ("per_request", "request"), ("video", "second")]:
            model["reference_price"] = {
                "currency": "CNY", "billing_mode": mode, "price_unit": unit,
                "default_request_price": .12,
                "request_tiers": [{"name": "standard", "price": .12}],
            }
            sync.checked_reference_prices(self.prices, self.catalog)
            card = sync.reference_price_cards(self.catalog["groups"][0], self.prices["groups"][0])[0]
            self.assertEqual(card["per_request_price"], .12)
            self.assertEqual(card["billing_mode"], mode)
            self.assertNotIn("use_custom_intervals", card)

    def test_shared_and_wildcard_cards_keep_other_models_while_exact_quote_wins(self):
        old = [
            {"platform": "openai", "models": ["model-*"], "billing_mode": "token",
             "input_price": .9, "output_price": 1.8, "cache_read_price": .7},
            {"platform": "openai", "models": ["model-a", "local-only"], "billing_mode": "token",
             "input_price": .3, "output_price": .6, "image_input_price": .2},
        ]
        cards = sync.reference_price_cards(self.catalog["groups"][0], self.prices["groups"][0], old)
        self.assertEqual(cards[0]["models"], ["model-*"])
        self.assertEqual(cards[1]["models"], ["local-only"])
        exact = sync.existing_model_card(cards, "model-a")
        self.assertEqual(exact["models"], ["model-a"])
        self.assertEqual(exact["input_price"], 20 / 1_000_000)
        self.assertEqual(exact["image_input_price"], .2)

    def test_time_validation_keeps_native_midnight_and_cent_precision(self):
        sync.checked_time_pricing({"timezone": "UTC", "periods": [
            {"start_time": "00:00", "end_time": "00:00", "multiplier": .01},
        ]})
        for multiplier in [0, -.1, .001, 1.234, float("inf")]:
            with self.subTest(multiplier=multiplier), self.assertRaises(ValueError):
                sync.checked_time_pricing({"timezone": "UTC", "periods": [
                    {"start_time": "08:00", "end_time": "12:00", "multiplier": multiplier},
                ]})
        with self.assertRaises(ValueError):
            sync.checked_time_pricing({"timezone": "UTC", "periods": [
                {"start_time": "08:00", "end_time": "24:00", "multiplier": 1},
            ]})

    def test_unpublished_fields_keep_local_values_out_of_cuai_reference_cards(self):
        self.run_sync()
        group = self.local.groups[0]
        original = group["model_pricing"][0]
        original["cache_read_price"] = .7
        original["intervals"][0]["cache_read_price"] = .8
        original["image_input_price"] = .9
        original["fast_multiplier"] = 2
        unrelated = {"platform": "openai", "models": ["local-only"], "billing_mode": "token",
                     "input_price": .2, "output_price": .4}
        group["model_pricing"].append(unrelated)
        quote = self.prices["groups"][0]["models"][0]["reference_price"]
        quote["token_tiers"][0].pop("cache_read_price")
        result = self.run_sync()
        updated = next(card for card in group["model_pricing"] if card["models"] == ["model-a"])
        self.assertEqual(updated["cache_read_price"], .8)
        self.assertEqual(updated["image_input_price"], .9)
        self.assertEqual(updated["fast_multiplier"], 2)
        self.assertIn(unrelated, group["model_pricing"])
        public = self.local.public_cards[group["id"]][0]
        self.assertNotIn("cache_read_price", public)
        self.assertNotIn("image_input_price", public)
        self.assertNotIn("fast_multiplier", public)
        self.assertIn("cache_read_price", result["unpublished_price_dimensions"][0]["dimensions"])

    def test_time_schedule_add_change_and_remove_follow_the_public_quote(self):
        quote = self.prices["groups"][0]["models"][0]["reference_price"]
        quote["time_pricing"] = {"timezone": "Asia/Shanghai", "periods": [
            {"start_time": "08:00", "end_time": "18:00", "multiplier": 1.2},
        ]}
        self.run_sync()
        group = self.local.groups[0]
        self.assertEqual(group["model_pricing"][0]["time_pricing"]["periods"][0]["multiplier"], 1.2)
        quote["time_pricing"]["periods"][0]["multiplier"] = .8
        self.run_sync()
        self.assertEqual(group["model_pricing"][0]["time_pricing"]["periods"][0]["multiplier"], .8)
        del quote["time_pricing"]
        self.run_sync()
        self.assertNotIn("time_pricing", group["model_pricing"][0])
        self.assertNotIn("time_pricing", self.local.public_cards[group["id"]][0])

    def test_unmappable_media_reference_stops_follow_sales_without_destroying_local_prices(self):
        self.run_sync()
        group = self.local.groups[0]
        group["status"] = "active"
        original = copy.deepcopy(group["model_pricing"])
        self.prices["groups"][0]["models"][0]["reference_price"] = {
            "currency": "CNY", "billing_mode": "image", "price_unit": "image",
            "request_tiers": [{"name": "计量价阶", "price": .2}],
        }
        self.local.writes.clear()
        result = self.run_sync()
        self.assertEqual(group["status"], "inactive")
        self.assertEqual(group["model_pricing"], original)
        self.assertFalse(any(path == sync.LOCAL_PRICING_ROUTE for _, path, _ in self.local.writes))
        self.assertEqual(result["unmapped_reference_models"], [{"group_id": POOL, "model": "model-a"}])

    def test_empty_reference_on_new_pool_prepares_without_price_api(self):
        self.prices["groups"][0]["models"][0]["reference_price"] = None
        result = self.run_sync()
        self.assertEqual(result["waiting_for_local_activation"], [POOL])
        self.assertEqual(self.local.groups[0]["status"], "inactive")
        self.assertEqual(len(self.local.accounts), 1)
        self.assertEqual(self.local.accounts[0]["status"], "inactive")
        self.assertFalse(any(path == sync.LOCAL_PRICING_ROUTE for _, path, _ in self.local.writes))


class LocalSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)
        self.target.joinpath(".env").write_text("ADMIN_EMAIL=owner@example.invalid\nADMIN_PASSWORD=fixture\n")
        self.origin = "http://127.0.0.1:8080"
        self.url = patch.object(sync, "local_url", return_value=self.origin)
        self.url.start()
        self.addCleanup(self.url.stop)
        self.tokens = {"access_token": "access-one", "refresh_token": "refresh-one", "expires_in": 3600,
                       "token_type": "Bearer", "user": {"email": "owner@example.invalid", "role": "admin"}}

    def stored(self, expires_in=3600):
        session = sync.save_local_session(self.target, self.origin, "owner@example.invalid", {
            **self.tokens, "expires_in": expires_in,
        })
        return session

    def test_first_mfa_login_prompts_once_and_persists_only_token_pair(self):
        client = Mock()
        client.call.side_effect = [
            {"requires_2fa": True, "temp_token": "temporary"}, self.tokens, {"required": False},
        ]
        with patch.object(sync, "Client", return_value=client), \
                patch.object(sync.sys.stdin, "isatty", return_value=True), \
                patch.object(sync, "getpass", return_value="123456"):
            sync.local_client(self.target)
        self.assertEqual(client.call.call_args_list[1].args, (
            "POST", "/api/v1/auth/login/2fa", {"temp_token": "temporary", "totp_code": "123456"},
        ))
        saved = self.target / sync.LOCAL_SESSION
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("123456", saved.read_text())
        self.assertNotIn("temporary", saved.read_text())
        self.assertNotIn("fixture", saved.read_text())
        client.call.reset_mock()
        client.call.return_value = {"required": False}
        client.call.side_effect = None
        with patch.object(sync, "Client", return_value=client), patch.object(sync, "getpass") as prompt:
            sync.local_client(self.target)
        prompt.assert_not_called()
        client.call.assert_called_once_with("GET", "/api/v1/admin/compliance")

    def test_refresh_is_saved_before_next_api_and_never_repeats_password_login(self):
        self.stored(expires_in=1)
        client = Mock()

        def call(method, path, payload=None):
            if path == "/api/v1/auth/refresh":
                self.assertEqual(payload, {"refresh_token": "refresh-one"})
                return {**self.tokens, "access_token": "access-two", "refresh_token": "refresh-two"}
            self.assertEqual(path, "/api/v1/admin/compliance")
            self.assertEqual(json.loads((self.target / sync.LOCAL_SESSION).read_text())["refresh_token"],
                             "refresh-two")
            return {"required": False}

        client.call.side_effect = call
        with patch.object(sync, "Client", return_value=client):
            sync.local_client(self.target)
        self.assertNotIn("/api/v1/auth/login", str(client.call.call_args_list))

    def test_revoked_refresh_requires_owner_login_without_fallback(self):
        self.stored(expires_in=1)
        client = Mock()
        client.call.side_effect = RuntimeError("HTTP 401")
        with patch.object(sync, "Client", return_value=client), \
                self.assertRaisesRegex(RuntimeError, "本人重新运行"):
            sync.local_client(self.target)
        client.call.assert_called_once_with("POST", "/api/v1/auth/refresh", {"refresh_token": "refresh-one"})

    def test_noninteractive_mfa_requires_owner_and_creates_no_saved_session(self):
        client = Mock()
        client.call.return_value = {"requires_2fa": True, "temp_token": "temporary"}
        with patch.object(sync, "Client", return_value=client), \
                patch.object(sync.sys.stdin, "isatty", return_value=False), \
                patch.object(sync, "getpass") as prompt, \
                self.assertRaisesRegex(RuntimeError, "本人完成"):
            sync.local_client(self.target)
        prompt.assert_not_called()
        self.assertFalse((self.target / sync.LOCAL_SESSION).exists())

    def test_owner_can_import_private_session_and_rotate_it_without_tty(self):
        supplied = self.target / "owner-session.json"
        sync.save_private(supplied, self.tokens)
        client = Mock()
        client.call.side_effect = [
            self.tokens["user"], {**self.tokens, "refresh_token": "rotated"}, self.tokens["user"],
        ]
        with patch.object(sync, "Client", return_value=client), patch.object(sync, "getpass") as prompt:
            result = sync.local_login(self.target, supplied)
        prompt.assert_not_called()
        self.assertEqual(json.loads((self.target / sync.LOCAL_SESSION).read_text())["refresh_token"], "rotated")
        self.assertNotIn("rotated", json.dumps(result))
        self.assertNotIn("access-one", json.dumps(result))
        self.assertFalse((self.target / sync.LOCAL_PENDING_SESSION).exists())

    def test_import_rejects_another_user_before_refresh_or_session_write(self):
        supplied = self.target / "owner-session.json"
        sync.save_private(supplied, self.tokens)
        client = Mock()
        client.call.return_value = {"email": "someone@example.invalid", "role": "admin"}
        with patch.object(sync, "Client", return_value=client), self.assertRaisesRegex(ValueError, "当前配置"):
            sync.local_login(self.target, supplied)
        client.call.assert_called_once_with("GET", "/api/v1/user/profile")
        self.assertFalse((self.target / sync.LOCAL_SESSION).exists())

    def test_import_detects_mismatched_token_pair_and_preserves_the_verified_session(self):
        self.stored()
        previous = (self.target / sync.LOCAL_SESSION).read_bytes()
        supplied = self.target / "mixed-session.json"
        sync.save_private(supplied, self.tokens)
        client = Mock()
        client.call.side_effect = [
            self.tokens["user"], {**self.tokens, "refresh_token": "mixed-rotation"},
            {"email": "other@example.invalid", "role": "admin"},
        ]
        with patch.object(sync, "Client", return_value=client), self.assertRaisesRegex(ValueError, "当前配置"):
            sync.local_login(self.target, supplied)
        self.assertEqual((self.target / sync.LOCAL_SESSION).read_bytes(), previous)
        pending = self.target / sync.LOCAL_PENDING_SESSION
        self.assertEqual(pending.stat().st_mode & 0o777, 0o600)
        self.assertFalse(json.loads(pending.read_text())["identity_verified"])

    def test_changed_origin_or_nonprivate_session_is_rejected_before_network(self):
        for unsafe in ("origin", "permissions"):
            self.stored()
            if unsafe == "origin":
                session = json.loads((self.target / sync.LOCAL_SESSION).read_text())
                session["origin"] = "https://another.example.invalid"
                sync.save_private(self.target / sync.LOCAL_SESSION, session)
            else:
                (self.target / sync.LOCAL_SESSION).chmod(0o644)
            with self.subTest(unsafe=unsafe), patch.object(sync, "Client") as client, \
                    self.assertRaises(ValueError):
                sync.local_client(self.target)
            client.assert_not_called()


class NativePricingTransportTests(unittest.TestCase):
    def test_native_price_route_uses_its_success_envelope(self):
        client = sync.Client("http://127.0.0.1:8080", "native-token")
        client.opener = Mock()
        client.opener.open.return_value = io.BytesIO(b'{"success":true,"data":{"groups":[]}}')
        self.assertEqual(client.call("GET", sync.LOCAL_PRICING_ROUTE), {"groups": []})
        request = client.opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer native-token")

    def test_false_success_is_rejected_even_if_legacy_code_is_zero(self):
        client = sync.Client("http://127.0.0.1:8080")
        client.opener = Mock()
        client.opener.open.return_value = io.BytesIO(b'{"success":false,"code":0,"data":null}')
        with self.assertRaises(RuntimeError):
            client.call("PATCH", sync.LOCAL_PRICING_ROUTE, {})

if __name__ == "__main__":
    unittest.main()
