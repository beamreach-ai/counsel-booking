// Public booking page: pick a day and a time in your own time zone, then give your details. Also the "manage" page.
(function () {
  const cfg = JSON.parse(document.getElementById("cfg").textContent);
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const tzSel = $("#tz");
  let tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  if (![...tzSel.options].some((o) => o.value === tz)) tz = "UTC";
  tzSel.value = tz;
  let from = null, days = [], dayIdx = 0, chosen = null;
  const base = cfg.mode === "manage" ? `/api/b/${cfg.token}/slots` : `/api/slots/${cfg.slug}`;

  async function load(start) {
    $("#times").innerHTML = '<p class="hint">Loading free times…</p>';
    const r = await fetch(`${base}?days=14&tz=${encodeURIComponent(tz)}${start ? "&start=" + start : ""}`);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { $("#times").innerHTML = `<p class="err">${esc(j.error || "Booking is not available right now.")}</p>`; $("#days").innerHTML = ""; return; }
    days = j.days; from = start;
    renderDays();
  }
  function fmtDay(d) {
    const dt = new Date(d + "T12:00:00Z");
    return { wd: dt.toLocaleDateString(undefined, { weekday: "short", timeZone: "UTC" }), n: dt.getUTCDate(), m: dt.toLocaleDateString(undefined, { month: "short", timeZone: "UTC" }) };
  }
  function renderDays() {
    const el = $("#days");
    if (!days.length) {
      el.innerHTML = "";
      $("#times").innerHTML = '<p class="hint">No free times in these two weeks.</p>';
      $("#more").hidden = false; return;
    }
    el.innerHTML = days.map((d, i) => { const f = fmtDay(d.date);
      return `<button type="button" class="day" data-i="${i}" aria-pressed="${i === dayIdx}" aria-label="${f.wd} ${f.n} ${f.m}, ${d.slots.length} times"><span>${esc(f.wd)}</span><b>${f.n}</b><span>${esc(f.m)}</span></button>`; }).join("");
    el.querySelectorAll(".day").forEach((b) => (b.onclick = () => { dayIdx = +b.dataset.i; renderDays(); }));
    if (dayIdx >= days.length) dayIdx = 0;
    const d = days[dayIdx];
    $("#times").innerHTML = d.slots.map((s) => `<button type="button" class="time" data-start="${s.start}">${s.label}</button>`).join("");
    $("#times").querySelectorAll(".time").forEach((b) => (b.onclick = () => pick(b.dataset.start, `${fmtDay(d.date).wd} ${fmtDay(d.date).n} ${fmtDay(d.date).m}, ${b.textContent}`)));
    $("#more").hidden = false;
  }
  $("#more").onclick = () => {
    const last = days.length ? days[days.length - 1].date : (from || new Date().toISOString().slice(0, 10));
    const n = new Date(last + "T12:00:00Z"); n.setUTCDate(n.getUTCDate() + 1);
    dayIdx = 0; load(n.toISOString().slice(0, 10));
  };
  tzSel.onchange = () => { tz = tzSel.value; load(from); };

  function pick(start, label) {
    chosen = start;
    if (cfg.mode === "manage") return move(start, label);
    $("#picker").hidden = true; $("#form").hidden = false;
    $("#chosen").textContent = `${label} (${tz})`;
    $("#name").focus();
  }
  if ($("#change")) $("#change").onclick = () => { $("#form").hidden = true; $("#picker").hidden = false; };

  if ($("#form")) $("#form").onsubmit = async (e) => {
    e.preventDefault();
    const answers = {};
    cfg.questions.forEach((k) => (answers[k] = $("#" + k).value));
    const body = { start: chosen, tz, name: $("#name").value, email: $("#email").value, names: $("#names") ? $("#names").value : "",
      answers, website: $("#website").value, turnstile: (document.querySelector("[name=cf-turnstile-response]") || {}).value };
    $("#go").disabled = true; $("#err").textContent = "";
    const r = await fetch(`/api/book/${cfg.slug}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    $("#go").disabled = false;
    if (!r.ok) {
      $("#err").textContent = j.detail || "Something went wrong. Please try again.";
      if (r.status === 409) { $("#form").hidden = true; $("#picker").hidden = false; load(from); }
      return;
    }
    $("#form").hidden = true;
    $("#done").hidden = false;
    $("#done").innerHTML = j.status === "pending"
      ? `<div class="big">Request sent</div><p>${esc(j.when || "")}</p><p class="hint">The time is held for you. The firm first checks that it can act for you, then confirms by email.</p>`
      : `<div class="big">You are booked</div><p>${esc(j.when || "")}</p>${j.meet ? `<p>Video: <a href="${esc(j.meet)}">${esc(j.meet)}</a></p>` : ""}<p class="hint">A confirmation with a calendar invite is on its way to your email.</p>`;
    if (j.manage) $("#done").innerHTML += `<p><a href="${esc(j.manage)}">Change or cancel</a></p>`;
    $("#done").focus && $("#done").setAttribute("tabindex", "-1"); $("#done").focus();
  };

  // manage page
  async function move(start, label) {
    if (!confirm(`Move your booking to ${label} (${tz})?`)) return;
    const r = await fetch(`/api/b/${cfg.token}/reschedule`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ start }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { $("#m-err").textContent = j.detail || "Could not move it."; load(from); return; }
    location.reload();
  }
  if ($("#m-move")) $("#m-move").onclick = () => { $("#picker").hidden = false; $("#m-move").hidden = true; load(null); };
  if ($("#m-cancel")) $("#m-cancel").onclick = async () => {
    if (!confirm("Cancel this booking?")) return;
    const r = await fetch(`/api/b/${cfg.token}/cancel`, { method: "POST" });
    if (r.ok) location.reload(); else $("#m-err").textContent = ((await r.json().catch(() => ({}))).detail) || "Could not cancel.";
  };

  if (cfg.mode === "book") load(null);
})();
