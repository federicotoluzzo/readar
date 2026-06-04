"""
notifier.py
-----------
Async Telegram Bot notification module.

Functions
~~~~~~~~~
send_alert_with_photo   — primary path: sends the listing's worst image
                          with a compact MarkdownV2 caption.
send_alert              — text-only fallback (used if no image available).
send_cycle_summary      — silent end-of-cycle digest (disabled_notification).
"""

from __future__ import annotations

import io
import logging
from typing import Optional

import aiohttp

import config

logger = logging.getLogger(__name__)

_API = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"

# Characters that MUST be escaped in Telegram MarkdownV2 (outside URLs)
_ESCAPE_CHARS = r"\_*[]()~`>#+-=|{}.!"


def _escape(text: str) -> str:
    """Escape special characters for Telegram MarkdownV2."""
    for ch in _ESCAPE_CHARS:
        text = text.replace(ch, f"\\{ch}")
    return text


# ---------------------------------------------------------------------------
# Alert message builders
# ---------------------------------------------------------------------------

def _build_caption(
    agency_name: str,
    price: str,
    phone: str,
    score: int,
    reason: str,
    listing_url: str,
    is_repeat: bool = False,
) -> str:
    """
    Build a compact MarkdownV2 caption (≤ 1024 chars) for sendPhoto.
    """
    repeat_badge = "🔴 *RECIDIVO\\!*  " if is_repeat else ""
    safe_agency  = _escape(agency_name or "Sconosciuta")
    safe_price   = _escape(price or "N/D")
    safe_score   = _escape(str(score))

    filled    = "🟥" * score
    empty     = "⬜" * (10 - score)
    score_bar = filled + empty

    # WhatsApp link
    if phone:
        digits = "".join(c for c in phone if c.isdigit())
        if digits.startswith("0"):
            digits = "39" + digits.lstrip("0")
        wa_link = f"https://wa.me/{digits}"
        phone_line = f"📞 {_escape(phone)} — [WhatsApp]({wa_link})\n"
    else:
        phone_line = "📞 _non disponibile_\n"

    # Reason — truncate if needed to stay under 1024 overall
    safe_reason = _escape(reason[:250] + "…" if len(reason) > 250 else reason)

    return (
        f"🎯 {repeat_badge}*TARGET TROVATO\\!*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🏢 *{safe_agency}*\n"
        f"💶 {safe_price}\n"
        f"{phone_line}"
        f"📸 Score: `{safe_score}/10`  {score_bar}\n"
        f"📝 _{safe_reason}_\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🔗 [Apri annuncio]({listing_url})"
    )


def _build_text_alert(
    agency_name: str,
    price: str,
    phone: str,
    score: int,
    reason: str,
    listing_url: str,
    is_repeat: bool = False,
) -> str:
    """Full MarkdownV2 text alert (no photo). Used as fallback."""
    repeat_badge = "🔴 *RECIDIVO\\!*\n" if is_repeat else ""
    safe_agency  = _escape(agency_name or "Sconosciuta")
    safe_price   = _escape(price or "N/D")
    safe_score   = _escape(str(score))
    safe_reason  = _escape(reason)

    filled    = "🟥" * score
    empty     = "⬜" * (10 - score)
    score_bar = filled + empty

    if phone:
        digits = "".join(c for c in phone if c.isdigit())
        if digits.startswith("0"):
            digits = "39" + digits.lstrip("0")
        wa_link = f"https://wa.me/{digits}"
        phone_line = f"📞 *Contatto:* {_escape(phone)} — [Apri WhatsApp]({wa_link})\n"
    else:
        phone_line = "📞 *Contatto:* _non disponibile_\n"

    return (
        f"🎯 *TARGET TROVATO\\!*\n"
        f"{repeat_badge}"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏢 *Agenzia:* {safe_agency}\n"
        f"💶 *Prezzo:* {safe_price}\n"
        f"{phone_line}\n"
        f"📸 *Analisi Gemini*\n"
        f"⭐ Score: `{safe_score}/10`\n"
        f"{score_bar}\n\n"
        f"📝 *Difetti rilevati:*\n_{safe_reason}_\n\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🔗 [Apri annuncio]({listing_url})"
    )


# ---------------------------------------------------------------------------
# Low-level HTTP helpers
# ---------------------------------------------------------------------------

async def _post_json(payload: dict) -> bool:
    """POST a JSON payload to sendMessage. Returns True on success."""
    url = f"{_API}/sendMessage"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url, json=payload,
                timeout=aiohttp.ClientTimeout(total=config.TELEGRAM_TIMEOUT),
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status == 200 and body.get("ok"):
                    return True
                logger.warning("Telegram sendMessage error %d: %s", resp.status, body.get("description", ""))
                return False
    except Exception as exc:
        logger.error("Telegram sendMessage exception: %s", exc)
        return False


async def _post_photo(image_url: str, caption: str) -> bool:
    """
    Send a photo to Telegram.
    First tries passing the URL directly (zero-download path).
    If Telegram rejects it, downloads the bytes and re-uploads as multipart.
    Returns True on success.
    """
    url = f"{_API}/sendPhoto"
    base_payload = {
        "chat_id":                  config.TELEGRAM_CHAT_ID,
        "caption":                  caption,
        "parse_mode":               "MarkdownV2",
        "disable_web_page_preview": True,
    }

    # ── Attempt 1: pass URL directly ────────────────────────────────────
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                json={**base_payload, "photo": image_url},
                timeout=aiohttp.ClientTimeout(total=config.TELEGRAM_TIMEOUT),
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status == 200 and body.get("ok"):
                    return True
                logger.debug("sendPhoto URL attempt failed (%d): %s", resp.status, body.get("description", ""))
    except Exception as exc:
        logger.debug("sendPhoto URL attempt exception: %s", exc)

    # ── Attempt 2: download bytes and upload as multipart ────────────────
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                image_url,
                headers={"User-Agent": config.USER_AGENT},
                timeout=aiohttp.ClientTimeout(total=config.IMAGE_DOWNLOAD_TIMEOUT),
            ) as img_resp:
                if img_resp.status != 200:
                    logger.warning("Could not download image for sendPhoto: HTTP %d", img_resp.status)
                    return False
                image_bytes = await img_resp.read()

            form = aiohttp.FormData()
            form.add_field("chat_id",    str(config.TELEGRAM_CHAT_ID))
            form.add_field("caption",    caption)
            form.add_field("parse_mode", "MarkdownV2")
            form.add_field(
                "photo", io.BytesIO(image_bytes),
                filename="photo.jpg", content_type="image/jpeg",
            )

            async with session.post(
                url, data=form,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status == 200 and body.get("ok"):
                    return True
                logger.warning("sendPhoto upload failed (%d): %s", resp.status, body.get("description", ""))
                return False
    except Exception as exc:
        logger.error("sendPhoto upload exception: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def send_alert_with_photo(
    image_url: str,
    agency_name: str,
    price: str,
    phone: str,
    score: int,
    reason: str,
    listing_url: str,
    is_repeat: bool = False,
) -> bool:
    """
    Send a Telegram photo alert with a compact caption.
    Falls back to text-only if photo sending fails.
    """
    caption = _build_caption(
        agency_name=agency_name,
        price=price,
        phone=phone,
        score=score,
        reason=reason,
        listing_url=listing_url,
        is_repeat=is_repeat,
    )

    success = await _post_photo(image_url, caption)
    if success:
        logger.info("✅ Photo alert sent: %s", listing_url)
        return True

    # Photo failed — fall back to text
    logger.warning("Photo send failed, falling back to text alert.")
    return await send_alert(
        agency_name=agency_name,
        price=price,
        phone=phone,
        score=score,
        reason=reason,
        listing_url=listing_url,
        is_repeat=is_repeat,
    )


async def send_alert(
    agency_name: str,
    price: str,
    phone: str,
    score: int,
    reason: str,
    listing_url: str,
    is_repeat: bool = False,
) -> bool:
    """Text-only alert. Retries once on failure."""
    message = _build_text_alert(
        agency_name=agency_name,
        price=price,
        phone=phone,
        score=score,
        reason=reason,
        listing_url=listing_url,
        is_repeat=is_repeat,
    )
    payload = {
        "chat_id":                  config.TELEGRAM_CHAT_ID,
        "text":                     message,
        "parse_mode":               "MarkdownV2",
        "disable_web_page_preview": False,
    }

    if await _post_json(payload):
        logger.info("✅ Text alert sent: %s", listing_url)
        return True

    logger.info("Retrying Telegram send…")
    if await _post_json(payload):
        logger.info("✅ Text alert sent (retry): %s", listing_url)
        return True

    logger.error("❌ Failed to send alert: %s", listing_url)
    return False


async def send_cycle_summary(
    cycle_number: int,
    total_scraped: int,
    total_targets: int,
    platforms_run: list[str],
) -> None:
    """Silent end-of-cycle summary (disable_notification=True)."""
    platforms_str = ", ".join(platforms_run) if platforms_run else "N/A"
    message = (
        f"📊 *Report Ciclo \\#{_escape(str(cycle_number))}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🔍 {_escape(platforms_str)}\n"
        f"📋 Scansionati: `{_escape(str(total_scraped))}`\n"
        f"🎯 Target: `{_escape(str(total_targets))}`\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )
    payload = {
        "chat_id":              config.TELEGRAM_CHAT_ID,
        "text":                 message,
        "parse_mode":           "MarkdownV2",
        "disable_notification": True,
    }
    await _post_json(payload)
