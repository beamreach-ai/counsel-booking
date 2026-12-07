# Counsel Booking

Consultation booking for law firms, on a server the firm runs.

A prospective client picks a time from your Google Calendar's free slots, in their own time zone, and leaves a
name, an email and the names of the other people involved. Nothing reaches your calendar until someone at the firm
has run a conflict check and pressed Confirm. Then the client gets a calendar invite with a Google Meet link.

The calendar event and every email carry the client's name and a link, never the answers they typed. The answers
stay in one SQLite file on your server.

It is free and open source (Apache 2.0). It is not a product with a support line: read "What it does not do" first.

## Why run this yourself

A booking form on a law firm's website is often the first time a prospective client tells the firm about their
matter. Under Rule 1.18 (ABA Model Rule 1.18 and the state rules based on it, such as
[North Carolina's](https://www.ncbar.gov/for-lawyers/ethics/rules-of-professional-conduct/rule-118-duties-to-prospective-client/)), that person can be a
prospective client, and what they tell you is protected even if you never take the matter. The rule's comments also
tell a lawyer to collect only what is needed to decide whether to take the matter.

Hosted schedulers are built for sales calls, so they work the other way:

- Calendly's [customer terms](https://calendly.com/legal/customer-terms-conditions) have the customer promise that
  its data contains no HIPAA-covered health information, and its
  [reminder emails](https://calendly.com/help/how-to-customize-emails-and-texts-for-automations) can include the
  invitee's answers.
- Acuity's account is
  [HIPAA-enabled only once a separate BAA is signed](https://help.acuityscheduling.com/hc/en-us/articles/16689567523597)
  for that account.
- Cal.com's open-source code now lives on as [Cal.diy](https://github.com/calcom/cal.diy), whose README says it is
  "strictly recommended for personal, non-production use".

This tool does one job: it books a first consultation in a way that suits a conflict check. It is not a sales funnel.

## What it does

- **Free times from Google Calendar.** Working hours are set in the host's own time zone and stay correct across
  daylight-saving changes. Buffers before and after, minimum notice, how far ahead people can book, a daily maximum,
  and date overrides for holidays or extra hours.
- **Hold, then confirm.** For a first consultation the time is held, and the client is told the firm will confirm.
  The firm sees the request with the names of the other parties, runs its conflict check, and confirms or declines.
  Only a confirmed booking creates a calendar event and a Meet link. A request nobody confirms is declined
  automatically once its time has passed.
- **Instant booking** for event types where no check is needed, such as follow-ups with existing clients.
- **Nothing private in calendars or email.** The event says "Consultation: Maria Garcia" and links to the admin
  page. Emails say when and where. Answers and other-party names never leave the server.
- **The client manages their own booking** through a signed link: move it (the invite keeps its reference and is
  updated in place) or cancel it.
- **Reminders** by email (by default a day and an hour before), with the invite attached.
- **Retention.** Answers to declined requests are wiped after 30 days and bookings are deleted after 12 months.
  Both can be changed. An activity log records what happened and when.
- **A webhook** (signed with HMAC-SHA256) and a **CSV export** so you can move bookings into your case-management
  system. A Clio connector is planned for v1.1.
- **Spam protection:** a hidden field, rate limits per address and per email, and optional
  [Cloudflare Turnstile](https://developers.cloudflare.com/turnstile/).
- **Embed** a booking page on your site with one line:

      <script src="https://book.example.com/static/embed.js" data-type="first-consultation"></script>

- **Checks page** that tests the calendar connection, the public address, that the admin pages cannot be reached
  from it, and SPF/DMARC for your sending domain, and can send a test email.

## What it does not do

- Microsoft 365 / Outlook calendars are not supported yet (planned for v1.1). Google Calendar only.
- No payments, no round-robin across a team, no SMS reminders, no Zoom or Teams links (Meet only).
- It does not run a conflict check. It collects the names you need to run one in your own system.
- It does not write into Clio, MyCase or anything else. Use the webhook or the CSV.
- There are no admin logins. The admin pages are for the computer the server runs on (see below).
- It is not legal advice, and neither is this page. Whether your intake wording is enough is for you and your bar.

## How it is built

One Python process: [FastAPI](https://fastapi.tiangolo.com/), [Jinja2](https://jinja.palletsprojects.com/) and
SQLite, with no JavaScript build step. It runs two web servers:

| Listener | Default | What is on it |
|---|---|---|
| Public | `0.0.0.0:8740` | Booking pages, the client's own booking page, free times, the embed script. Nothing else. |
| Admin | `127.0.0.1:8741` | Everything the firm does: requests, bookings, event types, hosts, settings, checks, log. |

The admin server refuses any request whose `Host` header is not `127.0.0.1` or `localhost` (or a name you list in
`COUNSEL_BOOKING_ADMIN_HOSTS`), checks the `Origin` of every form post, and requires a token on every form. Put a
tunnel or proxy in front of the public port only.

Data lives in one folder (`COUNSEL_BOOKING_HOME`, default `~/CounselBooking`, `/data` in Docker): the SQLite file,
the activity log, and two key files. The Google refresh token and SMTP password are encrypted with one of those keys.
Back up the folder, and keep it off cloud-synced drives.

## Install

### Docker (recommended for a server)

    git clone https://github.com/beamreach-ai/counsel-booking
    cd counsel-booking
    docker compose up -d

Booking pages are now on <http://127.0.0.1:8740> and the admin on <http://127.0.0.1:8741>, both on this machine only.
Data is kept in the `booking-data` volume.

To try it without a calendar: `docker compose exec booking python -m counsel_booking demo` adds a sample host and two
event types, and sends mail to an `outbox` folder instead of a mail server.

### Without Docker

Python 3.11 or later:

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python -m counsel_booking            # run
    .venv/bin/python -m counsel_booking check      # print the setup checks

## Set up

Work through the admin pages in this order. [CHECKLIST.md](CHECKLIST.md) covers the decisions behind each step.

### 1. Settings

Firm name, the public address (for example `https://book.example.com`), the address emails come from, and where
the firm's notifications go. Edit the notice shown above the questions and the message sent when a request is
declined.

### 2. Email

Any SMTP server works: Google Workspace, Microsoft 365, or a sending service. Enter host, port, user and password in
Settings, then send a test email from **Checks**. For mail to arrive, the sending domain needs SPF, DKIM and DMARC;
**Checks** looks up SPF and DMARC for you, and tells you how to confirm DKIM.

With Google Workspace, either create an [app password](https://support.google.com/accounts/answer/185833) for the
sending account (`smtp.gmail.com`, port 587, STARTTLS) or use the
[SMTP relay service](https://support.google.com/a/answer/2956491).

### 3. Google Calendar

You create your own Google OAuth client, so the calendar connection belongs to your firm and not to anyone else.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project (or choose one) and enable the
   **Google Calendar API**.
2. **OAuth consent screen**: if your firm uses Google Workspace, choose user type **Internal**. Then only your own
   accounts can connect and Google does not need to review the app. (With **External** in "Testing" mode, Google
   expires the connection every 7 days.)
3. Add these two scopes:
   - `https://www.googleapis.com/auth/calendar.freebusy`: see when you are busy, without seeing what the events are.
   - `https://www.googleapis.com/auth/calendar.events.owned`: create, move and delete events on calendars you own.
     Google's wording for this permission covers seeing those events too; Counsel Booking only ever calls it on the
     events it created itself.
4. **Credentials → Create credentials → OAuth client ID**, application type **Desktop app**. Copy the client ID and
   secret into Settings.
5. In **Hosts**, add each lawyer who takes bookings and press **Connect Google Calendar**. Do this in a browser on
   the server itself, or through an SSH tunnel (next section): Google sends you back to `http://127.0.0.1:8741`.

To find free times it uses the free/busy query, which returns busy periods only: no titles, no attendees.

### 4. Event types

Each event type has its own link (`/first-consultation`), duration, working hours, buffers, notice, questions, and
mode: **hold** (the firm confirms) or **instant**. Ask as little as you can. The "who else is involved" field is
there for your conflict check, and it is on by default.

### 5. Go public

Point a hostname at the public port and nowhere else. With a [Cloudflare
Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/), create a tunnel in the
dashboard, put its token in `.env` as `TUNNEL_TOKEN=…`, set the public hostname's service to `http://booking:8740`,
and run:

    docker compose --profile tunnel up -d

The public server takes the visitor's address from Cloudflare's `CF-Connecting-IP` header for rate limiting. If you
use a different proxy, make sure the public port is reachable only through it.

### Using the admin pages from another computer

Keep the admin port closed and use an SSH tunnel:

    ssh -L 8741:127.0.0.1:8741 you@your-server

then open <http://127.0.0.1:8741> on your laptop. If you reach the server by another private name (for example over
Tailscale), you can add that name to `COUNSEL_BOOKING_ADMIN_HOSTS` instead, but connect Google Calendar through the
SSH tunnel, because Google only returns to `127.0.0.1`.

## Webhook

Set a URL and a secret in Settings. On every change Counsel Booking sends a POST:

    {"event": "booking.confirmed",
     "booking": {"ref": "K7Q2MX", "status": "confirmed", "event_type": "first-consultation",
                 "start": "2027-01-12T15:00:00Z", "end": "2027-01-12T15:30:00Z", "name": "…", "email": "…",
                 "time_zone": "America/New_York", "other_parties": "…", "answers": {"q1": "…"}, "video": "https://meet.google.com/…"}}

Events: `booking.requested`, `booking.confirmed`, `booking.declined`, `booking.rescheduled`, `booking.cancelled`.
The header `X-Counsel-Booking-Signature: sha256=<hex>` is an HMAC-SHA256 of the raw body with your secret; check it
before trusting the body. The webhook does carry the answers, so send it only to a system that may hold them.

## Tests

    .venv/bin/python -m unittest discover -s tests

The tests cover daylight-saving changes in both directions, buffers and limits, two people booking the same time at
once, hold and confirm, rescheduling, retention, the webhook signature, that the admin pages are absent from the
public server, and that the answers never appear in an email or invite.

## Licence

Apache 2.0. See [LICENSE](LICENSE).

Made by [Yura](https://yura.works/) as part of "Run your own": open-source tools for law firms that would rather
not hand client data to another vendor.
