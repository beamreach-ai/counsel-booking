"""python -m unittest discover -s tests"""
import email
import json
import os
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["COUNSEL_BOOKING_HOME"] = TMP

from fastapi.testclient import TestClient  # noqa: E402

from counsel_booking import booking, store  # noqa: E402
from counsel_booking.slots import Rules, free_slots, parse_hours  # noqa: E402

UTC = timezone.utc


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC) if "+" not in s else datetime.fromisoformat(s)


class Slots(unittest.TestCase):
    def test_parse_hours(self):
        h = parse_hours("Mon-Fri 09:00-12:00, 13:00-17:00; Sat 10:00-12:00")
        self.assertEqual(h["mon"], [["09:00", "12:00"], ["13:00", "17:00"]])
        self.assertEqual(h["sat"], [["10:00", "12:00"]])
        self.assertNotIn("sun", h)
        with self.assertRaises(ValueError):
            parse_hours("Mon 12:00-09:00")

    def test_wall_clock_survives_dst(self):
        # Lisbon moves to summer time on 2027-03-28; New York on 2027-03-14. 09:00 Lisbon stays 09:00 Lisbon.
        r = Rules(duration=30, tz="Europe/Lisbon", hours={d: [["09:00", "10:00"]] for d in ("fri", "mon")}, min_notice=0, horizon_days=60)
        now = at("2027-03-20T00:00:00")
        s = free_slots(r, [], now)
        fri = [x for x in s if x.date() == date(2027, 3, 26)]
        mon = [x for x in s if x.date() == date(2027, 3, 29)]
        self.assertEqual(fri[0], at("2027-03-26T09:00:00"))       # winter: Lisbon = UTC
        self.assertEqual(mon[0], at("2027-03-29T08:00:00"))       # summer: Lisbon = UTC+1

    def test_us_host_between_the_two_changes(self):
        # between 14 and 28 March 2027 New York is on summer time and Lisbon is not: the gap is 4 hours, not 5
        r = Rules(duration=60, tz="America/New_York", hours={"wed": [["10:00", "11:00"]]}, min_notice=0)
        s = free_slots(r, [], at("2027-03-15T00:00:00"))
        self.assertEqual(s[0], at("2027-03-17T14:00:00"))

    def test_busy_notice_and_daily_limit(self):
        r = Rules(duration=30, tz="UTC", hours={"mon": [["09:00", "12:00"]]}, min_notice=60, daily_max=2)
        now = at("2027-01-04T08:30:00")                          # a Monday
        busy = [(at("2027-01-04T10:00:00"), at("2027-01-04T10:30:00"))]
        s = [x for x in free_slots(r, busy, now) if x.date() == date(2027, 1, 4)]
        self.assertEqual(s[0], at("2027-01-04T09:30:00"))        # 09:00 is inside the 60-minute notice
        self.assertNotIn(at("2027-01-04T10:00:00"), s)           # busy
        self.assertIn(at("2027-01-04T10:30:00"), s)              # right after the busy block
        full = free_slots(r, [], now, booked_per_day={date(2027, 1, 4): 2})
        self.assertFalse([x for x in full if x.date() == date(2027, 1, 4)])

    def test_buffer_blocks_the_slot_before_busy(self):
        r = Rules(duration=30, tz="UTC", hours={"mon": [["09:00", "12:00"]]}, buffer_after=15, min_notice=0)
        busy = [(at("2027-01-04T10:00:00"), at("2027-01-04T10:30:00"))]
        s = free_slots(r, busy, at("2027-01-01T00:00:00"))
        self.assertNotIn(at("2027-01-04T09:30:00"), s)           # 09:30-10:00 + 15 min touches the busy block
        self.assertIn(at("2027-01-04T09:00:00"), s)

    def test_overrides(self):
        r = Rules(duration=60, tz="UTC", hours={"fri": [["09:00", "12:00"]]}, min_notice=0,
                  overrides={"2027-01-08": [], "2027-01-09": [["10:00", "11:00"]]})
        s = free_slots(r, [], at("2027-01-07T00:00:00"), days=3)
        self.assertEqual(s, [at("2027-01-09T10:00:00")])


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init()
        if store.type_by_slug("consult"):
            cls.hold, cls.instant = store.type_by_slug("consult"), store.type_by_slug("quick")
            return
        store.set_settings(smtp_host="outbox", from_email="booking@example.com", firm_name="Test Firm", public_url="https://book.example.com")
        cls.hid = store.save_host("Alex Rivera", "alex@example.com", "UTC")
        hours = {d: [["00:00", "23:59"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
        cls.hold = store.type_by_id(store.save_type("consult", cls.hid, "First consultation", {"duration": 30, "hours": hours, "min_notice": 0},
                                                    confirm="hold", questions=[{"key": "q1", "label": "Matter", "type": "text", "required": True}]))
        cls.instant = store.type_by_id(store.save_type("quick", cls.hid, "Follow-up", {"duration": 30, "hours": hours, "min_notice": 0}, confirm="instant"))

    def slot(self, t, n=0):
        return booking.available(t, days=3)[n]

    def outbox(self):
        d = Path(TMP) / "outbox"
        return sorted(d.glob("*.eml"), key=lambda p: p.stat().st_mtime_ns) if d.exists() else []

    def invite_to(self, who):
        f = [p for p in self.outbox() if who in p.name][-1]
        return "".join(x.get_payload(decode=True).decode() for x in email.message_from_bytes(f.read_bytes()).walk()
                       if x.get_content_type() == "text/calendar")

    def test_hold_then_confirm_and_nothing_secret_in_mail(self):
        s = self.slot(self.hold, 5)
        b = booking.book(self.hold, s, name="Maria Garcia", email="maria@example.org", tz="UTC", names="Northwind Ltd",
                         answers={"q1": "SECRET-ANSWER custody dispute"})
        self.assertEqual(b["status"], "pending")
        self.assertNotIn(s, booking.available(self.hold, days=3))         # the held time is taken
        b = booking.confirm(b)
        self.assertEqual(b["status"], "confirmed")
        for f in self.outbox():
            raw = f.read_text()
            self.assertNotIn("SECRET-ANSWER", raw)
            self.assertNotIn("Northwind", raw)
        invite = [f for f in self.outbox() if "Confirmed" in f.name or "Confirmed" in f.read_text()]
        self.assertTrue(invite)
        msg = email.message_from_bytes(invite[-1].read_bytes())
        ics = [p for p in msg.walk() if p.get_content_type() == "text/calendar"][0].get_payload(decode=True).decode()
        self.assertIn("METHOD:REQUEST", ics)
        self.assertIn("SEQUENCE:0", ics)

    def test_double_booking_one_wins(self):
        s = self.slot(self.instant, 9)
        results = []

        def go(i):
            try:
                results.append(booking.book(self.instant, s, name=f"P{i}", email=f"p{i}@example.org", tz="UTC", names="", answers={}))
            except booking.BookingError:
                results.append(None)
        ts = [threading.Thread(target=go, args=(i,)) for i in range(4)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sum(1 for r in results if r), 1)

    def test_reschedule_keeps_reference_and_bumps_sequence(self):
        b = booking.book(self.instant, self.slot(self.instant, 13), name="Ann", email="ann@example.org", tz="UTC", names="", answers={})
        new = self.slot(self.instant, 20)
        b2 = booking.reschedule(b, new)
        self.assertEqual(b2["ref"], b["ref"])
        self.assertEqual(b2["seq"], 1)
        self.assertEqual(store.parse(b2["start"]), new)
        self.assertIn("SEQUENCE:1", self.invite_to("ann"))

    def test_decline_and_retention_wipes_answers(self):
        b = booking.book(self.hold, self.slot(self.hold, 25), name="Bo", email="bo@example.org", tz="UTC", names="Contoso",
                         answers={"q1": "something"})
        booking.decline(b)
        store.update_booking(b["id"], decided=store.iso(store.now() - timedelta(days=40)))
        booking.tick()
        after = store.booking(b["id"])
        self.assertEqual(after["answers"], {})
        self.assertEqual(after["names"], "")

    def test_unconfirmed_request_is_declined_when_its_time_passes(self):
        b = booking.book(self.hold, self.slot(self.hold, 30), name="Cy", email="cy@example.org", tz="UTC", names="x", answers={"q1": "y"})
        booking.tick(now=store.parse(b["start"]) + timedelta(minutes=1))
        self.assertEqual(store.booking(b["id"])["status"], "declined")

    def test_webhook_is_signed(self):
        seen = {}

        def fake_post(url, content, headers, timeout):
            seen.update(url=url, body=content, sig=headers["X-Counsel-Booking-Signature"])
            return mock.Mock(status_code=200)
        store.set_settings(webhook_url="https://hooks.example.com/x", webhook_secret="s3cret")
        try:
            with mock.patch("counsel_booking.booking.httpx.post", fake_post):
                booking.book(self.instant, self.slot(self.instant, 35), name="Di", email="di@example.org", tz="UTC", names="", answers={})
        finally:
            store.set_settings(webhook_url="")
        self.assertEqual(seen["sig"], booking.sign(seen["body"], "s3cret"))
        self.assertEqual(json.loads(seen["body"])["event"], "booking.confirmed")

    def test_webhook_on_every_change(self):
        events = []
        store.set_settings(webhook_url="https://hooks.example.com/x", webhook_secret="s3cret")
        try:
            with mock.patch("counsel_booking.booking.httpx.post",
                            lambda url, content, headers, timeout: events.append(json.loads(content)["event"]) or mock.Mock(status_code=200)):
                b = booking.book(self.hold, self.slot(self.hold, 40), name="Ed", email="ed@example.org", tz="UTC", names="x", answers={"q1": "y"})
                b = booking.reschedule(b, self.slot(self.hold, 41))
                booking.decline(b)
                b = booking.book(self.hold, self.slot(self.hold, 42), name="Flo", email="flo@example.org", tz="UTC", names="x", answers={"q1": "y"})
                booking.cancel(b, by="client")
        finally:
            store.set_settings(webhook_url="")
        self.assertEqual(events, ["booking.requested", "booking.rescheduled", "booking.declined", "booking.requested", "booking.cancelled"])


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Flow.setUpClass()
        from counsel_booking import server
        cls.server = server
        cls.pub = TestClient(server.public)
        cls.adm = TestClient(server.admin, base_url="http://127.0.0.1:8741")

    def test_public_has_no_admin(self):
        self.assertEqual(self.pub.get("/settings").status_code, 404)
        self.assertEqual(self.pub.get("/healthz").text, "ok")

    def test_admin_refuses_other_hosts_and_forms_without_token(self):
        evil = TestClient(self.server.admin, base_url="http://evil.example.com")
        self.assertEqual(evil.get("/").status_code, 403)
        self.assertEqual(self.adm.post("/settings", data={"firm_name": "x"}).status_code, 403)
        ok = self.adm.post("/settings", data={"firm_name": "Test Firm", "csrf": self.server.csrf()}, follow_redirects=False)
        self.assertEqual(ok.status_code, 303)
        self.assertEqual(self.adm.get("/").status_code, 200)

    def test_book_through_the_api(self):
        sl = self.pub.get("/api/slots/consult?days=3&tz=America/New_York").json()
        start = sl["days"][0]["slots"][-1]["start"]
        r = self.pub.post("/api/book/consult", json={"start": start, "tz": "America/New_York", "name": "Eve", "email": "eve@example.org",
                                                      "names": "none", "answers": {"q1": "lease"}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "pending")
        page = self.pub.get(r.json()["manage"])
        self.assertIn("Waiting for the firm to confirm", page.text)
        self.assertEqual(page.headers["x-robots-tag"], "noindex")
        again = self.pub.post("/api/book/consult", json={"start": start, "tz": "UTC", "name": "Fay", "email": "fay@example.org",
                                                          "names": "none", "answers": {"q1": "x"}})
        self.assertEqual(again.status_code, 409)

    def test_spam_trap_and_required_answers(self):
        start = self.pub.get("/api/slots/consult?days=3").json()["days"][0]["slots"][0]["start"]
        r = self.pub.post("/api/book/consult", json={"start": start, "name": "Bot", "email": "bot@example.org", "website": "http://spam"})
        self.assertEqual(r.json()["status"], "pending")
        self.assertIsNone(next((b for b in store.bookings() if b["email"] == "bot@example.org"), None))
        r = self.pub.post("/api/book/consult", json={"start": start, "name": "Gil", "email": "gil@example.org", "names": "none", "answers": {}})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
