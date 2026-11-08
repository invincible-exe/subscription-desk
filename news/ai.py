"""AI sub-editor: rewrites a fetched item into house style + teaser.

Talks to Groq (OpenAI-compatible HTTPS API) with the ``requests`` already
in requirements - no SDK. Never raises into the caller: when the key is
missing or the call fails we return ``None`` and the caller falls back to
the feed's own summary, so ingestion never depends on the AI.
"""
import json
import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are the sub-editor of a digital newspaper for a Nairobi media house. "
    "You rewrite wire copy into clean, factual house style: no invented facts, "
    "no opinion, Kenyan English, KES and local spelling. "
    'Reply with JSON only: {"section": "...", "teaser": "...", "body": "..."} '
    "- section: one short desk name (e.g. Politics, Business, Sport); "
    "- teaser: one sentence, max 30 words, that stands alone as a standfirst; "
    "- body: the story in 3-6 short paragraphs of plain text, no markdown, "
    "no headline, ending with nothing beyond the facts given."
)


RETRY_WAIT = 4  # seconds - a long run trips Groq's rate limit mid-fetch


def _retry_wait(response) -> int:
    """Honor Retry-After when the API sends one, capped so one bad header
    can never stall ingestion for minutes."""
    value = (getattr(response, "headers", {}) or {}).get("Retry-After", "")
    try:
        return max(1, min(int(float(value)), 30))
    except (TypeError, ValueError):
        return RETRY_WAIT


def _post(user_bits: list[str]):
    """One call, plus one retry when the API answers 429/5xx. Losing the
    sub-editor to a rate limit mid-run is otherwise silent: the stories
    still publish, just not in house style."""
    headers = {
        "Authorization": f"Bearer {settings.GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.GROQ_MODEL,
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(user_bits)},
        ],
    }
    response = None
    for attempt in (0, 1):
        response = requests.post(
            settings.GROQ_API_URL, headers=headers, json=payload, timeout=45
        )
        # Test doubles and proxies may not carry status_code at all.
        status = getattr(response, "status_code", 200)
        if attempt or not (status == 429 or status >= 500):
            break
        wait = _retry_wait(response)
        logger.warning("AI sub-editor got HTTP %s; retrying in %ss", status, wait)
        time.sleep(wait)
    return response


def rewrite(*, title: str, text: str, source: str = "") -> dict | None:
    """Return {section, teaser, body}, or None when AI is unavailable."""
    if not settings.GROQ_API_KEY:
        return None

    user_bits = [f"Headline: {title}"]
    if source:
        user_bits.append(f"Source: {source}")
    user_bits.append(f"Copy:\n{text[:6000]}")

    try:
        response = _post(user_bits)
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        data = json.loads(content)
    except Exception:
        logger.warning("AI rewrite failed for %r", title, exc_info=True)
        return None

    teaser = str(data.get("teaser") or "").strip()
    body = str(data.get("body") or "").strip()
    if not teaser or not body:
        return None
    return {
        "section": str(data.get("section") or "").strip()[:60],
        "teaser": teaser[:500],
        "body": body,
    }
