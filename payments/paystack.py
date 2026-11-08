"""Thin Paystack REST client.

Modes (PAYSTACK_MODE in .env):
  auto  -> call Paystack when a secret key is configured, otherwise simulate
  live  -> always call the Paystack API
  sim   -> never call out; the built-in checkout simulator is used instead
"""
import hashlib
import hmac
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

API_BASE = "https://api.paystack.co"


class PayStackError(Exception):
    """Raised when Paystack rejects a request."""


def mode() -> str:
    configured = (settings.PAYSTACK_MODE or "auto").lower()
    if configured in {"sim", "sandbox", "test-local"}:
        return "sim"
    if configured == "live":
        return "live"
    return "live" if settings.PAYSTACK_SECRET_KEY else "sim"


def is_simulated() -> bool:
    return mode() == "sim"


def _headers() -> dict:
    if not settings.PAYSTACK_SECRET_KEY:
        raise PayStackError(
            "PAYSTACK_SECRET_KEY is not configured. Set it in .env or use PAYSTACK_MODE=sim."
        )
    return {
        "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
        "Content-Type": "application/json",
    }


def initialize(*, amount, email: str, reference: str, callback_url: str, metadata=None) -> dict:
    """Create a transaction and return its authorization (redirect) URL."""
    if is_simulated():
        return {
            "status": True,
            "message": "Simulated checkout",
            "authorization_url": f"/payments/simulate/{reference}/",
            "reference": reference,
            "simulated": True,
        }

    payload = {
        "email": email,
        "amount": int(round(float(amount) * 100)),  # Paystack uses the minor unit
        "currency": settings.PAYSTACK_CURRENCY,
        "reference": reference,
        "callback_url": callback_url,
        "metadata": metadata or {},
    }
    try:
        response = requests.post(
            f"{API_BASE}/transaction/initialize",
            json=payload,
            headers=_headers(),
            timeout=25,
        )
    except requests.RequestException as exc:
        raise PayStackError(f"Could not reach Paystack: {exc}") from exc

    try:
        body = response.json()
    except ValueError:
        body = {"message": response.text[:300]}

    if response.status_code != 200 or not body.get("status"):
        logger.warning("Paystack initialize failed: %s", body)
        raise PayStackError(body.get("message", "Paystack rejected the transaction."))

    data = body.get("data") or {}
    data.setdefault("authorization_url", "")
    return data


def verify(reference: str) -> dict:
    """Fetch the authoritative state of a transaction from Paystack."""
    if is_simulated():
        return {"status": True, "data": {"status": "success", "reference": reference}}

    try:
        response = requests.get(
            f"{API_BASE}/transaction/verify/{reference}",
            headers=_headers(),
            timeout=25,
        )
    except requests.RequestException as exc:
        raise PayStackError(f"Could not reach Paystack: {exc}") from exc

    try:
        body = response.json()
    except ValueError:
        body = {"message": response.text[:300]}

    if response.status_code != 200 or not body.get("status"):
        logger.warning("Paystack verify failed for %s: %s", reference, body)
        raise PayStackError(body.get("message", "Verification failed."))
    return body


def webhook_signature_valid(raw_body: bytes, signature: str | None) -> bool:
    """Paystack signs webhooks with HMAC-SHA512 of the raw body."""
    if not signature or not settings.PAYSTACK_SECRET_KEY:
        return False
    expected = hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode("utf-8"), raw_body, hashlib.sha512
    ).hexdigest()
    return hmac.compare_digest(expected, signature)
