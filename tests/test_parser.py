"""
Tests for parser.py — all network calls are mocked.
Run with: python -m pytest tests/test_parser.py -v
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# make sure project root is importable when running from any cwd
sys.path.insert(0, str(Path(__file__).parent.parent))

from parser import (
    AdItem,
    _extract_ad_id,
    _extract_price,
    normalize_title,
    parse_listings,
    scrape_search,
)

FIXTURE_HTML = (Path(__file__).parent / "fixtures" / "olx_search.html").read_text(
    encoding="utf-8"
)
BASE_URL = "https://www.olx.kz/elektronika/?query=iphone"


# ── normalize_title ────────────────────────────────────────────────────────────

class TestNormalizeTitle:
    def test_lowercases(self):
        assert normalize_title("iPhone 15 PRO") == "iphone 15 pro"

    def test_strips_emoji(self):
        result = normalize_title("🔥 iPhone 15 Pro 🔥")
        assert "🔥" not in result
        assert "iphone" in result

    def test_strips_special_chars(self):
        result = normalize_title("iPhone!!! 15 Pro (новый)")
        assert "!" not in result
        assert "iphone" in result

    def test_collapses_whitespace(self):
        result = normalize_title("iphone   15   pro")
        assert result == "iphone 15 pro"

    def test_cyrillic_preserved(self):
        result = normalize_title("Айфон 15 Про — новый")
        assert "айфон" in result
        assert "про" in result


# ── _extract_price ─────────────────────────────────────────────────────────────

class TestExtractPrice:
    def test_plain_number(self):
        assert _extract_price("450000") == 450000.0

    def test_spaces_as_thousands_separator(self):
        assert _extract_price("1 200 000 тг") == 1200000.0

    def test_nbsp_separator(self):
        assert _extract_price("1\xa0500\xa0000 тг") == 1500000.0

    def test_decimal_comma(self):
        assert _extract_price("1,5 млн") == 1.5

    def test_non_numeric_returns_none(self):
        assert _extract_price("Договорная") is None

    def test_empty_returns_none(self):
        assert _extract_price("") is None

    def test_small_price(self):
        assert _extract_price("85 000 тг") == 85000.0


# ── _extract_ad_id ─────────────────────────────────────────────────────────────

class TestExtractAdId:
    def test_standard_olx_url(self):
        url = "https://www.olx.kz/d/obyavlenie/iphone-15-pro-ID123456789.html"
        assert _extract_ad_id(url) == "123456789"

    def test_uppercase_id(self):
        url = "https://www.olx.kz/d/obyavlenie/some-title-ID987654321.html"
        assert _extract_ad_id(url) == "987654321"

    def test_numeric_path_segment(self):
        url = "https://www.olx.kz/obyavlenie/12345678/"
        assert _extract_ad_id(url) == "12345678"

    def test_query_param(self):
        url = "https://www.olx.kz/listing?id=55555555"
        assert _extract_ad_id(url) == "55555555"

    def test_no_id_returns_none(self):
        url = "https://www.olx.kz/elektronika/"
        assert _extract_ad_id(url) is None

    def test_relative_url_still_works(self):
        url = "/d/obyavlenie/airpods-pro-ID444555666.html"
        assert _extract_ad_id(url) == "444555666"


# ── parse_listings ─────────────────────────────────────────────────────────────

class TestParseListings:
    def setup_method(self):
        self.items = parse_listings(FIXTURE_HTML, BASE_URL)

    def test_returns_four_valid_items(self):
        # card 5 has no link → skipped; 4 valid cards remain
        assert len(self.items) == 4

    def test_all_items_are_ad_item(self):
        assert all(isinstance(i, AdItem) for i in self.items)

    def test_first_item_fields(self):
        item = self.items[0]
        assert item.ad_id == "123456789"
        assert "iphone" in item.title.lower()
        assert item.price == 450000.0
        assert item.location == "Алматы"
        assert item.photo_url is not None
        assert item.url.endswith(".html")

    def test_second_item_price(self):
        assert self.items[1].price == 1200000.0

    def test_third_item_no_price(self):
        # "Договорная" → None
        assert self.items[2].price is None

    def test_fourth_item_no_photo(self):
        assert self.items[3].photo_url is None

    def test_all_items_have_url(self):
        assert all(i.url.startswith("http") for i in self.items)

    def test_empty_html_returns_empty_list(self):
        result = parse_listings("<html><body></body></html>", BASE_URL)
        assert result == []


# ── scrape_search (integration with mocked HTTP) ───────────────────────────────

class TestScrapeSearch:
    def test_returns_items_on_success(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = FIXTURE_HTML

        with patch("parser.requests.get", return_value=mock_resp):
            items = scrape_search(BASE_URL)

        assert len(items) == 4

    def test_returns_empty_list_on_403(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 403

        with patch("parser.requests.get", return_value=mock_resp), \
             patch("parser.time.sleep"):  # skip actual sleep in tests
            items = scrape_search(BASE_URL)

        assert items == []

    def test_returns_empty_list_on_network_error(self):
        import requests as req

        with patch("parser.requests.get", side_effect=req.ConnectionError("timeout")), \
             patch("parser.time.sleep"):
            items = scrape_search(BASE_URL)

        assert items == []

    def test_returns_empty_list_when_api_and_html_fail(self):
        with patch("parser._fetch_api", return_value=[]), \
             patch("parser.fetch_page", return_value=None):
            items = scrape_search(BASE_URL)

        assert items == []
