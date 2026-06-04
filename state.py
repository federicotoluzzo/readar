"""
state.py
--------
Shared mutable runtime state for the Readar system.

Single source of truth for all runtime-configurable settings.
Both the scraping loop and the Telegram command handler read/write this object.
Mutations are persisted back to .env so they survive restarts.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import config

logger = logging.getLogger(__name__)

# Valid platform keys — must match scraper._EXTRACTOR_MAP
PLATFORM_KEYS = {"immobiliare", "idealista", "casait"}
PLATFORM_LABELS = {
    "immobiliare": "Immobiliare.it",
    "idealista":   "Idealista.it",
    "casait":      "Casa.it",
}


class RuntimeState:
    def __init__(self) -> None:
        # ── Search parameters ──────────────────────────────────────────
        self.city: str                 = config.SEARCH_CITY
        self.region: str               = config.SEARCH_REGION
        self.max_price: int            = config.SEARCH_MAX_PRICE
        self.min_price: int            = config.SEARCH_MIN_PRICE
        self.min_sqm: int              = config.SEARCH_MIN_SQM
        self.score_threshold: int      = config.SCORE_THRESHOLD
        self.cycle_sleep_seconds: int  = config.CYCLE_SLEEP_SECONDS

        # ── Platform toggles ───────────────────────────────────────────
        # Keys in this set are skipped during build_platforms()
        self.disabled_platforms: set[str] = set()

        # ── Daily digest ───────────────────────────────────────────────
        # "HH:MM" local time to send daily summary, or "" to disable
        self.digest_time: str = ""

        # ── Control flags ──────────────────────────────────────────────
        self.paused: bool          = False
        self.scan_requested: bool  = False
        self.wakeup_event: asyncio.Event = asyncio.Event()

        # ── Thread safety ──────────────────────────────────────────────
        self._lock: asyncio.Lock = asyncio.Lock()

    def locked(self) -> asyncio.Lock:
        return self._lock

    # ------------------------------------------------------------------
    # Dynamic platform URL builder
    # ------------------------------------------------------------------

    def build_platforms(self) -> list[dict]:
        """Return enabled platforms with URLs reflecting the current state."""
        city      = self.city
        region    = self.region
        max_price = self.max_price
        min_price = self.min_price
        sqm       = self.min_sqm

        idealista_city = (
            config.SEARCH_CITY_IDEALISTA
            if config.SEARCH_CITY == city
            else f"{city}-{city}"
        )

        # Immobiliare requires parent city for frazioni (e.g. venezia/mestre)
        immo_city_overrides = {
            "mestre": "venezia/mestre",
            "ostia": "roma/ostia",
        }
        immo_city = immo_city_overrides.get(city, city)

        all_platforms = [
            {
                "name": "Immobiliare.it",
                "search_url": (
                    f"https://www.immobiliare.it/vendita-case/{immo_city}/"
                    f"?prezzoMinimo={min_price}"
                    f"&prezzoMassimo={max_price}"
                    f"&superficie[min]={sqm}"
                    f"&ordine=dataModifica-desc"
                ),
                "platform": "immobiliare",
            },
            {
                "name": "Idealista.it",
                "search_url": (
                    f"https://www.idealista.it/vendita-case/{idealista_city}/"
                    f"?ordine=pubblicazione-desc"
                ),
                "platform": "idealista",
            },
            {
                "name": "Casa.it",
                "search_url": (
                    f"https://www.casa.it/vendita/residenziale/{region}/{city}/"
                ),
                "platform": "casait",
            },
        ]

        return [p for p in all_platforms if p["platform"] not in self.disabled_platforms]

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def save(self) -> None:
        """Persist all mutable settings back to the .env file."""
        env_path: Path = config.BASE_DIR / ".env"

        keys: dict[str, Any] = {
            "SEARCH_CITY":           self.city,
            "SEARCH_REGION":         self.region,
            "SEARCH_MAX_PRICE":      self.max_price,
            "SEARCH_MIN_PRICE":      self.min_price,
            "SEARCH_MIN_SQM":        self.min_sqm,
            "SCORE_THRESHOLD":       self.score_threshold,
            "CYCLE_SLEEP_SECONDS":   self.cycle_sleep_seconds,
            "DISABLED_PLATFORMS":    ",".join(sorted(self.disabled_platforms)),
            "DIGEST_TIME":           self.digest_time,
        }

        try:
            existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
        except OSError as exc:
            logger.error("Could not read .env for saving state: %s", exc)
            return

        updated: set[str] = set()
        new_lines: list[str] = []
        for line in existing:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                new_lines.append(line)
                continue
            key = stripped.split("=", 1)[0].strip()
            if key in keys:
                new_lines.append(f"{key}={keys[key]}")
                updated.add(key)
            else:
                new_lines.append(line)

        for key, val in keys.items():
            if key not in updated:
                new_lines.append(f"{key}={val}")

        try:
            env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            logger.debug("State persisted to .env")
        except OSError as exc:
            logger.error("Could not write .env: %s", exc)

    # ------------------------------------------------------------------
    # /status summary
    # ------------------------------------------------------------------

    def summary(self, cycle: int) -> str:
        status_icon  = "⏸ PAUSA" if self.paused else "▶ ATTIVO"
        interval_h   = self.cycle_sleep_seconds // 3600
        interval_m   = (self.cycle_sleep_seconds % 3600) // 60
        interval_str = f"{interval_h}h" if interval_m == 0 else f"{interval_h}h {interval_m}m"
        min_price_str = f"€ {self.min_price:,}" if self.min_price else "nessuno"

        platform_lines = []
        for key, label in PLATFORM_LABELS.items():
            icon = "❌" if key in self.disabled_platforms else "✅"
            platform_lines.append(f"  {icon} {label}")

        digest_str = self.digest_time if self.digest_time else "disabilitato"

        return (
            f"🤖 *Readar — Stato del Sistema*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"*Stato:*       {status_icon}\n"
            f"*Ciclo n°:*    {cycle}\n\n"
            f"📍 *Area di ricerca*\n"
            f"  Città:       `{self.city}`\n"
            f"  Regione:     `{self.region}`\n"
            f"  Prezzo:      `{min_price_str} – € {self.max_price:,}`\n"
            f"  Min mq:      `{self.min_sqm} m²`\n\n"
            f"🌐 *Piattaforme*\n"
            + "\n".join(platform_lines) + "\n\n"
            f"⚙️ *Parametri*\n"
            f"  Soglia alert: `score ≤ {self.score_threshold}`\n"
            f"  Intervallo:   `ogni {interval_str}`\n"
            f"  Digest:       `{digest_str}`\n"
        )


# Global singleton
state = RuntimeState()
