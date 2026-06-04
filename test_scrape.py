import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto("https://www.casa.it/vendita/residenziale/lazio/roma/")
        with open("/home/fuffo/readar/page.html", "w") as f:
            f.write(await page.content())
        await browser.close()

asyncio.run(main())
