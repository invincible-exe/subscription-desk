# Secure Subscription Management System

A Django web application for a Nairobi media house to manage digital subscription
packages: role-based dashboards (administrator / support staff / reader),
subscriber registration with duplicate prevention, plan catalogue, online and
manual payments with a full audit trail.

Built to the requirements in the project proposal: *Secure Subscription
Management System* — replacing manual, error-prone records with a centralized,
role-restricted system.

## Stack

| Layer     | Choice                                                        |
| --------- | ------------------------------------------------------------- |
| Framework | Django (server-rendered templates)                            |
| Database  | MySQL 8.4+ — local project-space instance, or any server via `DATABASE_URL` |
| Payments  | Paystack REST API (with a built-in offline simulator)         |
| Frontend  | Bootstrap 5.3.3 + Chart.js 4.4.3 (vendored), custom CSS       |
| Env       | `python-dotenv`, `.env` (git-ignored)                         |

## Features

- **Role-based access** — `admin`, `staff`, `subscriber` roles with Django
  decorators (`accounts/decorators.py`); each role lands on its own dashboard
  and is denied the others (403).
- **Subscriber register with duplicate prevention** — case-insensitive unique
  indexes on email and phone (`uniq_subscriber_email_ci`,
  `uniq_subscriber_phone_ci`), Kenyan phone normalization (`07…` / `+254…` →
  `+254…`), and a form-level conflict check that names the existing record.
- **Plans & subscriptions** — activation extends from the current expiry date,
  so renewals are safe and idempotent.
- **Payments** — Paystack initialization, HMAC-SHA512-signed webhook
  verification, callback verification, simulated checkout (sandbox mode), and
  manual (M-Pesa / cash) capture by staff. Every transition goes through
  `payments/services.py` (`settle_payment` is idempotent).
- **Audit trail** — every create/update/payment writes an `AuditLog` row with
  the actor, IP, and a field-level diff (e.g.
  `address: P.O. Box 1000, Nairobi → 12 Kimathi Street, Nairobi`).
- **Account recovery & renewal reminders** — "Forgot password?" emails a
  one-time, 24-hour reset link; `manage.py remind_expiring` emails readers
  whose access is about to end (once per subscription per day, tracked in
  the audit trail so cron cannot spam anyone).
- **Complaint desk** — readers open a ticket from the site
  (`/support/complaints/new/`), staff reply, move it through
  open → in progress → resolved, and every step is audited. Tickets are
  scoped: a reader only ever sees their own.
- **Reports & exports** — `/support/reports/` gives a period summary
  (revenue, transactions, new readers, expiring subscriptions, open
  tickets) plus CSV downloads of the transaction book and the register.
- **Login throttling** — failed sign-ins are counted per IP *and* per
  account; past the limit the form refuses for the lockout window, before
  the password is even checked. Lockouts are written to the audit trail.
- **News with a teaser paywall** — `/news/` lists stories for every signed-in
  user; the full body needs staff access or a live subscription
  (`news/services.py:can_read_full`). The *list* is tiered too: everyone
  signed in without a subscription sees the latest `NEWS_FREE_LIMIT`
  (default 4) stories plus a prompt, while subscribers, staff and
  administrators see the whole newsroom. The page is split into **desks** —
  Politics, Business, Sports, Technology, Entertainment, World, Health and
  a General catch-all — as tabs with live counts, and every story is
  classified onto one of them by `news/sections.py`, both at import time
  and for stories written in the admin. Every card carries a headline
  picture: the photo the story's page advertises (`og:image`) where the
  feed supplies none, and a house-style section card where no picture
  exists to be had. Stories are written in the Django
  admin or imported automatically from RSS/Atom feeds by
  `manage.py fetch_news`, which rewrites each item into house style through
  an AI sub-editor (Groq) and stores its image under `media/`.

## Setup

### 1. Install

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. Database

Any MySQL 8.4+ (or MariaDB) works. For a local project-space instance used
during development (no sudo required — data lives in `.mydata/`, git-ignored).
The system `mysqld` on Ubuntu 24.04 is 8.0, which Django 6.1 no longer supports,
so fetch a user-space MySQL 8.4 first:

```bash
mkdir -p ~/mysql84 && cd ~/mysql84
curl -sO https://cdn.mysql.com/Downloads/MySQL-8.4/mysql-8.4.10-linux-glibc2.28-x86_64.tar.xz
tar -xJf mysql-8.4.10-linux-glibc2.28-x86_64.tar.xz --strip-components=1 && cd -

# Ubuntu 24.04 renamed libaio.so.1 -> libaio.so.1t64; bridge it for mysqld
mkdir -p ~/mysql84/userlib
ln -sf /lib/x86_64-linux-gnu/libaio.so.1t64 ~/mysql84/userlib/libaio.so.1
export LD_LIBRARY_PATH="$HOME/mysql84/userlib"

# initialise the data directory and start the server on port 3307
mkdir -p /tmp/mysql-run/undo
~/mysql84/bin/mysqld --no-defaults --basedir="$HOME/mysql84" \
  --initialize-insecure --datadir="$PWD/.mydata" \
  --innodb-undo-directory=/tmp/mysql-run/undo \
  --log-error=/tmp/mysql-run/init.log

~/mysql84/bin/mysqld --no-defaults --basedir="$HOME/mysql84" \
  --datadir="$PWD/.mydata" --socket=/tmp/mysql-run/mysqld.sock \
  --port=3307 --bind-address=127.0.0.1 --pid-file=/tmp/mysql-run/mysqld.pid \
  --innodb-undo-directory=/tmp/mysql-run/undo \
  --log-error=/tmp/mysql-run/server.log --daemonize

# create the app database and user (ALL on *.* so Django can build its
# throwaway test database — this instance is local, single-project only)
~/mysql84/bin/mysql --socket=/tmp/mysql-run/mysqld.sock -u root <<'SQL'
CREATE DATABASE subscription_db CHARACTER SET utf8mb4;
CREATE USER 'subapp'@'127.0.0.1' IDENTIFIED BY 'subapp-dev-pw';
GRANT ALL PRIVILEGES ON *.* TO 'subapp'@'127.0.0.1';
SQL
```

(`--innodb-undo-directory` is required on first boot: MySQL 8.4's default
undo path misbehaves when the data directory lives outside `/var/lib/mysql`.)

> **Load the time zone tables on first boot.** Django's `__date` lookups
> (`paid_at__date=today`, the dashboard trend, "verified today") compile to
> `CONVERT_TZ(..., 'Africa/Nairobi')`, which returns `NULL` until MySQL's named
> zones are loaded — every dashboard counter would read `0`:
>
> ```bash
> ~/mysql84/bin/mysql_tzinfo_to_sql /usr/share/zoneinfo | \
>   ~/mysql84/bin/mysql --socket=/tmp/mysql-run/mysqld.sock -u root mysql
> ```

**Building `mysqlclient`.** The driver has no Linux wheel, so pip compiles it
and needs MySQL client headers/`pkg-config`. If the distro dev package isn't
available (no sudo), build against the tarball — but its `mysqlclient.pc` ships
with `prefix=/usr/local/mysql`, so correct that first:

```bash
sed -i "s|^prefix=.*|prefix=$HOME/mysql84|" ~/mysql84/lib/pkgconfig/mysqlclient.pc
PKG_CONFIG_PATH=$HOME/mysql84/lib/pkgconfig .venv/bin/pip install -r requirements.txt
```

### 3. Environment

```bash
cp .env.example .env
```

Fill in `.env` (see below). **`.env` is git-ignored — never commit it.**

### 4. Migrate, seed, run

```bash
.venv/bin/python manage.py migrate
.venv/bin/python manage.py seed_demo      # plans, staff logins, 12 readers
.venv/bin/python manage.py runserver
```

To pull news in automatically every day, the fetcher runs from a **systemd
user timer**:

```bash
systemctl --user enable --now news-refresh.timer
systemctl --user list-timers          # next run: 06:15
```

The unit lives in `~/.config/systemd/user/news-refresh.{timer,service}` and
logs to `news-fetch.log` in the project. `Persistent=true` is the point of
it: a laptop asleep at 06:15 misses a plain cron window for the whole day,
whereas a persistent timer runs the job the moment the machine is back.
A second, independent cron window at 13:45 covers the case where the user
session's timer is not running at all:

```bash
crontab -e
45 13 * * * cd /path/to/project && .venv/bin/python manage.py fetch_news --limit 10 >> /path/to/project/news-fetch.log 2>&1
```

Both write the same log. Every run is bracketed with timestamps so a
stale newsroom can be diagnosed from the log alone, each feed is retried
twice with backoff inside the run (the 06:15 timer often fires seconds
after wake, before DNS is up), and one dead feed never stops the others.
A run where *every* feed fails exits non-zero, and the systemd service
restarts it two minutes later so a cold network does not cost the whole
day's window:

```
[2026-10-28 18:19] fetch_news feeds=24 limit=5
AI sub-editor: active (openai/gpt-oss-120b)
68 imported, 17 already present (67 rewritten by the sub-editor, 1 from feed summaries)
[2026-10-28 18:27] finished in 492s
```

(`fetch_news --draft` stages items for review instead of publishing, and
`--limit N` caps items per feed - 5 by default, so a run spends its AI
budget on the newest stories first.)

To load an archive quickly - a newsroom starting from nothing, or a
season of back issues - `--backfill` takes *every* item the feeds still
carry in one pass:

```bash
.venv/bin/python manage.py fetch_news --backfill   # ~680 stories in 40s
```

Backfill imports bare: the feed's own summary, no AI rewrite, no
picture. That is deliberate - pushing an archive through the sub-editor
burns credits and, at free-tier rate limits, stalls the whole run on 429s
(it once turned a 40-second load into a timeout). The daily run gives
every *new* arrival the full treatment, and `fetch_images` (below) fills
in the art afterwards.

Imported stories pick up a headline picture as they arrive - the feed's
own image, or the `og:image` meta tag on the story's page. To backfill a
newsroom imported before that, run:

```bash
.venv/bin/python manage.py fetch_images          # every pictureless story
.venv/bin/python manage.py fetch_images --limit 20
```

Stories reached through a Google News redirect have no readable page, so
they are reported as "no picture" rather than retried on every run; those
cards fall back to a house-style section graphic. Picture downloads send
a browser-shaped `Accept` header as well as the user agent - euronews
answers 406 otherwise, which silently cost africanews its photographs.

### Desks (news sections)

`/news/?section=business` filters the page to one desk; the tabs above the
grid show every desk with its story count, and a desk with nothing on it
says so rather than 404ing. The grid pages **60 stories at a time** —
`/news/?section=sports&page=2` — and the Newer/Older links carry the desk
along, so a thousand-story archive stays walkable. A reader on the free
slot gets one page only: paging them four stories at a time would be the
hold-back in name, so their page instead states how many stories are
waiting. The desks live in `news/sections.py`:

| Desk | Where a story's desk comes from |
| --- | --- |
| Politics, Business, Sports, Technology, Entertainment, World, Health | classified from the headline and copy |
| General | stories that name no desk of their own |

A desk hint always wins: the feed's `<category>` and the AI sub-editor's
`section` are normalized first (`Sport` → `Sports`, `Business & Economy` →
`Business`), and only labels that name no desk — `NATIONAL NEWS`, a blank
`<category>` — fall through to the classifier. `migration 0004` ran the
same code over the stories that predated the tabs, so the newsroom was
classified in place rather than left blank. Staff can still type any desk
name in the admin; one that is not in the list still gets a tab of its own.

Open <http://localhost:8000/>.

### Demo logins

All seeded passwords are **`Demo@1234`**.

| Role          | Username                         |
| ------------- | -------------------------------- |
| Administrator | `admin`                          |
| Support staff | `support`                        |
| Reader        | `amina.wanjiku@example.com`      |

(The other 11 seeded readers are linked accounts too — same password.)

## Database configuration

Settings are fully environment-driven (`config/settings.py`).

**Local MySQL** (defaults):

```
DB_NAME=subscription_db
DB_USER=subapp
DB_PASSWORD=subapp-dev-pw
DB_HOST=127.0.0.1
DB_PORT=3307
```

**Managed MySQL** — when `DATABASE_URL` is set it takes priority over the
`DB_*` variables, so switching is a one-line change:

```env
# any managed MySQL 8.4+ (or MariaDB) connection string
DATABASE_URL=mysql://user:PASSWORD@HOST:3306/subscription_db
```

Then run `.venv/bin/python manage.py migrate` against it. No code changes.

### Managed MySQL over TLS

Managed providers (Aiven, ...) only accept TLS connections. Point
`DB_SSL_CA_PATH` at the CA certificate they give you:

```env
DB_SSL_CA_PATH=/etc/secrets/aiven-ca.pem
```

## Deploying to Render

`render.yaml` describes a free Render web service. Render has no managed
MySQL, so the pieces are:

| What | Where | Cost |
| --- | --- | --- |
| Django app | Render free web service | $0 (sleeps after 15 min idle) |
| MySQL 8.4 | Aiven free plan | $0 |
| Article images | Cloudflare R2 | $0 (10 GB, free egress) |

`DJANGO_DB_DRIVER=pymysql` is set in the blueprint because Render's native
Python build has no MySQL headers to compile `mysqlclient` against; the
pure-Python driver talks to the same backend.

1. Render → **New → Blueprint**, pick this repository. Render reads
   `render.yaml`.
2. Fill the `sync: false` values: Aiven's `DATABASE_URL`, the service URL in
   `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`
   (`https://<name>.onrender.com`), and the R2 credentials.
3. Add Aiven's CA certificate as a Secret File named `aiven-ca.pem`
   (Environment → Secret Files).
4. Deploy. `migrate` runs as part of the start command.

Then create the admin login and import the archive once, from your machine,
against the hosted database (`DATABASE_URL` + `DB_SSL_CA_PATH` pointing at a
downloaded copy of the certificate):

```bash
DATABASE_URL=mysql://... DB_SSL_CA_PATH=~/aiven-ca.pem python manage.py createsuperuser
DATABASE_URL=mysql://... DB_SSL_CA_PATH=~/aiven-ca.pem python manage.py fetch_news --backfill
```

## Paystack configuration

```env
PAYSTACK_SECRET_KEY=sk_live_…        # server-side only, never sent to the browser
PAYSTACK_PUBLIC_KEY=pk_…             # optional, used by Paystack Inline
PAYSTACK_CALLBACK_URL=http://localhost:8000/payments/callback
PAYSTACK_MODE=auto                   # auto | live | sim
PAYSTACK_CURRENCY=KES
```

Modes (`payments/paystack.py`):

- **`auto`** — calls Paystack when a secret key is set, otherwise simulates.
- **`live`** — always calls the API.
- **`sim`** — never calls out; redirects to the built-in checkout simulator at
  `/payments/simulate/<reference>/`, where you can approve or decline the
  charge. Ideal for local development and demos.

For production, set:

```env
PAYSTACK_CALLBACK_URL=https://YOUR-DOMAIN/payments/callback
```

and register the webhook in the Paystack dashboard:

```
https://YOUR-DOMAIN/payments/webhook/
```

Inbound webhooks are authenticated with HMAC-SHA512 over the raw request body
using the secret key (`x-paystack-signature` header); unsigned or malformed
payloads are rejected with `400`.

> **Note:** `PAYSTACK_MODE=auto` with a **live** key will create real
> transactions. Use `PAYSTACK_MODE=sim` locally, or a Paystack **test** key
> (`sk_test_…`), until you are ready to go live.

## E-mail configuration

Password resets and expiry reminders both need a mailer. **Nothing has to
be configured to develop locally**: with no `EMAIL_HOST` the mail is
printed to the runserver console, so you can read the message and click
the link.

```env
# leave EMAIL_HOST empty for the console backend (local development)
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_HOST_USER=smtp-user
EMAIL_HOST_PASSWORD=smtp-password
EMAIL_USE_TLS=true
DEFAULT_FROM_EMAIL=Subscription Desk <noreply@your-domain>

# optional overrides
# EMAIL_BACKEND=django.core.smtp.EmailBackend
# PASSWORD_RESET_TIMEOUT=86400    # reset links valid for 24 hours
```

Schedule the renewal reminders daily (the news fetch is covered by the
timer above):

```bash
crontab -e
30 7 * * *  cd /path/to/project && .venv/bin/python manage.py remind_expiring --days 7 >> /dev/null 2>&1
45 13 * * * cd /path/to/project && .venv/bin/python manage.py fetch_news --limit 10 >> /path/to/project/news-fetch.log 2>&1
```

`remind_expiring --dry-run` lists who would be emailed without sending.

## Login throttling

Failed sign-in attempts are counted in Django's cache twice — once per
client IP and once per account name — and the form is refused for the
lockout window once either counter reaches the limit:

```env
LOGIN_MAX_FAILURES=5      # failures before the lockout
LOGIN_LOCKOUT_MINUTES=15  # how long the form stays refused
```

The counters reset on a successful sign-in and clear themselves when the
window expires. With the default locmem cache they are per-process; set a
shared cache (`Redis`, `Memcached` or `DatabaseCache`) in `CACHES` when
running several workers.

## News & AI configuration

```env
# comma-separated RSS/Atom URLs. Defaults pull the Kenyan publishers first
# (Citizen Digital, The Standard, Nation Africa), then BBC Africa and
# Google News Kenya. Direct publisher links are what let fetch_news find a
# photograph for each story.
NEWS_FEEDS=https://citizen.digital/feed.xml,https://www.standardmedia.co.ke/rss/headlines.php

# stories a non-subscriber sees before the subscribe prompt
NEWS_FREE_LIMIT=4

# AI sub-editor (Groq, OpenAI-compatible HTTPS API).
# Create a key at https://console.groq.com/ and paste it here - never
# into chat, commits or client code.
GROQ_API_KEY=gsk_…
GROQ_MODEL=openai/gpt-oss-120b
```

No key is required: without `GROQ_API_KEY`, `fetch_news` publishes the feed's
own summary instead of an AI rewrite, and says so on the first line of its
output. The model default matters — `llama-3.3-70b-versatile` (the original
setting) was retired for free/developer keys on 2026-08-16, so a key plus
that ID fails silently back to summaries; `openai/gpt-oss-120b` is Groq's
recommended replacement and a production model. Once the key is in `.env`,
check it with:

```bash
.venv/bin/python manage.py fetch_news --limit 1   # look for "AI sub-editor: active"
```

Uploaded images live in `media/` (git-ignored) and are served at `/media/`
in development.

For external feed items the body is the rewrite/summary and the page links
back to the original — full bodies are reserved for the media house's own
staff-written stories.

## Tests

```bash
.venv/bin/python manage.py test
```

133 tests covering auth/RBAC, account deletion from the access-control
screen, the news teaser paywall and RSS feed ingestion, duplicate
prevention, plan/subscription
lifecycle, payment settlement idempotency, webhook signature verification,
support record-update audit diffs, role-scoped audit access (full trail
for admin/staff; readers are refused with 403), password reset end to end,
login lockout behaviour, complaint permissions and reply flow, and the
report exports.

## Project layout

```
config/        settings (env-driven), root URLs
accounts/      custom User (role), login redirects, dashboards, guards
subscriptions/ Plan, Subscriber (duplicate detection), Subscription
payments/      Paystack client, settlement services, checkout/webhook viewssupport/      staff portal: record updates, manual payments,
              complaint desk, management reports + CSV exports
audit/         AuditLog model, log_action()/describe_changes(), trail view
news/          Article model, teaser paywall views, fetch_news RSS importer
templates/     server-rendered HTML (Bootstrap)
static/        vendored vendor libs, app.css design system, app.js
```
