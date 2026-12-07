"""Calendar connections. The tool asks the calendar only when the host is busy (free/busy), never what the events are.

Backends: "none" (bookings live only in this app; for trying it out and for tests) and "google".
Microsoft 365 is planned for v1.1.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
import urllib.parse
from datetime import datetime

import httpx

from . import config, store

# The narrowest scopes that allow both jobs: see when the host is busy, and add events to calendars the host owns.
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/calendar.freebusy",
                 "https://www.googleapis.com/auth/calendar.events.owned"]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/calendar/v3"

_access: dict[int, tuple[str, float]] = {}
_pending: dict[str, dict] = {}       # OAuth state -> {host_id, verifier, redirect}


class CalendarError(Exception):
    pass


def google_client():
    s = store.settings()
    cid = s.get("google_client_id", "")
    sec = config.decrypt(s.get("google_client_secret", "")) if s.get("google_client_secret") else ""
    return cid, sec


# ── OAuth (loopback redirect: the admin page runs on this computer, so Google returns to 127.0.0.1) ──
def google_auth_url(host_id: int, redirect: str) -> str:
    cid, _ = google_client()
    if not cid:
        raise CalendarError("Add the Google OAuth client ID and secret in Settings first.")
    state = secrets.token_urlsafe(16)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    _pending[state] = {"host_id": host_id, "verifier": verifier, "redirect": redirect}
    q = {"client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(GOOGLE_SCOPES),
         "access_type": "offline", "prompt": "consent", "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    host = store.host(host_id)
    if host and host["email"]:
        q["login_hint"] = host["email"]
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def google_finish(state: str, code: str) -> int:
    p = _pending.pop(state, None)
    if not p:
        raise CalendarError("This sign-in link expired. Start again from the host's page.")
    cid, sec = google_client()
    r = httpx.post(TOKEN_URL, data={"client_id": cid, "client_secret": sec, "code": code, "grant_type": "authorization_code",
                                    "redirect_uri": p["redirect"], "code_verifier": p["verifier"]}, timeout=20)
    if r.status_code != 200:
        raise CalendarError(f"Google refused the sign-in: {r.text[:300]}")
    tok = r.json()
    granted = set(tok.get("scope", "").split())
    missing = [s for s in GOOGLE_SCOPES if s not in granted]
    if missing:
        raise CalendarError("Google did not grant: " + ", ".join(missing) + ". Tick both boxes on Google's screen.")
    if not tok.get("refresh_token"):
        raise CalendarError("Google returned no refresh token. Remove the app's access in your Google account and connect again.")
    store.save_host(**{k: store.host(p["host_id"])[k] for k in ("name", "email", "tz")}, hid=p["host_id"],
                    calendar="google", token=config.encrypt(tok["refresh_token"]))
    _access[p["host_id"]] = (tok["access_token"], time.time() + tok.get("expires_in", 3600) - 60)
    config.log("calendar connected", host=p["host_id"], calendar="google", scopes=sorted(granted))
    return p["host_id"]


def _token(host: dict) -> str:
    cached = _access.get(host["id"])
    if cached and cached[1] > time.time():
        return cached[0]
    cid, sec = google_client()
    r = httpx.post(TOKEN_URL, data={"client_id": cid, "client_secret": sec, "grant_type": "refresh_token",
                                    "refresh_token": config.decrypt(host["token"])}, timeout=20)
    if r.status_code != 200:
        raise CalendarError(f"The Google connection for {host['name']} no longer works ({r.json().get('error', r.status_code)}). Connect it again.")
    tok = r.json()
    _access[host["id"]] = (tok["access_token"], time.time() + tok.get("expires_in", 3600) - 60)
    return tok["access_token"]


def _google(host, method, path, **kw):
    r = httpx.request(method, API + path, headers={"Authorization": "Bearer " + _token(host)}, timeout=20, **kw)
    if r.status_code >= 400:
        raise CalendarError(f"Google Calendar said {r.status_code}: {r.text[:300]}")
    return r.json() if r.content else {}


# ── what every backend does ──
def busy(host: dict, since: datetime, until: datetime) -> list[tuple[datetime, datetime]]:
    if host["calendar"] == "none":
        return []
    if host["calendar"] == "google":
        cal = host["calendar_id"] or "primary"
        data = _google(host, "POST", "/freeBusy", json={"timeMin": store.iso(since), "timeMax": store.iso(until), "items": [{"id": cal}]})
        info = data["calendars"][cal]
        if info.get("errors"):
            raise CalendarError(f"Google could not read free/busy: {info['errors']}")
        return [(store.parse(b["start"]), store.parse(b["end"])) for b in info.get("busy", [])]
    raise CalendarError("unknown calendar: " + host["calendar"])


def create_event(host: dict, etype: dict, b: dict, admin_link: str) -> dict:
    """The event holds the invitee's name and a link to the booking, never the intake answers."""
    if host["calendar"] == "none":
        return {"id": "", "ical_uid": f"{b['ref'].lower()}@counsel-booking", "meet": etype["video_link"] if etype["video"] == "link" else ""}
    body = {"summary": f"{etype['title']}: {b['name']}",
            "description": f"Booked with Counsel Booking. Details: {admin_link}",
            "start": {"dateTime": b["start"]}, "end": {"dateTime": b["end"]},
            "attendees": [{"email": b["email"], "displayName": b["name"]}],
            "reminders": {"useDefault": True}, "guestsCanInviteOthers": False, "guestsCanSeeOtherGuests": False}
    if etype["video"] == "meet":
        body["conferenceData"] = {"createRequest": {"requestId": b["token"][:32], "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
    elif etype["video"] == "link" and etype["video_link"]:
        body["location"] = etype["video_link"]
    cal = urllib.parse.quote(host["calendar_id"] or "primary")
    ev = _google(host, "POST", f"/calendars/{cal}/events", params={"conferenceDataVersion": 1, "sendUpdates": "none"}, json=body)
    return {"id": ev["id"], "ical_uid": ev.get("iCalUID", ""),
            "meet": ev.get("hangoutLink") or (etype["video_link"] if etype["video"] == "link" else "")}


def delete_event(host: dict, event_id: str):
    if host["calendar"] == "google" and event_id:
        cal = urllib.parse.quote(host["calendar_id"] or "primary")
        try:
            _google(host, "DELETE", f"/calendars/{cal}/events/{event_id}", params={"sendUpdates": "none"})
        except CalendarError as e:
            if "410" not in str(e) and "404" not in str(e):     # already gone is fine
                raise


def move_event(host: dict, event_id: str, start: str, end: str):
    if host["calendar"] == "google" and event_id:
        cal = urllib.parse.quote(host["calendar_id"] or "primary")
        _google(host, "PATCH", f"/calendars/{cal}/events/{event_id}", params={"sendUpdates": "none"},
                json={"start": {"dateTime": start}, "end": {"dateTime": end}})


def check(host: dict) -> tuple[bool, str]:
    """For the checks page: can we read free/busy right now?"""
    if host["calendar"] == "none":
        return False, "No calendar connected: bookings are kept in this app only, and calendar events are not checked."
    try:
        from datetime import timedelta
        n = store.now()
        b = busy(host, n, n + timedelta(days=7))
        return True, f"Google Calendar answers; {len(b)} busy periods in the next 7 days."
    except CalendarError as e:
        return False, str(e)

