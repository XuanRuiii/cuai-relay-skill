import unittest

from test_sync import public_pool, reference_prices
import sync


class TokenTierPreservationTests(unittest.TestCase):
    def test_renamed_tier_preserves_local_cache_price_only_at_matching_bounds(self):
        pool = public_pool()
        catalog = {"schema_version": 2, "complete": True, "user_id": 42,
                   "revision": "catalog-1", "groups": [pool]}
        prices = reference_prices(catalog)
        prices["groups"][0]["models"][0]["reference_price"] = {
            "currency": "USD", "billing_mode": "token", "price_unit": "million_tokens",
            "token_tiers": [
                {"name": "renamed", "max_context_inclusive": 100,
                 "input_price": 20, "output_price": 40, "cache_write_price": 3},
                {"name": "other", "min_context_exclusive": 110, "input_price": 30, "output_price": 50},
            ],
        }
        local_cards = [{
            "models": ["model-a"], "billing_mode": "token", "intervals": [
                {"min_tokens": 0, "max_tokens": 100, "tier_label": "original",
                 "cache_read_price": .8, "cache_write_multiplier": 2},
                {"min_tokens": 100, "tier_label": "other", "cache_read_price": .9},
            ],
        }]

        sync.checked_reference_prices(prices, catalog)
        local = sync.reference_price_cards(pool, prices["groups"][0], local_cards)[0]
        public = sync.reference_price_cards(pool, prices["groups"][0])[0]

        first, second = local["intervals"]
        self.assertEqual(first["tier_label"], "renamed")
        self.assertEqual(first["cache_read_price"], .8)
        self.assertEqual(local["cache_read_price"], .8)
        self.assertEqual(first["cache_write_price"], 3 / 1_000_000)
        self.assertNotIn("cache_write_multiplier", first)
        self.assertNotIn("cache_read_price", second)
        self.assertNotIn("cache_read_price", public["intervals"][0])
        self.assertNotIn("cache_read_price", public)
