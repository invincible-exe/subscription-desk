"""What is not news.

The wire carries everything: journalism, link farms posting ``%*[[[``,
social posts wearing emoji, and episode titles three words long. Deciding
what does not belong on the page is the first job of a newsroom, so a
headline is cleaned and judged here - before it is filed, not after a
reader has scrolled past it.
"""
import re
import unicodedata

#: Under this, something is not a headline at all. Deliberately low:
#: a wire desk writes terse headlines ("Shilling steadies") and losing
#: one of those to catch an episode title would be a bad trade.
MIN_HEADLINE = 8

#: ``%*[[[SPORT TV>]* Washington vs Lincoln ...`` - how a link farm files
#: its nonsense.
_SYMBOL_SPAM = re.compile(r"[%*\[\]{}<>^|~_=]{2,}")

#: ``... LIVE STREAMS ON TV CHANNEL - Port of Rotterdam``. Deliberately
#: narrow: a story *about* a live stream is journalism, a headline that
#: *is* one is bait.
_STREAM_SPAM = re.compile(
    r"live\s+streams?\s+on\s+tv|free\s+broadcast|on\s+tv\s+channel"
    r"|live\s+stream\s*[-\u2013\u2014]",
    re.IGNORECASE,
)

#: ``Don't miss!! - Facebook``
_SHOUT = re.compile(r"[!?]{2,}")

#: Emoji wear a social post; a headline wears a desk. Matched as a run so
#: a flag or a family emoji (which arrive as several code points, held
#: together by zero-width joiners) goes in one piece - and stripped rather
#: than used to reject a story, since a real outlet like TechCabal
#: prefixes every headline with one.
_EMOJI = re.compile(
    "[\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u200C\u200D\uFE0F]+"
)

_WS = re.compile(r"\s+")

#: Leading punctuation left behind once the emoji is gone.
_LOOSE_EDGES = " \t-–—,|:;·•"


def clean_headline(title: str) -> str:
    """A headline a newsroom would print.

    Unicode is round-tripped through NFKD and back: a good share of the
    wire arrives in maths-bold or full-width lettering (``𝗠𝘂𝗱𝗮𝘃𝗮𝗱𝗶``,
    ``３０ Oct ２０２6``), which reads as gibberish in a headline and
    breaks its slug. The round trip matters - NFKD alone leaves accents
    decomposed, so "Café" would come back as "Cafe" plus a floating
    accent mark.
    """
    text = unicodedata.normalize("NFKD", title or "")
    text = unicodedata.normalize("NFC", text)
    text = _EMOJI.sub(" ", text)
    text = _WS.sub(" ", text).strip(_LOOSE_EDGES)
    return text


def issue(title: str) -> str:
    """Why this headline is not newsroom material, or ``""`` if it is."""
    text = clean_headline(title)
    if len(text) < MIN_HEADLINE:
        return "not a headline"
    if _SYMBOL_SPAM.search(text):
        return "symbol spam"
    if _STREAM_SPAM.search(text):
        return "streaming spam"
    if _SHOUT.search(text):
        return "shouting"
    return ""
