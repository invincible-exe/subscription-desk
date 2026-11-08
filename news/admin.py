from django.contrib import admin

from .models import Article


@admin.register(Article)
class ArticleAdmin(admin.ModelAdmin):
    """Articles are data: write them here or let fetch_news import them."""

    list_display = ("title", "section", "source", "is_published", "published_at")
    list_filter = ("is_published", "source", "section")
    search_fields = ("title", "teaser", "body")
    prepopulated_fields = {"slug": ("title",)}
    date_hierarchy = "published_at"
    fieldsets = (
        (None, {"fields": ("title", "slug", "section", "teaser", "body", "image")}),
        (
            "Publishing",
            {
                "fields": (
                    "source",
                    "source_url",
                    "author",
                    "is_published",
                    "published_at",
                )
            },
        ),
    )
