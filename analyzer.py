"""
analyzer.py
-----------
Gemini Vision analysis engine.

Workflow per listing
~~~~~~~~~~~~~~~~~~~~
1. Download up to GEMINI_MAX_IMAGES images into memory (PIL / io.BytesIO).
2. Submit them to the gemini-1.5-flash model alongside a strict system prompt.
3. Parse the JSON response → return an AnalysisResult TypedDict.

The model is instructed to respond ONLY with a JSON object so that
structured parsing is reliable.  A robust fallback handles cases where
the model wraps its JSON in markdown code-fences.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from typing import Optional, TypedDict

import aiohttp
from PIL import Image
import google.generativeai as genai

import config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Gemini model — hot-swappable via set_model() called by /model command
# ---------------------------------------------------------------------------
genai.configure(api_key=config.GEMINI_API_KEY)
_model = genai.GenerativeModel(model_name=config.GEMINI_MODEL)

def set_model(model_name: str) -> None:
    """Hot-swap the Gemini model without restarting the process."""
    global _model
    _model = genai.GenerativeModel(model_name=model_name)
    logger.info("Gemini model switched to: %s", model_name)

# ---------------------------------------------------------------------------
# System / instruction prompt
# ---------------------------------------------------------------------------
_SYSTEM_PROMPT = """
Sei un esperto ispettore e fotografo d'architettura. Valuta in modo oggettivo ed equilibrato la qualità fotografica delle immagini fornite per un annuncio immobiliare italiano.

Il tuo compito è analizzare le immagini fornite e restituire ESCLUSIVAMENTE un oggetto JSON valido,
senza alcun testo aggiuntivo, senza markdown, senza spiegazioni fuori dal JSON.

Criteri di valutazione (penalizzanti, abbassano il punteggio):
- Linee verticali storte (effetto fisheye, obiettivi grandangolari non corretti, distorsione a barile)
- Finestre bruciate o completamente sovraesposte che cancellano la vista esterna
- Ombre scure o zone sottoeesposte che nascondono dettagli degli ambienti
- Disordine visibile (oggetti personali, cucine in disordine, arredi caotici)
- Fotografie scattate con smartphone in bassa risoluzione o con effetto "mosso"
- Composizione amatoriale (angoli di ripresa sbagliati, soffitti tagliati, specchi con il fotografo)
- Dominante di colore innaturale (giallo incandescente, luce fluorescente verde)
- HDR aggressivo o post-produzione eccessiva che rende l'immagine irreale

REGOLE CRITICHE SUI LOGHI/FILIGRANE:
Devi IGNORARE COMPLETAMENTE la presenza di loghi, filigrane (watermark) di agenzie immobiliari o scritte sovrimpresse sulle foto.
La presenza di un logo di un'agenzia immobiliare NON deve ASSOLUTAMENTE abbassare il punteggio.
Devi valutare esclusivamente la tecnica fotografica e l'illuminazione dell'immobile stesso. Se la foto è scattata da un fotografo professionista ma ha un logo dell'agenzia, il punteggio deve rimanere 10. Se la foto è amatoriale, abbassa il punteggio. Non considerare i loghi come difetti!

Scala di punteggio (score):
  1–3  → qualità gravemente insufficiente (foto palesemente amatoriali, buie, distorte o disordinate)
  4–5  → qualità mediocre/sufficiente (foto semplici, non professionali ma accettabili)
  6–7  → qualità discreta (buone foto commerciali, forse leggermente migliorabili)
  8–9  → qualità ottima (solo piccoli difetti)
  10   → qualità professionale impeccabile

is_target:
  true  se score <= 3 (la qualità è gravemente insufficiente e necessita urgentemente di rifotografare)
  false altrimenti

Rispondi SOLO con questo JSON, senza nient'altro:
{
  "score": <intero da 1 a 10>,
  "is_target": <true o false>,
  "reason": "<descrizione professionale e dettagliata IN ITALIANO dei difetti fotografici rilevati>"
}
"""

# ---------------------------------------------------------------------------
# Data contract
# ---------------------------------------------------------------------------

class AnalysisResult(TypedDict):
    score: int
    is_target: bool
    reason: str
    images_analyzed: int


_DEFAULT_RESULT = AnalysisResult(
    score=10,
    is_target=False,
    reason="Analisi non disponibile.",
    images_analyzed=0,
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

async def _download_image(
    session: aiohttp.ClientSession, url: str
) -> Optional[Image.Image]:
    """
    Download a single image URL into a PIL Image object held in memory.
    Returns None on any error so the caller can skip gracefully.
    """
    try:
        async with session.get(
            url,
            timeout=aiohttp.ClientTimeout(total=config.IMAGE_DOWNLOAD_TIMEOUT),
            allow_redirects=True,
            headers={"User-Agent": config.USER_AGENT},
        ) as response:
            if response.status != 200:
                logger.debug("Image download HTTP %d: %s", response.status, url)
                return None
            raw = await response.read()
            img = Image.open(io.BytesIO(raw))
            img.load()  # Force decode to catch corrupt images early
            # Ensure RGB (Gemini handles JPEG well; convert RGBA/P modes)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            return img
    except Exception as exc:
        logger.debug("Image download error (%s): %s", url, exc)
        return None


def _parse_gemini_response(text: str) -> Optional[dict]:
    """
    Extract and parse the JSON object from Gemini's response text.
    Handles responses wrapped in markdown code-fences gracefully.
    """
    if not text:
        return None

    # Strip markdown fences if present
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fenced:
        text = fenced.group(1).strip()

    # Find first { ... } block
    start = text.find("{")
    end = text.rfind("}") + 1
    if start == -1 or end == 0:
        logger.warning("JSON parser failed. No braces found. Raw text: %r", text)
        return None

    try:
        return json.loads(text[start:end])
    except json.JSONDecodeError as exc:
        logger.warning("JSON parse error in Gemini response: %s | raw: %r", exc, text[:300])
        return None


def _call_gemini_sync(images: list[Image.Image]) -> Optional[dict]:
    """
    Synchronous Gemini API call.  Wrapped in asyncio.to_thread by the async
    layer so it doesn't block the event loop.
    """
    # Build the multi-part prompt: [system_text, img1, img2, ...]
    parts: list = [_SYSTEM_PROMPT]
    for img in images:
        parts.append(img)

    try:
        response = _model.generate_content(
            parts,
            generation_config=genai.types.GenerationConfig(
                temperature=0.1,   # Low temperature for consistent structured output
                response_mime_type="application/json",  # Native JSON mode
            ),
            safety_settings={
                "HARM_CATEGORY_HARASSMENT": "BLOCK_NONE",
                "HARM_CATEGORY_HATE_SPEECH": "BLOCK_NONE",
                "HARM_CATEGORY_SEXUALLY_EXPLICIT": "BLOCK_NONE",
                "HARM_CATEGORY_DANGEROUS_CONTENT": "BLOCK_NONE",
            },
            request_options={"timeout": 60},
        )
        return _parse_gemini_response(response.text)
    except Exception as exc:
        logger.error("Gemini API call failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def analyze_listing(image_urls: list[str]) -> AnalysisResult:
    """
    Download images from *image_urls* and run Gemini Vision analysis.

    :param image_urls: List of image URLs (only the first GEMINI_MAX_IMAGES are used).
    :returns: AnalysisResult with score, is_target, reason, images_analyzed.
    """
    if not image_urls:
        logger.debug("analyze_listing called with no image URLs; returning default.")
        return _DEFAULT_RESULT

    urls_to_use = image_urls[: config.GEMINI_MAX_IMAGES]

    async with aiohttp.ClientSession() as session:
        download_tasks = [_download_image(session, url) for url in urls_to_use]
        raw_images = await asyncio.gather(*download_tasks)

    # Filter out failed downloads
    images: list[Image.Image] = [img for img in raw_images if img is not None]

    if not images:
        logger.warning("All image downloads failed for URLs: %s", urls_to_use)
        return _DEFAULT_RESULT

    logger.debug("Sending %d image(s) to Gemini for analysis. Sleeping 15s for rate limit...", len(images))
    
    # ── Rate Limiting (Free Tier: 5 requests per minute) ──
    # We sleep 15 seconds before each API call to guarantee we never hit the 429 quota limit.
    await asyncio.sleep(15)

    # Run synchronous Gemini call in a thread to avoid blocking the event loop
    parsed = await asyncio.to_thread(_call_gemini_sync, images)

    if parsed is None:
        logger.warning("Could not parse Gemini response; returning default result.")
        return _DEFAULT_RESULT

    # Validate and coerce types
    try:
        score = int(parsed.get("score", 10))
        score = max(1, min(10, score))  # Clamp to [1, 10]
        is_target: bool = bool(parsed.get("is_target", False))
        reason: str = str(parsed.get("reason", "Nessun dettaglio fornito.")).strip()
    except (TypeError, ValueError) as exc:
        logger.warning("Gemini response field coercion error: %s | parsed: %s", exc, parsed)
        return _DEFAULT_RESULT

    result = AnalysisResult(
        score=score,
        is_target=is_target,
        reason=reason,
        images_analyzed=len(images),
    )

    logger.info(
        "Gemini result → score=%d, is_target=%s, images=%d",
        score, is_target, len(images),
    )
    return result
