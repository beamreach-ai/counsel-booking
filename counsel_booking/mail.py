"""Emails and calendar invites. No email carries the intake answers: only the time, the video link and the
booking's own link. Set the SMTP host to "outbox" to write .eml files into the data folder instead of sending."""
from __future__ import annotations

import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from zoneinfo import ZoneInfo

from . import config, store


def when(dt: datetime, tz: str) -> str:
    z = ZoneInfo(tz or "UTC")
    loc = dt.astimezone(z)
    return f"{loc:%A, %-d %B %Y at %H:%M} ({tz or 'UTC'})"


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics(b: dict, etype: dict, host: dict, firm: str, method: str = "REQUEST", seq: int = 0) -> str:
    """RFC 5545 invite. The UID matches the calendar event's, so the invitee's calendar and the host's agree."""
    st = lambda s: store.parse(s).strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
    lines = ["BEGIN:VCALENDAR", "PRODID:-//Counsel Booking//EN", "VERSION:2.0", "CALSCALE:GREGORIAN", f"METHOD:{method}",
             "BEGIN:VEVENT", f"UID:{b['ical_uid'] or b['ref'].lower() + '@counsel-booking'}", f"SEQUENCE:{seq}",
             f"DTSTAMP:{store.now().strftime('%Y%m%dT%H%M%SZ')}", f"DTSTART:{st(b['start'])}", f"DTEND:{st(b['end'])}",
             f"SUMMARY:{_esc(etype['title'] + ' with ' + firm)}",
             f"ORGANIZER;CN={_esc(host['name'])}:mailto:{host['email']}",
             f"ATTENDEE;CN={_esc(b['name'])};ROLE=REQ-PARTICIPANT;PARTSTAT=ACCEPTED;RSVP=FALSE:mailto:{b['email']}"]
    if b.get("meet"):
        lines += [f"LOCATION:{_esc(b['meet'])}", f"URL:{b['meet']}"]
    lines += [f"DESCRIPTION:{_esc(('Video: ' + b['meet'] + chr(10)) if b.get('meet') else '')}"
              f"{_esc('Change or cancel: ' + manage_link(b))}",
              "STATUS:" + ("CANCELLED" if method == "CANCEL" else "CONFIRMED"), "END:VEVENT", "END:VCALENDAR"]
    # fold long lines at 75 octets as the standard asks
    out = []
    for ln in lines:
        while len(ln.encode()) > 75:
            cut = 75
            while len(ln[:cut].encode()) > 75:
                cut -= 1
            out.append(ln[:cut]); ln = " " + ln[cut:]
        out.append(ln)
    return "\r\n".join(out) + "\r\n"


def manage_link(b: dict) -> str:
    return store.settings()["public_url"].rstrip("/") + "/b/" + b["token"]


def send(to: str, subject: str, text: str, invite: str | None = None, method: str = "REQUEST", reply_to: str = ""):
    s = store.settings()
    msg = EmailMessage()
    msg["From"] = formataddr((s["firm_name"], s["from_email"] or "booking@localhost"))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=(s["from_email"].split("@")[-1] or "localhost"))
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(text)
    if invite:
        msg.add_attachment(invite.encode(), maintype="text", subtype="calendar", filename="invite.ics",
                           params={"method": method})
    host = s["smtp_host"]
    if not host:
        config.log("mail not sent", to=to, subject=subject, reason="no mail server in Settings")
        return False
    if host == "outbox":
        out = config.home() / "outbox"; out.mkdir(exist_ok=True)
        (out / f"{store.now():%Y%m%d-%H%M%S}-{to.split('@')[0]}-{subject[:30].replace(' ', '_').replace('/', '-')}.eml").write_bytes(bytes(msg))
        return True
    port = int(s["smtp_port"] or 587)
    pw = config.decrypt(s["smtp_password"]) if s["smtp_password"] else ""
    ctx = ssl.create_default_context()
    if s["smtp_tls"] == "ssl":
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as m:
            if s["smtp_user"]:
                m.login(s["smtp_user"], pw)
            m.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as m:
            m.starttls(context=ctx)
            if s["smtp_user"]:
                m.login(s["smtp_user"], pw)
            m.send_message(msg)
    return True


# ── the messages ──
def _sig(s):
    return f"\n\n{s['firm_name']}"


def to_invitee(kind: str, b: dict, etype: dict, host: dict):
    s = store.settings()
    t = when(store.parse(b["start"]), b["tz"] or host["tz"])
    link = manage_link(b)
    reply = host["email"]
    if kind == "pending":
        send(b["email"], f"Request received: {etype['title']}, {t}",
             f"Dear {b['name']},\n\nWe have received your request for {etype['title'].lower()} on {t}. The time is held for you. "
             f"We first check that we can act for you, and will confirm by email.\n\nTo cancel the request: {link}" + _sig(s), reply_to=reply)
    elif kind == "confirmed":
        video = f"\nVideo link: {b['meet']}" if b.get("meet") else ""
        send(b["email"], f"Confirmed: {etype['title']}, {t}",
             f"Dear {b['name']},\n\nYour {etype['title'].lower()} is confirmed for {t}.{video}\n\nTo change or cancel: {link}" + _sig(s),
             invite=ics(b, etype, host, s["firm_name"], seq=b.get("seq", 0)), reply_to=reply)
    elif kind == "declined":
        send(b["email"], f"About your request for {t}", f"Dear {b['name']},\n\n{s['decline_message']}" + _sig(s), reply_to=reply)
    elif kind == "cancelled":
        send(b["email"], f"Cancelled: {etype['title']}, {t}",
             f"Dear {b['name']},\n\nYour {etype['title'].lower()} on {t} is cancelled. To book another time: "
             f"{s['public_url'].rstrip('/')}/{etype['slug']}" + _sig(s),
             invite=ics(b, etype, host, s["firm_name"], "CANCEL", b.get("seq", 0) + 1) if b.get("decided") else None, method="CANCEL", reply_to=reply)
    elif kind == "reminder":
        video = f"\nVideo link: {b['meet']}" if b.get("meet") else ""
        send(b["email"], f"Reminder: {etype['title']}, {t}",
             f"Dear {b['name']},\n\nA reminder of your {etype['title'].lower()} on {t}.{video}\n\nTo change or cancel: {link}" + _sig(s), reply_to=reply)


def to_firm(kind: str, b: dict, etype: dict, host: dict, admin_link: str):
    """Tells the firm something happened. The answers stay in the app: the email has a link, not the content."""
    s = store.settings()
    to = s["notify_email"] or host["email"]
    t = when(store.parse(b["start"]), host["tz"])
    what = {"pending": "New request to confirm", "confirmed": "New booking", "cancelled": "Cancelled by the client",
            "rescheduled": "Moved by the client"}[kind]
    send(to, f"{what}: {etype['title']}, {t}",
         f"{what}: {etype['title']} on {t}, reference {b['ref']}.\n\nOpen it on the firm's computer: {admin_link}\n\n"
         "(The answers and names are in the app, not in this email.)")
