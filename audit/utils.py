"""Helper for writing audit-trail entries. Never raises into the caller:
an audit failure must not roll back the business transaction silently,
so problems are logged loudly instead."""
import logging

from .models import AuditLog

logger = logging.getLogger(__name__)


def describe_changes(before: dict, obj, fields) -> str:
    """Human-readable diff of the given fields, for audit messages."""
    parts = []
    for field in fields:
        old = str(before.get(field, "") or "-")
        new = str(getattr(obj, field, "") or "-")
        if old != new:
            parts.append(f"{field}: {old} -> {new}")
    return "; ".join(parts)


def client_ip(request) -> str | None:
    if request is None:
        return None
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR") or None


def log_action(
    *,
    request=None,
    actor=None,
    action: str,
    message: str,
    entity_type: str = "",
    entity_id=None,
) -> AuditLog | None:
    if actor is None and request is not None:
        actor = getattr(request, "user", None)
        if actor is not None and not actor.is_authenticated:
            actor = None
    try:
        return AuditLog.objects.create(
            actor=actor,
            actor_label=(
                actor.display_name
                if actor is not None
                else ("System" if request is None else "Anonymous")
            ),
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else "",
            message=message,
            ip_address=client_ip(request),
        )
    except Exception:  # pragma: no cover - defensive
        logger.exception("Failed to write audit entry for action=%s", action)
        return None
