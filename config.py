import logging
import logging.handlers
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required env variable: {name}")
    return value


# ── secrets ────────────────────────────────────────────────────────────────────

TELEGRAM_TOKEN: str = _require("TELEGRAM_TOKEN")
MY_CHAT_ID: int = int(_require("MY_CHAT_ID"))

# ── scheduler ─────────────────────────────────────────────────────────────────

POLL_INTERVAL_MIN: int = int(os.getenv("POLL_INTERVAL_MIN", "10"))
POLL_INTERVAL_MAX: int = int(os.getenv("POLL_INTERVAL_MAX", "15"))

# ── analyzer defaults ──────────────────────────────────────────────────────────

DEFAULT_DISCOUNT_THRESHOLD: float = float(os.getenv("DEFAULT_DISCOUNT_THRESHOLD", "30.0"))
ROLLING_AVG_DAYS: int = int(os.getenv("ROLLING_AVG_DAYS", "14"))

# Re-alert on an already-notified ad if its price drops by at least this percent.
PRICE_DROP_THRESHOLD: float = float(os.getenv("PRICE_DROP_THRESHOLD", "15.0"))

# ── geo defaults (applied automatically to /add URLs without a city filter) ───

DEFAULT_CITY_ID: int = int(os.getenv("DEFAULT_CITY_ID", "87"))   # 87 = Астана
DEFAULT_DIST_KM: int = int(os.getenv("DEFAULT_DIST_KM", "100"))

# ── parser ─────────────────────────────────────────────────────────────────────

MAX_PAGES: int = int(os.getenv("MAX_PAGES", "3"))  # pages fetched per search cycle

# ── logging ────────────────────────────────────────────────────────────────────

LOG_FILE = Path("olx_hunter.log")


def setup_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))

    logging.basicConfig(level=logging.INFO, handlers=[handler, console])
