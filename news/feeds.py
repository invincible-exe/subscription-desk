"""RSS 2.0 / Atom parsing with the stdlib - no feedparser dependency.

Each item comes back as a plain dict:

    {"title", "link", "summary", "content", "section", "image_url", "published"}

``summary``/``content`` are HTML-stripped text; ``published`` is a datetime
or None.
"""
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone as dt_timezone
from email.utils import parsedate_to_datetime

_ATOM = "{http://www.w3.org/2005/Atom}"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(value: str) -> str:
    """Plain text out of an HTML fragment."""
    if not value:
        return ""
    text = _TAG_RE.sub(" ", html.unescape(value))
    return _WS_RE.sub(" ", text).strip()


def _first_text(node, *names) -> str:
    for name in names:
        found = node.find(name)
        if found is not None and (found.text or "").strip():
            return found.text.strip()
    return ""


def _parse_date(value: str):
    if not value:
        return None
    parsed = None
    try:  # RSS: RFC 822, e.g. "Mon, 26 Oct 2026 09:15:00 +0000"
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        pass
    if parsed is None:
        try:  # Atom: ISO 8601
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:  # feeds that omit an offset are UTC
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    return parsed


def _image_from(node) -> str:
    """enclosure / media:content / media:thumbnail image URL, if any.

    Matched on the element's local name rather than on its namespace: the
    media namespace is the standard ``search.yahoo.com/mrss/``, which does
    not contain the word "media", so a naive substring test silently drops
    every <media:content> in the document.
    """
    for child in node.iter():
        tag = child.tag.rsplit("}", 1)[-1] if isinstance(child.tag, str) else ""
        if tag == "enclosure":
            if (child.get("type") or "").startswith("image/"):
                return child.get("url") or ""
        if tag in {"content", "thumbnail"}:
            url = child.get("url") or ""
            if not url:
                continue
            kind = child.get("type") or ""
            # Skip video/audio renditions advertised on the same element.
            if kind and not kind.startswith("image/"):
                continue
            return url
    return ""


def _links(node) -> tuple[str, str]:
    """(alternate link, image-ish enclosure link) for Atom entries."""
    alternate, enclosure = "", ""
    for link in node.findall(f"{_ATOM}link"):
        rel = link.get("rel") or "alternate"
        href = link.get("href") or ""
        if rel == "alternate" and not alternate:
            alternate = href
        elif rel == "enclosure" and (link.get("type") or "").startswith("image/"):
            enclosure = href
    return alternate, enclosure


def parse_feed(payload) -> list[dict]:
    """Parse an RSS or Atom document into item dicts."""
    root = ET.fromstring(payload)
    items: list[dict] = []

    if root.tag.rsplit("}", 1)[-1] == "feed":  # ------------------- Atom
        for entry in root.findall(f"{_ATOM}entry"):
            link, image = _links(entry)
            summary = strip_html(_first_text(entry, f"{_ATOM}summary", f"{_ATOM}content"))
            items.append(
                {
                    "title": _first_text(entry, f"{_ATOM}title"),
                    "link": link,
                    "summary": summary,
                    "content": summary,
                    "section": _first_text(entry, f"{_ATOM}category").strip(),
                    "image_url": image or _image_from(entry),
                    "published": _parse_date(
                        _first_text(entry, f"{_ATOM}published", f"{_ATOM}updated")
                    ),
                }
            )
        return items

    # ---------------------------------------------------------- RSS 2.0
    for item in root.iter("item"):
        link = _first_text(item, "link")
        summary = strip_html(_first_text(item, "description"))
        content_node = item.find(
            "{http://purl.org/rss/1.0/modules/content/}encoded"
        )
        content = strip_html(content_node.text if content_node is not None else "")
        items.append(
            {
                "title": _first_text(item, "title"),
                "link": link,
                "summary": summary,
                "content": content or summary,
                "section": _first_text(item, "category"),
                "image_url": _image_from(item),
                "published": _parse_date(_first_text(item, "pubDate")),
            }
        )
    return items
