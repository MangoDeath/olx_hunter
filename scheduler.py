"""
Async scheduler — polls OLX for each active search on a random interval,
runs the analyzer, and fires Telegram notifications for good deals.
"""
import asyncio
import logging
import random

from telegram import Bot

import db
from analyzer import analyze, comparable_prices
from bot import send_notification, send_price_drop
from config import (
    DEFAULT_DISCOUNT_THRESHOLD,
    MAX_PAGES,
    POLL_INTERVAL_MAX,
    POLL_INTERVAL_MIN,
    PRICE_DROP_THRESHOLD,
    ROLLING_AVG_DAYS,
)
from parser import normalize_title, scrape_search

logger = logging.getLogger(__name__)


async def run_once(bot: Bot) -> None:
    """Run one full scan cycle across all active searches."""
    searches = db.get_searches(active_only=True)
    if not searches:
        logger.info("No active searches, skipping cycle.")
        return

    for search in searches:
        try:
            await _process_search(bot, search)
        except Exception as exc:
            # never let one failing search kill the whole cycle
            logger.error(
                "Unhandled error processing search %s ('%s'): %s",
                search["id"], search["name"], exc,
                exc_info=True,
            )


async def _process_search(bot: Bot, search) -> None:
    search_id: int = search["id"]
    url: str = search["url"]

    logger.info("Scanning search %s: %s", search_id, search["name"])

    # run blocking HTTP + parse in executor so we don't block event loop
    loop = asyncio.get_event_loop()
    items = await loop.run_in_executor(None, scrape_search, url, MAX_PAGES)

    if not items:
        logger.info("No items returned for search %s", search_id)
        return

    new_count = 0
    notified_count = 0
    drop_count = 0

    for item in items:
        norm_title = normalize_title(item.title)
        is_new = not db.ad_exists(item.ad_id)

        if is_new:
            db.save_ad(
                ad_id=item.ad_id,
                search_id=search_id,
                title=item.title,
                normalized_title=norm_title,
                price=item.price,
                location=item.location,
                photo_url=item.photo_url,
                url=item.url,
            )
            new_count += 1
        else:
            # capture the previous price BEFORE recording the new one, so we can
            # detect a meaningful price drop on an ad we've already notified.
            old_price = db.get_last_price(item.ad_id)
            changed = db.update_price_if_changed(item.ad_id, item.price)

            if (
                changed
                and db.was_notified(item.ad_id)
                and not db.is_hidden(item.ad_id)
                and old_price and item.price
                and item.price < old_price
            ):
                drop_pct = (old_price - item.price) / old_price * 100
                if drop_pct >= PRICE_DROP_THRESHOLD:
                    sent = await send_price_drop(
                        bot=bot,
                        ad_id=item.ad_id,
                        title=item.title,
                        old_price=old_price,
                        new_price=item.price,
                        drop_pct=drop_pct,
                        location=item.location,
                        url=item.url,
                        photo_url=item.photo_url,
                    )
                    if sent:
                        db.mark_notified(item.ad_id, "price_drop")
                        drop_count += 1

        # skip first-time notification if already notified or hidden by user
        if db.was_notified(item.ad_id) or db.is_hidden(item.ad_id):
            continue

        titled_prices = db.get_recent_titled_prices(search_id, days=ROLLING_AVG_DAYS)
        recent_prices = comparable_prices(norm_title, titled_prices)

        result = analyze(
            price=item.price,
            min_price=search["min_price"],
            max_price=search["max_price"],
            discount_threshold=search["discount_threshold"] or DEFAULT_DISCOUNT_THRESHOLD,
            recent_prices=recent_prices,
        )

        if result.is_good:
            sent = await send_notification(
                bot=bot,
                ad_id=item.ad_id,
                title=item.title,
                price=item.price,
                location=item.location,
                url=item.url,
                photo_url=item.photo_url,
                result=result,
            )
            if sent:
                db.mark_notified(item.ad_id, result.reason)
                notified_count += 1

    logger.info(
        "Search %s done: %d new ads, %d notifications, %d price drops.",
        search_id, new_count, notified_count, drop_count,
    )


async def run_forever(bot: Bot) -> None:
    """
    Infinite loop: scan all searches, then sleep a random interval
    between POLL_INTERVAL_MIN and POLL_INTERVAL_MAX minutes.
    """
    logger.info(
        "Scheduler started. Interval: %d–%d min.",
        POLL_INTERVAL_MIN, POLL_INTERVAL_MAX,
    )
    while True:
        await run_once(bot)
        delay = random.uniform(POLL_INTERVAL_MIN * 60, POLL_INTERVAL_MAX * 60)
        logger.info("Next scan in %.0f seconds.", delay)
        await asyncio.sleep(delay)
