"""
test_notifier.py
----------------
Quick smoke-test to verify your Telegram credentials work before running
the full pipeline.  Run it manually:

    python test_notifier.py

You should receive a test message in your Telegram chat within a few seconds.
"""

import asyncio
import config
import notifier


async def main() -> None:
    print(f"Sending test alert to chat_id={config.TELEGRAM_CHAT_ID}…")
    ok = await notifier.send_alert(
        agency_name="Test Agency Srl",
        price="€ 320.000",
        phone="+39 06 1234567",
        score=3,
        reason=(
            "Linee verticali gravemente distorte con effetto fisheye accentuato. "
            "Le finestre sono completamente sovraesposte, privando l'immagine di qualsiasi "
            "dettaglio esterno. Ombre dense nella zona living rendono l'ambiente cupo e poco "
            "invitante. Disordine di arredi personali visibile in primo piano."
        ),
        listing_url="https://www.immobiliare.it/annunci/test-12345/",
    )
    if ok:
        print("✅ Test alert delivered successfully!")
    else:
        print("❌ Failed to deliver test alert. Check your TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.")


if __name__ == "__main__":
    asyncio.run(main())
