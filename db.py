import sqlite3
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

logger = logging.getLogger(__name__)

DB_PATH = Path("olx_hunter.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    min_price REAL,
    max_price REAL,
    discount_threshold REAL NOT NULL DEFAULT 30.0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ads (
    ad_id TEXT PRIMARY KEY,
    search_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    location TEXT,
    photo_url TEXT,
    url TEXT NOT NULL,
    first_seen TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (search_id) REFERENCES searches(id)
);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad_id TEXT NOT NULL,
    price REAL,
    recorded_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (ad_id) REFERENCES ads(ad_id)
);

CREATE TABLE IF NOT EXISTS notifications_sent (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad_id TEXT NOT NULL,
    sent_at TEXT NOT NULL DEFAULT (datetime('now')),
    reason TEXT NOT NULL,
    FOREIGN KEY (ad_id) REFERENCES ads(ad_id)
);

CREATE TABLE IF NOT EXISTS user_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad_id TEXT NOT NULL,
    action TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (ad_id) REFERENCES ads(ad_id)
);
"""


def init_db() -> None:
    """Create all tables if they don't exist."""
    with get_conn() as conn:
        conn.executescript(SCHEMA)
    logger.info("Database initialised at %s", DB_PATH)


@contextmanager
def get_conn() -> Generator[sqlite3.Connection, None, None]:
    """Context manager that yields a connection with row_factory set."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── searches ──────────────────────────────────────────────────────────────────

def add_search(name: str, url: str) -> int:
    """Insert a new search and return its id."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO searches (name, url) VALUES (?, ?)", (name, url)
        )
        return cur.lastrowid


def get_searches(active_only: bool = True) -> list[sqlite3.Row]:
    with get_conn() as conn:
        if active_only:
            return conn.execute(
                "SELECT * FROM searches WHERE active = 1"
            ).fetchall()
        return conn.execute("SELECT * FROM searches").fetchall()


def get_search(search_id: int) -> sqlite3.Row | None:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM searches WHERE id = ?", (search_id,)
        ).fetchone()


def update_search_prices(
    search_id: int, min_price: float | None, max_price: float | None
) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE searches SET min_price = ?, max_price = ? WHERE id = ?",
            (min_price, max_price, search_id),
        )


def update_search_discount(search_id: int, threshold: float) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE searches SET discount_threshold = ? WHERE id = ?",
            (threshold, search_id),
        )


def set_search_active(search_id: int, active: bool) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE searches SET active = ? WHERE id = ?",
            (1 if active else 0, search_id),
        )


def delete_search(search_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM searches WHERE id = ?", (search_id,))


# ── ads & price_history ────────────────────────────────────────────────────────

def ad_exists(ad_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM ads WHERE ad_id = ?", (ad_id,)
        ).fetchone()
        return row is not None


def save_ad(
    ad_id: str,
    search_id: int,
    title: str,
    normalized_title: str,
    price: float | None,
    location: str | None,
    photo_url: str | None,
    url: str,
) -> None:
    """Insert ad + first price_history record. Skips if ad_id already exists."""
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO ads
                (ad_id, search_id, title, normalized_title, location, photo_url, url)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (ad_id, search_id, title, normalized_title, location, photo_url, url),
        )
        conn.execute(
            "INSERT INTO price_history (ad_id, price) VALUES (?, ?)",
            (ad_id, price),
        )


def get_last_price(ad_id: str) -> float | None:
    """Return the most recently recorded price for an ad, or None."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT price FROM price_history
            WHERE ad_id = ?
            ORDER BY recorded_at DESC
            LIMIT 1
            """,
            (ad_id,),
        ).fetchone()
        return row["price"] if row else None


def update_price_if_changed(ad_id: str, new_price: float | None) -> bool:
    """Add a price_history record only if price changed. Returns True if recorded."""
    with get_conn() as conn:
        last = conn.execute(
            """
            SELECT price FROM price_history
            WHERE ad_id = ?
            ORDER BY recorded_at DESC
            LIMIT 1
            """,
            (ad_id,),
        ).fetchone()
        if last is None or last["price"] != new_price:
            conn.execute(
                "INSERT INTO price_history (ad_id, price) VALUES (?, ?)",
                (ad_id, new_price),
            )
            return True
        return False


def get_recent_titled_prices(
    search_id: int, days: int = 14
) -> list[tuple[str, float]]:
    """
    Return (normalized_title, price) pairs for all priced ads in a search
    over the last N days. Token-based similarity filtering is done in Python
    (see analyzer.comparable_prices) — SQL LIKE is too crude for product matching.
    """
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT a.normalized_title AS title, ph.price AS price
            FROM price_history ph
            JOIN ads a ON a.ad_id = ph.ad_id
            WHERE a.search_id = ?
              AND ph.price IS NOT NULL
              AND ph.recorded_at >= datetime('now', ? || ' days')
            """,
            (search_id, f"-{days}"),
        ).fetchall()
        return [(r["title"], r["price"]) for r in rows]


def get_price_history_for_ad(ad_id: str) -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT price, recorded_at FROM price_history
            WHERE ad_id = ?
            ORDER BY recorded_at ASC
            """,
            (ad_id,),
        ).fetchall()


def get_price_history_for_search(search_id: int, days: int = 30) -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT ph.price, ph.recorded_at
            FROM price_history ph
            JOIN ads a ON a.ad_id = ph.ad_id
            WHERE a.search_id = ?
              AND ph.price IS NOT NULL
              AND ph.recorded_at >= datetime('now', ? || ' days')
            ORDER BY ph.recorded_at ASC
            """,
            (search_id, f"-{days}"),
        ).fetchall()


# ── notifications & actions ────────────────────────────────────────────────────

def was_notified(ad_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM notifications_sent WHERE ad_id = ?", (ad_id,)
        ).fetchone()
        return row is not None


def mark_notified(ad_id: str, reason: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO notifications_sent (ad_id, reason) VALUES (?, ?)",
            (ad_id, reason),
        )


def is_hidden(ad_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_actions WHERE ad_id = ? AND action = 'hidden'",
            (ad_id,),
        ).fetchone()
        return row is not None


def record_user_action(ad_id: str, action: str) -> None:
    """Record 'hidden' or 'bought' action for an ad."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO user_actions (ad_id, action) VALUES (?, ?)",
            (ad_id, action),
        )


# ── stats ──────────────────────────────────────────────────────────────────────

def get_stats(period_days: int) -> list[sqlite3.Row]:
    """Aggregate per-search stats for the last N days."""
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT
                s.id,
                s.name,
                COUNT(DISTINCT a.ad_id)                        AS total_ads,
                COUNT(DISTINCT ns.ad_id)                       AS notified_ads,
                AVG(ph.price)                                  AS avg_price
            FROM searches s
            LEFT JOIN ads a        ON a.search_id = s.id
                AND a.first_seen >= datetime('now', ? || ' days')
            LEFT JOIN price_history ph ON ph.ad_id = a.ad_id AND ph.price IS NOT NULL
            LEFT JOIN notifications_sent ns ON ns.ad_id = a.ad_id
                AND ns.sent_at >= datetime('now', ? || ' days')
            GROUP BY s.id
            """,
            (f"-{period_days}", f"-{period_days}"),
        ).fetchall()


def get_top_deals(period_days: int, limit: int = 5) -> list[sqlite3.Row]:
    """Return top N cheapest notified ads for the period."""
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT a.ad_id, a.title, a.url, MIN(ph.price) AS min_price, s.name AS search_name
            FROM ads a
            JOIN price_history ph ON ph.ad_id = a.ad_id AND ph.price IS NOT NULL
            JOIN searches s ON s.id = a.search_id
            WHERE a.ad_id IN (SELECT ad_id FROM notifications_sent)
              AND a.first_seen >= datetime('now', ? || ' days')
            GROUP BY a.ad_id
            ORDER BY min_price ASC
            LIMIT ?
            """,
            (f"-{period_days}", limit),
        ).fetchall()
