import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            user_data_dir="/home/fuffo/readar/data/browser_profile",
            headless=True,
            args=["--disable-blink-features=AutomationControlled"]
        )
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://www.immobiliare.it/vendita-case/roma/?prezzoMinimo=0&prezzoMassimo=500000&superficie[min]=50", timeout=60000)
        await asyncio.sleep(5)
        html = await page.content()
        with open("immo.html", "w") as f:
            f.write(html)
        await context.close()

asyncio.run(main())
