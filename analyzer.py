import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# Common filler words that carry no product identity — excluded from token matching.
_STOPWORDS = {
    "новый", "новая", "новое", "продам", "продаю", "продается", "продаётся",
    "срочно", "торг", "бу", "идеал", "идеальном", "состояние", "состоянии",
    "хорошем", "отличном", "цена", "недорого", "дешево", "обмен", "оригинал",
    "са", "сатылады", "арзан", "бар", "for", "sale", "б", "у",
}

# How many meaningful tokens two titles must share to be considered the same product.
_MIN_SHARED_TOKENS = 2
# Minimum Jaccard overlap as a secondary guard against over-broad matches.
_MIN_JACCARD = 0.3


@dataclass
class AnalysisResult:
    is_good: bool
    reason: str                    # "price_limit" | "discount" | ""
    discount_pct: Optional[float]  # set only when reason == "discount"
    avg_price: Optional[float]     # rolling average used for comparison


# ── product similarity ─────────────────────────────────────────────────────────

def _significant_tokens(normalized_title: str) -> set[str]:
    """Split a normalized title into meaningful tokens (drop stopwords / 1-char)."""
    return {
        tok
        for tok in normalized_title.split()
        if len(tok) >= 2 and tok not in _STOPWORDS
    }


def _is_similar(target: set[str], candidate: set[str]) -> bool:
    """
    True if two token sets describe the same product.
    Requires a minimum number of shared tokens AND a minimum Jaccard overlap.
    """
    if not target or not candidate:
        return False

    shared = target & candidate
    # require all of target when target is tiny, else a fixed minimum
    needed = min(_MIN_SHARED_TOKENS, len(target))
    if len(shared) < needed:
        return False

    union = target | candidate
    jaccard = len(shared) / len(union)
    return jaccard >= _MIN_JACCARD


def comparable_prices(
    target_normalized_title: str,
    titled_prices: list[tuple[str, float]],
) -> list[float]:
    """
    From (normalized_title, price) pairs, return prices of ads that describe
    the same product as the target — using token-overlap similarity rather than
    a naive substring match. This is what feeds the rolling average.
    """
    target = _significant_tokens(target_normalized_title)
    if not target:
        return []

    out: list[float] = []
    for title, price in titled_prices:
        if price is None or price <= 0:
            continue
        if _is_similar(target, _significant_tokens(title)):
            out.append(price)
    return out


def analyze(
    price: Optional[float],
    min_price: Optional[float],
    max_price: Optional[float],
    discount_threshold: float,
    recent_prices: list[float],
) -> AnalysisResult:
    """
    Decide whether an ad is a good deal.

    Conditions (OR logic — either one triggers a notification):
    1. price_limit : price is within [min_price, max_price]
    2. discount    : price is below rolling average of recent_prices
                     by at least discount_threshold percent

    recent_prices  — prices of similar ads over the last 14 days, produced by
                     comparable_prices() (token-overlap matched, not substring)
    discount_threshold — e.g. 30.0 means "30% cheaper than average"
    """
    if price is None:
        return AnalysisResult(is_good=False, reason="", discount_pct=None, avg_price=None)

    avg = _rolling_average(recent_prices)

    # ── condition 1: price range ──
    in_range = _in_price_range(price, min_price, max_price)
    if in_range:
        return AnalysisResult(
            is_good=True,
            reason="price_limit",
            discount_pct=_discount_vs_avg(price, avg),
            avg_price=avg,
        )

    # ── condition 2: discount vs rolling average ──
    if avg is not None and discount_threshold > 0:
        discount_pct = _discount_vs_avg(price, avg)
        if discount_pct is not None and discount_pct >= discount_threshold:
            return AnalysisResult(
                is_good=True,
                reason="discount",
                discount_pct=discount_pct,
                avg_price=avg,
            )

    return AnalysisResult(is_good=False, reason="", discount_pct=None, avg_price=avg)


# ── helpers ────────────────────────────────────────────────────────────────────

def _rolling_average(prices: list[float]) -> Optional[float]:
    """Return mean of a non-empty list, else None."""
    clean = [p for p in prices if p is not None and p > 0]
    if not clean:
        return None
    return sum(clean) / len(clean)


def _in_price_range(
    price: float,
    min_price: Optional[float],
    max_price: Optional[float],
) -> bool:
    """
    True if price fits within the configured range.
    If both bounds are None — range filter is disabled.
    If only one bound is set — acts as a one-sided constraint.
    """
    if min_price is None and max_price is None:
        return False
    if min_price is not None and price < min_price:
        return False
    if max_price is not None and price > max_price:
        return False
    return True


def _discount_vs_avg(price: float, avg: Optional[float]) -> Optional[float]:
    """Return how many percent cheaper price is vs avg. None if avg is None/zero."""
    if avg is None or avg <= 0:
        return None
    return round((avg - price) / avg * 100, 1)


def format_notification_suffix(result: AnalysisResult) -> str:
    """
    Build the extra text appended to a Telegram notification caption.
    Returns empty string for non-discount results.
    """
    if result.reason == "discount" and result.discount_pct is not None and result.avg_price is not None:
        avg_fmt = _fmt_price(result.avg_price)
        return f"💎 На {result.discount_pct:.0f}% дешевле средней ({avg_fmt} тг)"
    return ""


def _fmt_price(price: float) -> str:
    """Format price with space thousands separator: 1500000 → '1 500 000'."""
    return f"{int(price):,}".replace(",", " ")
