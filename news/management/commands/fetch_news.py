"""Pull recent items from the configured RSS/Atom feeds and publish them.

    manage.py fetch_news              # uses NEWS_FEEDS from settings
    manage.py fetch_news --limit 3
    manage.py fetch_news --feeds https://example.com/rss
    manage.py fetch_news --draft      # stage for review instead of publishing
    manage.py fetch_news --backfill   # bulk-load history, bare (no AI/picture)

Holds out what is not news (news.quality): link-farm titles, streaming
bait, posts. Dedupes on source_url *and* on the headline itself - five
outlets file one event under five links, often under the same words, and
a newsroom that runs the same story five times is not a newsroom.
Rewrites through the AI sub-editor when a key is configured (news.ai),
downloads the feed image (falling back to the story page's own picture),
and falls back to the feed's summary when AI is unavailable.
"""
import re
import time

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from news import ai, quality, sections
from news.feeds import parse_feed, strip_html
from news.images import attach_image, og_image
from news.models import Article

USER_AGENT = "SubscriptionDesk/1.0 (news fetcher)"

# The daily run fires at 06:15, often seconds after a laptop wakes, when
# DNS and the route are not up yet. Retrying inside the run is what keeps
# one slow network from costing the whole day's news window - real runs
# on 28 Oct lost all six feeds this way and still exited "success".
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (4, 10)
REQUEST_TIMEOUT = 20

# --backfill imports everything bare: the feed's own summary, no AI
# rewrite, no picture. Backfilling hundreds of stories through the
# sub-editor costs credits and (at free-tier limits) stalls the run on 429s
# - it turned a 30-second archive load into a timeout. The daily run gives
# every new arrival the full treatment, and fetch_images backfills art.
BACKFILL_IS_BARE = True


def _transient(exc: Exception) -> bool:
    """Worth another attempt: no route, a timeout, or "come back later".
    A 404 is a 404 - retrying it only delays the report."""
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        code = exc.response.status_code
        return code == 429 or code >= 500
    return isinstance(exc, (requests.ConnectionError, requests.Timeout))


def _field_length(model, name: str) -> int:
    """The column's max_length, so imports can never exceed it."""
    return model._meta.get_field(name).max_length or 2000


_FOLD = re.compile(r"[^a-z0-9]+")


def _headline_key(title: str) -> str:
    """A headline with case, punctuation and spacing folded away.

    Deduping on ``source_url`` alone lets one event run five times: five
    outlets file the same story under five links, often under the very
    same words. ``"Uhuru meets Ruto."`` and ``"uhuru meets ruto"`` are
    one story to a reader, so they are one key here.
    """
    return _FOLD.sub(" ", title.casefold()).strip()


class Command(BaseCommand):
    help = "Fetch recent news from the configured RSS/Atom feeds."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help=(
                "Max new items per feed (default 5; with --backfill, every "
                "item the feed carries)."
            ),
        )
        parser.add_argument(
            "--feeds",
            default="",
            help="Comma-separated feed URLs, overriding NEWS_FEEDS.",
        )
        parser.add_argument(
            "--draft",
            action="store_true",
            help="Import as unpublished drafts instead of publishing.",
        )
        parser.add_argument(
            "--backfill",
            action="store_true",
            help=(
                "Bulk-load history: every item each feed carries imports - "
                "older ones from the feed's summary, without the AI rewrite "
                "or picture."
            ),
        )

    def handle(self, *args, **options):
        urls = (
            [u.strip() for u in options["feeds"].split(",") if u.strip()]
            or settings.NEWS_FEEDS
        )
        if not urls:
            raise CommandError(
                "No feeds configured. Set NEWS_FEEDS in .env or pass --feeds."
            )

        # The log is the only place this runs unattended, so say up front
        # whether the sub-editor is in play - "feed summaries" and "house
        # style" look identical on the page but are not the same newsroom.
        if settings.GROQ_API_KEY:
            self.stdout.write(
                f"AI sub-editor: active ({settings.GROQ_MODEL})"
            )
        else:
            self.stdout.write(
                "AI sub-editor: off (no GROQ_API_KEY) - "
                "publishing the feeds' own summaries"
            )

        # The log used to have no timestamps, so "why is the news stale?"
        # meant guessing which run had written which line.
        started = timezone.now()

        # A backfill exists to load the archive, so by default it takes
        # everything the feeds still carry; an explicit --limit always wins.
        if options["limit"] is None:
            limit = 0 if options["backfill"] else 5
        else:
            limit = max(options["limit"], 0)

        self.stdout.write(
            f"[{timezone.localtime():%Y-%m-%d %H:%M}] fetch_news "
            f"feeds={len(urls)} limit={limit or 'all'}"
        )
        # stderr is unbuffered; without a flush the header would land in
        # the log after the very failure lines it is meant to introduce.
        self.stdout.flush()
        created = skipped = rejected = 0
        self.rewritten = 0
        self.backfilled = 0
        errors = []

        # Every headline already filed, so this run and the next can tell
        # "a new story" from "the same story under another link".
        filed = {
            _headline_key(title)
            for title in Article.objects.values_list("title", flat=True)
        }

        for url in urls:
            try:
                items = parse_feed(self._download(url))
            except Exception as exc:  # one bad feed must not stop the run
                errors.append(f"{url}: {exc}")
                continue

            for item in items[:limit] if limit else items:
                if not item["title"] or not item["link"]:
                    continue
                # Cleaned first, then judged: the wire files link-farm
                # nonsense under a real URL, and a newsroom's first
                # decision is what does not belong on the page at all.
                title = quality.clean_headline(item["title"])
                reason = quality.issue(title)
                if reason:
                    rejected += 1
                    self.stdout.write(f"  held out: {title[:70]} ({reason})")
                    continue
                if Article.objects.filter(source_url=item["link"]).exists():
                    skipped += 1
                    continue
                key = _headline_key(title)
                if key in filed:
                    skipped += 1
                    continue
                # Backfill = archive load: bare for every item, so a bulk
                # run never touches the sub-editor (and never rate-limits).
                bare = BACKFILL_IS_BARE and bool(options["backfill"])
                self._import(item, draft=options["draft"], dress=not bare)
                if bare:
                    self.backfilled += 1
                filed.add(key)
                created += 1

        summary = f"{created} imported, {skipped} already present"
        if rejected:
            summary += f", {rejected} held out as not news"
        if created:
            summary += (
                f" ({self.rewritten} rewritten by the sub-editor, "
                f"{created - self.rewritten} from feed summaries)"
            )
        if self.backfilled:
            summary += f", {self.backfilled} backfilled bare"
        if errors:
            summary += f", {len(errors)} feed(s) failed"
        self.stdout.write(self.style.SUCCESS(summary))
        self.stdout.flush()
        for error in errors:
            self.stderr.write(self.style.WARNING(f"  feed failed: {error}"))
        elapsed = int((timezone.now() - started).total_seconds())
        self.stdout.write(
            f"[{timezone.localtime():%Y-%m-%d %H:%M}] finished in {elapsed}s"
        )
        self.stdout.flush()

        # Losing every feed is not "nothing new today" - it is a dead
        # connection, and exiting 0 hides that from the timer's status.
        if errors and len(errors) == len(urls):
            raise CommandError(
                f"All {len(urls)} feeds failed - the newsroom has no "
                "connection. Check the network, then run fetch_news again."
            )

    # ----------------------------------------------------------- helpers
    def _download(self, url: str) -> bytes:
        """GET a feed, riding out transient network failures in this run."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = requests.get(
                    url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT
                )
                response.raise_for_status()
                return response.content
            except Exception as exc:
                if attempt == MAX_ATTEMPTS or not _transient(exc):
                    raise
                wait = BACKOFF_SECONDS[attempt - 1]
                self.stderr.write(
                    f"  {url}: attempt {attempt}/{MAX_ATTEMPTS} failed "
                    f"({exc}); retrying in {wait}s"
                )
                time.sleep(wait)

    def _import(self, item: dict, *, draft: bool, dress: bool = True) -> Article:
        feed_text = item.get("content") or item.get("summary") or ""
        # dress=False: bare backfill import - summary in, no AI, no picture.
        rewrite = (
            ai.rewrite(title=item["title"], text=feed_text, source=item["link"])
            if dress
            else None
        )
        if rewrite:
            hint = rewrite["section"]
            teaser = rewrite["teaser"]
            body = rewrite["body"]
            self.rewritten += 1
        else:
            hint = item.get("section") or ""
            teaser = item.get("summary") or strip_html(feed_text)[:400]
            body = strip_html(feed_text)

        # Every story lands on a canonical desk (Business, Sports, ...) so
        # the section tabs group correctly - a feed's "NATIONAL NEWS" or a
        # blank <category> would otherwise leave the desk unknown.
        section = sections.assign(
            title=item["title"], text=body, hint=hint
        )

        article = Article(
            title=quality.clean_headline(item["title"])[: _field_length(Article, "title")],
            section=section[:60],
            teaser=teaser[:500],
            body=body,
            source=Article.Source.FEED,
            # Google News hands out very long redirect links; cap whatever
            # arrives so one pathologically long URL cannot fail the import.
            source_url=item["link"][: _field_length(Article, "source_url")],
            is_published=not draft,
            published_at=item.get("published") or timezone.now(),
        )
        article.save()

        if dress:
            self._picture(article, item)
        return article

    def _picture(self, article: Article, item: dict) -> None:
        """The feed's own picture first, then the one the story page
        advertises. A feed thumbnail too small for the lead card counts as
        missing, so the page behind it is asked instead - that is where the
        1200px version of the same photograph usually lives.
        A missing picture is never fatal: the story still publishes."""
        error = attach_image(article, item.get("image_url") or "", referer=item["link"])
        if error:
            discovered, page = og_image(item["link"])
            if discovered and discovered != item.get("image_url"):
                error = attach_image(article, discovered, referer=page)
        if error:
            self.stderr.write(f"  image skipped for {article.slug}: {error}")
