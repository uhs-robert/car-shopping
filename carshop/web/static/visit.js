/* Visit mode for one dealer. All price math happens in the core; the browser only displays it. */
"use strict";

const dealer_id = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
const root = document.getElementById("visit_root");
const CATEGORIES = [["fee", "Fee"], ["add_on", "Add-on"], ["price", "Sale price"], ["tax", "Tax"], ["incentive", "Discount / incentive"]];
const KIND_TEXT = {
  new_fee: "New fee not in your written quote",
  new_add_on: "Add-on not in your written quote",
  new_line: "New line not in your written quote",
  price_change: "Price changed from your written quote",
  changed: "Amount changed from your written quote",
  removed: "In your written quote but not on their paperwork",
};

let brief = null;
let state = null;
let tactics = null;
let offer_id = "";
let lines = [];
let check = null;
let check_error = "";
let check_pending = false;
let check_timer = null;
let check_seq = 0;

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
const INCENTIVE_WORDS = { loyalty: "Offer for current owners of the brand", conquest: "Offer for switching from another brand" };
function incentive_label(name) {
  return INCENTIVE_WORDS[name] || name.replace(/_/g, " ");
}
function money(v) {
  const n = Number(v);
  if (v === null || v === undefined || v === "" || Number.isNaN(n)) return "n/a";
  return n.toLocaleString("en-US", { style: "currency", currency: "USD" });
}
function num(v) {
  const n = Number(String(v ?? "").replace(/[$,\s]/g, ""));
  return v === null || v === undefined || String(v).trim() === "" || Number.isNaN(n) ? null : n;
}
async function api(method, path, body) {
  const res = await fetch("/api" + path, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error((data.errors || ["request failed"]).join("; "));
  return data;
}

/* ---------- written quote -> editable paperwork rows ---------- */

function parse_list(text, category) {
  return String(text || "").split(";").map((s) => s.trim()).filter(Boolean).map((item) => {
    const cut = item.lastIndexOf(":");
    return { category, label: item.slice(0, cut).trim(), amount: item.slice(cut + 1).trim(), on: true, quoted: true };
  });
}
function lines_from_offer(offer) {
  const out = [];
  if (num(offer.sale_price) !== null) out.push({ category: "price", label: "Sale price", amount: String(num(offer.sale_price)), on: true, quoted: true });
  if (num(offer.tax) !== null) out.push({ category: "tax", label: "Tax", amount: String(num(offer.tax)), on: true, quoted: true });
  return out.concat(parse_list(offer.fees, "fee"), parse_list(offer.add_ons, "add_on"), parse_list(offer.incentives, "incentive"));
}

function current_offer() {
  return brief.offers.find((o) => o.id === offer_id) || null;
}
function current_vehicle() {
  const offer = current_offer();
  return brief.vehicles.find((v) => offer && v.id === offer.vehicle_id) || brief.vehicles[0] || null;
}
function current_round() {
  return state?.round?.current || 1;
}

/* ---------- line-item check ---------- */

function schedule_check() {
  clearTimeout(check_timer);
  // Until the new result arrives, the old one must not keep showing OK TO SIGN.
  check = null;
  check_pending = lines.length > 0;
  render_signal();
  check_timer = setTimeout(run_check, 250);
}
async function run_check() {
  const offer = current_offer();
  if (!offer) return;
  if (!lines.length) {
    check_seq += 1;
    check = null;
    check_pending = false;
    check_error = "";
    render_check_result();
    render_signal();
    return;
  }
  const enabled = lines.filter((l) => l.on);
  const unreadable = enabled.find((l) => !l.label.trim() || num(l.amount) === null);
  if (unreadable) {
    check_seq += 1;
    check = null;
    check_pending = false;
    check_error = `Enter a number for "${unreadable.label.trim() || "unnamed line"}" or untick it.`;
    render_check_result();
    render_signal();
    return;
  }
  const paperwork = enabled
    .map((l) => ({ category: l.category, label: l.label.trim(), amount: num(l.amount) }));
  const seq = ++check_seq;
  try {
    const result = await api("POST", `/line-items/${encodeURIComponent(offer.id)}`, { paperwork });
    if (seq !== check_seq) return;
    check = result;
    check_error = "";
  } catch (err) {
    if (seq !== check_seq) return;
    check = null;
    check_error = err.message;
  }
  check_pending = false;
  render_check_result();
  render_signal();
}

function render_check_result() {
  const box = document.getElementById("check_result");
  if (!box) return;
  if (check_error) {
    box.innerHTML = `<div class="errors">${esc(check_error)}</div>`;
    return;
  }
  if (!check) {
    box.innerHTML = "";
    return;
  }
  const flags = check.flags.map((f) => {
    const was = f.quoted === null ? "" : ` (quote ${money(f.quoted)})`;
    const now = f.paperwork === null ? "" : ` now ${money(f.paperwork)}`;
    return `<li class="${f.kind === "removed" ? "ok" : "bad"}"><b>${esc(KIND_TEXT[f.kind] || f.kind)}:</b> ${esc(f.label)}${esc(now)}${esc(was)}</li>`;
  });
  const change = check.otd_change;
  box.innerHTML = `<div class="numbers">
      <div><span class="label">OTD on their paperwork</span><span class="value">${money(check.paperwork_otd)}</span></div>
      <div><span class="label">OTD in your written quote</span><span class="value">${money(check.quote_otd)}</span></div>
      <div><span class="label">Change</span><span class="value">${change > 0 ? "+" : ""}${money(change)}</span></div>
      <div><span class="label">Discount vs MSRP</span><span class="value">${check.discount === null ? "n/a" : money(check.discount)}${check.discount_pct === null ? "" : ` (${check.discount_pct}%)`}</span></div>
    </div>
    <ul class="flags">${check.matches_quote ? '<li class="ok"><b>Matches your written quote.</b> Nothing new.</li>' : ""}${flags.join("")}</ul>`;
}

function line_html(l, i) {
  const category = CATEGORIES.find((c) => c[0] === l.category)?.[1] || l.category;
  return `<div class="line ${l.on ? "" : "off"}" data-i="${i}">
    <input type="checkbox" data-act="tick" ${l.on ? "checked" : ""} aria-label="On their paperwork: ${esc(l.label)}">
    <div class="name">${esc(l.label)}<small>${esc(category)}${l.quoted ? "" : " - added by you"}</small></div>
    <input class="amount" type="text" inputmode="decimal" data-act="amount" value="${esc(l.amount)}" aria-label="Amount for ${esc(l.label)}">
    <button class="icon" data-act="remove" aria-label="Remove ${esc(l.label)}">&times;</button>
  </div>`;
}

function render_lines() {
  const box = document.getElementById("check_lines");
  if (box) box.innerHTML = lines.map(line_html).join("");
}

/* ---------- sections ---------- */

function signal_state() {
  const offer = current_offer();
  const vehicle = current_vehicle();
  const quoted = offer ? num(offer.otd_number ?? offer.otd) : null;
  const checked = check && check.paperwork_otd !== null && check.paperwork_otd !== undefined ? check.paperwork_otd : null;
  const current = checked !== null && !check.matches_quote ? checked : quoted;
  if (!offer || current === null) return { cls: "none", word: "GET IT IN WRITING", why: "No written out-the-door number from this dealer yet. Ask for an itemized OTD on one VIN." };
  const walk = num(vehicle?.walk_away_otd);
  const itemized = offer.otd_kind === "itemized" || lines.length > 0;
  const target = num(vehicle?.target_otd);
  const rival = num(brief.best_competing?.otd);
  // A removed fee helps the buyer; a removed incentive does not.
  const dirty = check && !check.matches_quote && check.flags.some((f) => f.kind !== "removed" || f.category === "incentive");
  const quoted_add_ons = (offer.add_ons || "").trim() !== "";
  if (lines.length && (check_pending || check_error)) return { cls: "none", word: "CHECKING", why: check_error ? "The paperwork check failed, so there is no signing signal. Fix the lines above." : "Checking their paperwork against the written quote." };
  if (walk !== null && current > walk) return { cls: "walk", word: "WALK", why: `${money(current)} is above your walk-away of ${money(walk)}. Leave politely and keep the email thread.` };
  if (!itemized) return { cls: "counter", word: "GET IT ITEMIZED", why: `${money(current)} is not itemized. Ask for every line in writing (sale price, each fee, tax, title) before you agree to anything.` };
  if (quoted_add_ons) return { cls: "counter", word: "COUNTER", why: "The written quote itself includes add-ons. Ask for a quote without them before you sign." };
  if (dirty) return { cls: "counter", word: "COUNTER", why: "Their paperwork has lines that are not in the written quote. Do not sign until each is removed or explained." };
  if (rival !== null && current > rival) return { cls: "counter", word: "COUNTER", why: `A comparable vehicle has a written offer of ${money(rival)}. Ask them to beat it in writing.` };
  if (target !== null && current > target) return { cls: "counter", word: "COUNTER", why: `Above your target of ${money(target)}. Ask for the target number.` };
  if (target === null) return { cls: "counter", word: "SET A TARGET", why: "No target OTD is set for this vehicle, so there is nothing to judge this number against. Set one in the dashboard settings." };
  return { cls: "sign", word: "OK TO SIGN", why: "At or below your target and nothing new on the paperwork. Read every page against the written quote first." };
}
function render_signal() {
  const box = document.getElementById("signal");
  if (!box) return;
  const s = signal_state();
  box.className = `signal ${s.cls}`;
  box.innerHTML = `<strong>${esc(s.word)}</strong>${esc(s.why)}`;
}

function citable_tag(level) {
  if (level === "signed") return '<span class="tag good">signed buyer\'s order</span>';
  if (level === "written") return '<span class="tag warn">written, no VIN order</span>';
  return '<span class="tag bad">not citable</span>';
}

function numbers_html() {
  const offer = current_offer();
  const vehicle = current_vehicle();
  const rival = brief.best_competing;
  const cell = (label, value) => `<div><span class="label">${esc(label)}</span><span class="value">${value}</span></div>`;
  const mismatch = offer?.msrp_flag ? `<div class="errors">${esc(offer.msrp_note)}</div>` : "";
  return `${mismatch}<div class="numbers">
    ${cell("Their written OTD", offer ? money(offer.otd_number) : "none")}
    ${cell("Best competing written OTD", rival ? money(rival.otd) : "none")}
    ${cell("Your target", money(vehicle?.target_otd))}
    ${cell("Walk away above", money(vehicle?.walk_away_otd))}
    ${cell(`Discount ${offer?.discount_basis || "vs quoted MSRP"}`, offer && offer.discount !== null && offer.discount !== undefined ? `${money(offer.discount)}${offer.discount_pct === null || offer.discount_pct === undefined ? "" : ` (${offer.discount_pct}%)`}` : "n/a")}
    ${cell("Days on lot", esc(offer?.days_on_lot || "unknown"))}
  </div>
  ${offer ? `<p class="muted">${citable_tag(offer.citable)} ${esc(offer.vin ? "VIN " + offer.vin : "no VIN yet")}${rival ? " - say 'a comparable vehicle', never the rival's name" : ""}</p>` : ""}`;
}

function script_html(script) {
  if (!script) return "";
  const block = (title, text) => (text ? `<div class="script_block"><b>${esc(title)}</b>${esc(text)}</div>` : "");
  const replies = (script.replies || []).map((r) => `<div class="when">${esc(r.when)}</div><div class="say">${esc(r.say)}</div>`).join("");
  return `${block("Goal", script.goal)}${block("If they call you", script.opener_incoming)}${block("If you call them back", script.opener_callback)}${block("The ask", script.the_ask)}
    ${replies ? `<div class="script_block"><b>If they say</b>${replies}</div>` : ""}${block("If they keep pushing", script.if_they_keep_pushing)}${block("Close", script.close)}`;
}

function scripts_html() {
  const round = current_round();
  const mine = (brief.phone_scripts || []).filter((s) => String(s.round) === String(round) || s.round === "visit");
  return mine.map((s, i) => `<details ${i === 0 ? "" : ""}><summary>${esc(s.title || "Phone script")}</summary>${script_html(s)}</details>`).join("")
    || '<p class="muted">No phone scripts in the data file.</p>';
}

function tactics_html() {
  return (brief.tactics || []).map((t) => `<details><summary>${esc(t.name)}</summary>
    <p class="muted">${esc(t.what_they_do)}</p>${(t.replies || []).map((r) => `<div class="say">${esc(r)}</div>`).join("")}</details>`).join("");
}

function notes_html() {
  const notes = (brief.messages || []).filter((m) => m.channel === "visit" || m.channel === "phone");
  return notes.slice().reverse().map((m) => `<div class="note"><time>${esc(m.date)}</time>${esc(m.summary)}</div>`).join("")
    || '<p class="muted">No notes yet.</p>';
}

function offer_select_html() {
  if (brief.offers.length < 2) return "";
  return `<label class="muted" for="offer_pick">Offer to check</label>
    <select id="offer_pick">${brief.offers.map((o) => `<option value="${esc(o.id)}" ${o.id === offer_id ? "selected" : ""}>${esc(o.id)} - ${esc(money(o.otd_number))}${o.date ? " - " + esc(o.date) : ""}</option>`).join("")}</select>`;
}

function render() {
  const d = brief.dealer;
  const contact = [d.contacts, d.phone, d.email].filter(Boolean);
  const offer = current_offer();
  root.innerHTML = `
    <div class="top"><div><h1>${esc(d.name)}</h1><span class="muted">${esc(contact.join(" - "))}</span></div>
      <div><span class="tag">Round ${esc(current_round())}</span> <a href="/brief/${encodeURIComponent(d.id)}">Print brief</a></div></div>
    <div class="muted"><a href="/">Dashboard</a>${d.phone ? ` - <a href="tel:${esc(d.phone)}">Call</a>` : ""}</div>
    ${tactics?.call_rules ? `<div class="rules">${esc(tactics.call_rules)}</div>` : ""}
    <div id="signal" class="signal none"></div>
    <section class="card"><h2>Numbers</h2>${offer_select_html()}${numbers_html()}</section>
    <section class="card"><h2>Check their paperwork</h2>
      <p class="muted">Tick each line that is on their paperwork. Fix any amount that differs. Add lines they added.</p>
      <div id="check_lines"></div>
      ${lines.length ? "" : '<p class="muted">This quote has no itemized lines, so there is nothing to compare yet. Enter each line from their paperwork and the total is recalculated.</p>'}
      <form id="add_line" class="add_row">
        <select name="category" aria-label="Line type">${CATEGORIES.map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select>
        <input type="text" name="amount" inputmode="decimal" placeholder="Amount" aria-label="Amount" required>
        <input class="wide" type="text" name="label" placeholder="Line name, e.g. Dealer prep" aria-label="Line name" required>
        <button class="primary wide" type="submit">Add line</button>
      </form>
      <div id="check_result" class="result"></div></section>
    <section class="card"><h2>Scripts and replies</h2>${scripts_html()}</section>
    <section class="card"><h2>When they use a tactic</h2>${tactics_html()}</section>
    <section class="card"><h2>Ask about these offers</h2><div class="incent">${brief.incentives.map((i) => `<span class="tag ${i.offered ? "good" : i.asked ? "warn" : ""}">${esc(incentive_label(i.name))}: ${i.offered ? "offered" : i.asked ? "asked" : "not asked"}</span>`).join("")}</div></section>
    <section class="card"><h2>Notes</h2>
      <form id="note_form"><textarea name="text" rows="3" placeholder="What they said, who said it" required></textarea>
        <button class="primary" type="submit" style="margin-top:.4rem">Save note</button> <span id="note_saved" class="saved"></span></form>
      <div id="notes">${notes_html()}</div></section>
    <section class="card"><h2>New number from them</h2>
      <form id="number_form"><div class="row2"><input type="text" name="otd" inputmode="decimal" placeholder="OTD amount" required aria-label="OTD amount">
        <select name="otd_kind" aria-label="How firm"><option value="estimate">Said out loud</option><option value="itemized">Itemized in writing</option></select></div>
        <input type="text" name="vin" placeholder="VIN (if known)" aria-label="VIN" style="margin-bottom:.4rem">
        <label class="check"><input type="checkbox" name="buyers_order"> Signed buyer's order with VIN</label>
        <input type="text" name="notes" placeholder="Notes" aria-label="Notes" style="margin-bottom:.4rem">
        <button class="primary" type="submit">Save number</button> <span id="number_saved" class="saved"></span>
        <div id="number_errors"></div></form></section>`;
  render_lines();
  render_check_result();
  render_signal();
  bind();
}

function select_offer(id) {
  offer_id = id;
  const offer = current_offer();
  lines = offer ? lines_from_offer(offer) : [];
  check = null;
  check_error = "";
  if (offer) run_check();
}

/* ---------- events ---------- */

function now_stamp() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return { date: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`, time: `${pad(d.getHours())}:${pad(d.getMinutes())}` };
}

function bind() {
  const box = document.getElementById("check_lines");
  box.addEventListener("click", (e) => {
    const act = e.target.dataset.act;
    const i = Number(e.target.closest(".line")?.dataset.i);
    if (act === "remove") {
      lines.splice(i, 1);
      render_lines();
      schedule_check();
    }
  });
  box.addEventListener("change", (e) => {
    if (e.target.dataset.act !== "tick") return;
    const i = Number(e.target.closest(".line").dataset.i);
    lines[i].on = e.target.checked;
    render_lines();
    schedule_check();
  });
  box.addEventListener("input", (e) => {
    if (e.target.dataset.act !== "amount") return;
    lines[Number(e.target.closest(".line").dataset.i)].amount = e.target.value;
    schedule_check();
  });
  document.getElementById("add_line").addEventListener("submit", (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    lines.push({ category: f.get("category"), label: String(f.get("label")).trim(), amount: String(f.get("amount")), on: true, quoted: false });
    e.target.reset();
    render_lines();
    run_check();
  });
  const pick = document.getElementById("offer_pick");
  if (pick) pick.addEventListener("change", () => { select_offer(pick.value); render(); });

  document.getElementById("note_form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = new FormData(e.target).get("text").trim();
    const stamp = now_stamp();
    try {
      const row = await api("POST", "/messages", {
        dealer_id, date: stamp.date, direction: "in", channel: "visit", round: String(current_round()),
        subject: "Visit note", summary: `${stamp.time} ${text}`,
      });
      brief.messages.push(row);
      e.target.reset();
      document.getElementById("notes").innerHTML = notes_html();
      document.getElementById("note_saved").textContent = "Saved";
    } catch (err) {
      document.getElementById("note_saved").textContent = "";
      alert("Note not saved: " + err.message);
    }
  });

  document.getElementById("number_form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const stamp = now_stamp();
    const offer = current_offer();
    const body = {
      dealer_id, vehicle_id: offer?.vehicle_id || current_vehicle()?.id || "", round: String(current_round()), date: stamp.date,
      otd: String(f.get("otd")).replace(/[$,\s]/g, ""), otd_kind: f.get("otd_kind"), vin: String(f.get("vin")).trim(),
      buyers_order: f.get("buyers_order") ? "yes" : "no", notes: `${stamp.time} at visit. ${String(f.get("notes")).trim()}`.trim(),
    };
    const errors = document.getElementById("number_errors");
    try {
      const saved = await api("POST", "/offers", body);
      offer_id = saved.id;
      errors.innerHTML = "";
      await load();
      document.getElementById("number_saved").textContent = "Saved";
    } catch (err) {
      errors.innerHTML = `<div class="errors">${esc(err.message)}</div>`;
    }
  });
}

async function load() {
  [brief, state] = await Promise.all([api("GET", `/brief/${encodeURIComponent(dealer_id)}`), api("GET", "/state")]);
  const ids = brief.offers.map((o) => o.id);
  if (!ids.includes(offer_id)) {
    const itemized = brief.offers.filter((o) => lines_from_offer(o).length > 0);
    const priced = brief.offers.filter((o) => o.otd_number !== null && o.otd_number !== undefined);
    const pool = itemized.length ? itemized : priced.length ? priced : brief.offers;
    offer_id = (pool[pool.length - 1] || {}).id || "";
  }
  const offer = current_offer();
  lines = offer ? lines_from_offer(offer) : [];
  check = null;
  check_pending = lines.length > 0;
  render();
  if (offer) run_check();
}

(async () => {
  try {
    tactics = await api("GET", "/tactics");
    await load();
  } catch (err) {
    root.innerHTML = `<div class="errors">Could not load this dealer (${esc(dealer_id)}): ${esc(err.message)}</div><p><a href="/">Back to the dashboard</a></p>`;
  }
})();
