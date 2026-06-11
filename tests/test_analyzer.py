"""
Tests for analyzer.py
Run with: python -m pytest tests/test_analyzer.py -v
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from analyzer import (
    AnalysisResult,
    _discount_vs_avg,
    _in_price_range,
    _rolling_average,
    _significant_tokens,
    _is_similar,
    analyze,
    comparable_prices,
    format_notification_suffix,
)


# ── _rolling_average ───────────────────────────────────────────────────────────

class TestRollingAverage:
    def test_simple_average(self):
        assert _rolling_average([100.0, 200.0, 300.0]) == 200.0

    def test_single_value(self):
        assert _rolling_average([500.0]) == 500.0

    def test_empty_list_returns_none(self):
        assert _rolling_average([]) is None

    def test_ignores_zeros(self):
        assert _rolling_average([0.0, 100.0, 200.0]) == 150.0

    def test_ignores_none_values(self):
        assert _rolling_average([None, 100.0, 300.0]) == 200.0  # type: ignore

    def test_all_zero_returns_none(self):
        assert _rolling_average([0.0, 0.0]) is None


# ── _in_price_range ────────────────────────────────────────────────────────────

class TestInPriceRange:
    def test_within_range(self):
        assert _in_price_range(150_000, 100_000, 200_000) is True

    def test_at_min_boundary(self):
        assert _in_price_range(100_000, 100_000, 200_000) is True

    def test_at_max_boundary(self):
        assert _in_price_range(200_000, 100_000, 200_000) is True

    def test_below_min(self):
        assert _in_price_range(50_000, 100_000, 200_000) is False

    def test_above_max(self):
        assert _in_price_range(250_000, 100_000, 200_000) is False

    def test_no_bounds_returns_false(self):
        # both None means filter is disabled
        assert _in_price_range(999_999, None, None) is False

    def test_only_min_bound(self):
        assert _in_price_range(150_000, 100_000, None) is True
        assert _in_price_range(50_000, 100_000, None) is False

    def test_only_max_bound(self):
        assert _in_price_range(150_000, None, 200_000) is True
        assert _in_price_range(250_000, None, 200_000) is False


# ── _discount_vs_avg ───────────────────────────────────────────────────────────

class TestDiscountVsAvg:
    def test_30_percent_discount(self):
        # price 700, avg 1000 → 30% cheaper
        assert _discount_vs_avg(700.0, 1000.0) == 30.0

    def test_zero_discount(self):
        assert _discount_vs_avg(1000.0, 1000.0) == 0.0

    def test_price_above_avg_negative(self):
        result = _discount_vs_avg(1200.0, 1000.0)
        assert result is not None and result < 0

    def test_none_avg_returns_none(self):
        assert _discount_vs_avg(500.0, None) is None

    def test_zero_avg_returns_none(self):
        assert _discount_vs_avg(500.0, 0.0) is None

    def test_rounding(self):
        # 333/1000 = 33.3%
        assert _discount_vs_avg(667.0, 1000.0) == 33.3


# ── analyze (main logic) ───────────────────────────────────────────────────────

class TestAnalyze:
    # --- price_limit cases ---

    def test_price_in_range_is_good(self):
        result = analyze(
            price=150_000,
            min_price=100_000,
            max_price=200_000,
            discount_threshold=30.0,
            recent_prices=[],
        )
        assert result.is_good is True
        assert result.reason == "price_limit"

    def test_price_above_range_is_not_good_without_discount(self):
        result = analyze(
            price=300_000,
            min_price=100_000,
            max_price=200_000,
            discount_threshold=30.0,
            recent_prices=[],
        )
        assert result.is_good is False

    # --- discount cases ---

    def test_discount_triggers_when_threshold_met(self):
        # avg = 1_000_000, price = 650_000 → 35% discount ≥ 30%
        result = analyze(
            price=650_000,
            min_price=None,
            max_price=None,
            discount_threshold=30.0,
            recent_prices=[1_000_000, 1_000_000, 1_000_000],
        )
        assert result.is_good is True
        assert result.reason == "discount"
        assert result.discount_pct == 35.0

    def test_discount_not_triggered_below_threshold(self):
        # avg = 1_000_000, price = 800_000 → 20% discount < 30%
        result = analyze(
            price=800_000,
            min_price=None,
            max_price=None,
            discount_threshold=30.0,
            recent_prices=[1_000_000, 1_000_000, 1_000_000],
        )
        assert result.is_good is False

    def test_discount_exactly_at_threshold(self):
        # avg = 1_000_000, price = 700_000 → exactly 30%
        result = analyze(
            price=700_000,
            min_price=None,
            max_price=None,
            discount_threshold=30.0,
            recent_prices=[1_000_000, 1_000_000, 1_000_000],
        )
        assert result.is_good is True
        assert result.reason == "discount"

    def test_no_recent_prices_no_discount(self):
        result = analyze(
            price=100_000,
            min_price=None,
            max_price=None,
            discount_threshold=30.0,
            recent_prices=[],
        )
        assert result.is_good is False
        assert result.avg_price is None

    # --- none price ---

    def test_none_price_is_not_good(self):
        result = analyze(
            price=None,
            min_price=100_000,
            max_price=200_000,
            discount_threshold=30.0,
            recent_prices=[1_000_000],
        )
        assert result.is_good is False

    # --- OR logic: price_limit wins even if discount also qualifies ---

    def test_price_limit_takes_priority_over_discount(self):
        # price in range AND below average by 40%
        result = analyze(
            price=150_000,
            min_price=100_000,
            max_price=200_000,
            discount_threshold=30.0,
            recent_prices=[250_000, 250_000, 250_000],
        )
        assert result.is_good is True
        assert result.reason == "price_limit"

    # --- avg is returned even when not good ---

    def test_avg_price_returned_when_not_good(self):
        result = analyze(
            price=900_000,
            min_price=None,
            max_price=None,
            discount_threshold=30.0,
            recent_prices=[1_000_000, 1_000_000],
        )
        assert result.avg_price == 1_000_000.0
        assert result.is_good is False


# ── format_notification_suffix ─────────────────────────────────────────────────

class TestFormatNotificationSuffix:
    def test_discount_reason_formats_correctly(self):
        result = AnalysisResult(
            is_good=True,
            reason="discount",
            discount_pct=35.0,
            avg_price=1_000_000.0,
        )
        text = format_notification_suffix(result)
        assert "35%" in text
        assert "1 000 000" in text
        assert "💎" in text

    def test_price_limit_reason_returns_empty(self):
        result = AnalysisResult(
            is_good=True,
            reason="price_limit",
            discount_pct=None,
            avg_price=None,
        )
        assert format_notification_suffix(result) == ""

    def test_not_good_returns_empty(self):
        result = AnalysisResult(
            is_good=False, reason="", discount_pct=None, avg_price=None
        )
        assert format_notification_suffix(result) == ""


# ── _significant_tokens ────────────────────────────────────────────────────────

class TestSignificantTokens:
    def test_splits_and_keeps_meaningful(self):
        assert _significant_tokens("iphone 15 pro 128gb") == {"iphone", "15", "pro", "128gb"}

    def test_drops_single_char_tokens(self):
        assert "a" not in _significant_tokens("iphone a pro")

    def test_drops_stopwords(self):
        toks = _significant_tokens("iphone 15 pro новый срочно продам")
        assert "новый" not in toks
        assert "срочно" not in toks
        assert "iphone" in toks

    def test_empty_title(self):
        assert _significant_tokens("") == set()


# ── _is_similar ────────────────────────────────────────────────────────────────

class TestIsSimilar:
    def test_same_model_different_storage_matches(self):
        a = _significant_tokens("iphone 15 pro 128gb")
        b = _significant_tokens("iphone 15 pro 256gb")
        assert _is_similar(a, b) is True

    def test_different_generation_does_not_match(self):
        a = _significant_tokens("iphone 15 pro 128gb")
        b = _significant_tokens("iphone 13")
        assert _is_similar(a, b) is False

    def test_completely_different_product(self):
        a = _significant_tokens("iphone 15 pro")
        b = _significant_tokens("samsung galaxy s24 ultra")
        assert _is_similar(a, b) is False

    def test_empty_sets_never_match(self):
        assert _is_similar(set(), {"iphone"}) is False
        assert _is_similar({"iphone"}, set()) is False

    def test_same_generation_matches(self):
        a = _significant_tokens("iphone 15 pro 128gb")
        b = _significant_tokens("iphone 15")
        assert _is_similar(a, b) is True


# ── comparable_prices ──────────────────────────────────────────────────────────

class TestComparablePrices:
    def test_filters_to_matching_product(self):
        target = "iphone 15 pro 128gb"
        rows = [
            ("iphone 15 pro 256gb", 480_000.0),   # match
            ("iphone 15 pro новый", 510_000.0),    # match
            ("iphone 13 64gb", 250_000.0),          # different gen — no
            ("samsung galaxy s24", 600_000.0),      # different brand — no
        ]
        prices = comparable_prices(target, rows)
        assert sorted(prices) == [480_000.0, 510_000.0]

    def test_ignores_none_and_zero_prices(self):
        rows = [
            ("iphone 15 pro 128gb", None),
            ("iphone 15 pro 256gb", 0.0),
            ("iphone 15 pro 512gb", 500_000.0),
        ]
        assert comparable_prices("iphone 15 pro 128gb", rows) == [500_000.0]

    def test_empty_target_returns_empty(self):
        assert comparable_prices("", [("iphone 15", 100.0)]) == []

    def test_no_matches_returns_empty(self):
        rows = [("samsung galaxy s24", 600_000.0)]
        assert comparable_prices("iphone 15 pro", rows) == []
