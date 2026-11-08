"""Put every existing story on a desk.

The news page gained section tabs, and 109 of the 119 stories imported
before them carried no ``section`` at all (or a raw feed label like
"NATIONAL NEWS"). Each one is classified from its headline and copy with
the same code ``fetch_news`` now uses at import time, so the tabs are
populated from the first page render.

Reversible as a no-op: the desk is derived data, the original label is
not worth restoring.
"""
from django.db import migrations


def assign_sections(apps, schema_editor):
    Article = apps.get_model("news", "Article")
    from news.sections import assign  # app code, not the migration's copy

    for article in Article.objects.iterator():
        label = (article.section or "").strip()
        desk = assign(title=article.title, text=article.body[:4000], hint=label)
        if desk != label:
            article.section = desk
            article.save(update_fields=["section"])


class Migration(migrations.Migration):
    dependencies = [
        ("news", "0003_remove_article_news_articl_source__40d702_idx_and_more"),
    ]

    operations = [
        migrations.RunPython(assign_sections, migrations.RunPython.noop),
    ]