"""Two web apps on two listeners.

public  booking pages, the client's own booking page (signed link), free times, embed script. Nothing else.
admin   everything the firm does. Listens on 127.0.0.1 by default and refuses requests whose Host header is not a
        local name (or one listed in COUNSEL_BOOKING_ADMIN_HOSTS), so a web page cannot reach it by DNS tricks.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import os
import re
import time
from collections import defaultdict, deque
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import __version__, booking, calendars, config, mail, store
from .slots import Rules, format_hours, parse_hours

HERE = Path(__file__).parent
env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))
ZONES = sorted(z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "SystemV/", "posix/", "right/")))
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def page(name, **ctx):
    s = store.settings()
    return HTMLResponse(env.get_template(name).render(firm=s["firm_name"], settings=s, version=__version__, **ctx))


SECURITY = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' https://challenges.cloudflare.com; "
                                       "frame-src https://challenges.cloudflare.com; style-src 'self' 'unsafe-inline'; img-src 'self' data:"}


# ═════════════════════════════ public ═════════════════════════════
public = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
public.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

_hits: dict[str, deque] = defaultdict(deque)


def limited(key: str, n: int, seconds: int) -> bool:
    q, t = _hits[key], time.time()
    while q and q[0] < t - seconds:
        q.popleft()
    if len(q) >= n:
        return True
    q.append(t)
    return False


def client_ip(req: Request) -> str:
    # behind Cloudflare Tunnel every request comes from the tunnel; Cloudflare passes the visitor's address
    return req.headers.get("cf-connecting-ip") or (req.client.host if req.client else "?")


@public.middleware("http")
async def public_headers(req: Request, call_next):
    resp = await call_next(req)
    for k, v in SECURITY.items():
        resp.headers.setdefault(k, v)
    if req.url.path.startswith("/b/"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex"
    return resp


@public.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


@public.get("/", response_class=HTMLResponse)
def index():
    return page("index.html", types=store.types(active_only=True))


def _type_or_404(slug):
    t = store.type_by_slug(slug)
    if not t or not t["active"]:
        raise HTTPException(404)
    return t


def _zone(tz):
    return tz if tz in ZONES or tz == "UTC" else "UTC"


def _days(slots, tz):
    z = ZoneInfo(_zone(tz))
    out: dict = {}
    for s in slots:
        loc = s.astimezone(z)
        out.setdefault(loc.date().isoformat(), []).append({"start": store.iso(s), "label": loc.strftime("%H:%M")})
    return [{"date": d, "slots": v} for d, v in out.items()]


def _slots_json(etype, start, days, tz, exclude=None):
    try:
        d0 = date.fromisoformat(start) if start else None
    except ValueError:
        raise HTTPException(400, "bad date")
    try:
        slots = booking.available(etype, start=d0, days=max(1, min(days, 31)), exclude_id=exclude)
    except calendars.CalendarError as e:
        config.log("calendar error", type=etype["slug"], error=str(e)[:200])
        return JSONResponse({"error": "Booking is not available right now. Please try again later or contact the firm."}, 503)
    return {"tz": _zone(tz), "days": _days(slots, tz)}


@public.get("/api/slots/{slug}")
def slots(slug: str, start: str = "", days: int = 14, tz: str = "UTC"):
    return _slots_json(_type_or_404(slug), start, days, tz)


@public.get("/{slug}", response_class=HTMLResponse)
def book_page(slug: str):
    t = _type_or_404(slug)
    host = store.host(t["host_id"])
    return page("book.html", t=t, host=host, zones=ZONES, mode="book", b=None)


def _answers(t, data):
    out, missing = {}, []
    for q in t["questions"]:
        v = str(data.get("answers", {}).get(q["key"], "")).strip()[:2000]
        if q.get("type") == "choice" and v and v not in q.get("options", []):
            raise HTTPException(400, "Choose one of the options.")
        if q.get("required") and not v:
            missing.append(q["label"])
        out[q["key"]] = v
    if missing:
        raise HTTPException(400, "Please answer: " + "; ".join(missing))
    return out


def _turnstile_ok(token, ip):
    s = store.settings()
    if not s["turnstile_secret"]:
        return True
    try:
        r = httpx.post("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                       data={"secret": config.decrypt(s["turnstile_secret"]), "response": token or "", "remoteip": ip}, timeout=10)
        return r.json().get("success", False)
    except httpx.HTTPError:
        return False


@public.post("/api/book/{slug}")
async def book(slug: str, req: Request):
    t = _type_or_404(slug)
    data = await req.json()
    ip = client_ip(req)
    if data.get("website"):                              # the hidden field only robots fill in
        config.log("spam trap", type=slug, ip=ip)
        return {"ok": True, "status": "pending"}         # say nothing useful to a robot
    if limited("ip:" + ip, 10, 3600):
        raise HTTPException(429, "Too many requests from this connection. Please try again in an hour.")
    name, email = str(data.get("name", "")).strip()[:200], str(data.get("email", "")).strip()[:200]
    if not name or not EMAIL.match(email):
        raise HTTPException(400, "Please give your name and a valid email address.")
    if limited("email:" + email.lower(), 3, 86400):
        raise HTTPException(429, "You have made several requests today. The firm will be in touch.")
    if t["ask_names"] and not str(data.get("names", "")).strip():
        raise HTTPException(400, "Please list the other people or companies involved, or write \"none\".")
    if not _turnstile_ok(data.get("turnstile"), ip):
        raise HTTPException(400, "Please complete the check above the button.")
    try:
        start = store.parse(str(data.get("start", "")))
    except ValueError:
        raise HTTPException(400, "Pick a time.")
    try:
        b = booking.book(t, start, name=name, email=email, tz=_zone(str(data.get("tz", "UTC"))),
                         names=str(data.get("names", "")).strip()[:2000], answers=_answers(t, data))
    except booking.BookingError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "status": b["status"], "ref": b["ref"], "manage": "/b/" + b["token"],
            "when": mail.when(store.parse(b["start"]), b["tz"]), "meet": b["meet"]}


def _by_token(token):
    b = store.booking(token=token)
    if not b:
        raise HTTPException(404)
    return b


@public.get("/b/{token}", response_class=HTMLResponse)
def manage(token: str):
    b = _by_token(token)
    t = store.type_by_id(b["type_id"])
    return page("book.html", t=t, host=store.host(b["host_id"]), zones=ZONES, mode="manage", b=b,
                when=mail.when(store.parse(b["start"]), b["tz"]), live=b["status"] in store.LIVE and store.parse(b["start"]) > store.now())


@public.get("/api/b/{token}/slots")
def manage_slots(token: str, start: str = "", days: int = 14, tz: str = "UTC"):
    b = _by_token(token)
    return _slots_json(store.type_by_id(b["type_id"]), start, days, tz, exclude=b["id"])


@public.post("/api/b/{token}/cancel")
def manage_cancel(token: str):
    b = _by_token(token)
    try:
        booking.cancel(b, by="client")
    except booking.BookingError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@public.post("/api/b/{token}/reschedule")
async def manage_reschedule(token: str, req: Request):
    b = _by_token(token)
    if limited("resched:" + token, 5, 86400):
        raise HTTPException(429, "This booking has been moved several times today. Please contact the firm.")
    data = await req.json()
    try:
        b = booking.reschedule(b, store.parse(str(data.get("start", ""))))
    except ValueError:
        raise HTTPException(400, "Pick a time.")
    except booking.BookingError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "when": mail.when(store.parse(b["start"]), b["tz"]), "status": b["status"]}


# ═════════════════════════════ admin ═════════════════════════════
admin = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
admin.mount("/static", StaticFiles(directory=HERE / "static"), name="astatic")
LOCAL = {"127.0.0.1", "localhost", "[::1]"} | {h.strip() for h in os.environ.get("COUNSEL_BOOKING_ADMIN_HOSTS", "").split(",") if h.strip()}


def csrf() -> str:
    return hmac.new(config.secret(), b"admin-form", hashlib.sha256).hexdigest()


@admin.middleware("http")
async def admin_guard(req: Request, call_next):
    host = req.headers.get("host", "").rsplit(":", 1)[0]
    if host not in LOCAL:
        return PlainTextResponse("The admin pages only answer on this computer.", 403)
    if req.method == "POST" and not req.url.path.startswith("/oauth/"):
        origin = req.headers.get("origin")
        if origin and origin.split("://", 1)[-1].rsplit(":", 1)[0] not in LOCAL:
            return PlainTextResponse("Cross-site request refused.", 403)
        form = await req.form()
        if not hmac.compare_digest(str(form.get("csrf", "")), csrf()):
            return PlainTextResponse("This form expired. Go back, reload the page and try again.", 403)
    resp = await call_next(req)
    for k, v in SECURITY.items():
        resp.headers.setdefault(k, v)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def apage(name, **ctx):
    return page(name, csrf=csrf(), problems=problems(), **ctx)


def back(url, msg=""):
    return RedirectResponse(url + (("&" if "?" in url else "?") + "msg=" + msg.replace(" ", "+") if msg else ""), 303)


def problems() -> list[str]:
    s, out = store.settings(), []
    if not store.hosts():
        out.append("Add a host (the attorney whose calendar is used).")
    elif any(h["calendar"] == "none" for h in store.hosts()):
        out.append("A host has no calendar connected: their busy times are not checked.")
    if not s["smtp_host"]:
        out.append("No mail server: clients get no confirmation emails.")
    if s["public_url"].startswith("http://127.0.0.1"):
        out.append("The public address is still the local one: set it to your booking address.")
    if not store.types(active_only=True):
        out.append("No active event type yet.")
    return out


@admin.get("/", response_class=HTMLResponse)
def dash(msg: str = ""):
    now = store.now()
    return apage("admin_home.html", msg=msg, pending=store.bookings(status=("pending",), since=now),
                 upcoming=store.bookings(status=("confirmed",), since=now, until=now + timedelta(days=21)),
                 types={t["id"]: t for t in store.types()}, hosts={h["id"]: h for h in store.hosts()}, fmt=_fmt)


def _fmt(b, hosts):
    return mail.when(store.parse(b["start"]), hosts[b["host_id"]]["tz"])


@admin.get("/bookings", response_class=HTMLResponse)
def all_bookings(msg: str = ""):
    return apage("admin_list.html", msg=msg, rows=store.bookings(limit=2000)[::-1], types={t["id"]: t for t in store.types()},
                 hosts={h["id"]: h for h in store.hosts()}, fmt=_fmt)


@admin.get("/bookings/{bid}", response_class=HTMLResponse)
def one(bid: int, msg: str = ""):
    b = store.booking(bid)
    if not b:
        return back("/bookings", "That booking no longer exists.")
    t, h = store.type_by_id(b["type_id"]), store.host(b["host_id"])
    return apage("admin_booking.html", msg=msg, b=b, t=t, h=h, when=mail.when(store.parse(b["start"]), h["tz"]),
                 their=mail.when(store.parse(b["start"]), b["tz"]) if b["tz"] and b["tz"] != h["tz"] else "",
                 log=[x for x in config.read_log(2000) if x.get("ref") == b["ref"]], manage=mail.manage_link(b))


@admin.post("/bookings/{bid}/{action}")
def act(bid: int, action: str):
    b = store.booking(bid)
    if not b:
        return back("/bookings", "That booking no longer exists.")
    try:
        if action == "confirm":
            booking.confirm(b); return back(f"/bookings/{bid}", "Confirmed. The client has the invite.")
        if action == "decline":
            booking.decline(b); return back(f"/bookings/{bid}", "Declined. The client has the decline message.")
        if action == "cancel":
            booking.cancel(b, by="firm"); return back(f"/bookings/{bid}", "Cancelled. The client was told.")
        if action == "delete":
            booking.delete(b); return back("/bookings", f"Booking {b['ref']} deleted.")
    except (booking.BookingError, calendars.CalendarError) as e:
        return back(f"/bookings/{bid}", str(e))
    raise HTTPException(404)


@admin.get("/export.csv")
def export():
    types_, hosts = {t["id"]: t for t in store.types()}, {h["id"]: h for h in store.hosts()}
    qkeys = sorted({k for t in types_.values() for k in (q["key"] for q in t["questions"])})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ref", "status", "event_type", "start_utc", "host", "name", "email", "client_time_zone", "other_parties", *qkeys])
    for b in store.bookings(limit=100000):
        w.writerow([b["ref"], b["status"], types_.get(b["type_id"], {}).get("slug", ""), b["start"], hosts.get(b["host_id"], {}).get("name", ""),
                    b["name"], b["email"], b["tz"], b["names"], *[b["answers"].get(k, "") for k in qkeys]])
    config.log("exported", what="bookings.csv")
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=bookings.csv"})


# ── event types ──
def _q_text(qs):
    lines = []
    for q in qs:
        flag = "*" if q.get("required") else ""
        if q["type"] == "choice":
            lines.append(f"{flag}{q['label']} [{' | '.join(q['options'])}]")
        else:
            lines.append(f"{flag}{q['label']}" + (" (long)" if q["type"] == "long" else ""))
    return "\n".join(lines)


def _q_parse(text):
    out = []
    for i, line in enumerate(x.strip() for x in text.splitlines() if x.strip()):
        req = line.startswith("*")
        line = line.lstrip("*").strip()
        m = re.match(r"(.*?)\s*\[(.+)\]\s*$", line)
        if m:
            q = {"label": m.group(1), "type": "choice", "options": [o.strip() for o in m.group(2).split("|") if o.strip()]}
        elif line.endswith("(long)"):
            q = {"label": line[:-6].strip(), "type": "long"}
        else:
            q = {"label": line, "type": "text"}
        q.update(key=f"q{i + 1}", required=req)
        out.append(q)
    return out


@admin.get("/types", response_class=HTMLResponse)
def types_page(msg: str = ""):
    return apage("admin_types.html", msg=msg, types=store.types(), hosts={h["id"]: h for h in store.hosts()})


@admin.get("/types/{tid}", response_class=HTMLResponse)
def type_page(tid: str, msg: str = ""):
    t = store.type_by_id(int(tid)) if tid != "new" else None
    r = Rules.from_dict(t["rules"] if t else {})
    return apage("admin_type.html", msg=msg, t=t, r=r, hours=format_hours(r.hours), hosts=store.hosts(),
                 questions=_q_text(t["questions"]) if t else "", overrides="\n".join(
                     f"{d} " + (", ".join(f"{a}-{b}" for a, b in v) or "closed") for d, v in sorted(r.overrides.items())))


@admin.post("/types/{tid}")
def type_save(tid: str, slug: str = Form(...), title: str = Form(...), host_id: int = Form(...), duration: int = Form(30),
              hours: str = Form(""), buffer_before: int = Form(0), buffer_after: int = Form(0), min_notice: int = Form(240),
              horizon_days: int = Form(30), daily_max: int = Form(0), confirm: str = Form("instant"), video: str = Form("meet"),
              video_link: str = Form(""), description: str = Form(""), questions: str = Form(""), ask_names: str = Form(""),
              overrides: str = Form(""), active: str = Form("")):
    slug = re.sub(r"[^a-z0-9-]", "", slug.lower().replace(" ", "-"))
    url = f"/types/{tid}"
    if not slug or slug in ("api", "b", "static", "healthz", "embed.js"):
        return back(url, "Choose another address (letters, digits and dashes).")
    try:
        ov = {}
        for line in (x.strip() for x in overrides.splitlines() if x.strip()):
            d, _, rest = line.partition(" ")
            date.fromisoformat(d)
            ov[d] = [] if rest.strip().lower() in ("", "closed") else parse_hours("mon " + rest)["mon"]
        rules = {"duration": duration, "hours": parse_hours(hours), "buffer_before": buffer_before, "buffer_after": buffer_after,
                 "min_notice": min_notice, "horizon_days": horizon_days, "daily_max": daily_max, "overrides": ov}
    except (ValueError, KeyError) as e:
        return back(url, f"Check the hours: {e}")
    other = store.type_by_slug(slug)
    if other and str(other["id"]) != tid:
        return back(url, "Another event type already uses that address.")
    new = store.save_type(slug, host_id, title.strip(), rules, confirm if confirm in ("instant", "hold") else "instant",
                          _q_parse(questions), description.strip(), bool(ask_names), video if video in ("meet", "link", "none") else "meet",
                          video_link.strip(), bool(active), tid=None if tid == "new" else int(tid))
    config.log("event type saved", slug=slug)
    return back(f"/types/{new}", "Saved.")


# ── hosts ──
@admin.get("/hosts/{hid}", response_class=HTMLResponse)
def host_page(hid: str, msg: str = ""):
    return apage("admin_host.html", msg=msg, h=store.host(int(hid)) if hid != "new" else None, zones=ZONES)


@admin.post("/hosts/{hid}")
def host_save(hid: str, name: str = Form(...), email: str = Form(...), tz: str = Form(...), calendar_id: str = Form("primary")):
    if tz not in ZONES or not EMAIL.match(email):
        return back(f"/hosts/{hid}", "Check the email address and the time zone.")
    new = store.save_host(name.strip(), email.strip(), tz, hid=None if hid == "new" else int(hid), calendar_id=calendar_id.strip() or "primary")
    config.log("host saved", host=new)
    return back(f"/hosts/{new}", "Saved.")


@admin.post("/hosts/{hid}/disconnect")
def host_disconnect(hid: int):
    h = store.host(hid)
    store.save_host(h["name"], h["email"], h["tz"], hid=hid, calendar="none", token="")
    config.log("calendar disconnected", host=hid)
    return back(f"/hosts/{hid}", "Disconnected. Also remove the app's access in the Google account's security settings.")


@admin.get("/oauth/google/start")
def oauth_start(req: Request, host: int):
    redirect = f"http://{req.headers['host']}/oauth/google/callback"
    try:
        return RedirectResponse(calendars.google_auth_url(host, redirect), 303)
    except calendars.CalendarError as e:
        return back(f"/hosts/{host}", str(e))


@admin.get("/oauth/google/callback")
def oauth_callback(state: str = "", code: str = "", error: str = ""):
    if error:
        return back("/", f"Google sign-in stopped: {error}")
    try:
        hid = calendars.google_finish(state, code)
    except calendars.CalendarError as e:
        return back("/", str(e))
    return back(f"/hosts/{hid}", "Google Calendar connected.")


# ── settings, checks, log ──
SECRET_FIELDS = ("smtp_password", "google_client_secret", "turnstile_secret")


@admin.get("/settings", response_class=HTMLResponse)
def settings_page(msg: str = ""):
    s = store.settings()
    return apage("admin_settings.html", msg=msg, s=s, has={k: bool(s[k]) for k in SECRET_FIELDS})


@admin.post("/settings")
async def settings_save(req: Request):
    form = dict(await req.form())
    kv = {}
    for k in store.DEFAULTS:
        if k not in form:
            continue
        v = str(form[k]).strip()
        if k in SECRET_FIELDS:
            if v:
                kv[k] = config.encrypt(v)        # empty means "keep the one stored"
            continue
        kv[k] = v
    if kv.get("public_url") and not re.match(r"^https?://[^/\s]+", kv["public_url"]):
        return back("/settings", "The public address must start with https://")
    if kv.get("webhook_url") and not kv.get("webhook_secret") and not store.settings()["webhook_secret"]:
        kv["webhook_secret"] = os.urandom(16).hex()
    store.set_settings(**kv)
    config.log("settings saved", keys=sorted(kv))
    return back("/settings", "Saved.")


def _dns_txt(name):
    try:
        r = httpx.get("https://cloudflare-dns.com/dns-query", params={"name": name, "type": "TXT"},
                      headers={"accept": "application/dns-json"}, timeout=10)
        return [a["data"].strip('"') for a in r.json().get("Answer", [])]
    except (httpx.HTTPError, ValueError):
        return None


def run_checks(send_test=False):
    s, rows = store.settings(), []
    for h in store.hosts():
        ok, detail = calendars.check(h)
        rows.append({"name": f"Calendar: {h['name']}", "ok": ok, "detail": detail})
    try:
        r = httpx.get(s["public_url"].rstrip("/") + "/healthz", timeout=10)
        rows.append({"name": "Public address answers", "ok": r.text == "ok", "detail": f"{s['public_url']} returned {r.status_code}."})
    except httpx.HTTPError as e:
        rows.append({"name": "Public address answers", "ok": False, "detail": f"{s['public_url']}: {e}"})
    try:
        r = httpx.get(s["public_url"].rstrip("/") + "/settings", timeout=10)
        leak = "Mail server" in r.text
        rows.append({"name": "Admin pages are not on the public address", "ok": not leak,
                     "detail": "The public address does not serve the admin pages." if not leak else "The admin pages are reachable from the public address. Fix this now."})
    except httpx.HTTPError:
        pass
    dom = (s["from_email"].split("@")[-1] if "@" in s["from_email"] else "")
    if dom:
        spf = _dns_txt(dom)
        dmarc = _dns_txt("_dmarc." + dom)
        if spf is not None:
            rows.append({"name": f"SPF for {dom}", "ok": any(x.startswith("v=spf1") for x in spf),
                         "detail": next((x for x in spf if x.startswith("v=spf1")), "No SPF record: mail from this domain may land in spam.")})
        if dmarc is not None:
            rows.append({"name": f"DMARC for {dom}", "ok": any(x.startswith("v=DMARC1") for x in dmarc),
                         "detail": next((x for x in dmarc if x.startswith("v=DMARC1")), "No DMARC record: Gmail and Yahoo expect one from bulk senders.")})
        rows.append({"name": "DKIM", "ok": True, "detail": "Check by hand: send the test email and look for dkim=pass in its headers (Show original in Gmail)."})
    else:
        rows.append({"name": "Sender address", "ok": False, "detail": "Set the address emails are sent from in Settings."})
    if send_test:
        to = s["notify_email"] or s["from_email"]
        try:
            sent = mail.send(to, "Counsel Booking test email", "If you can read this in your inbox (not spam), mail works.")
            rows.append({"name": "Test email", "ok": sent, "detail": f"Sent to {to}. Check the inbox and the spam folder." if sent else "No mail server set."})
        except Exception as e:
            rows.append({"name": "Test email", "ok": False, "detail": str(e)[:300]})
    return rows


@admin.get("/checks", response_class=HTMLResponse)
def checks_page(msg: str = ""):
    return apage("admin_checks.html", msg=msg, rows=run_checks())


@admin.post("/checks/mail")
def checks_mail():
    rows = run_checks(send_test=True)
    r = rows[-1]
    return back("/checks", ("Test email sent. " if r["ok"] else "Test email failed: ") + r["detail"][:200])


@admin.get("/log", response_class=HTMLResponse)
def log_page():
    return apage("admin_log.html", rows=config.read_log(500))


