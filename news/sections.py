"""Desks: the fixed set of sections shown across the newsroom.

``Article.section`` is free text and arrives from three places that never
agree on spelling or vocabulary - a feed's ``<category>`` ("NATIONAL
NEWS"), the AI sub-editor ("Sport"), or a reporter's own label. Left
alone it produces tabs like *NATIONAL NEWS* next to *News* next to
nothing at all, which is what the newsroom looked like before this
module: 109 of 119 stories had no section whatsoever.

Everything is therefore normalized into one canonical desk list, and
stories with no usable label are *classified* from their headline and
copy, so every story lands on exactly one desk and the tabs on ``/news/``
always group correctly.
"""
import re

GENERAL = "General"

#: The desks, in the order they appear on the news page. The last one is
#: the catch-all for stories that name no desk of their own.
DESKS: tuple[str, ...] = (
    "Politics",
    "Business",
    "Sports",
    "Technology",
    "Entertainment",
    "World",
    "Health",
    GENERAL,
)

#: Tie-break order when two desks score the same: the more newsworthy
#: desk wins, and anything still level falls through to ``General``.
_PRIORITY = DESKS

# Vocabulary per desk. Matched word-by-word against the headline, the
# desk hint and the body; deliberately ordinary words a Kenyan newsroom
# actually uses rather than an ontology.
_WORDS: dict[str, tuple[str, ...]] = {
    "Politics": (
        "politics", "political", "election", "elections", "president",
        "presidential", "parliament", "parliamentary", "senate", "governor",
        "county", "counties", "cabinet", "minister", "ministers", "deputy",
        "party", "opposition", "coalition", "constitution", "constitutional",
        "referendum", "vote", "votes", "voting", "voter", "campaign",
        "nomination", "mp", "mps", "court", "courts", "judiciary", "ruto",
        "raila", "odinga", "mudavadi", "kalonzo", "devolution", "hustler",
        "ballot", "assembly", "ward",
    ),
    "Business": (
        "business", "economy", "economic", "markets", "market", "shilling",
        "dollar", "inflation", "bank", "banking", "banks", "insurance",
        "investment", "investments", "investor", "trade", "trading",
        "company", "companies", "corporate", "profit", "profits", "revenue",
        "earnings", "ceo", "tax", "taxes", "budget", "treasury", "debt",
        "gdp", "securities", "shares", "stock", "stocks", "dividend",
        "commodities", "oil", "fuel", "price", "prices", "housing", "sacco",
        "payroll", "jobs", "unemployment", "exports", "imports",
        "manufacturing", "layoff", "layoffs", "contractor",
    ),
    "Sports": (
        "sport", "sports", "football", "soccer", "premier", "league",
        "afcon", "harambee stars", "rugby", "athletics", "marathon",
        "boxing", "basketball", "netball", "cricket", "grand prix",
        "striker", "goal", "goals", "fixtures", "fixture", "derby",
        "transfer", "transfers", "coach", "tournament", "championship",
        "olympics", "olympic", "world cup", "sevens", "shujaa",
        "playoffs", "kickoff", "penalty",
    ),
    "Technology": (
        "technology", "tech", "digital", "internet", "software", "app",
        "apps", "smartphone", "computer", "data", "cyber", "artificial",
        "intelligence", "ai", "startup", "startups", "robot", "robots",
        "space", "google", "apple", "microsoft", "openai", "algorithm",
        "online", "social media", "fintech", "blockchain", "cryptocurrency",
        "bitcoin", "automation", "innovation", "gadget",
    ),
    "Entertainment": (
        "entertainment", "music", "musician", "musicians", "song", "songs",
        "album", "film", "films", "movie", "movies", "celebrity",
        "celebrities", "fashion", "concert", "concerts", "theatre",
        "comedy", "comedian", "award", "awards", "reality", "artiste",
        "artistes", "dance", "gossip", "showbiz", "hollywood", "nollywood",
        "festival", "box office", "screens",
    ),
    "World": (
        "world", "international", "global", "africa", "african", "russia",
        "ukraine", "china", "chinese", "america", "american", "europe",
        "european", "britain", "british", "gaza", "israel", "israeli",
        "india", "pakistan", "nigeria", "nigerian", "ethiopia", "somalia",
        "sudan", "congo", "france", "french", "germany", "japan", "asia",
        "middle east", "united nations", "un",
    ),
    "Health": (
        "health", "hospital", "hospitals", "disease", "malaria", "cholera",
        "ebola", "covid", "virus", "vaccine", "vaccines", "outbreak",
        "cancer", "mental", "nutrition", "doctors", "nurses", "patients",
        "patient", "epidemic", "pandemic", "pregnancy", "hiv", "aids",
        "ministry of health", "public health", "infection", "superbug",
    ),
}

def _compile(phrase: str) -> re.Pattern:
    """One phrase -> one word-boundary pattern ("harambee stars" spans a
    flexible run of whitespace, and "goal" must not match "goals"' prefix
    while "goals" is listed separately)."""
    words = "\\s+".join(re.escape(word) for word in phrase.split())
    return re.compile(r"\b(?:" + words + r")\b", re.IGNORECASE)


_PATTERNS: dict[str, tuple[re.Pattern, ...]] = {
    desk: tuple(_compile(phrase) for phrase in vocabulary)
    for desk, vocabulary in _WORDS.items()
}

#: Plain labels feeds and the sub-editor use that do not literally name a
#: desk. Everything else falls through to the classifier.
_ALIASES = {
    "sport": "Sports",
    "sports news": "Sports",
    "tech": "Technology",
    "it": "Technology",
    "sci tech": "Technology",
    "showbiz": "Entertainment",
    "showbiz news": "Entertainment",
    "lifestyle": "Entertainment",
    "africa": "World",
    "international news": "World",
    "world news": "World",
    "nation": GENERAL,
    "national": GENERAL,
    "local": GENERAL,
    "local news": GENERAL,
    "headline": GENERAL,
    "top stories": GENERAL,
    "news": GENERAL,
}

_WS_RE = re.compile(r"\s+")


def _clean(value) -> str:
    if not value:
        return ""
    return _WS_RE.sub(" ", str(value)).strip()


def canonical(label) -> str:
    """Map a raw section label onto a desk, or ``""`` when it names none.

    ``""`` means "not classified by this label" - the caller then scores
    the headline and copy instead, rather than trusting a label like
    "NATIONAL NEWS" that describes nothing.
    """
    text = _clean(label)
    if not text:
        return ""
    low = text.lower().strip(" .-")
    if low in _ALIASES:
        return _ALIASES[low]
    for desk in DESKS:
        if re.search(r"\b" + desk.lower() + r"\b", low):
            return desk
    return ""


def _best(hint: str, title: str, text: str) -> str:
    """Score the desks against the copy and return the strongest match.

    Headlines count three times, a desk hint twice, body copy once: a
    story about "Equity bank" and "parliament" should be judged on what
    the headline says it is about.
    """
    totals = dict.fromkeys(DESKS, 0)
    for segment, weight in ((title, 3), (hint, 2), (text, 1)):
        if not segment:
            continue
        for desk, patterns in _PATTERNS.items():
            hits = sum(1 for pattern in patterns if pattern.search(segment))
            if hits:
                totals[desk] += hits * weight

    best, best_score = GENERAL, 0
    for desk in _PRIORITY:
        if totals[desk] > best_score:
            best, best_score = desk, totals[desk]
    return best


def assign(*, title: str = "", text: str = "", hint: str = "") -> str:
    """The desk for a story: trust a hint that names one, otherwise classify."""
    desk = canonical(hint)
    if desk:
        return desk
    return _best(_clean(hint), _clean(title), _clean(text)[:4000])


def desk_slug(label: str) -> str:
    """URL slug for a desk or a stray section label."""
    from django.utils.text import slugify

    return slugify(label) or "all"