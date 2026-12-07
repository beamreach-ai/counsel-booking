"""python -m counsel_booking            run the public and admin listeners and the reminder worker
python -m counsel_booking demo       add a sample host and two event types (no calendar), for trying it out
python -m counsel_booking check      print the setup checks"""
import asyncio
import sys
import threading

import uvicorn

from . import booking, config, store


def serve():
    store.init()
    stop = threading.Event()
    threading.Thread(target=booking.run_worker, args=(stop,), daemon=True).start()
    ph, pp = config.public_addr()
    ah, ap = config.admin_addr()
    servers = [uvicorn.Server(uvicorn.Config("counsel_booking.server:public", host=ph, port=pp, proxy_headers=True,
                                             forwarded_allow_ips="127.0.0.1", log_level="warning")),
               uvicorn.Server(uvicorn.Config("counsel_booking.server:admin", host=ah, port=ap, log_level="warning"))]
    where = "this computer only" if ah in ("127.0.0.1", "localhost", "::1") else "keep this port off public addresses"
    print(f"Counsel Booking: booking pages on http://{ph}:{pp}, admin on http://{ah}:{ap} ({where})")
    config.log("started", public=f"{ph}:{pp}", admin=f"{ah}:{ap}")

    async def both():
        await asyncio.gather(*(s.serve() for s in servers))
    try:
        asyncio.run(both())
    finally:
        stop.set()


def demo():
    store.init()
    if store.hosts():
        print("There is already a host; nothing added."); return
    hid = store.save_host("Alex Rivera", "alex@example.com", "America/New_York")
    store.save_type("first-consultation", hid, "First consultation",
                    {"duration": 30, "hours": {d: [["09:00", "12:00"], ["14:00", "17:00"]] for d in ("mon", "tue", "wed", "thu", "fri")},
                     "buffer_after": 15, "min_notice": 240, "horizon_days": 30, "daily_max": 4},
                    confirm="hold", description="A first talk about your situation. We confirm after a conflict check.",
                    questions=[{"key": "q1", "label": "What kind of matter is it?", "type": "choice", "required": True,
                                "options": ["Immigration", "Family", "Estate planning", "Real estate", "Other"]},
                               {"key": "q2", "label": "Is there a deadline we should know about?", "type": "text", "required": False}])
    store.save_type("follow-up", hid, "Follow-up call", {"duration": 15, "hours": {d: [["16:00", "17:00"]] for d in ("tue", "thu")}},
                    confirm="instant", ask_names=False, video="meet")
    store.set_settings(firm_name="Rivera Law (demo)", smtp_host="outbox", from_email="booking@example.com")
    print("Added a demo host and two event types. Mail goes to the outbox folder.")


def check():
    from .server import run_checks
    store.init()
    bad = 0
    for r in run_checks():
        print(("PASS " if r["ok"] else "FIX  ") + r["name"] + ": " + r["detail"])
        bad += not r["ok"]
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    {"demo": demo, "check": check}.get(sys.argv[1] if len(sys.argv) > 1 else "", serve)()
