"""Attach headline pictures to stories imported before image discovery
existed, or whose feed advertised one.

    manage.py fetch_images             # every pictureless story
    manage.py fetch_images --limit 20  # cheapest first: a short run
    manage.py fetch_images --refresh   # upgrade pictures already stored

Pictures come from two places, in order: the image the feed advertised for
that item (a round trip to the feed, not the story), then the ``og:image``
meta tag on the story's own page. Google News redirects are decoded to the
publisher's page first, since the stub itself advertises nothing.

A candidate narrower than the newsroom's picture floor is refused rather
than stored - ``--refresh`` re-asks the hosts that offer a bigger rendition
for the stories whose stored picture never cleared it, and keeps the old
file until a better one actually lands.
"""
import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from news.feeds import parse_feed
from news.images import (
    MIN_IMAGE_WIDTH,
    USER_AGENT,
    attach_image,
    og_image,
    stored_width,
)
from news.models import Article

FEED_TIMEOUT = 20

#: How many stories with a picture ``--refresh`` looks at, newest first.
#: The undersized ones are a minority of the archive, so a window this
#: wide covers the front page and several pages behind it.
REFRESH_SCAN = 400


def feed_pictures() -> dict:
    """{source_url: image_url} for every configured feed, best effort.
    A feed that is down simply contributes nothing."""
    pictures = {}
    for url in settings.NEWS_FEEDS:
        try:
            response = requests.get(
                url, headers={"User-Agent": USER_AGENT}, timeout=FEED_TIMEOUT
            )
            response.raise_for_status()
            items = parse_feed(response.content)
        except Exception:
            continue
        for item in items:
            if item.get("link") and item.get("image_url"):
                pictures.setdefault(item["link"], item["image_url"])
    return pictures


class Command(BaseCommand):
    help = "Download headline images for stories that have none."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Stop after this many stories (0 = no limit).",
        )
        parser.add_argument(
            "--refresh",
            action="store_true",
            help=(
                "Also re-request pictures that are stored but too small for "
                "the lead card, keeping the old file unless a better one "
                "is found."
            ),
        )

    def handle(self, *args, **options):
        limit = max(options["limit"], 0)
        pending = (
            Article.objects.filter(image="")
            .exclude(source_url="")
            .order_by("-published_at")
        )
        if limit:
            pending = pending[:limit]
        pending = list(pending)
        if options["refresh"]:
            pending += self._undersized()

        advertised = feed_pictures()

        attached = no_picture = failed = 0
        for article in pending:
            # Remembered so an upgrade can retire the file it replaces; a
            # refused picture leaves this one in place untouched.
            previous = article.image.name if article.image else ""
            feed_image = advertised.get(article.source_url, "")
            error = attach_image(article, feed_image, referer=article.source_url)
            if error:
                # Missing, unreachable, or too small for the lead card:
                # the story's own page is asked for its picture instead,
                # and named as the referrer - that is what gets past the
                # publishers who refuse to serve their photographs
                # elsewhere.
                page_image, page = og_image(article.source_url)
                if page_image and page_image != feed_image:
                    error = attach_image(article, page_image, referer=page)

            if not error:
                attached += 1
                if previous and article.image.name != previous:
                    article.image.storage.delete(previous)
                self.stdout.write(f"  attached: {article.slug}")
            elif error.startswith("no "):
                no_picture += 1
                self.stdout.write(f"  no picture: {article.slug} ({error})")
            else:
                failed += 1
                self.stderr.write(self.style.WARNING(f"  failed: {article.slug}: {error}"))

        self.stdout.write(
            self.style.SUCCESS(
                f"{attached} headline image(s) attached, "
                f"{no_picture} with no picture on the page, {failed} refused."
            )
        )

    def _undersized(self) -> list:
        """Stories whose stored picture is below the newsroom's floor.

        Newest first, bounded by ``REFRESH_SCAN``: the front page and a
        few pages behind it are what readers actually see.
        """
        found = []
        scan = (
            Article.objects.exclude(image="")
            .exclude(source_url="")
            .order_by("-published_at")[:REFRESH_SCAN]
        )
        for article in scan:
            width = stored_width(article)
            if 0 < width < MIN_IMAGE_WIDTH:
                found.append(article)
        return found
