"""SQLite storage: hosts, event types, bookings, settings. One file in the data folder; back it up with the folder."""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import config

UTC = timezone.utc
_lock = threading.RLock()

SCHEMA = """
create table if not exists hosts (
  id integer primary key, name text not null, email text not null, tz text not null,
  calendar text not null default 'none', calendar_id text not null default 'primary', token text not null default '');
create table if not exists event_types (
  id integer primary key, slug text unique not null, host_id integer not null references hosts(id),
  title text not null, description text not null default '', rules text not null default '{}',
  confirm text not null default 'instant', questions text not null default '[]',
  ask_names integer not null default 1, video text not null default 'meet', video_link text not null default '',
  active integer not null default 1);
create table if not exists bookings (
  id integer primary key, ref text unique not null, token text unique not null, type_id integer not null,
  host_id integer not null, start text not null, end text not null, status text not null,
  name text not null, email text not null, tz text not null default '', names text not null default '',
  answers text not null default '{}', created text not null, decided text, event_id text not null default '',
  ical_uid text not null default '', meet text not null default '', reminders text not null default '[]',
  seq integer not null default 0, note text not null default '');
create index if not exists bookings_start on bookings(start);
create table if not exists settings (key text primary key, value text not null);
"""

DEFAULTS = {
    "firm_name": "Our firm", "public_url": "http://127.0.0.1:8740", "from_email": "", "notify_email": "",
    "smtp_host": "", "smtp_port": "587", "smtp_user": "", "smtp_password": "", "smtp_tls": "starttls",
    "reminders": "1440,60", "retain_declined_days": "30", "retain_months": "12",
    "webhook_url": "", "webhook_secret": "", "google_client_id": "", "google_client_secret": "", "turnstile_site": "", "turnstile_secret": "",
    "form_notice": "Please do not include confidential details about your matter yet. We first check that we can "
                   "act for you (a conflict check); we will ask about your matter after that.",
    "decline_message": "Thank you for your request. We are not able to meet about this matter. "
                       "This is not a judgement about your matter; please consider contacting another firm.",
}


def now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


@contextmanager
def db():
    with _lock:
        con = sqlite3.connect(config.home() / "booking.sqlite3")
        con.row_factory = sqlite3.Row
        con.execute("pragma foreign_keys = on")
        try:
            yield con
            con.commit()
        finally:
            con.close()


def init():
    config.home().mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.executescript(SCHEMA)


# ── settings ──
def settings() -> dict:
    with db() as c:
        rows = dict(c.execute("select key, value from settings").fetchall())
    return {**DEFAULTS, **rows}


def set_settings(**kv):
    with db() as c:
        for k, v in kv.items():
            if k not in DEFAULTS:
                raise KeyError(k)
            c.execute("insert into settings(key, value) values(?, ?) on conflict(key) do update set value = excluded.value", (k, str(v)))


# ── hosts and event types ──
def hosts():
    with db() as c:
        return [dict(r) for r in c.execute("select * from hosts order by id")]


def host(hid):
    with db() as c:
        r = c.execute("select * from hosts where id = ?", (hid,)).fetchone()
    return dict(r) if r else None


def save_host(name, email, tz, hid=None, **extra):
    with db() as c:
        if hid:
            c.execute("update hosts set name = ?, email = ?, tz = ? where id = ?", (name, email, tz, hid))
        else:
            hid = c.execute("insert into hosts(name, email, tz) values(?, ?, ?)", (name, email, tz)).lastrowid
        for k, v in extra.items():
            if k in ("calendar", "calendar_id", "token"):
                c.execute(f"update hosts set {k} = ? where id = ?", (v, hid))
    return hid


def _type(r):
    d = dict(r)
    d["rules"] = json.loads(d["rules"])
    d["questions"] = json.loads(d["questions"])
    return d


def types(active_only=False):
    with db() as c:
        q = "select * from event_types" + (" where active = 1" if active_only else "") + " order by id"
        return [_type(r) for r in c.execute(q)]


def type_by_slug(slug):
    with db() as c:
        r = c.execute("select * from event_types where slug = ?", (slug,)).fetchone()
    return _type(r) if r else None


def type_by_id(tid):
    with db() as c:
        r = c.execute("select * from event_types where id = ?", (tid,)).fetchone()
    return _type(r) if r else None


def save_type(slug, host_id, title, rules, confirm="instant", questions=(), description="", ask_names=True,
              video="meet", video_link="", active=True, tid=None):
    vals = (slug, host_id, title, description, json.dumps(rules), confirm, json.dumps(list(questions)), int(ask_names),
            video, video_link, int(active))
    with db() as c:
        if tid:
            c.execute("""update event_types set slug=?, host_id=?, title=?, description=?, rules=?, confirm=?, questions=?,
                         ask_names=?, video=?, video_link=?, active=? where id=?""", vals + (tid,))
        else:
            tid = c.execute("""insert into event_types(slug, host_id, title, description, rules, confirm, questions, ask_names,
                               video, video_link, active) values(?,?,?,?,?,?,?,?,?,?,?)""", vals).lastrowid
    return tid


# ── bookings ──
LIVE = ("pending", "confirmed")


def _booking(r):
    d = dict(r)
    d["answers"] = json.loads(d["answers"])
    d["reminders"] = json.loads(d["reminders"])
    return d


def booking(bid=None, token=None, ref=None):
    with db() as c:
        if bid is not None:
            r = c.execute("select * from bookings where id = ?", (bid,)).fetchone()
        elif token is not None:
            r = c.execute("select * from bookings where token = ?", (token,)).fetchone()
        else:
            r = c.execute("select * from bookings where ref = ?", (ref,)).fetchone()
    return _booking(r) if r else None


def bookings(status=None, since=None, until=None, limit=500):
    q, a = "select * from bookings where 1=1", []
    if status:
        q += f" and status in ({','.join('?' * len(status))})"; a += list(status)
    if since:
        q += " and end > ?"; a.append(iso(since))
    if until:
        q += " and start < ?"; a.append(iso(until))
    q += " order by start limit ?"; a.append(limit)
    with db() as c:
        return [_booking(r) for r in c.execute(q, a)]


def busy_for_host(host_id, since, until, exclude_id=None):
    """The tool's own pending and confirmed bookings, as busy intervals (they may not be in the calendar yet)."""
    with db() as c:
        rows = c.execute("select id, start, end from bookings where host_id = ? and status in ('pending','confirmed') "
                         "and end > ? and start < ?", (host_id, iso(since), iso(until))).fetchall()
    return [(parse(r["start"]), parse(r["end"])) for r in rows if r["id"] != exclude_id]


def create_booking(*, type_id, host_id, start, end, status, name, email, tz, names, answers, check):
    """Insert inside the lock after check() confirms the slot is still free; returns the booking or None if taken."""
    with _lock:
        if not check():
            return None
        ref = secrets.token_hex(4).upper()
        token = secrets.token_urlsafe(24)
        with db() as c:
            bid = c.execute("""insert into bookings(ref, token, type_id, host_id, start, end, status, name, email, tz, names,
                               answers, created) values(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (ref, token, type_id, host_id, iso(start), iso(end), status, name, email, tz, names,
                             json.dumps(answers), iso(now()))).lastrowid
        return booking(bid)


def move_booking(bid, start, end, check):
    """Moves a booking to a new time if check() still finds it free; bumps the invite's sequence number."""
    with _lock:
        if not check():
            return None
        with db() as c:
            c.execute("update bookings set start = ?, end = ?, seq = seq + 1, reminders = '[]' where id = ?", (iso(start), iso(end), bid))
        return booking(bid)


def update_booking(bid, **kv):
    if "answers" in kv:
        kv["answers"] = json.dumps(kv["answers"])
    if "reminders" in kv:
        kv["reminders"] = json.dumps(kv["reminders"])
    with db() as c:
        for k, v in kv.items():
            c.execute(f"update bookings set {k} = ? where id = ?", (v, bid))
    return booking(bid)


def delete_booking(bid):
    with db() as c:
        c.execute("delete from bookings where id = ?", (bid,))


def purge(declined_days: int, keep_months: int):
    """Retention: answers of declined and cancelled requests, then whole old bookings. Returns what was removed."""
    cut1 = now() - timedelta(days=declined_days)
    cut2 = now() - timedelta(days=30 * keep_months) if keep_months else None
    with db() as c:
        wiped = [r["ref"] for r in c.execute("select ref from bookings where status in ('declined','cancelled') "
                                              "and coalesce(decided, created) < ? and (answers != '{}' or names != '')", (iso(cut1),))]
        c.execute("update bookings set answers = '{}', names = '', note = '' where status in ('declined','cancelled') "
                  "and coalesce(decided, created) < ?", (iso(cut1),))
        gone = []
        if cut2:
            gone = [r["ref"] for r in c.execute("select ref from bookings where end < ?", (iso(cut2),))]
            c.execute("delete from bookings where end < ?", (iso(cut2),))
    return wiped, gone
