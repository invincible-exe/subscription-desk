"""
Django settings for the Secure Subscription Management System.Configuration is environment driven so the same codebase runs locally
and against a managed MySQL instance later:

    DATABASE_URL=mysql://user:PASSWORD@HOST:3306/subscription_db
"""
import os
from pathlib import Path
from urllib.parse import unquote, urlparse

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------- core
DEBUG = os.environ.get("DJANGO_DEBUG", "true").strip().lower() in {"1", "true", "yes"}

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "").strip()
if not SECRET_KEY:
    # A deployed instance must never fall back to the repository's
    # development key: anyone reading this file could forge sessions.
    if not DEBUG:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is false.\n"
            "Generate one with:\n"
            "  python -c \"from django.core.management.utils import "
            "get_random_secret_key as k; print(k())\""
        )
    SECRET_KEY = "insecure-dev-only-key-change-me-before-deploying"

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,0.0.0.0").split(",")
    if h.strip()
]

# Hosts allowed to POST with a CSRF token (the public HTTPS origin of the
# deployment, e.g. https://desk.example.com). Separate from ALLOWED_HOSTS
# because Django compares these as full origins including the scheme.
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "subscriptions",
    "payments",
    "support",
    "audit",
    "news",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Serves collected static files straight from the app process, so a
    # deployment needs no separate web server for /static/.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# ------------------------------------------------------------ database
# Connection options shared by both branches below. Managed MySQL (Aiven,
# PlanetScale, ...) only accepts TLS: point DB_SSL_CA_PATH at the CA
# certificate the provider gives you (a Render Secret File, for example).
_db_options = {"charset": "utf8mb4"}
_db_ssl_ca = os.environ.get("DB_SSL_CA_PATH", "").strip()
if _db_ssl_ca:
    _db_options["ssl"] = {"ca": _db_ssl_ca}


def _database_from_url(url: str) -> dict:
    """Parse mysql:// / mysqlclient:// URLs."""
    parsed = urlparse(url)
    return {
        "ENGINE": "django.db.backends.mysql",
        "NAME": unquote((parsed.path or "/subscription_db").lstrip("/") or "subscription_db"),
        "USER": unquote(parsed.username or "root"),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "127.0.0.1",
        "PORT": str(parsed.port or 3306),
        "CONN_MAX_AGE": 60,
        "OPTIONS": dict(_db_options),
    }


_database_url = os.environ.get("DATABASE_URL") or ""

if _database_url:
    DATABASES = {"default": _database_from_url(_database_url)}
else:
    # Local development MySQL (project-space instance, see README).
    # Point DATABASE_URL at a managed MySQL server in production.
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.mysql",
            "NAME": os.environ.get("DB_NAME", "subscription_db"),
            "USER": os.environ.get("DB_USER", "subapp"),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("DB_PORT", "3307"),
            "CONN_MAX_AGE": 60,
            "OPTIONS": dict(_db_options),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ------------------------------------------------------------- i18n/tz
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Nairobi"
USE_I18N = True
USE_TZ = True

# -------------------------------------------------------------- static
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

# collectstatic + WhiteNoise: pre-compressed assets served by the app
# process. The non-manifest storage is deliberate - the vendored Bootstrap
# CSS references a source-map file the project does not ship, and the
# manifest backend refuses to finish collectstatic over a missing
# reference. WhiteNoise still sets ETags and gzip/brotli variants; run
# `manage.py collectstatic --noinput` as part of every deploy.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

# --------------------------------------------------------------- media
# Uploaded article images (news/). Local development writes them to
# MEDIA_ROOT and runserver serves them. A deployment instead points the
# same ImageFields at S3-compatible object storage (Cloudflare R2,
# Backblaze B2, AWS S3): a container's filesystem is discarded on the
# next deploy, so uploads kept there would vanish.
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# Leave AWS_STORAGE_BUCKET_NAME unset for local disk; set it (plus the
# credentials) to hand every upload to the bucket instead.
MEDIA_STORAGE_BUCKET = os.environ.get("AWS_STORAGE_BUCKET_NAME", "").strip()
if MEDIA_STORAGE_BUCKET:
    _media_storage_options = {
        "bucket_name": MEDIA_STORAGE_BUCKET,
        "region_name": os.environ.get("AWS_S3_REGION_NAME", "auto").strip()
        or "auto",
        # A public bucket (R2 public domain / CDN) serves plain URLs;
        # a private one falls back to expiring signed URLs.
        "querystring_auth": os.environ.get("AWS_QUERYSTRING_AUTH", "false")
        .strip()
        .lower()
        in {"1", "true", "yes"},
        "file_overwrite": False,
    }
    for _option, _env in (
        ("access_key", "AWS_ACCESS_KEY_ID"),
        ("secret_key", "AWS_SECRET_ACCESS_KEY"),
        ("endpoint_url", "AWS_S3_ENDPOINT_URL"),
        ("custom_domain", "AWS_S3_CUSTOM_DOMAIN"),
    ):
        _value = os.environ.get(_env, "").strip()
        if _value:
            if _option == "custom_domain":
                # django-storages writes "https://" itself, so a pasted
                # full URL would otherwise become https://https://...
                _value = _value.split("://", 1)[-1].rstrip("/")
            _media_storage_options[_option] = _value

    STORAGES["default"] = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": _media_storage_options,
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"

# ---------------------------------------------------------------- auth
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

# Session hardening: no JS access to cookies, session cookie only.
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = 60 * 60 * 12  # 12 hours
SESSION_EXPIRE_AT_BROWSER_CLOSE = not DEBUG

# ---------------------------------------------------------------- email
# Password resets and expiry reminders both need a working mailer.
# With EMAIL_HOST set, mail goes through SMTP; without it (the local
# default) mail is printed to the console, so development never needs a
# mail server and nothing silently disappears.
EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587") or 587)
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "").strip()
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "").strip()
EMAIL_USE_TLS = (
    os.environ.get("EMAIL_USE_TLS", "true").strip().lower() in {"1", "true", "yes"}
)
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL", "Subscription Desk <noreply@subscription-desk.local>"
).strip()
# An explicit EMAIL_BACKEND always wins; otherwise use SMTP when a host is
# configured and the console backend everywhere else.
EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND", "").strip() or (
    "django.core.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend"
)
# Password-reset links stay valid for this long.
PASSWORD_RESET_TIMEOUT = int(os.environ.get("PASSWORD_RESET_TIMEOUT", 60 * 60 * 24) or 60 * 60 * 24)

# ------------------------------------------------------- login throttling
# Brute-force protection: after this many failed attempts from one IP or
# against one account, sign-in is refused for the lockout window.
LOGIN_MAX_FAILURES = int(os.environ.get("LOGIN_MAX_FAILURES", "5") or 5)
LOGIN_LOCKOUT_SECONDS = int(
    os.environ.get("LOGIN_LOCKOUT_MINUTES", "15") or 15
) * 60

SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"

# Behind a PaaS/reverse proxy the TLS connection terminates at the proxy;
# this header is what tells Django the request was already secure.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True

# ----------------------------------------------------------- paystack
PAYSTACK_SECRET_KEY = os.environ.get("PAYSTACK_SECRET_KEY", "").strip()
PAYSTACK_PUBLIC_KEY = os.environ.get("PAYSTACK_PUBLIC_KEY", "").strip()
PAYSTACK_CALLBACK_URL = os.environ.get(
    "PAYSTACK_CALLBACK_URL", "http://localhost:8000/payments/callback"
).strip()
# auto  -> use PayStack whenever a secret key is configured
# live  -> always call the PayStack API
# sim   -> never call PayStack, use the built-in sandbox simulator
PAYSTACK_MODE = os.environ.get("PAYSTACK_MODE", "auto").strip().lower()
PAYSTACK_CURRENCY = os.environ.get("PAYSTACK_CURRENCY", "KES").strip().upper()

# ---------------------------------------------------------------- news
# RSS/Atom feeds pulled by `manage.py fetch_news` (comma-separated).
# Defaults give Kenyan AND global coverage out of the box.
# Pulls Kenyan publishers first, then the wider feeds. Each feed is
# independent: one failing never stops the others (fetch_news).
_DEFAULT_NEWS_FEEDS = (
    # --- Kenyan publishers: direct links, so stories also get photographs
    "https://citizen.digital/feed.xml,"
    "https://www.standardmedia.co.ke/rss/headlines.php,"
    "https://nation.africa/kenya/rss.xml,"
    "https://capitalfm.africa/news/feed/,"
    # Eastleigh Voice: Nairobi reporting on WordPress, 150 items deep and
    # every item carries a media:thumbnail, so the desk photographs itself.
    "https://www.eastleighvoice.co.ke/feed/,"
    # --- Google News: Kenyan papers without usable RSS of their own, plus
    # desk queries so Sports/Business/Technology carry daily volume too.
    "https://news.google.com/rss/search?q=Kenya+when:3d&hl=en-KE&gl=KE&ceid=KE:en,"
    "https://news.google.com/rss/search?q=Africa+when:2d&hl=en-KE&gl=KE&ceid=KE:en,"
    "https://news.google.com/rss/search?q=sport+when:1d&hl=en-KE&gl=KE&ceid=KE:en,"
    "https://news.google.com/rss/search?q=business+when:1d&hl=en-KE&gl=KE&ceid=KE:en,"
    "https://news.google.com/rss/search?q=technology+when:1d&hl=en-KE&gl=KE&ceid=KE:en,"
    # --- African coverage from international newsrooms (direct links)
    "https://feeds.bbci.co.uk/news/world/africa/rss.xml,"
    "https://www.theguardian.com/world/africa/rss,"
    "https://rss.nytimes.com/services/xml/rss/nyt/Africa.xml,"
    "https://www.aljazeera.com/xml/rss/all.xml,"
    "https://rss.dw.com/xml/rss-en-all,"
    "https://www.africanews.com/feed/,"
    "https://www.france24.com/en/rss,"
    # --- global newsrooms
    "https://feeds.bbci.co.uk/news/world/rss.xml,"
    "https://feeds.npr.org/1004/rss.xml,"
    "https://techcabal.com/feed/,"
    "https://techcrunch.com/feed/,"
    # --- desks that carry their own volume (and their own pictures)
    "https://feeds.bbci.co.uk/sport/rss.xml,"
    "https://www.skysports.com/rss/12040,"
    "https://www.cnbc.com/id/15839069/device/rss/rss.html"
)
NEWS_FEEDS = [
    f.strip()
    for f in os.environ.get("NEWS_FEEDS", _DEFAULT_NEWS_FEEDS).split(",")
    if f.strip()
]

# How many stories a signed-out-of-subscription visitor sees on the news
# list. Everyone else sees the whole page.
NEWS_FREE_LIMIT = int(os.environ.get("NEWS_FREE_LIMIT", "4") or 4)

# AI sub-editor: rewrites a fetched item into house style plus its teaser.
# Without a key the fetcher falls back to the feed's own summary, so
# ingestion never depends on the AI being configured.
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
# llama-3.3-70b-versatile was retired for free/developer keys on
# 2026-08-16 (Groq's recommended replacement is gpt-oss-120b), so the
# default targets a production model that still answers.
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

# ------------------------------------------------------------- logging
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {name} {message}",
            "style": "{",
        }
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "verbose"},
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "payments": {"level": "INFO", "propagate": True},
        "django.request": {"level": "WARNING", "propagate": True},
    },
}
