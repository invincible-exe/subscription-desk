"""Newsroom pages: list, single story and the live heartbeat, with the
   teaser paywall."""
from datetime import timedelta, timezone as dt_timezone
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.text import slugify
from django.views.decorators.cache import never_cache

from .models import Article
from .sections import DESKS, GENERAL, desk_slug
from .services import can_read_full

#: How many arrivals the heartbeat hands the page in one go. Enough to
#: make a busy morning feel live, small enough to inject without a
#: layout jump the reader did not ask for.
LIVE_BATCH = 8

#: Stories on one page of the archive. The list used to render a flat 60
#: and stop there, so with a thousand stories in the newsroom everything
#: past the sixtieth was unreachable from the page itself.
LIST_PAGE_SIZE = 60

#: Headlines in the block that opens the All tab.
TOP_HEADLINES = 6

#: Politics leads that block, but only while it is still news: a story
#: from last week must not head the page merely for belonging to a desk.
TOP_FRESH_HOURS = 36

#: How many of the six seats politics may take before the other desks are
#: invited in. "Mostly politics" is the brief; *entirely* politics is a
#: single-desk page wearing a six-tab navigation.
TOP_POLITICS_SEATS = 4

#: How many stories are considered when the block is chosen. Bounded so
#: building the front page never walks the whole archive.
TOP_SCAN = 150


def _visible_to(user):
    """Readers see published stories; staff also see drafts."""
    queryset = Article.objects.all()
    if not (user.is_admin_role or user.is_staff_role):
        queryset = queryset.filter(is_published=True)
    return queryset


def _desks(queryset):
    """Tab list: every canonical desk with its story count, plus any stray
    section a reporter typed in the admin so nothing becomes unreachable."""
    counts = {}
    for row in queryset.values("section").annotate(n=Count("id")):
        label = (row["section"] or "").strip() or GENERAL
        counts[label] = counts.get(label, 0) + row["n"]

    labels = list(DESKS) + sorted(set(counts) - set(DESKS))
    return [
        {"label": label, "slug": desk_slug(label), "count": counts.get(label, 0)}
        for label in labels
    ]


def _for_desk(queryset, label):
    """One desk's stories. Blank sections belong to the catch-all desk:
    they are stories nobody labelled, which is what General means."""
    match = Q(section__iexact=label)
    if label == GENERAL:
        match |= Q(section__isnull=True) | Q(section__exact="")
    return queryset.filter(match)


def _top_headlines(queryset, limit: int = TOP_HEADLINES) -> list:
    """The block above the fold on the All tab.

    A newsroom's front page is not a conveyor of whatever arrived last:
    the top of it is what the paper is *leading* with, and for a Kenyan
    reader that is politics. Politics takes the first seats, the other
    desks fill what is left, and inside each group the most recently
    updated story goes first - so a page left open still shows news that
    has moved.
    """
    cutoff = timezone.now() - timedelta(hours=TOP_FRESH_HOURS)
    recent = [a for a in queryset[:TOP_SCAN] if a.published_at >= cutoff]

    def politics(article) -> bool:
        return (article.section or "").strip().casefold() == "politics"

    newest_first = lambda items: sorted(  # noqa: E731 - reads as its name
        items, key=lambda a: a.updated_at, reverse=True
    )

    lead_desk = newest_first([a for a in recent if politics(a)])
    rest = newest_first([a for a in recent if not politics(a)])

    # Politics takes its seats first; the other desks are invited in
    # before any politics is repeated, so a slow day on every other desk
    # still fills the block rather than shortening it.
    politics_taken = lead_desk[: min(TOP_POLITICS_SEATS, limit)]
    filling_up = rest + lead_desk[len(politics_taken) :]
    return (politics_taken + filling_up)[:limit]


@never_cache
@login_required
def news_list(request):
    """Headlines for everyone, full text for subscribers.

    The desk tabs (``?section=business``) filter the page; non-subscribers
    also get a *shorter* list - the latest few teasers of whichever desk
    they are on - with the remainder held back behind the subscription, so
    the front page itself shows what a subscription buys.
    """
    visible = _visible_to(request.user)
    sections = _desks(visible)

    wanted = slugify(request.GET.get("section") or "")
    active = next((s for s in sections if s["slug"] == wanted), None) if wanted else None
    for section in sections:
        section["is_active"] = active is not None and section["slug"] == active["slug"]

    scoped = _for_desk(visible, active["label"]) if active else visible
    can_read = can_read_full(request.user)

    paginator = Paginator(scoped, LIST_PAGE_SIZE)
    if not can_read:
        # A reader on the free slot sees only the newest few stories, one
        # page. Everyone else gets the full archive, newest first.
        requested = "1"
    else:
        requested = request.GET.get("page") or "1"
    try:
        page = paginator.page(requested)
    except PageNotAnInteger:
        page = paginator.page(1)
    except EmptyPage:
        page = paginator.page(paginator.num_pages)

    articles = list(page.object_list)
    newest = scoped.first()  # cursor + headline strip, one query

    hidden = 0
    if not can_read:
        # Counted against the whole desk, not this page's slice, so the
        # band below says what is really held back.
        hidden = max(paginator.count - settings.NEWS_FREE_LIMIT, 0)
        articles = articles[: settings.NEWS_FREE_LIMIT]

    # The All tab opens with a *chosen* block rather than whatever
    # arrived last: politics first, the rest behind it. The lead card is
    # left out of it - the page is already showing that story at full
    # size - which is why one extra candidate is asked for.
    top = []
    if not active and articles:
        lead_id = articles[0].id
        top = [
            item
            for item in _top_headlines(scoped, TOP_HEADLINES + 1)
            if item.id != lead_id
        ][:TOP_HEADLINES]

    def page_url(number: int) -> str:
        params = {"page": number}
        if active:
            params["section"] = active["slug"]
        return f"{reverse('news_list')}?{urlencode(params)}"

    pager = {
        "number": page.number,
        "num_pages": paginator.num_pages,
        "count": paginator.count,
        # The free-slot band already explains what is held back, so paging
        # controls are for readers who can actually travel.
        "visible": can_read and paginator.num_pages > 1,
        "prev_url": page_url(page.previous_page_number()) if page.has_previous() else "",
        "next_url": page_url(page.next_page_number()) if page.has_next() else "",
    }

    context = {
        # The topbar names the section of the site; the desk itself is the
        # editorial heading below, so the two do not repeat each other.
        "page_title": "News",
        "nav": "news",
        "articles": articles,
        "sections": sections,
        "active_section": active["label"] if active else "",
        "active_slug": active["slug"] if active else "",
        "total_count": sum(s["count"] for s in sections),
        "can_read": can_read,
        "hidden_count": hidden,
        "top_headlines": top,
        "pager": pager,
        # Cursor for the live heartbeat: everything published after this
        # instant is news to the browser. Taken from the desk in view, so
        # a reader on the Sports tab is not told about politics.
        "latest_published": newest.published_at if newest else None,
        # Headline strip across the top of the front page. Headlines are
        # public - the paywall guards the body - so this is not clipped to
        # the free slot the way the cards below are.
        "ticker": [
            {
                "title": item.title,
                "url": item.get_absolute_url(),
                "desk": (item.section or "").strip() or GENERAL,
                "published": item.published_at,
            }
            for item in scoped[:6]
        ],
    }
    return render(request, "news/list.html", context)


def _cursor(value):
    """The ``since`` parameter as an aware datetime, or None.

    None means "the browser has no cursor yet", which the heartbeat
    answers by describing everything it can rather than nothing.
    """
    if not value:
        return None
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    return parsed


@never_cache
@login_required
def news_live(request):
    """JSON heartbeat the front page polls so the newsroom feels live.

    Returns what has appeared since the reader loaded the page, applying
    the list view's rules again rather than trusting the browser:

    * only stories this reader may see are counted, drafts included for
      staff and staff only;
    * the payload carries teasers and never ``body``, so polling can
      never become a way around the paywall;
    * a reader on the free slot is told *how many* stories arrived but
      not sent them - their page is capped, and quietly growing it while
      the tab sits open would defeat the hold-back.
    """
    visible = _visible_to(request.user)
    sections = _desks(visible)

    wanted = slugify(request.GET.get("section") or "")
    active = next((s for s in sections if s["slug"] == wanted), None) if wanted else None
    scoped = _for_desk(visible, active["label"]) if active else visible

    cursor = _cursor(request.GET.get("since"))
    newest = scoped.first()

    if cursor is None:
        # No cursor: describe what exists so the page can establish one.
        fresh = scoped.all()
    else:
        fresh = scoped.filter(published_at__gt=cursor)

    stories = list(fresh[:LIVE_BATCH])
    can_read = can_read_full(request.user)

    return JsonResponse(
        {
            "server_time": timezone.now().isoformat(),
            "latest": newest.published_at.isoformat() if newest else "",
            "new_count": fresh.count(),
            # Free-slot readers get the count, never the stories.
            "stories": [
                {
                    "id": item.id,
                    "title": item.title,
                    "url": item.get_absolute_url(),
                    "desk": (item.section or "").strip() or GENERAL,
                    "desk_url": (
                        f"{reverse('news_list')}?section="
                        f"{desk_slug((item.section or '').strip() or GENERAL)}"
                    ),
                    "teaser": item.teaser,
                    "image": item.image.url if item.image else "",
                    "published_at": item.published_at.isoformat(),
                    "source": item.source,
                    "is_published": item.is_published,
                }
                for item in (stories if can_read else [])
            ],
            "sections": [
                {"label": s["label"], "slug": s["slug"], "count": s["count"]}
                for s in sections
            ],
        }
    )


@never_cache
@login_required
def news_detail(request, slug):
    article = get_object_or_404(_visible_to(request.user), slug=slug)
    context = {
        # Topbar says "News"; the headline belongs to the story itself.
        # <title> still carries the headline (see the template's title block).
        "page_title": "News",
        "nav": "news",
        "article": article,
        "section_slug": desk_slug(
            (article.section or "").strip() or GENERAL
        ),
        "can_read": can_read_full(request.user),
    }
    return render(request, "news/detail.html", context)