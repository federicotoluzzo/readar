"""
main.py
-------
Master orchestration controller for the Readar Visual Arbitrage system.

Three concurrent asyncio tasks:
  1. scraping_loop    — scan platforms, analyse images, send alerts.
  2. cmd_listener     — poll Telegram for /commands, mutate state.
  3. digest_loop      — send a daily summary at the configured time.

Execution flow (per cycle)
~~~~~~~~~~~~~~~~~~~~~~~~~~
1.  If state.paused → wait.
2.  For each *enabled* platform from state.build_platforms():
    a. Scrape search-results page → list[ListingData]
    b. For each listing:
       i.   Blacklist check.
       ii.  Deduplication check.
       iii. Gemini Vision analysis.
       iv.  Repeat-offender check (2+ previous bad listings → badge).
       v.   Persist to DB.
       vi.  If is_target → send photo alert (text fallback).
3.  Send silent cycle summary.
4.  Check due reminders.
5.  Sleep state.cycle_sleep_seconds (interruptible).
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from datetime import datetime
from types import FrameType
from typing import Optional

import aiohttp

import config
import database
import scraper
import analyzer
import notifier
from state import state
from commands import run_command_listener, set_last_alert

config.configure_logging()
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Graceful shutdown
# ---------------------------------------------------------------------------

_shutdown_event = asyncio.Event()
_shutdown_requested = False


def _request_shutdown() -> None:
    global _shutdown_requested
    _shutdown_requested = True
    _shutdown_event.set()
    logger.info("Shutdown signal received. Stopping after current task…")


# ---------------------------------------------------------------------------
# Per-listing pipeline
# ---------------------------------------------------------------------------

async def process_listing(
    listing: scraper.ListingData,
    platform_name: str,
) -> bool:
    """
    Full analysis + notification pipeline for a single listing.
    Returns True if a target alert was sent.
    """
    url         = listing["url"]
    agency_name = listing["agency_name"]

    # --- Agency blacklist ---
    try:
        if await database.is_agency_blocked(agency_name):
            logger.debug("⛔ Blocked agency '%s' — skipping: %s", agency_name, url)
            return False
    except Exception as exc:
        logger.error("Blacklist check failed for %s: %s", url, exc)

    # --- Deduplication ---
    try:
        if await database.url_exists(url):
            logger.debug("⏭  Already processed: %s", url)
            return False
    except Exception as exc:
        logger.error("DB lookup failed for %s: %s", url, exc)
        return False

    logger.info("🔎 Analysing: %s", url)

    # --- Vision analysis ---
    try:
        result = await analyzer.analyze_listing(listing["image_urls"])
    except Exception as exc:
        logger.error("Analyzer error for %s: %s", url, exc)
        result = analyzer._DEFAULT_RESULT

    score: int      = result["score"]
    is_target: bool = result["is_target"]
    reason: str     = result["reason"]

    # --- Repeat offender check ---
    is_repeat = False
    if is_target and score <= state.score_threshold:
        try:
            prior_count = await database.get_agency_target_count(agency_name, state.score_threshold)
            is_repeat = prior_count >= 2
            if is_repeat:
                logger.info("🔴 REPEAT OFFENDER: %s (%d prior targets)", agency_name, prior_count)
        except Exception as exc:
            logger.error("Repeat-offender check failed: %s", exc)

    # --- Persist to DB ---
    try:
        await database.insert_listing(
            url=url,
            agency_name=agency_name,
            score=score,
            price=listing["price"],
            phone=listing["phone"],
        )
    except Exception as exc:
        logger.error("DB insert failed for %s: %s", url, exc)

    # --- Alert ---
    if is_target and score <= state.score_threshold:
        logger.info("🎯 TARGET → %s | %s | score=%d%s",
                    platform_name, agency_name, score,
                    " [REPEAT]" if is_repeat else "")
        try:
            image_urls = listing["image_urls"]
            if image_urls:
                await notifier.send_alert_with_photo(
                    image_url=image_urls[0],
                    agency_name=agency_name,
                    price=listing["price"],
                    phone=listing["phone"],
                    score=score,
                    reason=reason,
                    listing_url=url,
                    is_repeat=is_repeat,
                )
            else:
                await notifier.send_alert(
                    agency_name=agency_name,
                    price=listing["price"],
                    phone=listing["phone"],
                    score=score,
                    reason=reason,
                    listing_url=url,
                    is_repeat=is_repeat,
                )
            set_last_alert(url, agency_name)
        except Exception as exc:
            logger.error("Notifier error: %s", exc)
        return True

    logger.debug("✗ Not a target: score=%d | %s", score, url)
    return False


# ---------------------------------------------------------------------------
# Single platform run
# ---------------------------------------------------------------------------

async def run_platform(platform_cfg: dict) -> tuple[int, int]:
    """Scrape one platform and process each listing. Returns (scraped, targets)."""
    platform_name = platform_cfg["name"]
    listings: list[scraper.ListingData] = []

    try:
        listings = await scraper.scrape_platform(platform_cfg)
    except Exception as exc:
        logger.error("[%s] Scraper error: %s", platform_name, exc)
        return 0, 0

    total_targets = 0
    for listing in listings:
        if _shutdown_requested:
            break
        try:
            if await process_listing(listing, platform_name):
                total_targets += 1
        except Exception as exc:
            logger.error("[%s] process_listing error: %s", platform_name, exc)
        await asyncio.sleep(1.5)

    return len(listings), total_targets


# ---------------------------------------------------------------------------
# Reminder checker
# ---------------------------------------------------------------------------

async def check_reminders() -> None:
    """Fire any due follow-up reminders."""
    try:
        due = await database.get_due_reminders()
    except Exception as exc:
        logger.error("Could not fetch reminders: %s", exc)
        return

    for reminder in due:
        try:
            agency = reminder.get("agency_name") or "Annuncio"
            url    = reminder["url"]
            msg = (
                f"⏰ *Promemoria follow\\-up\\!*\n\n"
                f"🏢 {notifier._escape(agency)}\n"
                f"🔗 [Apri annuncio]({url})\n\n"
                f"_Usa /pitched, /no\\_answer o /lost per aggiornare lo stato\\._"
            )
            payload = {
                "chat_id":    config.TELEGRAM_CHAT_ID,
                "text":       msg,
                "parse_mode": "MarkdownV2",
            }
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if (await resp.json(content_type=None)).get("ok"):
                        await database.mark_reminder_sent(reminder["id"])
                        logger.info("Reminder sent: %s", url)
        except Exception as exc:
            logger.error("Failed to send reminder id=%s: %s", reminder.get("id"), exc)


# ---------------------------------------------------------------------------
# Daily digest
# ---------------------------------------------------------------------------

async def _send_daily_digest() -> None:
    """Fetch stats and pipeline, format and send the morning digest."""
    try:
        stats    = await database.get_stats()
        pipeline = await database.get_pipeline_counts()

        new_c      = pipeline.get("new", 0)
        pitched_c  = pipeline.get("pitched", 0)
        won_c      = pipeline.get("got_job", 0)
        no_ans_c   = pipeline.get("no_answer", 0)
        lost_c     = pipeline.get("lost", 0)

        total_p = pitched_c + won_c + no_ans_c + lost_c
        rate    = f"{won_c/total_p*100:.0f}%" if total_p > 0 else "N/D"

        msg = (
            f"☀️ *Digest mattutino Readar*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📊 *Ieri e oggi*\n"
            f"  Analizzati: `{notifier._escape(str(stats['total_processed']))}`\n"
            f"  Target totali: `{notifier._escape(str(stats['total_targets']))}`\n\n"
            f"💼 *Pipeline attuale*\n"
            f"  🆕 Nuovi: `{notifier._escape(str(new_c))}`\n"
            f"  📤 Contattati: `{notifier._escape(str(pitched_c))}`\n"
            f"  🔇 Nessuna risposta: `{notifier._escape(str(no_ans_c))}`\n"
            f"  ✅ Vinti: `{notifier._escape(str(won_c))}`\n"
            f"  ❌ Persi: `{notifier._escape(str(lost_c))}`\n\n"
            f"  📈 Conversion rate: `{notifier._escape(rate)}`\n"
        )
        payload = {
            "chat_id":    config.TELEGRAM_CHAT_ID,
            "text":       msg,
            "parse_mode": "MarkdownV2",
        }
        async with aiohttp.ClientSession() as session:
            await session.post(
                f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                json=payload,
                timeout=aiohttp.ClientTimeout(total=10),
            )
        logger.info("Daily digest sent.")
    except Exception as exc:
        logger.error("Failed to send daily digest: %s", exc)


async def digest_loop() -> None:
    """
    Check once per minute if it's time to send the daily digest.
    Fires at most once per calendar day at state.digest_time ("HH:MM").
    """
    last_sent_date: Optional[object] = None
    while True:
        await asyncio.sleep(60)
        if not state.digest_time:
            continue
        now = datetime.now()
        if now.strftime("%H:%M") == state.digest_time and now.date() != last_sent_date:
            last_sent_date = now.date()
            await _send_daily_digest()


# ---------------------------------------------------------------------------
# Interruptible sleep
# ---------------------------------------------------------------------------

async def _interruptible_sleep(seconds: int) -> None:
    """Sleep for seconds but wake immediately on shutdown or scan_requested."""
    _shutdown_event.clear()
    state.wakeup_event.clear()

    shutdown_task = asyncio.create_task(_shutdown_event.wait(), name="shutdown_sleep")
    wakeup_task = asyncio.create_task(state.wakeup_event.wait(), name="wakeup_sleep")

    try:
        await asyncio.wait(
            [shutdown_task, wakeup_task],
            timeout=seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
    except Exception:
        pass
    finally:
        shutdown_task.cancel()
        wakeup_task.cancel()
        try:
            await asyncio.gather(shutdown_task, wakeup_task, return_exceptions=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Main scraping loop
# ---------------------------------------------------------------------------

async def scraping_loop(cycle_ref: list[int]) -> None:
    await database.init_db()

    stats = await database.get_stats()
    logger.info(
        "Database ready. Processed: %d listings, %d targets.",
        stats["total_processed"], stats["total_targets"],
    )

    while not _shutdown_requested:

        # Pause gate
        while state.paused and not _shutdown_requested:
            await asyncio.sleep(5)
        if _shutdown_requested:
            break

        async with state.locked():
            state.scan_requested = False

        cycle_ref[0] += 1
        cycle = cycle_ref[0]
        logger.info("━━━ Cycle #%d started ━━━", cycle)

        cycle_scraped = 0
        cycle_targets = 0
        platforms_run: list[str] = []

        platforms = state.build_platforms()
        if not platforms:
            logger.warning("No platforms enabled — skipping cycle. Use /enable to re-enable one.")
        
        for platform_cfg in platforms:
            if _shutdown_requested or state.paused:
                break

            platform_name = platform_cfg["name"]
            platforms_run.append(platform_name)

            scraped, targets = await run_platform(platform_cfg)
            cycle_scraped += scraped
            cycle_targets += targets

            logger.info("[%s] Cycle #%d — scraped=%d, targets=%d",
                        platform_name, cycle, scraped, targets)

            if not _shutdown_requested:
                await asyncio.sleep(5)

        try:
            await notifier.send_cycle_summary(
                cycle_number=cycle,
                total_scraped=cycle_scraped,
                total_targets=cycle_targets,
                platforms_run=platforms_run,
            )
        except Exception as exc:
            logger.warning("Could not send cycle summary: %s", exc)

        logger.info("━━━ Cycle #%d done — scraped=%d, targets=%d ━━━",
                    cycle, cycle_scraped, cycle_targets)

        if _shutdown_requested:
            break

        sleep_secs = state.cycle_sleep_seconds
        logger.info("💤 Sleeping %ds…", sleep_secs)
        await check_reminders()
        await _interruptible_sleep(sleep_secs)

    logger.info("Scraping loop exited cleanly.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    logger.info("=" * 60)
    logger.info(" Readar Visual Arbitrage — starting up")
    logger.info("  City: %s | Region: %s | Max: €%s | Threshold: ≤%s",
                state.city, state.region, state.max_price, state.score_threshold)
    logger.info("=" * 60)

    cycle_ref: list[int] = [0]

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _request_shutdown)

    shutdown_task = asyncio.create_task(_shutdown_event.wait(), name="shutdown_wait")
    tasks = [
        asyncio.create_task(scraping_loop(cycle_ref),       name="scraping_loop"),
        asyncio.create_task(run_command_listener(cycle_ref), name="cmd_listener"),
        asyncio.create_task(digest_loop(),                   name="digest_loop"),
        shutdown_task,
    ]

    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.get_name() != "shutdown_wait" and task.exception():
                logger.error("Task %s raised: %s", task.get_name(), task.exception())
    except asyncio.CancelledError:
        pass
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    logger.info("Readar shut down cleanly. Goodbye.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
