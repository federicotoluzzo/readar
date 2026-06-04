"""
database.py
-----------
Async SQLite persistence layer using aiosqlite.

Tables
~~~~~~
  processed_listings  — deduplication + target tracking + lead status
  blocked_agencies    — agency blacklist
  reminders           — follow-up reminders with due timestamps
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import aiosqlite

import config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_DDL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS processed_listings (
    url           TEXT PRIMARY KEY,
    agency_name   TEXT,
    score         INTEGER,
    price         TEXT,
    phone         TEXT,
    pitch         TEXT,
    lead_status   TEXT DEFAULT 'new',
    timestamp     DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_pl_timestamp
    ON processed_listings (timestamp DESC);

CREATE INDEX IF NOT EXISTS idx_pl_status
    ON processed_listings (lead_status);

CREATE TABLE IF NOT EXISTS blocked_agencies (
    agency_name   TEXT PRIMARY KEY,
    blocked_at    DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reminders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    url           TEXT NOT NULL,
    agency_name   TEXT,
    due_at        DATETIME NOT NULL,
    sent          INTEGER DEFAULT 0
);
"""

# Valid lead status values
LEAD_STATUSES = {"new", "pitched", "no_answer", "got_job", "lost"}


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------

async def init_db() -> None:
    """Create the data directory, database file, and all tables."""
    db_path: Path = config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(db_path) as db:
        await db.executescript(_DDL)
        await db.commit()

    logger.info("Database initialised at %s", db_path)


# ---------------------------------------------------------------------------
# processed_listings
# ---------------------------------------------------------------------------

async def url_exists(url: str) -> bool:
    """Return True if the URL has already been processed."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM processed_listings WHERE url = ? LIMIT 1;", (url,)
        ) as cur:
            return (await cur.fetchone()) is not None


async def batch_url_exists(urls: list[str]) -> set[str]:
    """Return the subset of urls that already exist in the DB (single query)."""
    if not urls:
        return set()
    placeholders = ",".join("?" * len(urls))
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute(
            f"SELECT url FROM processed_listings WHERE url IN ({placeholders});",
            urls,
        ) as cur:
            rows = await cur.fetchall()
    return {row[0] for row in rows}


async def insert_listing(
    url: str,
    agency_name: Optional[str],
    score: Optional[int],
    price: Optional[str] = None,
    phone: Optional[str] = None,
    pitch: Optional[str] = None,
) -> None:
    """Persist a new processed listing. Uses INSERT OR IGNORE for safety."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            """
            INSERT OR IGNORE INTO processed_listings
                (url, agency_name, score, price, phone, pitch)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (url, agency_name, score, price, phone, pitch),
        )
        await db.commit()
    logger.debug("Inserted listing: %s (score=%s)", url, score)


async def set_lead_status(url: str, status: str) -> bool:
    """
    Update the lead_status for a listing.
    Returns True if a row was actually updated.
    """
    if status not in LEAD_STATUSES:
        return False
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            "UPDATE processed_listings SET lead_status = ? WHERE url = ?;",
            (status, url),
        )
        await db.commit()
        async with db.execute(
            "SELECT changes();",
        ) as cur:
            changed = (await cur.fetchone())[0]
    return changed > 0


async def get_listing_by_url(url: str) -> Optional[dict]:
    """Return a single listing row as a dict, or None."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM processed_listings WHERE url = ? LIMIT 1;", (url,)
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_stats() -> dict:
    """Return basic statistics about processed listings."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) as total, "
            "SUM(CASE WHEN score IS NOT NULL AND score <= ? THEN 1 ELSE 0 END) as targets, "
            "AVG(score) as avg_score "
            "FROM processed_listings;",
            (config.SCORE_THRESHOLD,),
        ) as cur:
            row = await cur.fetchone()
            total     = row[0] or 0
            targets   = row[1] or 0
            avg_score = row[2] or 0.0
    return {
        "total_processed": total,
        "total_targets": targets,
        "avg_score": float(avg_score),
    }


async def get_pipeline() -> dict[str, list[dict]]:
    """
    Return all target listings grouped by lead_status.
    Used by the /pipeline command.
    """
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT url, agency_name, score, price, lead_status, timestamp
            FROM processed_listings
            WHERE score IS NOT NULL AND score <= ?
            ORDER BY timestamp DESC;
            """,
            (config.SCORE_THRESHOLD,),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

    pipeline: dict[str, list[dict]] = {s: [] for s in LEAD_STATUSES}
    for row in rows:
        status = row.get("lead_status", "new") or "new"
        pipeline.setdefault(status, []).append(row)
    return pipeline


async def get_recent_targets(limit: int = 5) -> list[dict]:
    """Return the most recent target listings, newest first."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT url, agency_name, score, price, lead_status, timestamp
            FROM processed_listings
            WHERE score IS NOT NULL AND score <= ?
            ORDER BY timestamp DESC
            LIMIT ?;
            """,
            (config.SCORE_THRESHOLD, limit),
        ) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def clear_all() -> int:
    """Delete ALL rows from processed_listings (including pipeline). Used by /reset."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM processed_listings;") as cur:
            count = (await cur.fetchone())[0] or 0
        await db.execute("DELETE FROM processed_listings;")
        await db.commit()
    logger.info("Dedup DB cleared: %d rows removed.", count)
    return count


async def clear_seen_history() -> int:
    """
    Delete only non-target 'seen' entries (score > threshold or score IS NULL).
    Preserves all leads, pipeline data, and targets. Safe to run anytime.
    Used by /clear_history to let the bot re-evaluate old listings without
    wiping pipeline progress.
    """
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM processed_listings WHERE score IS NULL OR score > ?;",
            (config.SCORE_THRESHOLD,),
        ) as cur:
            count = (await cur.fetchone())[0] or 0
        await db.execute(
            "DELETE FROM processed_listings WHERE score IS NULL OR score > ?;",
            (config.SCORE_THRESHOLD,),
        )
        await db.commit()
    logger.info("Seen-history cleared: %d non-target rows removed.", count)
    return count


async def get_agency_target_count(agency_name: str, score_threshold: int) -> int:
    """
    Return how many times this agency already appears as a TARGET in the DB.
    Used to badge repeat offenders — agencies that consistently post bad photos.
    """
    if not agency_name:
        return 0
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM processed_listings WHERE agency_name = ? AND score <= ?;",
            (agency_name.strip(), score_threshold),
        ) as cur:
            return (await cur.fetchone())[0] or 0


async def get_pipeline_counts() -> dict[str, int]:
    """
    Return a count per lead_status for all target listings.
    Used by /won_rate.
    """
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT lead_status, COUNT(*) as cnt
            FROM processed_listings
            WHERE score IS NOT NULL AND score <= ?
            GROUP BY lead_status;
            """,
            (config.SCORE_THRESHOLD,),
        ) as cur:
            rows = await cur.fetchall()
    return {row["lead_status"]: row["cnt"] for row in rows}



# ---------------------------------------------------------------------------
# blocked_agencies
# ---------------------------------------------------------------------------

async def block_agency(agency_name: str) -> None:
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO blocked_agencies (agency_name) VALUES (?);",
            (agency_name.strip(),),
        )
        await db.commit()
    logger.info("Agency blocked: %s", agency_name)


async def unblock_agency(agency_name: str) -> bool:
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            "DELETE FROM blocked_agencies WHERE agency_name = ?;",
            (agency_name.strip(),),
        )
        await db.commit()
        async with db.execute("SELECT changes();") as cur:
            changed = (await cur.fetchone())[0]
    return changed > 0


async def is_agency_blocked(agency_name: str) -> bool:
    if not agency_name:
        return False
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM blocked_agencies WHERE agency_name = ? LIMIT 1;",
            (agency_name.strip(),),
        ) as cur:
            return (await cur.fetchone()) is not None


async def get_blocked_agencies() -> list[str]:
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT agency_name FROM blocked_agencies ORDER BY agency_name;"
        ) as cur:
            rows = await cur.fetchall()
    return [r["agency_name"] for r in rows]


# ---------------------------------------------------------------------------
# reminders
# ---------------------------------------------------------------------------

async def add_reminder(url: str, agency_name: Optional[str], due_at: str) -> int:
    """
    Insert a reminder row.
    :param due_at: ISO-8601 datetime string (UTC) when the reminder fires.
    :returns: The new row id.
    """
    async with aiosqlite.connect(config.DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO reminders (url, agency_name, due_at) VALUES (?, ?, ?);",
            (url, agency_name, due_at),
        )
        await db.commit()
        return cur.lastrowid


async def get_due_reminders() -> list[dict]:
    """Return all unsent reminders whose due_at is now or in the past (UTC)."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, url, agency_name, due_at
            FROM reminders
            WHERE sent = 0 AND due_at <= datetime('now')
            ORDER BY due_at ASC;
            """
        ) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def mark_reminder_sent(reminder_id: int) -> None:
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            "UPDATE reminders SET sent = 1 WHERE id = ?;", (reminder_id,)
        )
        await db.commit()
