import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            user_data_dir="/home/fuffo/readar/data/browser_profile",
            headless=False,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox"
            ]
        )
        page = context.pages[0] if context.pages else await context.new_page()
        print("Going to immobiliare...")
        await page.goto("https://www.immobiliare.it/vendita-case/roma/?prezzoMinimo=0&prezzoMassimo=500000&superficie[min]=50", timeout=60000)
        print("Waiting 45 seconds for user to solve Captcha...")
        await asyncio.sleep(45)
        print("Dumping HTML...")
        html = await page.content()
        with open("/home/fuffo/readar/immo_real.html", "w") as f:
            f.write(html)
        print("Done.")
        await context.close()

asyncio.run(main())
