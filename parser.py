import json
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse, parse_qs, unquote

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

# ── User-Agent pool ────────────────────────────────────────────────────────────

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36 Edg/123.0.0.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) "
    "Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4_1) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4.1 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 OPR/108.0.0.0",
]

# ── Data class ─────────────────────────────────────────────────────────────────

@dataclass
class AdItem:
    ad_id: str
    title: str
    price: Optional[float]
    location: Optional[str]
    published_at: Optional[str]
    url: str
    photo_url: Optional[str]


# ── Helpers ────────────────────────────────────────────────────────────────────

def normalize_title(title: str) -> str:
    """Lowercase, strip emoji/special chars, keep alphanumeric + spaces."""
    title = title.lower()
    # remove emoji (broad unicode ranges)
    title = re.sub(
        r"[\U00010000-\U0010ffff"
        r"\U0001F300-\U0001F9FF"
        r"☀-⛿✀-➿]+",
        "",
        title,
        flags=re.UNICODE,
    )
    # keep only letters (any language), digits, spaces
    title = re.sub(r"[^\w\s]", " ", title, flags=re.UNICODE)
    title = re.sub(r"\s+", " ", title).strip()
    return title


def _extract_price(raw: str) -> Optional[float]:
    """Parse price string like '1 500 000 тг' → 1500000.0. Returns None if not parseable."""
    digits = re.sub(r"[^\d.,]", "", raw.replace(" ", "").replace("\xa0", ""))
    digits = digits.replace(",", ".")
    # take the first valid number
    match = re.search(r"\d+(\.\d+)?", digits)
    if match:
        try:
            return float(match.group())
        except ValueError:
            pass
    return None


def _extract_ad_id(url: str) -> Optional[str]:
    """
    Extract OLX ad id from URL.
    Handles patterns like:
      /d/obyavlenie/iphone-15-pro-ID123456789.html
      /obyavlenie/ID123456789/
      ?id=123456789
    """
    # most common: trailing numeric ID before .html
    match = re.search(r"-?ID(\d+)\.html", url, re.IGNORECASE)
    if match:
        return match.group(1)

    # fallback: last path segment of all digits
    path = urlparse(url).path.rstrip("/")
    last_seg = path.rsplit("/", 1)[-1]
    if re.fullmatch(r"\d+", last_seg):
        return last_seg

    # fallback: query param ?id=
    qs = parse_qs(urlparse(url).query)
    if "id" in qs:
        return qs["id"][0]

    # last resort: any long digit sequence in the path
    match = re.search(r"(\d{7,})", path)
    if match:
        return match.group(1)

    return None


def _build_headers() -> dict:
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
    }


OLX_API = "https://www.olx.kz/api/v1/offers/"
PAGE_SIZE = 50

# ── HTTP helpers ───────────────────────────────────────────────────────────────

def _get(url: str, params: dict | None = None, max_retries: int = 4, base_delay: float = 5.0) -> Optional[requests.Response]:
    """GET with exponential backoff on 403/429/503. Returns Response or None."""
    headers = _build_headers()
    headers["Accept"] = "application/json"

    for attempt in range(max_retries):
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=20, allow_redirects=True)

            if resp.status_code == 200:
                return resp

            if resp.status_code in (403, 429, 503):
                delay = base_delay * (2 ** attempt) + random.uniform(0, 2)
                logger.warning("HTTP %s — backoff %.1fs (attempt %d/%d)", resp.status_code, delay, attempt + 1, max_retries)
                time.sleep(delay)
                continue

            logger.error("HTTP %s for %s", resp.status_code, url)
            return None

        except requests.RequestException as exc:
            delay = base_delay * (2 ** attempt) + random.uniform(0, 2)
            logger.warning("Request error: %s — retry in %.1fs", exc, delay)
            time.sleep(delay)

    logger.error("Giving up on %s after %d attempts", url, max_retries)
    return None


# kept for backwards-compat with tests that mock fetch_page
def fetch_page(url: str, max_retries: int = 4, base_delay: float = 5.0) -> Optional[str]:
    resp = _get(url, max_retries=max_retries, base_delay=base_delay)
    return resp.text if resp else None


# ── URL → API params ───────────────────────────────────────────────────────────

def _url_to_api_params(url: str) -> dict:
    """
    Convert an OLX search page URL to OLX REST API query parameters.

    Handles:
      /q-{query}/           → query
      search[filter_float_price:to]  → filter_float_price:to
      search[filter_enum_*][0]       → filter_enum_*[0]
      search[order]                  → sort_by
    """
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=False)
    params: dict = {"limit": 50}

    # query from path segment /q-айфон/ or /d/q-айфон/
    for part in parsed.path.split("/"):
        if part.startswith("q-") and len(part) > 2:
            params["query"] = unquote(part[2:])
            break

    # fallback: explicit search[query] or plain ?query=
    if "query" not in params:
        for key in ("search[query]", "query"):
            if key in qs:
                params["query"] = qs[key][0]
                break

    # price filters and other search params
    for key, values in qs.items():
        # search[filter_float_price:to] → filter_float_price:to
        if key.startswith("search[") and key.endswith("]"):
            clean = key[len("search["):-1]
            params[clean] = values[0]
        # search[filter_enum_x][0] → filter_enum_x[0]
        elif key.startswith("search[") and "][" in key:
            inner = key[len("search["):]
            bracket = inner.index("]")
            field = inner[:bracket]
            index = inner[bracket + 1:]
            params[f"{field}{index}"] = values[0]

    # city_id and dist passed directly (not under search[])
    for key in ("city_id", "region_id", "dist"):
        if key in qs:
            params[key] = qs[key][0]

    # sort — default to newest first
    params.setdefault("sort_by", "created_at:desc")

    return params


# ── Parsing ────────────────────────────────────────────────────────────────────

def parse_listings(html: str, search_url: str) -> list[AdItem]:
    """
    Parse OLX search results page and return list of AdItem.

    OLX is a Next.js app — listings are embedded as JSON in
    <script id="__NEXT_DATA__"> rather than rendered HTML.
    Falls back to HTML scraping if the JSON block is not found.
    """
    # primary: extract from __NEXT_DATA__ JSON (Next.js)
    items = _parse_next_data(html, search_url)
    if items:
        logger.info("Parsed %d listings (JSON) from %s", len(items), search_url)
        return items

    # fallback: try HTML scraping (older OLX markup)
    items = _parse_html_cards(html, search_url)
    if items:
        logger.info("Parsed %d listings (HTML) from %s", len(items), search_url)
        return items

    logger.warning("No listings found on page: %s", search_url)
    return []


def _parse_next_data(html: str, search_url: str) -> list[AdItem]:
    """Extract listings from the __NEXT_DATA__ JSON block embedded by Next.js."""
    soup = BeautifulSoup(html, "lxml")
    tag = soup.find("script", {"id": "__NEXT_DATA__"})
    if not tag:
        return []

    try:
        data = json.loads(tag.string or "")
    except (json.JSONDecodeError, TypeError):
        logger.debug("Failed to decode __NEXT_DATA__ JSON")
        return []

    # walk possible paths where OLX puts the ads list
    ads_raw = (
        _dig(data, "props", "pageProps", "ads")
        or _dig(data, "props", "pageProps", "data", "ads")
        or _dig(data, "props", "pageProps", "listings")
        or []
    )

    parsed = urlparse(search_url)
    base = f"{parsed.scheme}://{parsed.netloc}"

    items: list[AdItem] = []
    for raw in ads_raw:
        try:
            item = _parse_next_ad(raw, base)
            if item:
                items.append(item)
        except Exception as exc:
            logger.debug("Skipping ad in __NEXT_DATA__: %s", exc)

    return items


def _dig(obj: dict, *keys):
    """Safely traverse nested dicts; returns None if any key is missing."""
    for key in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _parse_next_ad(raw: dict, base_url: str) -> Optional[AdItem]:
    """Parse one ad object from __NEXT_DATA__ JSON."""
    ad_id = str(raw.get("id", ""))
    if not ad_id:
        return None

    title = raw.get("title", "").strip()
    if not title:
        return None

    # URL
    url = raw.get("url", "")
    if url.startswith("/"):
        url = base_url + url

    # price — nested under params list or dedicated price key
    price: Optional[float] = None
    price_raw = raw.get("price")
    if isinstance(price_raw, dict):
        label = price_raw.get("display_value") or price_raw.get("regularPrice", {}).get("label", "")
        price = _extract_price(str(label))
    elif isinstance(price_raw, (int, float)):
        price = float(price_raw)
    else:
        # try params array
        for param in raw.get("params", []):
            if param.get("key") == "price":
                val = param.get("value", {})
                label = val.get("label", "") if isinstance(val, dict) else str(val)
                price = _extract_price(label)
                break

    # location
    location: Optional[str] = None
    loc = raw.get("location") or raw.get("map", {})
    if isinstance(loc, dict):
        location = loc.get("city_name") or loc.get("region_name") or loc.get("label")
    elif isinstance(loc, str):
        location = loc

    # published_at
    published_at: Optional[str] = raw.get("created_time") or raw.get("last_refresh_time")

    # photo — first item from photos array
    photo_url: Optional[str] = None
    photos = raw.get("photos") or raw.get("photo") or []
    if isinstance(photos, list) and photos:
        first = photos[0]
        if isinstance(first, dict):
            link = first.get("link") or first.get("url") or ""
            # OLX photo links contain {width} / {height} placeholders
            photo_url = link.replace("{width}", "644").replace("{height}", "461")
        elif isinstance(first, str):
            photo_url = first
    elif isinstance(photos, str):
        photo_url = photos

    return AdItem(
        ad_id=ad_id,
        title=title,
        price=price,
        location=location,
        published_at=published_at,
        url=url,
        photo_url=photo_url,
    )


def _parse_html_cards(html: str, search_url: str) -> list[AdItem]:
    """Legacy HTML scraping fallback."""
    soup = BeautifulSoup(html, "lxml")
    cards = soup.select("[data-cy='l-card']") or soup.select("div.offer-wrapper, li.offer")
    items = []
    for card in cards:
        try:
            item = _parse_card(card, search_url)
            if item:
                items.append(item)
        except Exception as exc:
            logger.debug("Failed to parse HTML card: %s", exc)
    return items


def _parse_card(card: BeautifulSoup, base_url: str) -> Optional[AdItem]:
    """Extract all fields from a single HTML listing card."""

    # ── link & ad_id ──
    link_tag = card.select_one("a[href]")
    if not link_tag:
        return None

    href = link_tag["href"]
    if href.startswith("/"):
        parsed = urlparse(base_url)
        href = f"{parsed.scheme}://{parsed.netloc}{href}"

    ad_id = _extract_ad_id(href)
    if not ad_id:
        return None

    # ── title ──
    title_tag = (
        card.select_one("h6")
        or card.select_one("[data-cy='ad-card-title']")
        or card.select_one("h3.offer-title")
        or card.select_one("strong.offer-title")
    )
    if not title_tag:
        return None
    title = title_tag.get_text(strip=True)
    if not title:
        return None

    # ── price ──
    price_tag = (
        card.select_one("[data-testid='ad-price']")
        or card.select_one("p[data-testid='ad-price']")
        or card.select_one(".price")
        or card.select_one("strong.price-label")
    )
    price: Optional[float] = None
    if price_tag:
        price = _extract_price(price_tag.get_text(strip=True))

    # ── location & date ──
    loc_tag = (
        card.select_one("[data-testid='location-date']")
        or card.select_one("p[data-testid='location-date']")
        or card.select_one(".offer-details__location")
    )
    location: Optional[str] = None
    published_at: Optional[str] = None
    if loc_tag:
        raw_loc = loc_tag.get_text(strip=True)
        parts = [p.strip() for p in raw_loc.split("-")]
        if parts:
            location = parts[0]
        if len(parts) > 1:
            published_at = parts[1]

    # ── photo ──
    img_tag = card.select_one("img[src]")
    photo_url: Optional[str] = None
    if img_tag:
        src = img_tag.get("src") or img_tag.get("data-src") or ""
        if src.startswith("http") and len(src) > 50:
            photo_url = src

    return AdItem(
        ad_id=ad_id,
        title=title,
        price=price,
        location=location,
        published_at=published_at,
        url=href,
        photo_url=photo_url,
    )


# ── OLX API fetch ──────────────────────────────────────────────────────────────

def _fetch_api(search_url: str, max_pages: int = 3) -> list[AdItem]:
    """
    Call OLX REST API across multiple pages and return all AdItems.
    Stops early if a page returns fewer results than PAGE_SIZE (last page).
    """
    base_params = _url_to_api_params(search_url)
    base_params["limit"] = PAGE_SIZE

    parsed = urlparse(search_url)
    base = f"{parsed.scheme}://{parsed.netloc}"

    seen_ids: set[str] = set()
    items: list[AdItem] = []

    for page in range(max_pages):
        params = {**base_params, "offset": page * PAGE_SIZE}
        resp = _get(OLX_API, params=params)
        if resp is None:
            break

        try:
            data = resp.json()
        except Exception as exc:
            logger.error("JSON decode error from OLX API (page %d): %s", page + 1, exc)
            break

        ads_raw = data.get("data") or []
        for raw in ads_raw:
            try:
                item = _parse_api_ad(raw, base)
                if item and item.ad_id not in seen_ids:
                    seen_ids.add(item.ad_id)
                    items.append(item)
            except Exception as exc:
                logger.debug("Skipping API ad: %s", exc)

        logger.debug("Page %d: %d ads fetched", page + 1, len(ads_raw))

        # last page — no point fetching more
        if len(ads_raw) < PAGE_SIZE:
            break

    return items


def _parse_api_ad(raw: dict, base_url: str) -> Optional[AdItem]:
    """Parse one ad object from the OLX REST API response."""
    ad_id = str(raw.get("id", ""))
    if not ad_id:
        return None

    title = (raw.get("title") or "").strip()
    if not title:
        return None

    url = raw.get("url", "")
    if url.startswith("/"):
        url = base_url + url

    # price is in params list under key "price"
    price: Optional[float] = None
    for param in raw.get("params", []):
        if param.get("key") == "price":
            val = param.get("value", {})
            if isinstance(val, dict):
                raw_price = val.get("value")
                if raw_price is not None and not val.get("arranged", False):
                    price = float(raw_price)
            break

    # location
    location: Optional[str] = None
    loc = raw.get("location") or {}
    city = loc.get("city", {})
    location = city.get("name") if isinstance(city, dict) else None

    # published_at
    published_at: Optional[str] = raw.get("created_time") or raw.get("last_refresh_time")

    # photo — first photo, replace {width}x{height} placeholders
    photo_url: Optional[str] = None
    photos = raw.get("photos") or []
    if photos:
        link = photos[0].get("link", "")
        if link:
            photo_url = link.replace("{width}", "644").replace("{height}", "461")

    return AdItem(
        ad_id=ad_id,
        title=title,
        price=price,
        location=location,
        published_at=published_at,
        url=url,
        photo_url=photo_url,
    )


# ── Public API ─────────────────────────────────────────────────────────────────

def scrape_search(url: str, max_pages: int = 3) -> list[AdItem]:
    """
    Fetch listings for a search URL across up to max_pages pages.
    Uses OLX REST API first, HTML as fallback.
    Never raises — returns [] on any failure so scheduler can continue.
    """
    try:
        items = _fetch_api(url, max_pages=max_pages)
        if items:
            logger.info("Parsed %d listings (API, %d pages) from %s", len(items), max_pages, url)
            return items

        # fallback to HTML parsing
        html = fetch_page(url)
        if html:
            return parse_listings(html, url)
    except Exception as exc:
        logger.error("scrape_search failed for %s: %s", url, exc)

    return []
