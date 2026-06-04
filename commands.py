"""
commands.py
-----------
Telegram command handler — long-polls getUpdates and dispatches /commands.

Security: every message is verified against TELEGRAM_CHAT_ID. Unknown
senders are silently ignored.

Commands
~~~~~~~~
  /help               full reference
  /status             current settings & state
  /pause / /resume    control scanning
  /scan               trigger immediate scan
  /stats              DB totals
  /recent [n]         last N targets
  /pipeline           kanban board by lead status
  /reset              wipe dedup DB

  /pitched <url>      mark lead as contacted
  /got_job <url>      mark lead as won
  /no_answer <url>    mark lead as no answer
  /lost <url>         mark lead as lost
  /remind <days>      follow-up reminder for last alert
  /won_rate           conversion rate stats

  /block <agency>     add to blacklist
  /unblock <agency>   remove from blacklist
  /blocked            list blacklisted agencies

  /platforms          show enabled/disabled status
  /enable <key>       enable a platform  (immobiliare / idealista / casait)
  /disable <key>      disable a platform

  /city / /region / /maxprice / /minprice / /minsqm
  /threshold / /interval / /digest_time
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import aiohttp

import analyzer
import config
import database
from state import state, PLATFORM_KEYS, PLATFORM_LABELS

logger = logging.getLogger(__name__)

_TG_BASE      = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"
_ALLOWED_CHAT = str(config.TELEGRAM_CHAT_ID)

# Last alert context — updated by main.py via set_last_alert()
_last_alert_url: str    = ""
_last_alert_agency: str = ""


def set_last_alert(url: str, agency_name: str) -> None:
    """Called by main.py after each successful alert to update /remind context."""
    global _last_alert_url, _last_alert_agency
    _last_alert_url    = url
    _last_alert_agency = agency_name


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------

async def _api(session: aiohttp.ClientSession, method: str, **kwargs) -> Optional[dict]:
    try:
        async with session.post(
            f"{_TG_BASE}/{method}", json=kwargs,
            timeout=aiohttp.ClientTimeout(total=35),
        ) as resp:
            data = await resp.json(content_type=None)
            return data.get("result") if data.get("ok") else None
    except Exception as exc:
        logger.debug("Telegram API %s error: %s", method, exc)
        return None


async def _reply(session: aiohttp.ClientSession, text: str, parse_mode: str = "Markdown") -> None:
    await _api(session, "sendMessage",
               chat_id=_ALLOWED_CHAT, text=text,
               parse_mode=parse_mode, disable_web_page_preview=True)


def _esc(text: str) -> str:
    for ch in r"\_*[]()~`>#+-=|{}.!":
        text = text.replace(ch, f"\\{ch}")
    return text


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

async def _cmd_help(s, _a, _c):
    await _reply(s,
        "🤖 *Readar — Comandi*\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "📊 *Info*\n"
        "`/status` · `/stats` · `/recent [n]` · `/pipeline`\n\n"
        "🎮 *Controllo*\n"
        "`/pause` · `/resume` · `/scan` · `/reset`\n"
        "`/clear_history` — rivaluta annunci visti, mantieni pipeline\n\n"
        "💼 *Lead*\n"
        "`/pitched <url>` · `/got_job <url>`\n"
        "`/no_answer <url>` · `/lost <url>`\n"
        "`/remind <giorni>` · `/won_rate`\n\n"
        "🚫 *Blacklist*\n"
        "`/block <nome>` · `/unblock <nome>` · `/blocked`\n\n"
        "🌐 *Piattaforme*\n"
        "`/platforms` · `/enable <key>` · `/disable <key>`\n"
        "_key: immobiliare · idealista · casait_\n\n"
        "📍 *Area*\n"
        "`/city` · `/region` · `/maxprice` · `/minprice` · `/minsqm`\n\n"
        "⚙️ *Parametri*\n"
        "`/threshold` · `/interval` · `/digest_time HH:MM`\n\n"
        "🤖 *Modello AI*\n"
        "`/model` — mostra modello attuale\n"
        "`/model lite` — Gemini 3.1 Flash Lite (veloce, free, consigliato)\n"
        "`/model flash` — Gemini 3.5 Flash (veloce, quota limitata)\n"
        "`/model pro` — Gemini 3.1 Pro (accurato)\n"
        "`/model flash3` — Gemini 3 Flash (base)\n"
    )


async def _cmd_status(s, _a, cycle_ref):
    await _reply(s, state.summary(cycle_ref[0]))


async def _cmd_pause(s, _a, _c):
    async with state.locked():
        state.paused = True
    await _reply(s, "⏸ *Pausa attivata.* Usa /resume per riprendere.")


async def _cmd_resume(s, _a, _c):
    async with state.locked():
        state.paused = False
        state.scan_requested = True
        state.wakeup_event.set()
    await _reply(s, "▶ *Ripreso!* Avvio scansione immediata…")


async def _cmd_scan(s, _a, _c):
    async with state.locked():
        if state.paused:
            await _reply(s, "⚠️ Il bot è in pausa. Usa /resume prima.")
            return
        state.scan_requested = True
        state.wakeup_event.set()
    await _reply(s, "🔍 Scansione immediata avviata!")


async def _cmd_stats(s, _a, _c):
    try:
        st    = await database.get_stats()
        rec   = await database.get_recent_targets(limit=1)
        last  = rec[0]["timestamp"][:16] if rec else "mai"
        await _reply(s,
            "📊 *Statistiche*\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📋 Analizzati: `{st['total_processed']}`\n"
            f"🎯 Target: `{st['total_targets']}`\n"
            f"📈 Score medio: `{st['avg_score']:.1f}/10`\n"
            f"🕐 Ultimo: `{last}`\n"
        )
    except Exception as exc:
        await _reply(s, f"❌ Errore: {exc}")


async def _cmd_recent(s, args, _c):
    try:
        n = int(args.strip()) if args.strip().isdigit() else 5
        n = max(1, min(n, 20))
        rows = await database.get_recent_targets(limit=n)
        if not rows:
            await _reply(s, "🔍 Nessun target trovato.")
            return
        STATUS = {"new":"🆕","pitched":"📤","got_job":"✅","no_answer":"🔇","lost":"❌"}
        lines  = [f"🎯 *Ultimi {len(rows)} target*\n━━━━━━━━━━━━━━━━━━━━\n"]
        for i, r in enumerate(rows, 1):
            icon = STATUS.get(r.get("lead_status","new"), "🆕")
            lines.append(
                f"*{i}.* {icon} `{r['score']}/10` — {r['agency_name'] or 'N/D'}\n"
                f"   {r['timestamp'][:16]}\n"
                f"   {r['url']}\n"
            )
        await _reply(s, "\n".join(lines))
    except Exception as exc:
        await _reply(s, f"❌ Errore: {exc}")


async def _cmd_pipeline(s, _a, _c):
    try:
        pipeline = await database.get_pipeline()
        LABELS   = {
            "new":       "🆕 Nuovi",
            "pitched":   "📤 Contattati",
            "no_answer": "🔇 Nessuna risposta",
            "got_job":   "✅ Vinti",
            "lost":      "❌ Persi",
        }
        lines = ["💼 *Pipeline Lead*\n━━━━━━━━━━━━━━━━━━━━\n"]
        empty = True
        for status, label in LABELS.items():
            rows = pipeline.get(status, [])
            if not rows:
                continue
            empty = False
            lines.append(f"\n*{label}* ({len(rows)})")
            for r in rows[:5]:
                lines.append(f"  • {r['agency_name'] or 'N/D'} — {r.get('price','N/D')}")
            if len(rows) > 5:
                lines.append(f"  _…e altri {len(rows)-5}_")
        if empty:
            lines.append("_Nessun lead ancora._")
        await _reply(s, "\n".join(lines))
    except Exception as exc:
        await _reply(s, f"❌ Errore: {exc}")


async def _cmd_reset(s, _a, _c):
    try:
        n = await database.clear_all()
        await _reply(s, f"🗑 *DB completamente svuotato.* {n} annunci rimossi \u2014 incluso il pipeline.")
    except Exception as exc:
        await _reply(s, f"❌ Errore: {exc}")


async def _cmd_clear_history(s, _a, _c):
    """Clears seen-dedup entries but preserves targets and pipeline."""
    try:
        n = await database.clear_seen_history()
        await _reply(s,
            f"🧹 *Cronologia annunci azzerata.*\n"
            f"`{n}` annunci già visti rimossi.\n\n"
            "Il pipeline, i target e i lead sono stati _mantenuti_.\n"
            "Il bot rivaluterà tutti gli annunci al prossimo ciclo."
        )
    except Exception as exc:
        await _reply(s, f"❌ Errore: {exc}")


# ── Lead status ──────────────────────────────────────────────────────────────

async def _set_status(s, args, status, label):
    url = args.strip() or _last_alert_url
    if not url:
        await _reply(s, f"⚠️ Uso: `/{status} <url>` — o invia subito dopo un alert.")
        return
    ok = await database.set_lead_status(url, status)
    if ok:
        await _reply(s, f"{label} Aggiornato:\n{url}")
    else:
        await _reply(s, f"⚠️ URL non in DB:\n`{url}`")

async def _cmd_pitched(s, a, _c):   await _set_status(s, a, "pitched",   "📤")
async def _cmd_got_job(s, a, _c):   await _set_status(s, a, "got_job",   "✅ *Ottimo lavoro!*")
async def _cmd_no_answer(s, a, _c): await _set_status(s, a, "no_answer", "🔇")
async def _cmd_lost(s, a, _c):      await _set_status(s, a, "lost",      "❌")


async def _cmd_remind(s, args, _c):
    url = _last_alert_url
    if not url:
        await _reply(s, "⚠️ Nessun alert recente in memoria.")
        return
    try:
        days = float(args.strip()) if args.strip() else 3
        if not 0 < days <= 30:
            raise ValueError
    except ValueError:
        await _reply(s, "⚠️ Uso: `/remind <giorni>` — es. `/remind 3`")
        return
    due = (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    await database.add_reminder(url, _last_alert_agency, due)
    await _reply(s, f"⏰ Promemoria tra *{days:.0f} giorni*.")


async def _cmd_won_rate(s, _a, _c):
    try:
        counts  = await database.get_pipeline_counts()
        pitched = counts.get("pitched", 0) + counts.get("got_job", 0) \
                + counts.get("no_answer", 0) + counts.get("lost", 0)
        won     = counts.get("got_job", 0)
        rate    = f"{won/pitched*100:.0f}%" if pitched > 0 else "N/D (nessun contatto ancora)"
        await _reply(s,
            "📈 *Conversion Rate*\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📤 Contattati: `{pitched}`\n"
            f"✅ Vinti:      `{won}`\n"
            f"📊 Rate:       `{rate}`\n"
        )
    except Exception as exc:
        await _reply(s, f"❌ Errore: {exc}")


# ── Blacklist ────────────────────────────────────────────────────────────────

async def _cmd_block(s, args, _c):
    name = args.strip()
    if not name:
        await _reply(s, "⚠️ Uso: `/block <nome agenzia>`"); return
    await database.block_agency(name)
    await _reply(s, f"🚫 *{name}* bloccata.")

async def _cmd_unblock(s, args, _c):
    name = args.strip()
    if not name:
        await _reply(s, "⚠️ Uso: `/unblock <nome agenzia>`"); return
    ok = await database.unblock_agency(name)
    await _reply(s, f"✅ *{name}* sbloccata." if ok else f"⚠️ *{name}* non era in blacklist.")

async def _cmd_blocked(s, _a, _c):
    agencies = await database.get_blocked_agencies()
    if not agencies:
        await _reply(s, "✅ Nessuna agenzia bloccata."); return
    await _reply(s, "🚫 *Blacklist*\n━━━━━━━━━━━━━━━━━━━━\n" +
                 "\n".join(f"  • {a}" for a in agencies))


# ── Platform toggles ─────────────────────────────────────────────────────────

async def _cmd_platforms(s, _a, _c):
    lines = ["🌐 *Piattaforme*\n━━━━━━━━━━━━━━━━━━━━\n"]
    for key, label in PLATFORM_LABELS.items():
        icon = "❌ disabilitata" if key in state.disabled_platforms else "✅ attiva"
        lines.append(f"  {icon} — *{label}* `({key})`")
    lines.append("\n_/enable <key> · /disable <key>_")
    await _reply(s, "\n".join(lines))


async def _cmd_enable(s, args, _c):
    key = args.strip().lower()
    if key not in PLATFORM_KEYS:
        await _reply(s, f"⚠️ Chiavi valide: `{' · '.join(sorted(PLATFORM_KEYS))}`"); return
    async with state.locked():
        state.disabled_platforms.discard(key)
        state.save()
    label = PLATFORM_LABELS[key]
    await _reply(s, f"✅ *{label}* abilitata.")


async def _cmd_disable(s, args, _c):
    key = args.strip().lower()
    if key not in PLATFORM_KEYS:
        await _reply(s, f"⚠️ Chiavi valide: `{' · '.join(sorted(PLATFORM_KEYS))}`"); return
    async with state.locked():
        state.disabled_platforms.add(key)
        state.save()
    label = PLATFORM_LABELS[key]
    remaining = [p for p in PLATFORM_KEYS if p not in state.disabled_platforms]
    if not remaining:
        await _reply(s, f"⚠️ *{label}* disabilitata — *ATTENZIONE: nessuna piattaforma attiva!*\nUsa /enable per riattivarne una.")
    else:
        await _reply(s, f"❌ *{label}* disabilitata.")


# ── Search / settings ────────────────────────────────────────────────────────

async def _cmd_city(s, args, _c):
    val = args.strip().lower()
    if not val:
        await _reply(s, "⚠️ Uso: `/city milano`"); return
    async with state.locked():
        state.city = val; state.save()
    await _reply(s, f"📍 Città: `{val}`")

async def _cmd_region(s, args, _c):
    val = args.strip().lower()
    if not val:
        await _reply(s, "⚠️ Uso: `/region lombardia`"); return
    async with state.locked():
        state.region = val; state.save()
    await _reply(s, f"📍 Regione: `{val}`")

async def _cmd_maxprice(s, args, _c):
    val = args.strip().replace(".","").replace(",","").replace("€","").strip()
    if not val.isdigit():
        await _reply(s, "⚠️ Uso: `/maxprice 400000`"); return
    p = int(val)
    if not 10_000 <= p <= 10_000_000:
        await _reply(s, "⚠️ Range: 10.000–10.000.000 €"); return
    async with state.locked():
        state.max_price = p; state.save()
    await _reply(s, f"💶 Prezzo max: `€ {p:,}`")

async def _cmd_minprice(s, args, _c):
    val = args.strip().replace(".","").replace(",","").replace("€","").strip()
    if not val.isdigit():
        await _reply(s, "⚠️ Uso: `/minprice 150000`"); return
    p = int(val)
    if p < 0 or p > 5_000_000:
        await _reply(s, "⚠️ Range: 0–5.000.000 €"); return
    async with state.locked():
        state.min_price = p; state.save()
    await _reply(s, f"💶 Prezzo min: `€ {p:,}`")

async def _cmd_minsqm(s, args, _c):
    val = args.strip()
    if not val.isdigit():
        await _reply(s, "⚠️ Uso: `/minsqm 60`"); return
    sqm = int(val)
    if not 10 <= sqm <= 1000:
        await _reply(s, "⚠️ Range: 10–1000 m²"); return
    async with state.locked():
        state.min_sqm = sqm; state.save()
    await _reply(s, f"📐 Min mq: `{sqm} m²`")

async def _cmd_threshold(s, args, _c):
    val = args.strip()
    if not val.isdigit() or not 1 <= int(val) <= 10:
        await _reply(s, "⚠️ Uso: `/threshold 4` (1–10)"); return
    t = int(val)
    async with state.locked():
        state.score_threshold = t; state.save()
    note = "⚠️ Alta — molti alert." if t >= 7 else "✅"
    await _reply(s, f"⭐ Soglia: `score ≤ {t}/10` {note}")

async def _cmd_interval(s, args, _c):
    val = args.strip()
    if not val.replace(".","").isdigit():
        await _reply(s, "⚠️ Uso: `/interval 2` (ore)"); return
    h = float(val)
    if not 0.25 <= h <= 24:
        await _reply(s, "⚠️ Range: 0.25–24 ore"); return
    async with state.locked():
        state.cycle_sleep_seconds = int(h * 3600); state.save()
    await _reply(s, f"⏱ Intervallo: `ogni {h:.2g}h`")

async def _cmd_digest_time(s, args, _c):
    val = args.strip().lower()
    if val in ("off", "disattiva", ""):
        async with state.locked():
            state.digest_time = ""; state.save()
        await _reply(s, "☀️ Digest mattutino disattivato.")
        return
    # Validate HH:MM
    try:
        datetime.strptime(val, "%H:%M")
    except ValueError:
        await _reply(s, "⚠️ Formato: `/digest_time 09:00` oppure `/digest_time off`"); return
    async with state.locked():
        state.digest_time = val; state.save()
    await _reply(s, f"☀️ Digest mattutino alle `{val}` ogni giorno.")


async def _cmd_model(s, args, _c):
    key = args.strip().lower()
    if not key:
        # Show current model
        current = config.GEMINI_MODEL
        lines = [f"🤖 *Modello Gemini attuale:* `{current}`\n"]
        lines.append("_Modelli disponibili:_")
        for k, name in config.VALID_GEMINI_MODELS.items():
            marker = " ✅" if name == current else ""
            lines.append(f"  `/model {k}` → `{name}`{marker}")
        await _reply(s, "\n".join(lines))
        return
    if key not in config.VALID_GEMINI_MODELS:
        valid = " · ".join(f"`{k}`" for k in config.VALID_GEMINI_MODELS)
        await _reply(s, f"⚠️ Modello non valido. Usa: {valid}")
        return
    model_name = config.VALID_GEMINI_MODELS[key]
    config.GEMINI_MODEL = model_name
    analyzer.set_model(model_name)
    await _reply(s, f"🤖 Modello cambiato: `{model_name}`")


# ---------------------------------------------------------------------------
# Dispatch table
# ---------------------------------------------------------------------------

_COMMANDS = {
    "help":       _cmd_help,
    "status":     _cmd_status,
    "pause":      _cmd_pause,
    "resume":     _cmd_resume,
    "scan":       _cmd_scan,
    "stats":      _cmd_stats,
    "recent":     _cmd_recent,
    "pipeline":   _cmd_pipeline,
    "reset":      _cmd_reset,
    "clear_history": _cmd_clear_history,
    # Lead status
    "pitched":    _cmd_pitched,
    "got_job":    _cmd_got_job,
    "no_answer":  _cmd_no_answer,
    "lost":       _cmd_lost,
    "remind":     _cmd_remind,
    "won_rate":   _cmd_won_rate,
    # Blacklist
    "block":      _cmd_block,
    "unblock":    _cmd_unblock,
    "blocked":    _cmd_blocked,
    # Platform toggles
    "platforms":  _cmd_platforms,
    "enable":     _cmd_enable,
    "disable":    _cmd_disable,
    # Settings
    "city":         _cmd_city,
    "region":       _cmd_region,
    "maxprice":     _cmd_maxprice,
    "minprice":     _cmd_minprice,
    "minsqm":       _cmd_minsqm,
    "threshold":    _cmd_threshold,
    "interval":     _cmd_interval,
    "digest_time":  _cmd_digest_time,
    "model":        _cmd_model,
}


async def _dispatch(session, text: str, cycle_ref: list[int]) -> None:
    if not text.strip().startswith("/"):
        return
    parts  = text.strip().lstrip("/").split(None, 1)
    cmd    = parts[0].split("@")[0].lower()
    args   = parts[1] if len(parts) > 1 else ""
    handler = _COMMANDS.get(cmd)
    if handler:
        try:
            await handler(session, args, cycle_ref)
        except Exception as exc:
            logger.error("[CMD] /%s raised: %s", cmd, exc)
            await _reply(session, f"❌ Errore nel comando `/{cmd}`: {exc}")
    else:
        await _reply(session, f"❓ Comando sconosciuto: `/{cmd}`\nUsa /help.")


# ---------------------------------------------------------------------------
# Polling loop
# ---------------------------------------------------------------------------

async def run_command_listener(cycle_ref: list[int]) -> None:
    logger.info("Telegram command listener started.")
    offset = 0

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=5)) as session:
        await _reply(session,
            f"🚀 *Readar avviato\\!*\n"
            f"Città: `{state.city}` · Max: `€{state.max_price:,}` · "
            f"Soglia: `≤{state.score_threshold}`\n"
            f"Usa /help per i comandi\\.",
            parse_mode="MarkdownV2",
        )

        while True:
            try:
                result = await _api(session, "getUpdates",
                                    offset=offset, timeout=10,
                                    allowed_updates=["message"])
                if not result:
                    await asyncio.sleep(1)
                    continue

                for update in result:
                    offset  = update["update_id"] + 1
                    msg     = update.get("message", {})
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    text    = msg.get("text", "")
                    if chat_id != _ALLOWED_CHAT:
                        logger.warning("Ignored message from chat_id=%s", chat_id)
                        continue
                    if text:
                        await _dispatch(session, text, cycle_ref)

            except asyncio.CancelledError:
                await _reply(session, "🛑 *Readar in arresto\\. A presto\\!*", parse_mode="MarkdownV2")
                return
            except Exception as exc:
                logger.error("Command listener error (retry in 5s): %s", exc)
                await asyncio.sleep(5)
