# HolidayGiftExchange

A private, family-run holiday gift exchange website. Public source code does **not**
mean public family data: every family page requires sign-in, and account creation
requires an organizer-issued invitation.

## What it does

- Family accounts with single-use, seven-day invitation links. Organizers manage
  the family; members manage their own wish lists and see only their own published
  recipient. Organizers can review all assignments and wish lists.
- Multiple Amazon, Elfster, or other HTTP(S) wish-list links per person. The site
  does not scrape lists, connect to shopping accounts, or purchase gifts.
- Directional parent/child relationships and symmetric partner/sibling
  relationships. Rules can exclude parents buying for their own children, the
  reverse direction, partners, siblings, or specific giver/recipient pairs.
- Exact one-to-one draws: everyone participating gives once and receives once,
  never to themselves. Impossible configurations produce an explicit error;
  rules are never silently relaxed.
- Year-specific participation. Skipping or rejoining automatically generates a
  replacement **draft**, hides old recipient views, and requires organizer
  approval before revealing new recipients. Changes that make a draw impossible
  are still saved and logged, with no active assignments until resolved.
- Repeat avoidance defaults to the previous calendar year. The organizer can
  explicitly choose a longer window or zero to allow repeats. Every published
  revision in that window counts, including recipients revealed before a redraw;
  unpublished drafts never count.
- Retained draw revisions with name/rule/history-window snapshots and an
  organizer-only, paginated audit log of participation, configuration, invitations,
  drafts, approvals, and other application changes.
- Closing a year permanently freezes its participation and final assignments.
  Family rule changes affect only open years.

Each deployment serves **one family**. PostgreSQL is recommended for production;
SQLite is provided for single-process local development. Django provides
authentication, password validation, CSRF protection, and database migrations.
The interface is responsive and uses no third-party scripts or fonts.

## Run locally

Requires Python 3.12 or newer.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export DJANGO_DEBUG=True
python manage.py migrate
python manage.py create_organizer --username organizer --name "Your display name" --family "Our family"
python manage.py runserver
```

Open <http://127.0.0.1:8000> and sign in with the organizer account you created.
The command prompts for a password; do not pass passwords as command-line
arguments or commit them. Local SQLite data is ignored by Git.

### Set up your exchange

1. Add family members and send their generated invitation links privately. A
   person may participate before accepting an invite, but needs an account to
   view their recipient and add wish lists. For children without accounts, an
   organizer can share the assignment privately with a guardian.
2. Record relationships, then add exclusion rules. Recording a relationship
   alone does not create an exclusion. Parent rules are directional; add the
   child-to-parent rule separately if desired.
3. Start a year, adjust participants and the repeat-history window, and review
   the generated draft. Approve and publish to reveal each member's recipient.
4. If someone skips, review and publish the automatically generated replacement.
   The site cannot make someone forget a recipient they previously saw; coordinate
   changes with your family if gifts have already been purchased.
5. Close and freeze the year when finished. Create years in chronological order
   and close earlier years first. Publishing an earlier open year redraws later
   open years whose repeat-history windows include it.

New family members automatically participate in all open years and trigger fresh
drafts. Remove them from individual years using **Skip** if necessary. Relationship
and rule additions/removals likewise require fresh approval for all open years.
Redraws randomize eligible choices and prefer existing pairings where possible,
but do not guarantee the minimum number of changed assignments or a statistically
uniform draw.

## Host privately

Provision a private PostgreSQL database and a Python web service. Configure
environment variables using `.env.example` as a reference; the app does **not**
automatically load `.env` files.

| Variable | Production value |
| --- | --- |
| `DJANGO_SECRET_KEY` | A unique, long random secret from your host's secret store |
| `DJANGO_DEBUG` | `False` |
| `DATABASE_URL` | Private PostgreSQL connection URL; use TLS as required by your provider |
| `DJANGO_ALLOWED_HOSTS` | Your exact hostname(s), comma-separated |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Your HTTPS origin(s), comma-separated |
| `DJANGO_SECURE_SSL_REDIRECT` | `True` (default) |
| `DJANGO_TRUST_PROXY` | `True` only behind a trusted proxy that strips client-supplied `X-Forwarded-Proto` |

Use HTTPS. Secure cookies and HTTPS redirects are enabled outside development;
configure the trusted proxy setting correctly to avoid redirect loops on hosting
platforms that terminate TLS upstream.

```sh
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py check --deploy --fail-level WARNING
python manage.py create_organizer --username organizer --name "Your display name"
gunicorn holiday.wsgi:application --bind 0.0.0.0:8000
```

Run `create_organizer` once via a private operator console, not on every deploy.
Static assets are served by WhiteNoise. Put login/invitation rate limiting at the
trusted reverse proxy or host: Django's built-in login does not rate-limit
password attempts. No email delivery, notifications, public registration, or
email-based password recovery is configured. An operator can reset passwords
with `python manage.py changepassword USERNAME`.

Grant an existing family account organizer access with:

```sh
python manage.py set_organizer USERNAME
python manage.py set_organizer USERNAME --revoke
```

The last organizer cannot be revoked. Organizer access is separate from Django
staff/superuser status. These operator changes are audit-logged.

All application writes serialize on a family database row to keep redraws,
participation, and approvals consistent; PostgreSQL provides the row locking
needed for concurrent workers. Do not use SQLite for a multi-worker deployment.
Audit events are retained and have no edit/delete web endpoints, but are **not**
a tamper-proof ledger against a database operator. Back up the database and
restrict operator access. Keep databases, invitation links, family information,
and credentials out of this public repository and public issues.

## Development

```sh
DJANGO_DEBUG=True python manage.py test
DJANGO_DEBUG=True python manage.py makemigrations --check --dry-run
```

The tests cover the matching algorithm against exhaustive/randomized permutation
oracles, relationship exclusions, repeat history, skipped years, immutable closed
years, stale approval rejection, account invitations, authorization, CSRF,
wish-list ownership, and audit pagination. GitHub Actions runs them on PostgreSQL.

Dependencies are bounded in `requirements.txt`; review and update them regularly,
especially Django security releases. This repository includes an MIT license.
