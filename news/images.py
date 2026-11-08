"""Headline pictures for imported stories.

Neither default feed carries an image URL in its RSS, so the picture has to
come from the story's own page: publishers stamp an ``og:image`` meta tag
on every article, which is what social previews use. Google News redirect
links are decoded first (see ``decode_news_redirect``) because they too
lead to a real story page in the end.
"""
import html
import json
import mimetypes
import re
from io import BytesIO
from urllib.parse import urljoin, urlparse

import requests
from django.core.files.base import ContentFile
from PIL import Image

# Publishers reject plain library user agents often enough to matter.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# ...and some CDNs answer 406 to a request that never advertises the
# formats a browser sends. euronews (africanews' image host) refused every
# picture until Accept named avif/webp explicitly - the download then
# returns 200 with the bytes.
PAGE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/avif,image/webp,*/*;q=0.8",
}
IMAGE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}

# Redirect hosts that never expose page metadata.
SKIP_HOSTS = ("news.google.com",)

#: A picture narrower than this is a smear once the design stretches it
#: across the lead card, which renders around 470 CSS pixels and twice
#: that on the screens people read news on. Refusing it costs nothing:
#: the card falls back to the desk's own headline treatment, which is a
#: deliberate design rather than a blurred box.
MIN_IMAGE_WIDTH = 600

#: What to ask a size-aware CDN for. Big enough for the lead card at 2x,
#: small enough that the archive does not become a bandwidth bill.
WANTED_WIDTH = 1600

#: ``...photo.jpg?w=400`` - publishers advertise their thumbnail in the
#: query string, and the same URL with a bigger number is the same photo.
_QUERY_SIZE = re.compile(r"([?&](?:w|max-w|maxwidth)=)(\d+)")
#: ``width`` counts as a size hint only when no ``height`` pins the crop:
#: asking a resizer for 1600x630 is how a picture comes back letterboxed
#: - or a 400 - so those URLs are taken exactly as advertised.
_QUERY_WIDTH = re.compile(r"([?&]width=)(\d+)")
_HEIGHT_PINNED = re.compile(r"[?&](?:height|h)=")
#: ``...photo=w400-h225`` - Google's rendition syntax, at the end of the
#: path. ``=s1600`` asks for the long edge, which keeps the crop.
_GOOGLE_SIZE = re.compile(r"=[wsh]\d+(?:-[wsh]\d+)?$")


def larger_rendition(url: str) -> str:
    """The same photograph at a bigger size, or ``""`` if the host offers
    no size hint to bump.

    A feed advertising ``?w=240`` is asking for a thumbnail, and storing
    that is what left the front page lined with soft pictures.
    """
    if not url:
        return ""
    bigger = url
    if "googleusercontent.com" in urlparse(url).netloc.lower():
        bigger = _GOOGLE_SIZE.sub(f"=s{WANTED_WIDTH}", bigger)
    bigger = _QUERY_SIZE.sub(rf"\g<1>{WANTED_WIDTH}", bigger)
    if not _HEIGHT_PINNED.search(bigger):
        bigger = _QUERY_WIDTH.sub(rf"\g<1>{WANTED_WIDTH}", bigger)
    return bigger if bigger != url else ""


def picture_width(content: bytes) -> int:
    """The picture's width in pixels, or 0 when it cannot be decoded.

    0 means "unknown", not "bad": a format Pillow does not recognise is
    stored rather than thrown away, because refusing a picture nobody can
    measure would cost more stories than it saves.
    """
    if not content:
        return 0
    try:
        with Image.open(BytesIO(content)) as image:
            return int(image.width or 0)
    except Exception:  # unreadable bytes are not a reason to fail an import
        return 0


def stored_width(article) -> int:
    """The width of the picture already attached to ``article``."""
    if not article.image:
        return 0
    try:
        article.image.open("rb")
        with Image.open(article.image) as image:
            return int(image.width or 0)
    except Exception:
        return 0
    finally:
        try:
            article.image.close()
        except Exception:
            pass

_ARTICLE_ID = re.compile(r"/articles/([^?&\"']+)")
_TS = re.compile(r'data-n-a-ts="(\d+)"')
_SIGNATURE = re.compile(r'data-n-a-sg="([^"]+)"')
_DECODE_URL = (
    "https://news.google.com/_/DotsSplashUi/data/batchexecute?rpcids=Fbv4je"
)
# The parts of the decode request that describe the reader's locale. The
# endpoint answers with the publisher's URL for any of them - what it
# will not accept is a request whose payload is an object instead of a
# JSON string, which fails with wrb error [3].
_DECODE_CONTEXT = (
    '["en-US","US",["FINANCE_TOP_INDICES","WEB_TEST_1_0_0"],null,null,1,1,'
    '"US:en",null,180,null,null,null,null,null,0,0],'
    '"US","US",1,[2,4,8],1,1,null,0,0,null,0'
)


def decode_news_redirect(url: str, *, timeout: int = 20) -> str:
    """The publisher's URL behind a ``news.google.com`` article link.

    Google's RSS hands out redirect links that land on an Angular stub
    carrying no meta tags at all, so a story arriving that way could never
    find its photograph - which is most of a Kenyan newsroom, since those
    are the papers whose RSS does not work.

    The stub does carry the three parameters Google's own decode endpoint
    wants (``data-n-a-id``/``-ts``/``-sg``); a POST to that endpoint answers
    with the real URL. Returns ``""`` when anything about that fails, so a
    blocked or reworked page costs a missing picture and nothing more.
    """
    if "news.google.com" not in (urlparse(url).netloc.lower()):
        return ""

    match = _ARTICLE_ID.search(url)
    if not match:
        return ""
    article_id = match.group(1)

    try:
        page = requests.get(url, headers=PAGE_HEADERS, timeout=timeout)
        page.raise_for_status()
    except requests.RequestException:
        return ""

    stamp = _TS.search(page.text)
    signature = _SIGNATURE.search(page.text)
    if not (stamp and signature):
        return ""

    # The payload is JSON *text* nested inside the envelope, not an object:
    # the endpoint rejects a nested array with error [3].
    request_body = json.dumps(
        [
            [
                [
                    "Fbv4je",
                    json.dumps(
                        [
                            "garturlreq",
                            json.loads(f"[{_DECODE_CONTEXT}]"),
                            article_id,
                            int(stamp.group(1)),
                            signature.group(1),
                        ]
                    ),
                    None,
                    "generic",
                ]
            ]
        ]
    )
    try:
        response = requests.post(
            _DECODE_URL,
            data={"f.req": request_body},
            headers={
                **PAGE_HEADERS,
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            },
            timeout=timeout,
        )
        response.raise_for_status()
    except requests.RequestException:
        return ""

    # The answer arrives JSON-escaped inside a nested string:
    # [\"garturlres\",\"https://...\"]. Unescape once, then read it.
    flat = response.text.replace('\\"', '"')
    found = re.search(r'garturlres","([^"]+)"', flat)
    return found.group(1) if found else ""

_META_OG = re.compile(
    r"""<meta[^>]+(?:property|name)=["'](?:og:image|twitter:image)["']"""
    r"""[^>]+content=["']([^"']+)""",
    re.IGNORECASE,
)
_META_OG_REVERSED = re.compile(
    r"""<meta[^>]+content=["']([^"']+)["'][^>]+"""
    r"""(?:property|name)=["'](?:og:image|twitter:image)["']""",
    re.IGNORECASE,
)

# Enough of the document to catch the head, without reading a whole page.
_HEAD_BYTES = 400_000


def og_image(page_url: str, *, timeout: int = 15) -> tuple[str, str]:
    """The picture a page advertises, and the page it was read from.

    The page matters as much as the picture: publishers guard their
    images against hotlinking (nation.africa answers 403 to every request
    that arrives without one), so the caller has to be able to name the
    story page when it asks for the file. Never raises - a blocked, slow
    or malformed page is simply "no picture".
    """
    if not page_url:
        return "", ""
    # A Google News link has to be followed to the story it points at
    # before its meta tags can be read; the stub itself carries none.
    target = page_url
    if "news.google.com" in urlparse(page_url).netloc.lower():
        target = decode_news_redirect(page_url)
        if not target:
            return "", ""

    host = urlparse(target).netloc.lower()
    if any(skipped in host for skipped in SKIP_HOSTS):
        return "", ""

    try:
        response = requests.get(target, headers=PAGE_HEADERS, timeout=timeout)
        response.raise_for_status()
    except requests.RequestException:
        return "", ""

    if "html" not in (response.headers.get("Content-Type") or ""):
        return "", target

    head = response.text[:_HEAD_BYTES]
    match = _META_OG.search(head) or _META_OG_REVERSED.search(head)
    if not match:
        return "", target
    found = html.unescape(match.group(1).strip())
    if not found:
        return "", target
    return urljoin(target, found), target


def og_image_url(page_url: str, *, timeout: int = 15) -> str:
    """Just the picture. ``og_image`` also hands back the page it came
    from, which is what the picture's host wants to see as a referrer."""
    return og_image(page_url, timeout=timeout)[0]


def attach_image(article, *image_urls: str, referer: str = "") -> str:
    """Download the first picture that is good enough onto ``article``.

    Every candidate is tried at its larger rendition first, then as
    itself; one narrower than ``MIN_IMAGE_WIDTH`` is refused, so a
    feed's 240px thumbnail never ends up stretched across the lead card.

    ``referer`` is the page the picture is taken from, sent as a header
    for hosts that refuse to serve their images to other sites.

    Returns "" on success or the last short reason on failure, so callers
    can log without ever failing an import over a picture.
    """
    reason = "no image URL"
    for candidate in image_urls:
        if not candidate:
            continue
        attempts = [candidate]
        larger = larger_rendition(candidate)
        if larger:
            # Ask for the big one first: the reason we are here at all is
            # that what the feed advertised was too small.
            attempts = [larger, candidate]
        for url in attempts:
            reason = _store(article, url, referer=referer)
            if not reason:
                return ""
    return reason


def _store(article, image_url: str, *, referer: str = "") -> str:
    """One candidate URL, downloaded and judged: "" or a short reason."""
    headers = dict(IMAGE_HEADERS)
    if referer:
        headers["Referer"] = referer
    try:
        response = requests.get(image_url, headers=headers, timeout=20)
        response.raise_for_status()
        content = response.content
        content_type = (response.headers.get("Content-Type") or "").split(";")[0]
    except requests.RequestException as exc:
        return f"download failed: {exc}"

    width = picture_width(content)
    if 0 < width < MIN_IMAGE_WIDTH:
        return f"picture is only {width}px wide"

    extension = mimetypes.guess_extension(content_type) or ".jpg"
    try:
        article.image.save(
            f"{article.slug}{extension}",
            ContentFile(content),
            save=True,
        )
    except OSError as exc:
        return f"could not store: {exc}"
    return ""
