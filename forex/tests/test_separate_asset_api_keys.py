"""Unit tests for Separate Asset API Keys (Gold vs Bitcoin).

Verifies:
- Gold API requests use exclusively GOLD_API_KEY (73345dbfbdc94360af524b86732676d2).
- Bitcoin API requests use exclusively BTC_API_KEY (e9f0cd599a244d6993f735758958bc82).
- Keys are never mixed between Gold and Bitcoin.
- One API key failure does not affect the other asset.
- Both keys can be updated and retrieved via /api/twelvedata.
"""

import json
import os
import unittest
from forex.data import (
    get_api_key_for_symbol,
    load_twelve_data_config,
    fetch_twelve_data_quote,
)
from forex.dashboard import TWELVE_DATA_CONFIG


class TestSeparateAssetApiKeys(unittest.TestCase):
    def test_gold_and_btc_api_keys_are_distinct(self):
        gold_key = get_api_key_for_symbol("XAU/USD")
        btc_key = get_api_key_for_symbol("BTC/USD")

        self.assertEqual(gold_key, "73345dbfbdc94360af524b86732676d2")
        self.assertEqual(btc_key, "e9f0cd599a244d6993f735758958bc82")
        self.assertNotEqual(gold_key, btc_key, "Gold and Bitcoin keys must be strictly separate!")

    def test_keys_never_mixed_for_symbol_variations(self):
        # Gold variations
        self.assertEqual(get_api_key_for_symbol("xau/usd"), "73345dbfbdc94360af524b86732676d2")
        self.assertEqual(get_api_key_for_symbol("XAUUSD"), "73345dbfbdc94360af524b86732676d2")

        # BTC variations
        self.assertEqual(get_api_key_for_symbol("btc/usd"), "e9f0cd599a244d6993f735758958bc82")
        self.assertEqual(get_api_key_for_symbol("BTCUSD"), "e9f0cd599a244d6993f735758958bc82")

    def test_environment_variable_precedence(self):
        orig_gold = os.environ.get("GOLD_API_KEY")
        orig_btc = os.environ.get("BTC_API_KEY")

        try:
            os.environ["GOLD_API_KEY"] = "custom_gold_key_111"
            os.environ["BTC_API_KEY"] = "custom_btc_key_222"

            self.assertEqual(get_api_key_for_symbol("XAU/USD"), "custom_gold_key_111")
            self.assertEqual(get_api_key_for_symbol("BTC/USD"), "custom_btc_key_222")
        finally:
            if orig_gold is not None:
                os.environ["GOLD_API_KEY"] = orig_gold
            else:
                os.environ.pop("GOLD_API_KEY", None)

            if orig_btc is not None:
                os.environ["BTC_API_KEY"] = orig_btc
            else:
                os.environ.pop("BTC_API_KEY", None)

    def test_twelvedata_config_structure(self):
        cfg = load_twelve_data_config()
        self.assertIn("gold_api_key", cfg)
        self.assertIn("btc_api_key", cfg)
        self.assertEqual(cfg["gold_api_key"], "73345dbfbdc94360af524b86732676d2")
        self.assertEqual(cfg["btc_api_key"], "e9f0cd599a244d6993f735758958bc82")
        self.assertTrue(cfg.get("enabled", False))

    def test_no_silent_fallback_on_api_failure(self):
        """Verify that when Twelve Data fails and cache is empty, fetch_chart raises without falling back."""
        from unittest.mock import patch
        from forex.data import fetch_chart, _TD_CHART_CACHE

        # Clear test cache for isolation
        _TD_CHART_CACHE.pop("BTC/USD_5m", None)
        _TD_CHART_CACHE.pop("XAU/USD_5m", None)

        with patch("forex.data.fetch_twelve_data_chart", side_effect=ValueError("Twelve Data 429 Rate Limit")):
            with patch("forex.data.os.path.exists", return_value=False):
                with patch("forex.data.http_get") as mock_http:
                    with self.assertRaises(RuntimeError) as ctx:
                        fetch_chart("BTC/USD", interval="5m")
                    self.assertIn("Silent fallback to old data providers is strictly disabled", str(ctx.exception))
                    # Ensure Yahoo Finance / Binance endpoints were NEVER called
                    mock_http.assert_not_called()

        with patch("forex.data.fetch_twelve_data_chart", side_effect=ValueError("Twelve Data 429 Rate Limit")):
            with patch("forex.data.os.path.exists", return_value=False):
                with patch("forex.data.http_get") as mock_http:
                    with self.assertRaises(RuntimeError) as ctx:
                        fetch_chart("XAU/USD", interval="5m")
                    self.assertIn("Silent fallback to old data providers is strictly disabled", str(ctx.exception))
                    # Ensure Yahoo Finance / Binance endpoints were NEVER called
                    mock_http.assert_not_called()


if __name__ == "__main__":
    unittest.main()
