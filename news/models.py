"""Newsroom articles: staff-written stories and automated feed imports.

Teaser + locked body is the paywall: ``teaser`` is always public, ``body``
is for readers with an active subscription (see news.services).
"""
from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify


class Article(models.Model):
    class Source(models.TextChoices):
        STAFF = "staff", "Staff"
        FEED = "feed", "Feed"

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True, blank=True)
    section = models.CharField(
        max_length=60, blank=True, help_text="Desk/section, e.g. Politics."
    )
    teaser = models.CharField(
        max_length=500,
        blank=True,
        help_text="Standfirst shown to everyone, subscriber or not.",
    )
    body = models.TextField(
        help_text="The story itself. Locked behind an active subscription."
    )
    image = models.ImageField(upload_to="news/%Y/%m/", blank=True, null=True)
    source = models.CharField(
        max_length=10, choices=Source.choices, default=Source.STAFF
    )
    source_url = models.URLField(
        # Roomy on purpose: Google News links carry a long redirect payload
        # and blow past 600 characters. The column is deliberately
        # unindexed - at utf8mb4 an index over this width would exceed
        # InnoDB's key limit, and the fetcher only dedupes in small scans.
        max_length=2000,
        blank=True,
        help_text="Canonical/original link. Feeds keep it for attribution.",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="articles",
    )
    is_published = models.BooleanField(default=False)
    published_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-published_at"]
        indexes = [models.Index(fields=["-published_at", "is_published"])]

    def __str__(self) -> str:
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            base = (slugify(self.title)[:180] or "article").strip("-")
            slug, n = base, 2
            while Article.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{n}"
                n += 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("news_detail", args=[self.slug])
