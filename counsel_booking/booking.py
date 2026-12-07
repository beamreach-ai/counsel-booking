"""What happens to a booking: free times, booking (with a re-check at the last moment), confirm, decline, cancel,
reschedule, reminders, retention and the webhook. The web layer only calls these."""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import calendars, config, mail, store
from .slots import Rules, free_slots, slot_is_free


class BookingError(Exception):
    pass


def admin_link(b: dict) -> str:
    host, port = config.admin_addr()
    return f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/bookings/{b['id']}"


def _busy(host: dict, since: datetime, until: datetime, exclude_id=None):
    return calendars.busy(host, since, until) + store.busy_for_host(host["id"], since, until, exclude_id)


def _per_day(host: dict, since, until, exclude_id=None):
    z = ZoneInfo(host["tz"])
    counts: dict = {}
    for b in store.bookings(status=store.LIVE, since=since, until=until):
        if b["host_id"] == host["id"] and b["id"] != exclude_id:
            d = store.parse(b["start"]).astimezone(z).date()
            counts[d] = counts.get(d, 0) + 1
    return counts


def available(etype: dict, start=None, days: int = 14, exclude_id=None) -> list[datetime]:
    host = store.host(etype["host_id"])
    rules = Rules.from_dict({**etype["rules"], "tz": host["tz"]})
    now = store.now()
    since, until = now, now + timedelta(days=rules.horizon_days + 2)
    return free_slots(rules, _busy(host, since, until, exclude_id), now, _per_day(host, since, until, exclude_id), start=start, days=days)


def book(etype: dict, start: datetime, *, name: str, email: str, tz: str, names: str, answers: dict) -> dict:
    host = store.host(etype["host_id"])
    rules = Rules.from_dict({**etype["rules"], "tz": host["tz"]})
    end = start + timedelta(minutes=rules.duration)

    def still_free():
        return _still_free(rules, host, start, end)

    status = "confirmed" if etype["confirm"] == "instant" else "pending"
    b = store.create_booking(type_id=etype["id"], host_id=host["id"], start=start, end=end, status=status, name=name,
                             email=email, tz=tz, names=names, answers=answers, check=still_free)
    if not b:
        raise BookingError("That time was just taken. Please pick another.")
    config.log("booked", ref=b["ref"], type=etype["slug"], start=b["start"], status=status)
    if status == "confirmed":
        b = _confirm(b, etype, host)
    else:
        mail.to_invitee("pending", b, etype, host)
        mail.to_firm("pending", b, etype, host, admin_link(b))
        webhook("booking.requested", b, etype)
    return b


def _still_free(rules, host, start, end, exclude=None):
    now = store.now()
    since, until = start - timedelta(days=1), end + timedelta(days=1)
    return slot_is_free(rules, start, _busy(host, since, until, exclude), now, _per_day(host, since, until, exclude))


def reschedule(b: dict, start: datetime) -> dict:
    """Moves the same booking: same reference, same calendar event, same invite with a higher sequence number, so
    the client's calendar updates the entry instead of keeping the old one."""
    if b["status"] not in store.LIVE:
        raise BookingError("This booking is no longer active.")
    etype, host = store.type_by_id(b["type_id"]), store.host(b["host_id"])
    rules = Rules.from_dict({**etype["rules"], "tz": host["tz"]})
    end = start + timedelta(minutes=rules.duration)
    old = b["start"]
    moved = store.move_booking(b["id"], start, end, check=lambda: _still_free(rules, host, start, end, exclude=b["id"]))
    if not moved:
        raise BookingError("That time was just taken. Please pick another.")
    b = moved
    if b["status"] == "confirmed":
        calendars.move_event(host, b["event_id"], b["start"], b["end"])
        mail.to_invitee("confirmed", b, etype, host)
    else:
        mail.to_invitee("pending", b, etype, host)
    webhook("booking.rescheduled", b, etype)
    mail.to_firm("rescheduled", b, etype, host, admin_link(b))
    config.log("rescheduled", ref=b["ref"], before=old, after=b["start"])
    return b


def _confirm(b, etype, host):
    ev = calendars.create_event(host, etype, b, admin_link(b))
    b = store.update_booking(b["id"], status="confirmed", decided=store.iso(store.now()), event_id=ev["id"],
                             ical_uid=ev["ical_uid"], meet=ev["meet"])
    mail.to_invitee("confirmed", b, etype, host)
    if etype["confirm"] == "instant":
        mail.to_firm("confirmed", b, etype, host, admin_link(b))
    webhook("booking.confirmed", b, etype)
    return b


def confirm(b: dict) -> dict:
    if b["status"] != "pending":
        raise BookingError("Only a pending request can be confirmed.")
    etype, host = store.type_by_id(b["type_id"]), store.host(b["host_id"])
    b = _confirm(b, etype, host)
    config.log("confirmed", ref=b["ref"])
    return b


def decline(b: dict) -> dict:
    if b["status"] != "pending":
        raise BookingError("Only a pending request can be declined.")
    etype, host = store.type_by_id(b["type_id"]), store.host(b["host_id"])
    b = store.update_booking(b["id"], status="declined", decided=store.iso(store.now()))
    mail.to_invitee("declined", b, etype, host)
    webhook("booking.declined", b, etype)
    config.log("declined", ref=b["ref"])
    return b


def cancel(b: dict, by: str, quiet=False, reason="") -> dict:
    if b["status"] not in store.LIVE:
        raise BookingError("This booking is no longer active.")
    etype, host = store.type_by_id(b["type_id"]), store.host(b["host_id"])
    calendars.delete_event(host, b["event_id"])
    was_confirmed = b["status"] == "confirmed"
    b = store.update_booking(b["id"], status="cancelled", decided=b["decided"] or store.iso(store.now()))
    if not quiet:
        mail.to_invitee("cancelled", b if was_confirmed else {**b, "decided": None}, etype, host)
    if by == "client":
        mail.to_firm("cancelled", b, etype, host, admin_link(b))
    webhook("booking.cancelled", b, etype)
    config.log("cancelled", ref=b["ref"], by=by, **({"reason": reason} if reason else {}))
    return b


def delete(b: dict, by="firm"):
    if b["status"] in store.LIVE:
        cancel(b, by=by, quiet=True, reason="deleted")
    store.delete_booking(b["id"])
    config.log("deleted", ref=b["ref"], by=by)


# ── the webhook: a signed JSON post the firm's own automation can use (Zapier, Make, a Clio connector) ──
def payload(b: dict, etype: dict) -> dict:
    return {"ref": b["ref"], "status": b["status"], "event_type": etype["slug"], "start": b["start"], "end": b["end"],
            "name": b["name"], "email": b["email"], "time_zone": b["tz"], "other_parties": b["names"],
            "answers": b["answers"], "video": b["meet"]}


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def webhook(event: str, b: dict, etype: dict):
    s = store.settings()
    if not s["webhook_url"]:
        return
    body = json.dumps({"event": event, "booking": payload(b, etype)}).encode()
    try:
        r = httpx.post(s["webhook_url"], content=body, timeout=15,
                       headers={"Content-Type": "application/json", "X-Counsel-Booking-Signature": sign(body, s["webhook_secret"])})
        config.log("webhook", ref=b["ref"], what=event, status=r.status_code)
    except httpx.HTTPError as e:
        config.log("webhook failed", ref=b["ref"], what=event, error=str(e)[:200])


# ── once a minute: reminders, requests left too long, retention ──
def tick(now: datetime | None = None):
    now = now or store.now()
    s = store.settings()
    mins = sorted({int(x) for x in s["reminders"].replace(" ", "").split(",") if x.strip().isdigit()}, reverse=True)
    for b in store.bookings(status=("confirmed",), since=now, until=now + timedelta(minutes=(mins[0] if mins else 0) + 1)):
        start = store.parse(b["start"])
        for m in mins:
            if m not in b["reminders"] and now >= start - timedelta(minutes=m) and now < start:
                etype, host = store.type_by_id(b["type_id"]), store.host(b["host_id"])
                mail.to_invitee("reminder", b, etype, host)
                b = store.update_booking(b["id"], reminders=b["reminders"] + [m])
                config.log("reminder sent", ref=b["ref"], minutes_before=m)
                break
    # a request nobody confirmed before its time is declined, so the client is not left waiting
    for b in store.bookings(status=("pending",), until=now):
        decline(b)
    wiped, gone = store.purge(int(s["retain_declined_days"] or 30), int(s["retain_months"] or 0))
    if wiped:
        config.log("answers deleted (retention)", refs=wiped)
    if gone:
        config.log("bookings deleted (retention)", refs=gone)


def run_worker(stop: threading.Event):
    while not stop.wait(60):
        try:
            tick()
        except Exception as e:      # keep the worker alive; the error is in the log
            config.log("worker error", error=str(e)[:300])
