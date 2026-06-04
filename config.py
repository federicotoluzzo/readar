"""
config.py
---------
Centralised configuration and constants for the Readar prospecting system.
All sensitive values are loaded from environment variables (or a .env file).
"""

import os
import logging
from pathlib import Path
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# .env loading
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# Secrets – raise early if critical values are missing
# ---------------------------------------------------------------------------
GEMINI_API_KEY: str = os.environ.get("GEMINI_API_KEY", "")
TELEGRAM_BOT_TOKEN: str = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str = os.environ.get("TELEGRAM_CHAT_ID", "")

_missing = [
    name for name, val in [
        ("GEMINI_API_KEY", GEMINI_API_KEY),
        ("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN),
        ("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID),
    ]
    if not val
]
if _missing:
    raise EnvironmentError(
        f"[config] Missing required environment variables: {', '.join(_missing)}\n"
        f"Copy .env.example to .env and fill in your credentials."
    )

# ---------------------------------------------------------------------------
# Gemini settings
# ---------------------------------------------------------------------------
# Available models — keys used by /model command
VALID_GEMINI_MODELS: dict[str, str] = {
    "lite":     "gemini-3.1-flash-lite",
    "flash":    "gemini-3.5-flash",
    "pro":      "gemini-3.1-pro",
    "flash3":   "gemini-3-flash",
}
# Active model — can be overridden at runtime via /model command
GEMINI_MODEL: str = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
# Maximum images per listing sent to Vision
GEMINI_MAX_IMAGES: int = 3
# A listing is a "target" if score <= this threshold
SCORE_THRESHOLD: int = 3

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
DB_PATH: Path = BASE_DIR / "data" / "readar.db"

# ---------------------------------------------------------------------------
# Scraper / Playwright settings
# ---------------------------------------------------------------------------
# How many listings to pull per scraping run (per platform)
SCRAPE_LIMIT: int = 30
# Page navigation timeout in milliseconds
PAGE_TIMEOUT_MS: int = 60_000
# Time to wait after page load before scraping, in milliseconds
PAGE_SETTLE_MS: int = 2_500
# User-agent string (common desktop Chrome UA)
USER_AGENT: str = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# Search area — configured via .env, never hardcoded
# ---------------------------------------------------------------------------
# City slug used in platform URLs  (e.g. "roma", "milano", "napoli", "torino")
SEARCH_CITY: str = os.environ.get("SEARCH_CITY", "roma").lower().strip()

# For Idealista the city slug is doubled (e.g. "roma-roma", "milano-milano")
# Override this only if your city uses a different Idealista slug.
SEARCH_CITY_IDEALISTA: str = os.environ.get(
    "SEARCH_CITY_IDEALISTA", f"{SEARCH_CITY}-{SEARCH_CITY}"
)

# Italian region slug used by Casa.it  (e.g. "lazio", "lombardia", "campania")
SEARCH_REGION: str = os.environ.get("SEARCH_REGION", "lazio").lower().strip()

# Maximum listing price in euros
SEARCH_MAX_PRICE: int = int(os.environ.get("SEARCH_MAX_PRICE", "500000"))

# Minimum floor area in square metres
SEARCH_MIN_SQM: int = int(os.environ.get("SEARCH_MIN_SQM", "50"))

# Minimum listing price in euros (skip cheap listings with no photo budget)
SEARCH_MIN_PRICE: int = int(os.environ.get("SEARCH_MIN_PRICE", "0"))


# ---------------------------------------------------------------------------
# Target platforms  (URLs built dynamically from the search settings above)
# Each entry is a dict with:
#   name        – human-readable label
#   search_url  – the URL to load
#   platform    – key used by scraper.py to select the right extractor
# ---------------------------------------------------------------------------
TARGET_PLATFORMS: list[dict] = [
    {
        "name": "Immobiliare.it",
        "search_url": (
            f"https://www.immobiliare.it/vendita-case/{SEARCH_CITY}/"
            f"?prezzoMassimo={SEARCH_MAX_PRICE}&superficie[min]={SEARCH_MIN_SQM}"
        ),
        "platform": "immobiliare",
    },
    {
        "name": "Idealista.it",
        "search_url": (
            f"https://www.idealista.it/vendita-case/{SEARCH_CITY_IDEALISTA}/"
            "?ordine=pubblicazione-desc"
        ),
        "platform": "idealista",
    },
    {
        "name": "Casa.it",
        "search_url": (
            f"https://www.casa.it/vendita/residenziale/{SEARCH_REGION}/{SEARCH_CITY}/"
        ),
        "platform": "casait",
    },
]

# ---------------------------------------------------------------------------
# HTTP / network settings
# ---------------------------------------------------------------------------
# Timeout for downloading listing images (seconds)
IMAGE_DOWNLOAD_TIMEOUT: int = 15
# Timeout for Telegram API calls (seconds)
TELEGRAM_TIMEOUT: int = 10

# ---------------------------------------------------------------------------
# Orchestration loop
# ---------------------------------------------------------------------------
# Seconds to sleep between full scraping cycles
CYCLE_SLEEP_SECONDS: int = 3600  # 1 hour

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_LEVEL: str = os.environ.get("LOG_LEVEL", "INFO").upper()
LOG_FORMAT: str = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
LOG_DATE_FORMAT: str = "%Y-%m-%d %H:%M:%S"


def configure_logging() -> None:
    """Apply the global logging configuration."""
    logging.basicConfig(
        level=getattr(logging, LOG_LEVEL, logging.INFO),
        format=LOG_FORMAT,
        datefmt=LOG_DATE_FORMAT,
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(BASE_DIR / "readar.log", encoding="utf-8"),
        ],
    )
