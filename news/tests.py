"""Newsroom: teaser paywall for readers, full access for staff and payers,
plus the RSS ingestion pipeline behind `manage.py fetch_news`."""
import io
from datetime import timedelta
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from subscriptions.models import Plan, Subscriber, Subscription

from .feeds import parse_feed
from .models import Article
from .quality import clean_headline, issue
from .sections import DESKS, GENERAL, assign, canonical
from . import ai as news_ai

SAMPLE_RSS = b"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Cabinet meets in Nairobi</title>
      <link>https://example.com/cabinet</link>
      <description>&lt;p&gt;Cabinet met on Monday to discuss the budget.&lt;/p&gt;</description>
      <category>Politics</category>
      <pubDate>Mon, 26 Oct 2026 09:15:00 +0000</pubDate>
      <enclosure url="https://example.com/pic.jpg" type="image/jpeg"/>
    </item>
    <item>
      <title>Shilling steadies</title>
      <link>https://example.com/shilling</link>
      <description>The shilling held steady against the dollar.</description>
      <pubDate>Mon, 26 Oct 2026 08:00:00 +0000</pubDate>
    </item>
  </channel>
</rss>
"""


class FakeResponse:
    def __init__(self, content, content_type="application/rss+xml"):
        self.content = content
        self.headers = {"Content-Type": content_type}

    @property
    def text(self):
        # og-image discovery reads the page as text, like requests does.
        return self.content.decode("utf-8", "replace")

    def raise_for_status(self):
        return None


def fake_get(url, **kwargs):
    if str(url).endswith(".jpg"):
        return FakeResponse(b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")
    return FakeResponse(SAMPLE_RSS)


def make_user(username, role_name, email=""):
    return User.objects.create_user(
        username=username,
        password="SecretPass123!",
        role=Role.objects.get(name=role_name),
        email=email,
    )


def make_article(**overrides):
    defaults = {
        "title": "Cabinet meets in Nairobi",
        "teaser": "Cabinet met on Monday to discuss the budget.",
        "body": "FULL-BODY-SENTENCE The cabinet sat for three hours in Nairobi.",
        "section": "Politics",
        "is_published": True,
    }
    defaults.update(overrides)
    return Article.objects.create(**defaults)


def jpeg(width: int, height: int = 120) -> bytes:
    """A real JPEG ``width`` pixels wide.

    Picture quality is judged on pixels, so an unreadable stand-in would
    let every assertion here pass without testing anything.
    """
    from PIL import Image as PILImage

    buffer = io.BytesIO()
    PILImage.new("RGB", (width, height), (124, 32, 38)).save(buffer, "JPEG")
    return buffer.getvalue()


class NewsAccessTests(TestCase):
    """Teaser is public, body needs staff or a live subscription."""

    def setUp(self):
        self.article = make_article()
        self.draft = make_article(
            title="Unpublished draft", slug="unpublished-draft", is_published=False
        )
        self.list_url = reverse("news_list")
        self.detail_url = reverse("news_detail", args=[self.article.slug])

        plan = Plan.objects.create(
            name="Monthly Digital", slug="monthly-digital", price=1200,
            duration_days=30,
        )
        today = timezone.localdate()

        self.reader = make_user("reader@example.com", "subscriber",
                                email="reader@example.com")
        self.reader_record = Subscriber.objects.create(
            first_name="Amina", last_name="Wanjiku",
            email="reader@example.com", user=self.reader,
        )

        self.payer = make_user("payer@example.com", "subscriber",
                               email="payer@example.com")
        payer_record = Subscriber.objects.create(
            first_name="Paying", last_name="Reader",
            email="payer@example.com", user=self.payer,
        )
        Subscription.objects.create(
            subscriber=payer_record, plan=plan,
            start_date=today, end_date=today + timedelta(days=30),
            status=Subscription.Status.ACTIVE,
        )

        self.staff = make_user("helper", "staff")

    def test_news_requires_a_login(self):
        self.assertEqual(self.client.get(self.list_url).status_code, 302)
        self.assertEqual(self.client.get(self.detail_url).status_code, 302)

    def test_reader_sees_published_stories_but_not_drafts(self):
        self.client.force_login(self.reader)
        response = self.client.get(self.list_url)
        self.assertContains(response, self.article.title)
        self.assertNotContains(response, self.draft.title)

    def test_teaser_is_public_and_body_is_locked(self):
        self.client.force_login(self.reader)
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.article.teaser)
        self.assertNotContains(response, "FULL-BODY-SENTENCE")
        self.assertContains(response, reverse("plan_list"))

    def test_paying_reader_unlocks_the_body(self):
        self.client.force_login(self.payer)
        response = self.client.get(self.detail_url)
        self.assertContains(response, "FULL-BODY-SENTENCE")

    def test_staff_unlocks_the_body_and_sees_drafts(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.detail_url), "FULL-BODY-SENTENCE")
        self.assertContains(self.client.get(self.list_url), self.draft.title)

    def test_unpublished_story_is_not_readable_by_readers(self):
        self.client.force_login(self.reader)
        url = reverse("news_detail", args=[self.draft.slug])
        self.assertEqual(self.client.get(url).status_code, 404)


class NewsListTierTests(TestCase):
    """The list itself is the offer: a short free page for everyone else,
    the whole newsroom for subscribers, staff and administrators."""

    TOTAL = 10

    def setUp(self):
        for index in range(self.TOTAL):
            make_article(
                title=f"Story {index:02d}",
                slug=f"story-{index:02d}",
                teaser=f"Teaser {index:02d}.",
                body=f"BODY-{index:02d} The rest of the story.",
            )
        self.free = settings.NEWS_FREE_LIMIT
        self.list_url = reverse("news_list")

        today = timezone.localdate()
        plan = Plan.objects.create(
            name="Monthly", slug="monthly", price=1200, duration_days=30
        )

        self.reader = make_user("reader@example.com", "subscriber", email="reader@example.com")
        record = Subscriber.objects.create(
            first_name="Amina", last_name="Wanjiku",
            email="reader@example.com", user=self.reader,
        )
        Subscription.objects.create(
            subscriber=record, plan=plan,
            start_date=today, end_date=today + timedelta(days=30),
            status=Subscription.Status.ACTIVE,
        )
        self.bystander = make_user(
            "bystander@example.com", "subscriber", email="bystander@example.com"
        )
        self.staff = make_user("helper", "staff")
        self.admin = make_user("boss", "admin")

    def test_non_subscriber_sees_only_the_free_slot(self):
        self.client.force_login(self.bystander)
        response = self.client.get(self.list_url)
        self.assertEqual(len(response.context["articles"]), self.free)
        self.assertEqual(response.context["hidden_count"], self.TOTAL - self.free)
        # The hold-back has to point at what to do about it.
        self.assertContains(response, reverse("plan_list"))

    def test_subscriber_sees_every_story(self):
        self.client.force_login(self.reader)
        response = self.client.get(self.list_url)
        self.assertEqual(len(response.context["articles"]), self.TOTAL)
        self.assertEqual(response.context["hidden_count"], 0)

    def test_staff_and_admin_see_every_story(self):
        for user in (self.staff, self.admin):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(self.list_url)
                self.assertEqual(len(response.context["articles"]), self.TOTAL)
                self.assertEqual(response.context["hidden_count"], 0)

    def test_a_short_newsroom_does_not_show_the_prompt(self):
        Article.objects.all().delete()
        make_article(title="Only story", slug="only-story")
        self.client.force_login(self.bystander)
        response = self.client.get(self.list_url)
        self.assertEqual(response.context["hidden_count"], 0)
        self.assertContains(response, "Only story")


class TopHeadlinesTests(TestCase):
    """The All tab opens with a chosen block rather than the last arrival:
    politics first, and only while it is still news."""

    def setUp(self):
        self.list_url = reverse("news_list")
        self.admin = make_user("boss", "admin")

    def _story(self, title, section, hours_ago, slug=None):
        article = make_article(
            title=title,
            slug=slug or title.lower().replace(" ", "-"),
            section=section,
            teaser=f"{title}.",
            published_at=timezone.now() - timedelta(hours=hours_ago),
        )
        # published_at is not updated_at, and the block is ordered by
        # what has been updated - which for an import is its creation.
        Article.objects.filter(pk=article.pk).update(
            updated_at=timezone.now() - timedelta(hours=hours_ago)
        )
        article.refresh_from_db()
        return article

    def test_politics_leads_the_block_even_when_something_is_newer(self):
        politics = self._story("Parliament passes budget", "Politics", 5)
        sports = self._story("Harambee Stars win", "Sports", 1)
        self.client.force_login(self.admin)

        response = self.client.get(self.list_url)
        top = list(response.context["top_headlines"])

        # The newest story is still the lead card; the block is chosen.
        self.assertEqual(response.context["articles"][0].pk, sports.pk)
        self.assertEqual(top[0].pk, politics.pk)
        self.assertNotIn(sports.pk, [item.pk for item in top])
        self.assertContains(response, "Top headlines")

    def test_other_desks_fill_in_behind_politics(self):
        self._story("Parliament passes budget", "Politics", 5)
        self._story("Shilling steadies", "Business", 4)
        self._story("Fibre rollout begins", "Technology", 1)
        self.client.force_login(self.admin)

        top = list(self.client.get(self.list_url).context["top_headlines"])
        desks = [item.section for item in top]
        self.assertEqual(desks[:2], ["Politics", "Business"])

    def test_politics_that_is_no_longer_news_does_not_head_the_page(self):
        stale = self._story("Old vote count", "Politics", 72)
        self._story("Cabinet sits today", "Politics", 3)
        self._story("Tax portal opens", "Business", 2)
        self.client.force_login(self.admin)

        top = list(self.client.get(self.list_url).context["top_headlines"])
        self.assertNotIn(stale.pk, [item.pk for item in top])
        self.assertEqual(top[0].section, "Politics")

    def test_a_desk_tab_has_no_top_block(self):
        self._story("Parliament passes budget", "Politics", 5)
        self.client.force_login(self.admin)

        response = self.client.get(f"{self.list_url}?section=politics")
        self.assertEqual(list(response.context["top_headlines"]), [])
        self.assertNotContains(response, "Top headlines")

    def test_the_block_is_headlines_only_so_a_free_reader_sees_it(self):
        for index in range(9):
            self._story(
                f"Budget line {index}", "Politics", index + 1, slug=f"line-{index}"
            )
        bystander = make_user("bystander@example.com", "subscriber", email="bystander@example.com")
        self.client.force_login(bystander)

        response = self.client.get(self.list_url)
        self.assertEqual(len(response.context["top_headlines"]), 6)
        self.assertContains(response, "Top headlines")


class LiveHeartbeatTests(TestCase):
    """The /news/live/ poll: a cursor in, teasers back, paywall intact.

    The front page trusts this contract - cursor semantics, the field
    names the JavaScript reads, and the rule that a free-slot reader is
    told *how many* stories arrived but never sent them.
    """

    def setUp(self):
        self.cursor = timezone.now()
        self.on_page = make_article(
            title="Already on the page",
            slug="already-on-the-page",
            published_at=self.cursor - timedelta(minutes=10),
        )
        self.fresh = make_article(
            title="Just in from the wire",
            slug="just-in-from-the-wire",
            published_at=self.cursor + timedelta(minutes=1),
        )
        self.list_url = reverse("news_list")
        self.live_url = reverse("news_live")

        plan = Plan.objects.create(
            name="Monthly", slug="monthly", price=1200, duration_days=30
        )
        today = timezone.localdate()

        self.payer = make_user("payer@example.com", "subscriber",
                               email="payer@example.com")
        record = Subscriber.objects.create(
            first_name="Paying", last_name="Reader",
            email="payer@example.com", user=self.payer,
        )
        Subscription.objects.create(
            subscriber=record, plan=plan,
            start_date=today, end_date=today + timedelta(days=30),
            status=Subscription.Status.ACTIVE,
        )
        self.bystander = make_user(
            "bystander@example.com", "subscriber",
            email="bystander@example.com",
        )
        self.staff = make_user("helper", "staff")

    def _poll(self, user, since=None):
        self.client.force_login(user)
        query = {}
        if since is not None:
            query["since"] = since.isoformat()
        response = self.client.get(self.live_url, query)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_poll_requires_a_login(self):
        self.assertEqual(self.client.get(self.live_url).status_code, 302)

    def test_returns_only_stories_newer_than_the_cursor(self):
        data = self._poll(self.payer, since=self.cursor)
        self.assertEqual(
            [s["id"] for s in data["stories"]], [self.fresh.id]
        )
        self.assertEqual(data["new_count"], 1)

    def test_without_a_cursor_it_describes_what_exists(self):
        data = self._poll(self.payer)
        self.assertEqual(data["new_count"], 2)
        # Established so the next poll has something to compare against.
        self.assertEqual(data["latest"], self.fresh.published_at.isoformat())

    def test_a_quiet_poll_announces_nothing(self):
        data = self._poll(self.payer, since=self.fresh.published_at)
        self.assertEqual(data["new_count"], 0)
        self.assertEqual(data["stories"], [])

    def test_payload_carries_teasers_and_never_the_body(self):
        data = self._poll(self.payer, since=self.cursor)
        payload = str(data)
        for story in data["stories"]:
            self.assertNotIn("body", story)
            self.assertIn("title", story)
            self.assertIn("url", story)
            self.assertIn("published_at", story)
        self.assertNotIn("FULL-BODY-SENTENCE", payload)

    def test_free_slot_reader_gets_the_count_but_not_the_stories(self):
        data = self._poll(self.bystander, since=self.cursor)
        self.assertEqual(data["new_count"], 1)
        self.assertEqual(data["stories"], [])

    def test_staff_get_the_stories_like_paying_readers(self):
        data = self._poll(self.staff, since=self.cursor)
        self.assertEqual(len(data["stories"]), 1)
        self.assertEqual(data["stories"][0]["title"], self.fresh.title)

    def test_front_page_renders_the_live_hooks(self):
        """The elements the JavaScript looks for must survive templating."""
        self.client.force_login(self.payer)
        response = self.client.get(self.list_url)
        self.assertContains(response, 'class="live-bar"')
        self.assertContains(response, "data-live-pill")
        self.assertContains(response, "data-live-feed")
        self.assertContains(response, 'js/news-live.js')
        self.assertContains(response, "ticker-track")
        # The cursor handed to the first poll is the newest story.
        since = response.context["latest_published"]
        self.assertEqual(since, self.fresh.published_at)


@override_settings(GROQ_API_KEY="")
class FetchNewsTests(TestCase):
    """`fetch_news` imports feeds, dedupes, and degrades without AI."""

    def _run(self, *args, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with patch(
            "news.management.commands.fetch_news.requests.get", side_effect=fake_get
        ):
            call_command("fetch_news", *args, stdout=out, stderr=err, **kwargs)
        return out.getvalue(), err.getvalue()

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_import_creates_published_articles_with_attribution(self):
        out, _ = self._run()
        self.assertIn("2 imported", out)
        first = Article.objects.get(source_url="https://example.com/cabinet")
        self.assertEqual(first.source, Article.Source.FEED)
        self.assertEqual(first.section, "Politics")
        self.assertTrue(first.is_published)
        self.assertEqual(
            first.teaser, "Cabinet met on Monday to discuss the budget."
        )
        self.assertTrue(first.image)  # enclosure image was stored

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_second_run_imports_nothing_new(self):
        self._run()
        out, _ = self._run()
        self.assertIn("0 imported, 2 already present", out)
        self.assertEqual(Article.objects.count(), 2)

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_a_headline_already_filed_is_not_imported_again(self):
        # Five outlets file one event under five links, very often under
        # the same words - which is how one story came to run five times
        # on the front page.
        make_article(title="cabinet meets in nairobi!", slug="cabinet-already")

        out, _ = self._run()

        self.assertIn("1 imported, 1 already present", out)
        self.assertEqual(
            Article.objects.filter(title__icontains="cabinet").count(), 1
        )
        self.assertTrue(
            Article.objects.filter(source_url="https://example.com/shilling").exists()
        )

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_wire_junk_is_held_out_before_it_reaches_the_newsroom(self):
        payload = SAMPLE_RSS.replace(
            b"<title>Cabinet meets in Nairobi</title>",
            b"<title>%*[[[SPORT TV>]* Washington vs Lincoln LIVE STREAMS ON TV CHANNEL"
            b"</title>",
        )
        out = io.StringIO()
        with patch(
            "news.management.commands.fetch_news.requests.get",
            side_effect=lambda url, **kw: FakeResponse(payload),
        ):
            call_command("fetch_news", stdout=out, stderr=out)

        self.assertIn("held out as not news", out.getvalue())
        self.assertFalse(
            Article.objects.filter(title__contains="SPORT TV").exists()
        )
        # The clean story in the same feed still lands.
        self.assertTrue(
            Article.objects.filter(source_url="https://example.com/shilling").exists()
        )

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_draft_flag_stages_instead_of_publishing(self):
        self._run("--draft")
        self.assertFalse(Article.objects.filter(is_published=True).exists())

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_ai_rewrite_supplies_section_teaser_and_body(self):
        with patch(
            "news.ai.rewrite",
            return_value={
                "section": "Business",
                "teaser": "One-line standfirst for the story.",
                "body": "AI-WRITTEN-BODY in three short paragraphs.",
            },
        ):
            self._run()
        article = Article.objects.get(source_url="https://example.com/shilling")
        self.assertEqual(article.section, "Business")
        self.assertEqual(article.teaser, "One-line standfirst for the story.")
        self.assertIn("AI-WRITTEN-BODY", article.body)

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_missing_ai_key_falls_back_to_the_feed_summary(self):
        out, _ = self._run()
        self.assertIn("2 imported", out)
        article = Article.objects.get(source_url="https://example.com/shilling")
        self.assertEqual(
            article.body, "The shilling held steady against the dollar."
        )

    @override_settings(NEWS_FEEDS=[])
    def test_no_feeds_configured_is_a_clear_error(self):
        with self.assertRaisesMessage(CommandError, "No feeds configured"):
            self._run()

    def test_the_log_says_whether_the_sub_editor_is_running(self):
        out, _ = self._run()
        self.assertIn("AI sub-editor: off (no GROQ_API_KEY)", out)

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    @override_settings(GROQ_API_KEY="gsk_test_key")
    def test_rewrites_are_counted_when_the_sub_editor_is_active(self):
        with patch(
            "news.ai.rewrite",
            return_value={
                "section": "Politics",
                "teaser": "A standfirst in house style.",
                "body": "HOUSE-STYLE-BODY in three paragraphs.",
            },
        ):
            out, _ = self._run()
        self.assertIn("AI sub-editor: active", out)
        self.assertIn("(2 rewritten by the sub-editor, 0 from feed summaries)", out)
        self.assertEqual(
            Article.objects.filter(body__startswith="HOUSE-STYLE-BODY").count(), 2
        )

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_a_transient_network_blip_is_retried_within_the_run(self):
        import requests

        calls = {"n": 0}

        def flaky(url, **kwargs):
            if not str(url).endswith("rss.xml"):
                # Images and story pages share the patched requests module;
                # only the feed fetch itself is under test here.
                return fake_get(url, **kwargs)
            calls["n"] += 1
            if calls["n"] == 1:
                raise requests.ConnectionError("Network is unreachable")
            return fake_get(url, **kwargs)

        out = io.StringIO()
        with patch(
            "news.management.commands.fetch_news.requests.get", side_effect=flaky
        ), patch("news.management.commands.fetch_news.time.sleep") as napped:
            call_command("fetch_news", stdout=out, stderr=out)

        self.assertIn("2 imported", out.getvalue())
        self.assertIn("retrying in", out.getvalue())
        napped.assert_called_once()
        self.assertEqual(calls["n"], 2)

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_a_run_that_loses_every_feed_fails_instead_of_looking_fine(self):
        # The 28 Oct runs lost all six feeds to a cold network and still
        # exited 0, which is why the stale newsroom looked healthy.
        import requests

        with patch(
            "news.management.commands.fetch_news.requests.get",
            side_effect=requests.ConnectionError(
                "Temporary failure in name resolution"
            ),
        ), patch("news.management.commands.fetch_news.time.sleep"):
            with self.assertRaisesMessage(CommandError, "All 1 feeds failed"):
                call_command(
                    "fetch_news", stdout=io.StringIO(), stderr=io.StringIO()
                )

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_the_log_carries_a_timestamp_for_each_run(self):
        out, _ = self._run()
        self.assertRegex(out, r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}\] fetch_news")
        self.assertRegex(out, r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}\] finished in")

    # A feed carrying both a story from today and one from last week,
    # so --backfill's age split can be observed in a single run.
    @staticmethod
    def _dated_feed():
        fresh = timezone.now().strftime("%a, %d %b %Y %H:%M:%S +0000")
        old = (timezone.now() - timedelta(days=6)).strftime(
            "%a, %d %b %Y %H:%M:%S +0000"
        )
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<rss version="2.0"><channel><title>Ages</title>'
            f"<item><title>Fresh story today</title>"
            "<link>https://example.com/fresh</link>"
            "<description>Fresh copy from the feed.</description>"
            f"<pubDate>{fresh}</pubDate></item>"
            f"<item><title>Old story from last week</title>"
            "<link>https://example.com/old</link>"
            "<description>Old copy from the feed.</description>"
            f"<pubDate>{old}</pubDate></item>"
            "</channel></rss>"
        ).encode()

    def _run_dated(self, *args):
        payload = self._dated_feed()
        out = io.StringIO()
        with patch(
            "news.management.commands.fetch_news.requests.get",
            side_effect=lambda url, **kw: FakeResponse(payload),
        ), patch(
            "news.ai.rewrite",
            return_value={
                "section": "Politics",
                "teaser": "A standfirst in house style.",
                "body": "HOUSE-STYLE-BODY in three paragraphs.",
            },
        ):
            call_command("fetch_news", *args, stdout=out, stderr=out)
        return out.getvalue()

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_backfill_imports_everything_bare(self):
        out = self._run_dated("--backfill")

        fresh = Article.objects.get(source_url="https://example.com/fresh")
        old = Article.objects.get(source_url="https://example.com/old")
        # An archive load never calls the sub-editor: at free-tier rate
        # limits one bulk run of rewrites stalled on 429s until it timed
        # out. The daily run polishes new arrivals instead.
        self.assertEqual(fresh.body, "Fresh copy from the feed.")
        self.assertEqual(old.body, "Old copy from the feed.")
        self.assertTrue(fresh.is_published and old.is_published)
        self.assertIn("2 backfilled bare", out)
        self.assertIn("0 rewritten by the sub-editor", out)

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_backfill_takes_every_item_a_feed_carries(self):
        # A daily run stops at --limit per feed; a backfill exists to load
        # the archive, so it must not inherit that cap.
        stamp = (timezone.now() - timedelta(days=7)).strftime(
            "%a, %d %b %Y %H:%M:%S +0000"
        )
        items = "".join(
            f"<item><title>Feed story number {i}</title>"
            f"<link>https://example.com/story-{i}</link>"
            f"<description>Copy {i}.</description>"
            f"<pubDate>{stamp}</pubDate></item>"
            for i in range(9)
        )
        payload = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<rss version="2.0"><channel><title>Many</title>'
            f"{items}</channel></rss>"
        ).encode()
        with patch(
            "news.management.commands.fetch_news.requests.get",
            side_effect=lambda url, **kw: FakeResponse(payload),
        ), patch("news.ai.rewrite") as rewrite:
            call_command(
                "fetch_news", "--backfill", stdout=io.StringIO(), stderr=io.StringIO()
            )

        self.assertEqual(Article.objects.count(), 9)
        rewrite.assert_not_called()

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_without_the_flag_every_item_gets_the_full_treatment(self):
        out = self._run_dated()

        old = Article.objects.get(source_url="https://example.com/old")
        self.assertIn("HOUSE-STYLE-BODY", old.body)
        self.assertNotIn("backfilled bare", out)


class DeskClassificationTests(SimpleTestCase):
    """Every story lands on one canonical desk, whatever the feed calls it."""

    def test_headlines_land_on_the_right_desk(self):
        cases = {
            "Equity Bank posts 24% profit growth as loans rise": "Business",
            "Harambee Stars beat Uganda in AFCON qualifier": "Sports",
            "Ruto chairs Cabinet meeting at State House": "Politics",
            "Safaricom launches a new app for small traders": "Technology",
            "Singer drops new album ahead of December festival": "Entertainment",
            "Israel-Gaza ceasefire talks resume in Egypt": "World",
            "Cholera outbreak confirmed in three counties": "Health",
        }
        for headline, desk in cases.items():
            with self.subTest(headline=headline):
                self.assertEqual(assign(title=headline), desk)

    def test_copy_that_names_no_desk_falls_back_to_general(self):
        self.assertEqual(assign(title="Boda boda riders meet in Nairobi"), GENERAL)
        self.assertEqual(assign(), GENERAL)

    def test_feed_labels_are_normalized_rather_than_trusted(self):
        self.assertEqual(canonical("Sport"), "Sports")        # sub-editor's example
        self.assertEqual(canonical("Business & Economy"), "Business")
        self.assertEqual(canonical("Tech"), "Technology")
        # A label that names no desk must not become a desk of its own.
        self.assertEqual(canonical("NATIONAL NEWS"), "")
        self.assertEqual(canonical(""), "")

    def test_a_label_that_names_a_desk_wins_over_the_headline(self):
        # The feed knows its own desk even when the headline does not say so.
        self.assertEqual(
            assign(title="Boda boda riders meet in Nairobi", hint="Sports"),
            "Sports",
        )

    def test_the_catch_all_is_part_of_the_desk_list(self):
        self.assertIn(GENERAL, DESKS)
        self.assertEqual(len(set(DESKS)), len(DESKS))


@override_settings(GROQ_API_KEY="")
class ImportedStoriesGetADeskTests(TestCase):
    """A fresh import is classified even when the feed gives no category."""

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_every_imported_story_lands_on_a_canonical_desk(self):
        out, err = io.StringIO(), io.StringIO()
        with patch(
            "news.management.commands.fetch_news.requests.get", side_effect=fake_get
        ):
            call_command("fetch_news", stdout=out, stderr=err)

        sections = set(Article.objects.values_list("section", flat=True))
        self.assertTrue(sections, "no story was imported")
        self.assertTrue(
            sections <= set(DESKS), f"unknown desks: {sections - set(DESKS)}"
        )
        # "Cabinet meets in Nairobi" takes the feed's Politics category;
        # "Shilling steadies" has no category at all and is classified.
        self.assertEqual(
            Article.objects.get(source_url="https://example.com/cabinet").section,
            "Politics",
        )
        self.assertEqual(
            Article.objects.get(source_url="https://example.com/shilling").section,
            "Business",
        )


class SectionTabTests(TestCase):
    """The news page is split into desks, each with its own tab and count."""

    def setUp(self):
        for index in range(6):
            make_article(
                title=f"Business story {index}",
                slug=f"business-story-{index}",
                section="Business",
                teaser=f"Markets note {index}.",
                body=f"BODY-B{index} The rest of the story.",
            )
        make_article(
            title="Sports story", slug="sports-story", section="Sports",
            teaser="A match was played.", body="BODY-SPORTS The rest.",
        )
        make_article(
            title="Unlabelled story", slug="unlabelled-story", section="",
            teaser="Nobody filed a desk.", body="BODY-BLANK The rest.",
        )
        self.list_url = reverse("news_list")
        self.free = settings.NEWS_FREE_LIMIT

        self.bystander = make_user(
            "bystander@example.com", "subscriber", email="bystander@example.com"
        )
        self.staff = make_user("helper", "staff")

    def test_tabs_show_every_desk_with_a_count(self):
        self.client.force_login(self.bystander)
        response = self.client.get(self.list_url)
        tabs = {d["label"]: d["count"] for d in response.context["sections"]}
        self.assertEqual(tabs["Business"], 6)
        self.assertEqual(tabs["Sports"], 1)
        self.assertEqual(tabs["Health"], 0)      # empty desks stay reachable
        self.assertEqual(response.context["total_count"], 8)
        self.assertContains(response, "?section=business")

    def test_a_desk_tab_filters_the_page(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.list_url, {"section": "business"})
        titles = [a.title for a in response.context["articles"]]
        self.assertEqual(len(titles), 6)
        self.assertTrue(all(t.startswith("Business story") for t in titles))
        self.assertEqual(response.context["active_section"], "Business")
        # The topbar names the section of the site, not the desk twice.
        self.assertEqual(response.context["page_title"], "News")
        self.assertContains(response, "<title>News &middot; Business")

    def test_the_catch_all_desk_collects_unlabelled_stories(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.list_url, {"section": "general"})
        titles = [a.title for a in response.context["articles"]]
        self.assertEqual(titles, ["Unlabelled story"])

    def test_an_unknown_desk_falls_back_to_the_whole_newsroom(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.list_url, {"section": "cricket"})
        self.assertEqual(response.context["active_section"], "")
        self.assertEqual(len(response.context["articles"]), 8)

    def test_an_empty_desk_explains_itself_instead_of_erroring(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.list_url, {"section": "health"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["articles"], [])
        self.assertContains(response, "Nothing on the Health desk yet")

    def test_the_free_limit_applies_inside_a_desk_too(self):
        self.client.force_login(self.bystander)
        response = self.client.get(self.list_url, {"section": "business"})
        self.assertEqual(len(response.context["articles"]), self.free)
        self.assertEqual(response.context["hidden_count"], 6 - self.free)
        # The counts still tell the truth about what is held back.
        tabs = {d["label"]: d["count"] for d in response.context["sections"]}
        self.assertEqual(tabs["Business"], 6)

    def test_a_story_page_links_back_to_its_own_desk(self):
        self.client.force_login(self.bystander)
        response = self.client.get(reverse("news_detail", args=["sports-story"]))
        self.assertContains(response, "?section=sports")


class ArchivePagingTests(TestCase):
    """A newsroom holding a thousand stories has to be walkable.

    The list used to stop dead at sixty, which was invisible while the
    archive was small and a wall once it filled up.
    """

    def setUp(self):
        self.list_url = reverse("news_list")
        self.staff = make_user("helper", "staff")
        self.bystander = make_user(
            "bystander@example.com", "subscriber", email="bystander@example.com"
        )
        self.free = settings.NEWS_FREE_LIMIT

    @staticmethod
    def _fill(count, *, section="Politics", prefix="Archive"):
        for index in range(count):
            make_article(
                title=f"{prefix} {index:03d}",
                section=section,
                teaser=f"Teaser {index:03d}.",
                body=f"BODY-{prefix}-{index:03d} The rest of the story.",
            )

    def test_the_archive_pages_beyond_the_first_sixty(self):
        self._fill(65)
        self.client.force_login(self.staff)

        first = self.client.get(self.list_url)
        self.assertEqual(len(first.context["articles"]), 60)
        self.assertEqual(first.context["pager"]["num_pages"], 2)
        self.assertTrue(first.context["pager"]["next_url"])
        self.assertFalse(first.context["pager"]["prev_url"])

        second = self.client.get(self.list_url, {"page": 2})
        self.assertEqual(len(second.context["articles"]), 5)
        self.assertFalse(second.context["pager"]["next_url"])

        # Two pages of different stories, never the same sixty twice.
        overlap = {a.title for a in first.context["articles"]} & {
            a.title for a in second.context["articles"]
        }
        self.assertEqual(overlap, set())

    def test_a_page_past_the_end_lands_on_the_last_one(self):
        self._fill(65)
        self.client.force_login(self.staff)
        response = self.client.get(self.list_url, {"page": 99})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["articles"]), 5)

    def test_a_free_reader_cannot_page_through_the_archive(self):
        self._fill(65)
        self.client.force_login(self.bystander)
        response = self.client.get(self.list_url, {"page": 2})

        # Four stories per page would be the hold-back in name only, so
        # the free slot stays on the newest page of the newest stories.
        self.assertEqual(len(response.context["articles"]), self.free)
        self.assertEqual(response.context["pager"]["number"], 1)
        self.assertFalse(response.context["pager"]["visible"])
        # ...and the count below it has to be about the whole archive.
        self.assertEqual(response.context["hidden_count"], 65 - self.free)

    def test_a_desk_keeps_its_filter_across_pages(self):
        self._fill(65, section="Business", prefix="Markets")
        self._fill(3, section="Sports", prefix="Match")
        self.client.force_login(self.staff)

        response = self.client.get(
            self.list_url, {"section": "business", "page": 2}
        )
        titles = [a.title for a in response.context["articles"]]
        self.assertEqual(len(titles), 5)
        self.assertTrue(all(t.startswith("Markets") for t in titles))
        self.assertEqual(response.context["active_section"], "Business")
        # The way back carries the desk, or page 2 drops the reader into
        # a different section of the paper.
        self.assertIn("section=business", response.context["pager"]["prev_url"])
        self.assertIn("page=1", response.context["pager"]["prev_url"])


class AITests(TestCase):
    """The sub-editor talks to Groq, but ingestion never depends on it:
    no key, a bad key or an outage must all land on the feed summary."""

    REPLY = {
        "section": "Business",
        "teaser": "One-line standfirst for the story.",
        "body": "HOUSE-STYLE-BODY in three short paragraphs.",
    }

    def _reply(self, payload=None):
        import json

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(payload or AITests.REPLY)
                            }
                        }
                    ]
                }

        return Response()

    @override_settings(GROQ_API_KEY="gsk_test_key")
    def test_the_rewrite_posts_to_the_configured_model(self):
        with patch("news.ai.requests.post", return_value=self._reply()) as post:
            result = news_ai.rewrite(title="Shilling steadies", text="Copy.")

        self.assertEqual(result, self.REPLY)
        sent = post.call_args.kwargs
        self.assertEqual(sent["json"]["model"], settings.GROQ_MODEL)
        self.assertEqual(sent["json"]["response_format"], {"type": "json_object"})
        self.assertEqual(sent["headers"]["Authorization"], "Bearer gsk_test_key")

    def test_without_a_key_nothing_is_sent(self):
        with override_settings(GROQ_API_KEY=""):
            with patch(
                "news.ai.requests.post",
                side_effect=AssertionError("no key must mean no network call"),
            ):
                self.assertIsNone(news_ai.rewrite(title="x", text="y"))

    @override_settings(GROQ_API_KEY="gsk_test_key")
    def test_an_api_failure_returns_none_so_the_import_survives(self):
        import requests

        with patch(
            "news.ai.requests.post",
            side_effect=requests.HTTPError("404 model_not_found"),
        ):
            self.assertIsNone(news_ai.rewrite(title="x", text="y"))

    @override_settings(GROQ_API_KEY="gsk_test_key")
    def test_a_rate_limit_is_retried_once_before_giving_up(self):
        import requests

        limited = Mock(status_code=429, headers={"Retry-After": "2"})
        limited.raise_for_status.side_effect = requests.HTTPError(
            "429 rate_limit_exceeded", response=limited
        )

        with patch(
            "news.ai.requests.post", side_effect=[limited, self._reply()]
        ) as post, patch("news.ai.time.sleep") as napped:
            result = news_ai.rewrite(title="x", text="y")

        self.assertEqual(result, self.REPLY)
        self.assertEqual(post.call_count, 2)
        napped.assert_called_once_with(2)

    @override_settings(GROQ_API_KEY="gsk_test_key")
    def test_a_reply_without_a_body_is_treated_as_a_failure(self):
        with patch(
            "news.ai.requests.post",
            return_value=self._reply({"section": "Business", "teaser": "t"}),
        ):
            self.assertIsNone(news_ai.rewrite(title="x", text="y"))


def fake_page_then_image(url, **kwargs):
    """A story page advertising its picture, then the picture itself."""
    if str(url).endswith(".jpg"):
        return FakeResponse(b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")
    return FakeResponse(
        b'<html><head><meta property="og:image" '
        b'content="https://example.com/pic.jpg"/></head></html>',
        "text/html",
    )


class GoogleNewsRedirectTests(SimpleTestCase):
    """A Google News link has to be followed before its picture is found.

    Those redirects land on an Angular stub with no meta tags, which is
    why most of a Kenyan newsroom used to arrive pictureless. The stub
    does carry the parameters Google's decode endpoint wants.
    """

    GOOGLE = "https://news.google.com/rss/articles/CBMiTESTARTICLE?oc=5"
    PUBLISHER = "https://www.publisher.example/story-1"
    STUB = (
        '<html><head></head><body><c-wiz data-n-a-ts="1793208084" '
        'data-n-a-sg="SIGNATURE" data-n-a-id="ARTICLE-ID"></c-wiz>'
        "</body></html>"
    )
    PAGE = (
        '<html><head><meta property="og:image" '
        'content="https://cdn.publisher.example/pic.jpg"/></head></html>'
    )
    DECODED = '[\\"garturlres\\",\\"' + PUBLISHER + '\\"]'

    def test_a_google_link_is_resolved_then_read_for_its_picture(self):
        from .images import og_image_url

        def fake_get(url, **kwargs):
            body = self.STUB if "news.google.com" in url else self.PAGE
            return FakeResponse(body.encode(), "text/html")

        with patch("news.images.requests.get", side_effect=fake_get) as get, patch(
            "news.images.requests.post"
        ) as post:
            post.return_value = FakeResponse(self.DECODED.encode(), "text/json")
            found = og_image_url(self.GOOGLE)

        self.assertEqual(found, "https://cdn.publisher.example/pic.jpg")
        self.assertEqual(post.call_count, 1)
        requested = [call.args[0] for call in get.call_args_list]
        self.assertEqual(requested[0], self.GOOGLE)
        self.assertIn(self.PUBLISHER, requested)

    def test_the_decode_payload_is_json_text_not_an_object(self):
        # The endpoint answers wrb error [3] to a nested array - only the
        # stringified form resolves, so the shape is part of the contract.
        from .images import decode_news_redirect

        seen = {}

        def capture(url, **kwargs):
            seen.update(kwargs)
            return FakeResponse(self.DECODED.encode(), "text/json")

        with patch(
            "news.images.requests.get",
            return_value=FakeResponse(self.STUB.encode(), "text/html"),
        ), patch("news.images.requests.post", side_effect=capture):
            resolved = decode_news_redirect(self.GOOGLE)

        self.assertEqual(resolved, self.PUBLISHER)
        payload = seen["data"]["f.req"]
        self.assertIsInstance(payload, str)
        self.assertIn("garturlreq", payload)

    def test_a_stub_without_the_parameters_finds_no_picture(self):
        from .images import og_image_url

        with patch("news.images.requests.get") as get, patch(
            "news.images.requests.post"
        ) as post:
            get.return_value = FakeResponse(b"<html>nothing</html>", "text/html")
            self.assertEqual(og_image_url(self.GOOGLE), "")
        post.assert_not_called()

    def test_other_hosts_never_reach_the_decode_endpoint(self):
        from .images import og_image_url

        with patch("news.images.requests.get") as get, patch(
            "news.images.requests.post"
        ) as post:
            get.return_value = FakeResponse(b"<html>no meta</html>", "text/html")
            self.assertEqual(og_image_url("https://example.com/story"), "")
        post.assert_not_called()


class FeedImageParsingTests(TestCase):
    """Images advertised by the feed itself.

    The media namespace is ``search.yahoo.com/mrss/`` - it does not contain
    the word "media", so matching on that substring silently dropped every
    <media:content> and left most Kenyan feeds pictureless.
    """

    SAMPLE_MRSS = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
        b"<channel><title>Feed</title><item>"
        b"<title>Story with a picture</title>"
        b"<link>https://example.com/story</link>"
        b"<media:group>"
        b'<media:content url="https://example.com/pic.jpg" type="image/jpeg"/>'
        b"</media:group>"
        b"</item></channel></rss>"
    )

    def test_media_content_in_the_standard_namespace_is_found(self):
        item = parse_feed(self.SAMPLE_MRSS)[0]
        self.assertEqual(item["image_url"], "https://example.com/pic.jpg")

    def test_video_renditions_are_not_mistaken_for_a_picture(self):
        payload = self.SAMPLE_MRSS.replace(
            b'type="image/jpeg"', b'type="video/mp4"'
        )
        self.assertEqual(parse_feed(payload)[0]["image_url"], "")

    def test_kenyan_publishers_stay_in_the_default_feed_list(self):
        joined = ",".join(settings.NEWS_FEEDS)
        for host in ("citizen.digital", "standardmedia.co.ke", "nation.africa"):
            with self.subTest(host=host):
                self.assertIn(host, joined)

    def test_picture_downloads_advertise_what_a_browser_accepts(self):
        # euronews - africanews' image host - answers 406 unless Accept
        # names avif/webp, which silently cost every one of those stories
        # its photograph. The header is part of the contract now.
        import requests

        from .images import attach_image, og_image_url

        seen = {}

        def capture(url, **kwargs):
            seen.update(kwargs.get("headers") or {})
            raise requests.RequestException("stop after the request is seen")

        with patch("news.images.requests.get", side_effect=capture):
            attach_image(
                make_article(title="Picture", slug="picture"),
                "https://images.example.com/pic.jpg",
            )
        self.assertIn("image/avif", seen.get("Accept", ""))
        self.assertIn("Mozilla", seen.get("User-Agent", ""))

        with patch("news.images.requests.get", side_effect=capture):
            og_image_url("https://example.com/story")
        self.assertIn("text/html", seen.get("Accept", ""))

    @override_settings(NEWS_FEEDS=["https://feed.test/rss.xml"])
    def test_fetch_images_uses_the_picture_the_feed_advertised(self):
        make_article(
            title="Bare import", slug="bare-import",
            source_url="https://example.com/cabinet",
        )

        def fake(url, **kwargs):
            if str(url).endswith(".jpg"):
                return FakeResponse(b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")
            if "feed.test" in str(url):
                return FakeResponse(SAMPLE_RSS, "application/rss+xml")
            # The story page gives nothing, so only the feed can win here.
            return FakeResponse(b"<html><head><title>no picture</title></head></html>", "text/html")

        with patch("news.management.commands.fetch_images.requests.get", side_effect=fake):
            call_command("fetch_images")
        self.assertTrue(Article.objects.get(slug="bare-import").image)


@override_settings(NEWS_FEEDS=[])
class PictureQualityTests(TestCase):
    """A picture is stored only at a size the design can show.

    The lead card stretches its image across roughly 470 CSS pixels, and
    twice that on the screens news is read on; below the floor the desk's
    own headline card reads better than a smeared thumbnail.
    """

    PAGE = (
        b'<html><head><meta property="og:image" '
        b'content="https://cdn.example.com/pic.jpg"/></head></html>'
    )

    def test_larger_rendition_asks_the_host_for_a_bigger_picture(self):
        from .images import larger_rendition

        self.assertEqual(
            larger_rendition("https://cdn.example.com/pic.jpg?w=400"),
            "https://cdn.example.com/pic.jpg?w=1600",
        )
        # A height pins the crop: asking the resizer for 1600x630 would
        # letterbox or break the picture rather than enlarge it.
        self.assertEqual(
            larger_rendition("https://cdn.example.com/pic.jpg?width=1200&height=630"),
            "",
        )
        self.assertEqual(
            larger_rendition("https://lh3.googleusercontent.com/abc=w400-h225"),
            "https://lh3.googleusercontent.com/abc=s1600",
        )
        self.assertEqual(larger_rendition("https://cdn.example.com/pic.jpg"), "")
        self.assertEqual(larger_rendition(""), "")

    def test_a_thumbnail_is_refused_rather_than_stretched(self):
        from .images import attach_image

        article = make_article(title="Tiny picture", slug="tiny-picture")
        with patch(
            "news.images.requests.get",
            return_value=FakeResponse(jpeg(240), "image/jpeg"),
        ):
            reason = attach_image(article, "https://cdn.example.com/pic.jpg?w=240")

        self.assertIn("240px wide", reason)
        article.refresh_from_db()
        self.assertFalse(article.image)

    def test_the_bigger_rendition_is_what_gets_stored(self):
        from .images import attach_image, stored_width

        article = make_article(title="Bigger picture", slug="bigger-picture")
        requested = []

        def serve(url, **kwargs):
            requested.append(str(url))
            width = 1600 if "w=1600" in str(url) else 400
            return FakeResponse(jpeg(width), "image/jpeg")

        with patch("news.images.requests.get", side_effect=serve):
            self.assertEqual(
                attach_image(article, "https://cdn.example.com/pic.jpg?w=400"), ""
            )

        self.assertEqual(requested[0], "https://cdn.example.com/pic.jpg?w=1600")
        self.assertEqual(stored_width(article), 1600)

    def test_a_picture_that_cannot_be_measured_is_stored_anyway(self):
        from .images import attach_image

        article = make_article(title="Odd format", slug="odd-format")
        with patch(
            "news.images.requests.get",
            return_value=FakeResponse(b"\xff\xd8\xff\xe0notreallyajpeg", "image/jpeg"),
        ):
            self.assertEqual(
                attach_image(article, "https://cdn.example.com/pic.jpg"), ""
            )
        article.refresh_from_db()
        self.assertTrue(article.image)

    def test_refresh_upgrades_a_stored_thumbnail(self):
        from .images import stored_width

        article = make_article(
            title="Story with a thumb",
            slug="story-with-a-thumb",
            source_url="https://example.com/story",
        )
        article.image.save(
            "story-with-a-thumb.jpg", ContentFile(jpeg(240)), save=True
        )
        previous = article.image.name

        def serve(url, **kwargs):
            if "example.com/story" in str(url):
                return FakeResponse(self.PAGE, "text/html")
            return FakeResponse(jpeg(1200), "image/jpeg")

        with patch("news.images.requests.get", side_effect=serve):
            call_command("fetch_images", "--refresh")

        article.refresh_from_db()
        self.assertEqual(stored_width(article), 1200)
        self.assertNotEqual(article.image.name, previous)
        self.assertFalse(article.image.storage.exists(previous))

    def test_refresh_keeps_the_old_picture_when_none_better_exists(self):
        from .images import stored_width

        article = make_article(
            title="Story with a thumb",
            slug="story-with-a-thumb",
            source_url="https://example.com/story",
        )
        article.image.save(
            "story-with-a-thumb.jpg", ContentFile(jpeg(240)), save=True
        )
        previous = article.image.name

        with patch(
            "news.images.requests.get",
            return_value=FakeResponse(b"<html><head></head></html>", "text/html"),
        ):
            call_command("fetch_images", "--refresh")

        article.refresh_from_db()
        self.assertEqual(stored_width(article), 240)
        self.assertEqual(article.image.name, previous)


@override_settings(NEWS_FEEDS=[])
class HeadlineQualityTests(SimpleTestCase):
    """The wire sends everything; the newsroom decides what is news.

    Two treatments: what is merely *dressed* wrong is cleaned and kept,
    what is not a headline at all is held out of the newsroom.
    """

    def test_link_farm_and_bait_titles_are_not_news(self):
        self.assertEqual(
            issue("%*[[[SPORT TV>]* Washington vs Lincoln LIVE STREAMS ON TV CHANNEL"),
            "symbol spam",
        )
        self.assertEqual(
            issue("Devils Lake vs Central Cass Free Broadcast ON Tv Channel 30 October"),
            "streaming spam",
        )
        self.assertEqual(issue("Don't miss!! - Facebook"), "shouting")
        # A floor, not a style rule: empty or truncated titles are not
        # headlines, but terse wire headlines are.
        self.assertEqual(issue(""), "not a headline")
        self.assertEqual(issue("Shilling steadies"), "")

    def test_a_story_about_a_live_stream_is_still_news(self):
        self.assertEqual(
            issue("Kenya to live stream parliamentary proceedings from Tuesday"),
            "",
        )
        self.assertEqual(
            issue("Parliament passes the Finance Bill after a long night"), ""
        )

    def test_dressing_is_removed_rather_than_rejected(self):
        # TechCabal prefixes every headline with an emoji; the story is
        # good, and the emoji is not part of the headline.
        self.assertEqual(
            clean_headline(
                "\U0001F468\U0001F3FF\u200d\U0001F680TechCabal Daily \u2013 Safaricom cleans house"
            ),
            "TechCabal Daily \u2013 Safaricom cleans house",
        )

    def test_maths_bold_lettering_returns_to_the_alphabet(self):
        # NFKD alone would also shred accents, so the round trip is part
        # of the contract: text stays text.
        def bold(word: str) -> str:
            out = []
            for letter in word:
                if not letter.isalpha():
                    out.append(letter)
                    continue
                base = 0x1D5D4 if letter.isupper() else 0x1D5EE
                out.append(chr(base + ord(letter.upper()) - 65))
            return "".join(out)

        self.assertEqual(
            clean_headline(bold("Mudavadi explores digital partnerships")),
            "Mudavadi explores digital partnerships",
        )
        self.assertEqual(
            clean_headline("ＣＡＢＩＮＥＴ meets in ＮＡＩＲＯＢＩ"),
            "CABINET meets in NAIROBI",
        )
        self.assertEqual(clean_headline("Caf\u00e9 Na\u00efve meeting"), "Caf\u00e9 Na\u00efve meeting")


class HeadlineImageTests(TestCase):
    """Pictures come from the story's own page; a story without one still
    renders a headline card instead of an empty box.

    No feed list: ``fetch_images`` reads every configured feed for the
    pictures it advertises, and a unit test has no business downloading
    the real Kenyan newsroom to assert one.
    """

    def setUp(self):
        self.list_url = reverse("news_list")
        self.admin = make_user("boss", "admin")

    def test_fetch_images_reads_the_page_metadata(self):
        make_article(
            title="Bare import", slug="bare-import",
 source_url="https://example.com/story",
        )
        with patch("news.images.requests.get", side_effect=fake_page_then_image):
            call_command("fetch_images")
        self.assertTrue(Article.objects.get(slug="bare-import").image)

    def test_google_redirects_are_decoded_then_read_for_the_picture(self):
        # The stub carries no meta tags, but it does carry Google's decode
        # parameters - so the redirect is followed to the publisher's page
        # instead of being written off as pictureless.
        make_article(
            title="Redirected", slug="redirected",
            source_url="https://news.google.com/rss/articles/CBMiAAAA?oc=5",
        )
        stub = (
            b'<html><body><c-wiz data-n-a-ts="1793208084" '
            b'data-n-a-sg="SIGNATURE" data-n-a-id="ID"></c-wiz></body></html>'
        )
        page = (
            b'<html><head><meta property="og:image" '
            b'content="https://cdn.publisher.example/pic.jpg"/></head></html>'
        )
        decoded = b'[\\"garturlres\\",\\"https://www.publisher.example/story-1\\"]'
        requested = []

        def fake_get(url, **kwargs):
            requested.append(str(url))
            if "news.google.com" in str(url):
                return FakeResponse(stub, "text/html")
            if str(url).startswith("https://www.publisher.example/"):
                return FakeResponse(page, "text/html")
            return FakeResponse(b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")

        with patch("news.images.requests.get", side_effect=fake_get), patch(
            "news.images.requests.post",
            return_value=FakeResponse(decoded, "text/json"),
        ) as post:
            call_command("fetch_images")

        post.assert_called_once()
        self.assertTrue(
            any(url.startswith("https://www.publisher.example/") for url in requested)
        )
        self.assertTrue(Article.objects.get(slug="redirected").image)

    def test_a_redirect_that_cannot_be_decoded_stays_pictureless(self):
        make_article(
            title="Redirected", slug="redirected",
            source_url="https://news.google.com/rss/articles/CBMiAAAA?oc=5",
        )
        with patch(
            "news.images.requests.get",
            return_value=FakeResponse(b"<html>nothing here</html>", "text/html"),
        ), patch("news.images.requests.post") as post:
            call_command("fetch_images")

        post.assert_not_called()
        self.assertFalse(Article.objects.get(slug="redirected").image)

    def test_an_escaped_picture_url_is_unescaped_before_it_is_fetched(self):
        # HTML escapes the query string in the meta tag, so the extractor
        # used to ask the CDN for a parameter literally called "&amp;width"
        # - which answers 400.
        page = (
            b'<html><head><meta property="og:image" '
            b'content="https://cdn.example.com/pic.jpg?smart=true&amp;width=1200"/>'
            b"</head></html>"
        )
        requested = []

        def serve(url, **kwargs):
            requested.append(str(url))
            if str(url).endswith("story"):
                return FakeResponse(page, "text/html")
            return FakeResponse(jpeg(1200), "image/jpeg")

        make_article(
            title="Escaped URL", slug="escaped-url",
            source_url="https://example.com/story",
        )
        with patch("news.images.requests.get", side_effect=serve):
            call_command("fetch_images")

        fetched = [u for u in requested if "pic.jpg" in u]
        self.assertEqual(len(fetched), 1)
        self.assertIn("width=", fetched[0])
        self.assertNotIn("&amp;", fetched[0])
        self.assertTrue(Article.objects.get(slug="escaped-url").image)

    def test_a_picture_is_asked_for_as_a_guest_of_the_story_page(self):
        # nation.africa answers 403 to its own photographs when they are
        # requested without the page they appear on, so the page has to
        # travel with the request.
        from .images import attach_image

        article = make_article(title="Guarded picture", slug="guarded-picture")
        seen = {}

        def capture(url, **kwargs):
            seen.update(kwargs.get("headers") or {})
            return FakeResponse(jpeg(1200), "image/jpeg")

        with patch("news.images.requests.get", side_effect=capture):
            attach_image(
                article,
                "https://cdn.example.com/pic.jpg",
                referer="https://nation.africa/story",
            )

        self.assertEqual(seen.get("Referer"), "https://nation.africa/story")
        self.assertIn("image/avif", seen.get("Accept", ""))

    def test_list_shows_the_picture_when_there_is_one(self):
        article = make_article(title="With picture", slug="with-picture")
        article.image.save(
            "with-picture.jpg", ContentFile(b"\xff\xd8\xff\xe0fakejpeg"), save=True
        )
        self.client.force_login(self.admin)
        response = self.client.get(self.list_url)
        self.assertContains(response, "/media/news/")
        self.assertNotContains(response, "headline-fallback")

    def test_list_falls_back_to_a_branded_monogram_without_a_picture(self):
        make_article(title="No picture", slug="no-picture")
        self.client.force_login(self.admin)
        response = self.client.get(self.list_url)
        # Branded monogram placeholder: first letter of the desk, centred on a
        # solid background. No image container, no empty box.
        self.assertNotContains(response, "<img")
        self.assertContains(response, "monogram")
