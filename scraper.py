"""
scraper.py
----------
Resilient, asynchronous scraping engine built on Playwright.

Architecture
~~~~~~~~~~~~
- One public function: ``scrape_platform(platform_cfg)`` → list[ListingData]
- Each platform has a dedicated *extractor* function that receives a Playwright
  Page object (already loaded to the search-results page) and returns a raw
  list of dicts.
- All Playwright calls are wrapped with try-except so a single broken listing
  never aborts the whole run.

ListingData schema (TypedDict)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    url          : str                   – canonical listing URL
    price        : str                   – price as displayed ("€ 250.000")
    agency_name  : str                   – agency or private-seller label
    phone        : str                   – contact phone (may be empty)
    image_urls   : list[str]             – up to GEMINI_MAX_IMAGES image URLs
"""

from __future__ import annotations

import asyncio
import json as _json
import logging
import random
from typing import Optional, TypedDict

from playwright.async_api import (
    async_playwright,
    Browser,
    BrowserContext,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

import config
import database

logger = logging.getLogger(__name__)

# ── DataDome / bot-block detection strings ────────────────────────────────────
# We avoid checking generic strings like "robot" or "datadome" in the whole page content,
# as they appear in standard meta tags and script tags on successful page loads.
_BLOCK_SIGNALS = (
    "unusual activity",
    "captcha-delivery.com",
    "geo.captcha",
    "please complete the security check",
)


async def _is_blocked(page: Page) -> bool:
    """Return True if the page is showing a DataDome/bot-block screen."""
    try:
        content = (await page.content()).lower()
        title = (await page.title()).lower()

        # Check block page titles
        if "access denied" in title or "accesso negato" in title or "attention required" in title:
            logger.warning("[Block Detector] Blocked by page title: '%s'", title)
            return True

        # Check specific body signals
        for sig in _BLOCK_SIGNALS:
            if sig in content:
                logger.warning("[Block Detector] Match found for signal '%s'. Page title: '%s'", sig, title)
                return True
        return False
    except Exception as e:
        logger.error("[Block Detector] Error checking block: %s", e)
        return False


async def _human_interact(page: Page) -> None:
    """Simulate brief human-like behaviour: scroll down then back, wiggle mouse."""
    try:
        await page.mouse.move(
            random.randint(300, 900), random.randint(200, 500)
        )
        await page.wait_for_timeout(random.randint(400, 900))
        await page.evaluate("window.scrollBy(0, window.innerHeight * 0.6)")
        await page.wait_for_timeout(random.randint(600, 1200))
        await page.evaluate("window.scrollBy(0, -window.innerHeight * 0.3)")
        await page.wait_for_timeout(random.randint(300, 700))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Data contract
# ---------------------------------------------------------------------------

class ListingData(TypedDict):
    url: str
    price: str
    agency_name: str
    phone: str
    image_urls: list[str]


# ---------------------------------------------------------------------------
# Helper: stealth context factory
# ---------------------------------------------------------------------------

# We no longer need _new_context since launch_persistent_context handles it,
# but we can leave this here as a no-op or just remove it if unused.
# In the new design, we configure the context directly during launch.


# ---------------------------------------------------------------------------
# Extractor: Immobiliare.it
# ---------------------------------------------------------------------------

async def _extract_immobiliare(page: Page, limit: int) -> list[ListingData]:
    """Extract listings from an Immobiliare.it search results page."""
    results: list[ListingData] = []

    try:
        # Wait a moment for the page to settle, though __NEXT_DATA__ is usually immediate
        try:
            await page.wait_for_selector("script#__NEXT_DATA__", state="attached", timeout=15000)
        except PlaywrightTimeoutError:
            logger.warning("[immobiliare] Could not find __NEXT_DATA__ script.")
            return []

        next_data_json = await page.locator("script#__NEXT_DATA__").text_content()
        data = _json.loads(next_data_json or "{}")
        queries = data.get("props", {}).get("pageProps", {}).get("dehydratedState", {}).get("queries", [])
        
        items = []
        for q in queries:
            if q.get("queryKey") and q["queryKey"][0] == "real-estate-list":
                items = q.get("state", {}).get("data", {}).get("results", [])
                break

        logger.info("[immobiliare] Found %d listings in NEXT_DATA.", len(items))

        for res in items:
            if len(results) >= limit:
                break
                
            real_estate = res.get("realEstate", {})
            url = res.get("seo", {}).get("url", "")
            if not url:
                continue

            price = real_estate.get("price", {}).get("formattedValue") or "N/D"
            agency = real_estate.get("advertiser", {}).get("agency", {}).get("displayName") or "Privato"
            
            photo_urls = []
            props = real_estate.get("properties", [])
            if props:
                photos = props[0].get("multimedia", {}).get("photos", [])
                for p in photos:
                    # Prefer large, fallback to medium, then small
                    urls = p.get("urls", {})
                    img_url = urls.get("large") or urls.get("medium") or urls.get("small")
                    if img_url:
                        photo_urls.append(img_url)

            results.append(
                ListingData(
                    url=url,
                    price=price,
                    agency_name=agency,
                    phone="",
                    image_urls=photo_urls[:config.GEMINI_MAX_IMAGES],
                )
            )

    except Exception as exc:
        logger.error("[immobiliare] NEXT_DATA extraction failed: %s", exc)

    return results


# ---------------------------------------------------------------------------
# Extractor: Idealista.it
# ---------------------------------------------------------------------------

async def _extract_idealista(page: Page, limit: int) -> list[ListingData]:
    """Extract listings from an Idealista.it search results page."""
    results: list[ListingData] = []

    for selector in ("article.item", "section.items-list article", "div.item"):
        try:
            await page.wait_for_selector(selector, timeout=10_000)
            break
        except PlaywrightTimeoutError:
            pass

    cards = await page.query_selector_all("article.item")
    if not cards:
        cards = await page.query_selector_all("div.item")
    logger.info("[idealista] Found %d card elements.", len(cards))

    for card in cards[:limit]:
        try:
            anchor = await card.query_selector("a.item-link[href], a[href][class*='item-link']")
            if not anchor:
                anchor = await card.query_selector("h2 a[href], h3 a[href]")
            if not anchor:
                continue
            href = await anchor.get_attribute("href") or ""
            if not href.startswith("http"):
                href = "https://www.idealista.it" + href

            price_el = await card.query_selector(
                ".item-price, [class*='item-price'], span[class*='price']"
            )
            price = (await price_el.inner_text()).strip() if price_el else "N/D"

            # Idealista shows agency name in .advertiser-name or .item-agency-name
            agency = ""
            for sel in (".item-agency-name", ".advertiser-name", "[class*='agency-name']", ".listing-tags"):
                el = await card.query_selector(sel)
                if el:
                    agency = (await el.inner_text()).strip()
                    break
            agency = agency or "Privato"

            image_urls: list[str] = []
            for img in await card.query_selector_all("img"):
                src = (
                    await img.get_attribute("src")
                    or await img.get_attribute("data-src")
                    or ""
                )
                if src and src.startswith("http"):
                    image_urls.append(src)
                if len(image_urls) >= config.GEMINI_MAX_IMAGES:
                    break

            results.append(ListingData(
                url=href, price=price,
                agency_name=agency, phone="",
                image_urls=image_urls,
            ))
        except Exception as exc:
            logger.debug("[idealista] Card parse error: %s", exc)

    return results


# ---------------------------------------------------------------------------
# Extractor: Casa.it
# ---------------------------------------------------------------------------

async def _extract_casait(page: Page, limit: int) -> list[ListingData]:
    """
    Extract listings from a Casa.it search results page.

    Strategy 1 — JSON-LD structured data (<script type="application/ld+json">).
    This is embedded by all major Italian real estate portals for SEO and is
    far more stable than CSS class names, which change with every redesign.

    Strategy 2 — CSS selector fallback if JSON-LD yields nothing.
    """
    results: list[ListingData] = []

    # ── Strategy 1: JSON-LD ─────────────────────────────────────────────────
    ld_listings: list[dict] = []
    try:
        scripts = await page.query_selector_all('script[type="application/ld+json"]')
        for script in scripts:
            try:
                raw = await script.inner_text()
                data = _json.loads(raw)
            except Exception:
                continue

            # Flatten: handle single object or array
            items = data if isinstance(data, list) else [data]
            for item in items:
                t = item.get("@type", "")
                # ItemList wraps individual listings
                if t == "ItemList":
                    for elem in item.get("itemListElement", []):
                        child = elem.get("item", elem)
                        if child.get("url"):
                            ld_listings.append(child)
                elif t in ("RealEstateListing", "Product", "Apartment",
                           "SingleFamilyResidence", "House") or "url" in item:
                    ld_listings.append(item)
    except Exception as exc:
        logger.debug("[casait] JSON-LD extraction error: %s", exc)

    for item in ld_listings[:limit]:
        try:
            url = item.get("url", "")
            if not url or not url.startswith("http"):
                continue

            # Price — check offers.price or floorPrice
            offers = item.get("offers") or item.get("priceSpecification") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            price_val = offers.get("price") or offers.get("minPrice") or ""
            try:
                price_str = f"€ {int(float(str(price_val))):,}"
            except (ValueError, TypeError):
                price_str = str(price_val) if price_val else "N/D"

            # Images
            img_raw = item.get("image", [])
            if isinstance(img_raw, str):
                img_list = [img_raw]
            elif isinstance(img_raw, dict):
                img_list = [img_raw.get("url", "")]
            else:
                img_list = [i if isinstance(i, str) else i.get("url", "") for i in img_raw]
            image_urls = [u for u in img_list if isinstance(u, str) and u.startswith("http")][:config.GEMINI_MAX_IMAGES]

            results.append(ListingData(
                url=url, price=price_str,
                agency_name="N/D",  # JSON-LD rarely includes agency name
                phone="",
                image_urls=image_urls,
            ))
        except Exception as exc:
            logger.debug("[casait] JSON-LD item parse error: %s", exc)

    valid_results = [r for r in results if r["image_urls"]]
    if valid_results:
        logger.info("[casait] Extracted %d listings via JSON-LD.", len(valid_results))
        return valid_results

    # ── Strategy 2: CSS selector fallback ───────────────────────────────────
    logger.debug("[casait] JSON-LD empty or missing images — trying CSS selectors.")
    cards = []
    for selector in (
        "[class*='csaSrpcard__cnt-card']",
        "[class*='csaSrpcard']",
        "div[role='article']",
        "[class*='listing-card']",
        "[class*='ListingCard']",
        "[class*='property-card']",
        "article",
    ):
        cards = await page.query_selector_all(selector)
        if cards:
            logger.info("[casait] CSS fallback matched %d cards with '%s'.", len(cards), selector)
            break

    for card in cards[:limit]:
        try:
            anchor = await card.query_selector("a[href]")
            if not anchor:
                continue
            href = await anchor.get_attribute("href") or ""
            if not href.startswith("http"):
                href = "https://www.casa.it" + href

            price_el = await card.query_selector("[class*='price'], [class*='Price'], [class*='feats--price']")
            price = (await price_el.inner_text()).strip() if price_el else "N/D"

            agency_el = await card.query_selector(
                "[class*='agency'], [class*='Agency'], [class*='agent-name'], [class*='agz']"
            )
            agency = (await agency_el.inner_text()).strip() if agency_el else "Privato"

            image_urls = []
            for img in await card.query_selector_all("img"):
                src = (
                    await img.get_attribute("src")
                    or await img.get_attribute("data-src")
                    or await img.get_attribute("data-lazy-src")
                    or ""
                )
                if src and src.startswith("http"):
                    image_urls.append(src)
                if len(image_urls) >= config.GEMINI_MAX_IMAGES:
                    break

            results.append(ListingData(
                url=href, price=price,
                agency_name=agency, phone="",
                image_urls=image_urls,
            ))
        except Exception as exc:
            logger.debug("[casait] CSS card parse error: %s", exc)

    logger.info("[casait] CSS fallback extracted %d listings.", len(results))
    return results


# ---------------------------------------------------------------------------
# Detail-page phone scraper (best-effort, runs after main extraction)
# ---------------------------------------------------------------------------

async def _scrape_phone(page: Page, url: str) -> str:
    """
    Navigate to the listing detail page and attempt to extract a phone number.
    Returns an empty string on any failure.
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=config.PAGE_TIMEOUT_MS)
        await page.wait_for_timeout(1500)

        # Generic phone patterns across platforms
        selectors = [
            "[href^='tel:']",
            "[class*='phone']",
            "[class*='Phone']",
            "[class*='contact'] span",
            "[data-phone]",
        ]
        for sel in selectors:
            el = await page.query_selector(sel)
            if el:
                text = await el.inner_text()
                text = text.strip()
                if text:
                    return text
                # Also try href attribute for tel: links
                href = await el.get_attribute("href") or ""
                if href.startswith("tel:"):
                    return href[4:]

    except Exception as exc:
        logger.debug("Phone scrape failed for %s: %s", url, exc)

    return ""


# ---------------------------------------------------------------------------
# Platform dispatcher
# ---------------------------------------------------------------------------

_EXTRACTOR_MAP = {
    "immobiliare": _extract_immobiliare,
    "idealista": _extract_idealista,
    "casait": _extract_casait,
}

# ---------------------------------------------------------------------------
# Page URL builders for pagination
# ---------------------------------------------------------------------------

def _build_page_url(base_url: str, platform_key: str, page_num: int) -> str:
    """Return the URL for page N of a search, using the platform's pagination scheme."""
    if page_num <= 1:
        return base_url
    if platform_key == "immobiliare":
        sep = "&" if "?" in base_url else "?"
        return f"{base_url}{sep}pag={page_num}"
    if platform_key == "idealista":
        # Idealista appends the page number as a path segment before query string
        if "?" in base_url:
            path, query = base_url.split("?", 1)
            return f"{path.rstrip('/')}/{page_num}/?{query}"
        return f"{base_url.rstrip('/')}/{page_num}/"
    if platform_key == "casait":
        sep = "&" if "?" in base_url else "?"
        return f"{base_url}{sep}page={page_num}"
    return base_url


async def scrape_platform(platform_cfg: dict) -> list[ListingData]:
    """
    Navigate to the search page(s), returning only NEW listings not yet in the DB.

    Pagination logic:
    - Extracts listings from page 1.
    - Pre-filters against the DB with a single batch query.
    - If fewer than MIN_NEW_PER_PAGE (10) new listings were found, advances to the
      next page and repeats.
    - Stops when: ≥10 new listings collected, the page returns fewer results than
      SCRAPE_LIMIT (i.e. it is the last page), or MAX_PAGES is reached.
    """
    MIN_NEW_PER_PAGE = 10
    MAX_PAGES        = 5

    platform_key:  str = platform_cfg["platform"]
    base_url:      str = platform_cfg["search_url"]
    platform_name: str = platform_cfg["name"]

    extractor = _EXTRACTOR_MAP.get(platform_key)
    if extractor is None:
        logger.error("No extractor registered for platform key '%s'.", platform_key)
        return []

    all_new_listings: list[ListingData] = []

    async with async_playwright() as pw:
        user_data_dir = "/home/fuffo/readar/data/browser_profile"

        context: BrowserContext = await pw.chromium.launch_persistent_context(
            user_data_dir,
            headless=False,
            user_agent=config.USER_AGENT,
            locale="it-IT",
            timezone_id="Europe/Rome",
            viewport={"width": 1366, "height": 768},
            java_script_enabled=True,
            ignore_https_errors=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-blink-features=AutomationControlled",
                "--disable-infobars",
                "--disable-dev-shm-usage",
                "--disable-extensions",
                "--disable-gpu",
                "--window-size=1366,768",
            ],
        )

        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )

        try:
            pages = context.pages
            page: Page = pages[0] if pages else await context.new_page()

            await page.route(
                "**/*",
                lambda route, request: (
                    route.abort()
                    if request.resource_type in ("font", "media", "websocket")
                    else route.continue_()
                ),
            )

            for page_num in range(1, MAX_PAGES + 1):
                search_url = _build_page_url(base_url, platform_key, page_num)
                logger.info("▶ Scraping %s → %s (page %d)", platform_name, search_url, page_num)

                try:
                    await page.goto(
                        search_url,
                        wait_until="domcontentloaded",
                        timeout=config.PAGE_TIMEOUT_MS,
                    )
                except PlaywrightTimeoutError:
                    logger.warning("[%s] Navigation timed out (page %d).", platform_name, page_num)
                    break
                except Exception as exc:
                    logger.error("[%s] Navigation failed (page %d): %s", platform_name, page_num, exc)
                    break

                # Accept cookie banners once (only matters on first page)
                if page_num == 1:
                    for consent_sel in [
                        "button#didomi-notice-agree-button",
                        "button[id*='accept']",
                        "button[class*='accept']",
                        "button[class*='cookie']",
                        "button[aria-label*='accetta']",
                        "#onetrust-accept-btn-handler",
                    ]:
                        try:
                            btn = await page.query_selector(consent_sel)
                            if btn and await btn.is_visible():
                                await btn.click(timeout=3000)
                                await page.wait_for_timeout(800)
                                break
                        except Exception:
                            pass

                await page.wait_for_timeout(config.PAGE_SETTLE_MS)

                # ── Simulate human behaviour before scraping ──
                await _human_interact(page)

                # ── DataDome / block detection ──
                if await _is_blocked(page):
                    logger.warning(
                        "[%s] Bot-block detected on page %d — skipping platform. "
                        "Your IP may be temporarily flagged by Idealista/DataDome. "
                        "Try again in 30-60 minutes.",
                        platform_name, page_num,
                    )
                    # Send Telegram warning
                    try:
                        import aiohttp as _aiohttp
                        _payload = {
                            "chat_id": config.TELEGRAM_CHAT_ID,
                            "text": (
                                f"⚠️ *{platform_name}* ha bloccato il bot\n"
                                "DataDome ha rilevato attività automatizzata\\. "
                                "Riprova tra 30\\-60 minuti o usa /disable per disabilitare questa piattaforma\\."
                            ),
                            "parse_mode": "MarkdownV2",
                        }
                        async with _aiohttp.ClientSession() as _sess:
                            await _sess.post(
                                f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                                json=_payload,
                                timeout=_aiohttp.ClientTimeout(total=10),
                            )
                    except Exception:
                        pass
                    break

                raw_listings = await extractor(page, config.SCRAPE_LIMIT)

                if not raw_listings:
                    logger.info("[%s] Page %d returned 0 results — stopping.", platform_name, page_num)
                    break

                # ── Pre-filter: skip already-seen URLs ──
                candidate_urls = [l["url"] for l in raw_listings]
                already_seen   = await database.batch_url_exists(candidate_urls)
                new_on_page    = [l for l in raw_listings if l["url"] not in already_seen]

                logger.info(
                    "[%s] Page %d — %d total, %d already seen, %d new.",
                    platform_name, page_num,
                    len(raw_listings), len(already_seen), len(new_on_page),
                )

                all_new_listings.extend(new_on_page)

                last_page = len(raw_listings) < config.SCRAPE_LIMIT
                enough    = len(new_on_page) >= MIN_NEW_PER_PAGE

                if enough or last_page:
                    break

                # Not enough new — go to next page
                logger.info(
                    "[%s] Only %d new listings on page %d (< %d), fetching page %d…",
                    platform_name, len(new_on_page), page_num, MIN_NEW_PER_PAGE, page_num + 1,
                )
                await asyncio.sleep(random.uniform(5, 10))  # Human-paced delay between pages

            # Phone enrichment on new listings only
            if all_new_listings:
                detail_page: Page = await context.new_page()
                await detail_page.route(
                    "**/*",
                    lambda route, request: (
                        route.abort()
                        if request.resource_type in ("font", "media", "websocket", "stylesheet")
                        else route.continue_()
                    ),
                )
                for listing in all_new_listings:
                    if listing["phone"]:
                        continue
                    phone = await _scrape_phone(detail_page, listing["url"])
                    listing["phone"] = phone
                    await asyncio.sleep(random.uniform(0.8, 2.0))
                await detail_page.close()

        finally:
            await context.close()

    logger.info("✔ %s — %d new listings collected.", platform_name, len(all_new_listings))
    return all_new_listings
