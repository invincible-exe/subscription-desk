from django.shortcuts import render

from accounts.decorators import staff_required

from .models import AuditLog


@staff_required
def audit_trail(request):
    """Auditable history of record changes - administrators and support
    staff only. Readers are refused outright (403): the trail names every
    actor, IP address and field-level diff on the site.
    """
    entries = AuditLog.objects.select_related("actor")[:200]

    return render(
        request,
        "audit/trail.html",
        {"page_title": "Audit trail", "nav": "audit", "entries": entries},
    )
