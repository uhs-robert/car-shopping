/* Visit mode for one dealer. The server decides sign, counter, your call or leave; this page holds
   what was confirmed on the dealer's paper and shows the answer.

   The salesperson can see the screen: target and walk-away are put in the DOM only while the limits
   window is open. */
"use strict";

const dealer_id = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
const app = document.getElementById("app");
const sheet_root = document.getElementById("sheet");
const limits_box = document.getElementById("limits");

const STORE_KEY = `carshop_visit:${dealer_id}`;
// Ticks from an earlier visit must not vouch for today's paper.
const STORE_HOURS = 4;
const VISIT_MINUTES = 90;
// How long edits stay blocked while a new price is saved, so a hung connection cannot lock the page.
const SAVE_TIMEOUT_MS = 10000;
// The server words a quote copied off a new sheet differently, and knows it by this note.
const NEW_SHEET_NOTE = "on the buyer's order at the visit";
// A save replaces the lines on screen with the saved ones, so none of these may run during it.
const EDITS = new Set(["same", "differ_save", "missing", "drop", "extra_save", "line_save", "lines_done", "fixed", "refuse", "pushed", "price_said", "price_written", "pick"]);

const EXTRAS = { "Dealer prep": "fee", "Window etching": "add_on", "Paint protection": "add_on", "Nitrogen tires": "add_on", "Advertising fee": "fee", "Something else": "fee" };
const COPIED_LINES = { "Sale price": "price", "Tax": "tax", "Doc fee": "fee", "Title and registration": "fee", "Rebate": "incentive", "Add-on": "add_on", "Other fee": "fee" };
const INCENTIVE_WORDS = {
  loyalty: "Current owner of this brand",
  conquest: "Switching from another brand",
  military: "Military",
  first_responder: "First responder",
  graduate: "Recent graduate",
  finance_rebates: "Rebate for using their loan",
};

let brief = null;
let round = 4;
let current_vehicle = "";
let saved = { picked: null, step: 0, leave_at: null, quotes: {} };
let verdict = null;
let verdict_seq = 0;
let sheet = null;
let sheet_arg = null;
let busy = false;
// Quote states whose new price is being saved, so one paper is never recorded twice.
const saving_paper = new Set();

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function money(n) {
  if (n === null || n === undefined) return "";
  const cents = Math.abs(n % 1) > 0.004 ? 2 : 0;
  const text = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: cents, maximumFractionDigits: cents });
  return `${n < 0 ? "-" : ""}$${text}`;
}
const line_money = (category, amount) => money(category === "incentive" && amount ? -amount : amount);
async function api(method, path, body, signal) {
  const res = await fetch("/api" + path, {
    method,
    signal,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error((data.errors || ["request failed"]).join("; "));
  return data;
}

/* ---------- the quote and what was confirmed against it ---------- */

const written_quotes = () => brief.offers.filter((o) => o.is_written_quote);
function offer_id() {
  return written_quotes().some((o) => o.id === saved.picked) ? saved.picked : brief.quote_id;
}
const offer = () => brief.offers.find((o) => o.id === offer_id()) || null;
const words = () => brief.visit_lines;

function fresh_quote(o) {
  const rows = o && o.itemized ? o.lines.map((l) => ({ category: l.category, label: l.label, quoted: l.amount, amount: null, extra: false })) : [];
  return { total: o ? o.quote_total : null, lower_total: o?.lower_total?.otd ?? null, rows, own_quote: null, every_line: false, spoken: null, pushed: false, refused: false };
}

/* Stored ticks count only for lines the quote still has at the same amount. */
function reconcile(o, stored) {
  const fresh = fresh_quote(o);
  if (!stored || stored.total !== fresh.total || (stored.lower_total ?? null) !== fresh.lower_total) return fresh;
  if (stored.new_total || !o || !o.itemized) return stored;
  const before = stored.rows.filter((r) => !r.extra);
  for (const row of fresh.rows) {
    const at = before.findIndex((r) => r.category === row.category && r.label === row.label && r.quoted === row.quoted);
    if (at >= 0) row.amount = before.splice(at, 1)[0].amount;
  }
  return { ...stored, own_quote: null, rows: [...stored.rows.filter((r) => r.extra), ...fresh.rows] };
}

const quote = () => (saved.quotes[offer_id() || "none"] ||= fresh_quote(offer()));
// `new_total` is a new price on paper whose lines are still being copied; the old quote is not saved over yet.
const copying_lines = () => !!quote().new_total || !(offer()?.itemized || quote().own_quote);
const lines_left = () => quote().rows.filter((r) => !r.extra && r.amount === null).length;
const is_unsettled = () => !!verdict?.unsettled;

const is_old = (state) => Date.now() - state.saved_at > STORE_HOURS * 3600000;

/* A tab can stay open overnight, so age is checked again whenever the page is used. */
function reload_if_old() {
  if (!saved.saved_at || !is_old(saved)) return false;
  saved.saved_at = null;
  location.reload();
  return true;
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) reload_if_old(); });
window.addEventListener("pageshow", reload_if_old);
setInterval(reload_if_old, 60000);

function load_saved() {
  try {
    const stored = JSON.parse(localStorage.getItem(STORE_KEY));
    if (stored && !is_old(stored)) saved = stored;
  } catch {
    /* Without storage the visit still works; it only forgets on reload. */
  }
  const o = offer();
  const id = offer_id() || "none";
  saved.quotes[id] = reconcile(o, saved.quotes[id]);
}
function store() {
  saved.leave_at ||= Date.now() + VISIT_MINUTES * 60000;
  saved.saved_at = Date.now();
  try {
    localStorage.setItem(STORE_KEY, JSON.stringify(saved));
  } catch {
    /* see load_saved */
  }
}

/* ---------- asking the server ---------- */

function verdict_request() {
  const q = quote();
  return {
    offer_id: offer_id(),
    paperwork: q.rows.map(({ category, label, amount, extra }) => ({ category, label, amount, extra })),
    own_quote: q.own_quote,
    every_line: q.every_line,
    spoken: q.spoken,
    pushed: q.pushed,
    refused: q.refused,
    new_total: q.new_total,
  };
}

function placeholder(word, why) {
  return { code: "pending", stale: true, cls: "", word, why, line: words().read, push_line: verdict?.push_line || "", bad_rows: verdict?.bad_rows || [], unsettled: verdict?.unsettled, beat_on_screen: verdict?.beat_on_screen ?? null, limits: verdict?.limits || null };
}

/* For a switch of quote, where nothing about the old answer still holds. */
function forget_verdict() {
  verdict = null;
  verdict = placeholder("CHECKING", "");
}

async function refresh() {
  const seq = ++verdict_seq;
  // An old answer that allows signing must not stay up while the new one is on its way.
  if (verdict && (verdict.cls === "sign" || verdict.cls === "call")) verdict = placeholder("CHECKING", "");
  if (verdict) verdict.stale = true;
  render();
  let result;
  try {
    result = await api("POST", `/verdict/${encodeURIComponent(dealer_id)}`, verdict_request());
  } catch (err) {
    if (seq !== verdict_seq) return null;
    verdict = { ...placeholder("NOT CHECKED", `Don't sign yet. ${err.message}`), code: "error", cls: "counter", bad_rows: [] };
    render();
    update_limits();
    return null;
  }
  if (seq !== verdict_seq) return null;
  const q = quote();
  if (result.new_offer) {
    // Nothing is signed on lines that are not saved yet.
    verdict = placeholder("SAVING", "");
    render();
    save_paper(q, result.new_offer);
    return result;
  }
  verdict = result;
  if (result.adopted && !q.own_quote) {
    q.own_quote = result.adopted;
    q.rows = result.adopted.map((l) => ({ ...l, quoted: l.amount, extra: false }));
    q.every_line = false;
    store();
  }
  render();
  update_limits();
  return result;
}

function changed() {
  store();
  return refresh();
}

/* ---------- page ---------- */

const ICON = (paths) => `<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
const STEPS = [
  ["Arrive", ICON('<path d="M12 21s7-6.2 7-11.5A7 7 0 0 0 5 9.5C5 14.8 12 21 12 21z"/><circle cx="12" cy="9.5" r="2.5"/>')],
  ["Check", ICON('<rect x="5" y="4.5" width="14" height="16.5" rx="2"/><path d="M9 4.5V3h6v1.5M8.8 13.2l2.3 2.3 4.3-4.8"/>')],
  ["Drive", ICON('<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.2"/><path d="M3.3 10.5c5-1.6 12.4-1.6 17.4 0M12 14.2V21"/>')],
  ["Push", ICON('<path d="M8 4v15M3.5 14.5 8 19l4.5-4.5"/><path d="M20.5 8.2c-.6-1-1.6-1.4-2.7-1.4-1.5 0-2.6.7-2.6 1.9 0 2.7 5.5 1.3 5.5 4.2 0 1.3-1.2 2.1-2.8 2.1-1.4 0-2.5-.6-3-1.7M17.9 5v1.8M17.9 15v1.8"/>')],
  ["Decide", ICON('<path d="M12 21v-7M12 14 5.5 7.5M12 14l6.5-6.5M5 12V7h5M19 12V7h-5"/>')],
];
const BUBBLE = ICON('<path d="M4 5h16v11h-9l-4.5 4v-4H4z"/>');

const btn = (action, inner, cls = "", arg = "") => `<button type="button" data-a="${action}" data-v="${esc(arg)}" class="${cls}">${inner}</button>`;
const link = (href, text) => `<a class="button" href="${esc(href)}">${text}</a>`;
const say = (text, cls = "", label = "Say") => `<div class="say ${cls}"><small>${label}</small><p>${esc(text)}</p></div>`;
const tile = (action, title, sub, arg = "") => btn(action, `<b>${esc(title)}</b><span>${esc(sub)}</span>`, "tile", arg);
const card = (title, sub) => `<div class="tile"><b>${esc(title)}</b><span>${esc(sub)}</span></div>`;
const tiles = (inner, cls = "") => `<div class="tiles ${cls}">${inner}</div>`;
const main_btn = (action, text, arg = "") => btn(action, esc(text), "primary", arg);
const signal = (word, why, line, cls = "") => ({ cls, word, why, line });

function row_html(l, i) {
    const bad = verdict?.bad_rows?.includes(i);
    if (l.extra) return `<div class="row"><div class="n">${esc(l.label)}<b>${esc(line_money(l.category, l.amount))}</b></div><span class="soft">Not in quote</span>${btn("drop", "Undo", "off", i)}</div>`;
    const same = l.amount === l.quoted;
    const differs = l.amount !== null && !same;
    const shown = differs
      ? `<s>${esc(line_money(l.category, l.quoted))}</s> ${esc(line_money(l.category, l.amount))}`
      : esc(line_money(l.category, l.quoted));
    return `<div class="row ${l.amount === null ? "todo" : ""}"><div class="n">${esc(l.label)}<b>${shown}</b></div>${btn("same", "Same", same ? (bad ? "off" : "on") : "", i)}${btn("sheet", "Different", differs ? "off" : "", `differ:${i}`)}</div>`;
}

const rows_html = () => `<div class="rows">${quote().rows.map(row_html).join("")}</div>`;

function copied_html() {
  // A line without an amount was copied from a sheet they have since replaced, and is read again.
  const rows = quote().rows.map((l, i) => (l.amount === null ? row_html(l, i) : `<div class="row two_col"><div class="n">${esc(l.label)}<b>${esc(line_money(l.category, l.amount))}</b></div>${btn("drop", "Remove", "", i)}</div>`)).join("");
  const done = rows ? tile("lines_done", "That's every line", "Compare with their total") : card("Nothing to compare yet", "Copy each line from their paperwork");
  return `${rows ? `<div class="rows">${rows}</div>` : ""}${tiles(done, "one")}`;
}

const written_date = (iso) => (iso ? new Date(`${iso}T12:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "No date");
const mid_sentence = (words) => words.charAt(0).toLowerCase() + words.slice(1);
/* The quote's lines still find added fees, but the total they wrote later is the most to sign. */
function lower_total_card() {
  const lower = offer()?.lower_total;
  return lower ? tiles(card(`They wrote a lower total: ${money(lower.otd)}`, `${written_date(lower.date)}, ${mid_sentence(lower.financing_words)}. Don't sign above it.`), "one") : "";
}
const paper_above_total = () => verdict.code === "over_own_total" && quote().spoken === null;
const not_saved_card = () => (paper_above_total() ? tiles(card("Not saved as their new quote", "See My limits."), "one") : "");
/* For the limits window only: that their total ran out, or that a higher price may be accepted, would
   help the salesperson. */
function accept_note() {
  if (!paper_above_total()) return "";
  const expired = verdict.limits.own_total_expired;
  return `${expired ? `Their written total expired ${written_date(expired)}. ` : ""}To accept ${money(quote().new_total || verdict.total)}, add it as a new offer in the dashboard.`;
}
const refuse_tile = () => tile("refuse", "They won't fix it", "Time to leave");

const vin_card = () => card("Same car?", offer()?.vin ? `VIN ends in ${offer().vin.slice(-6)}` : "Ask for the VIN");

/* Each step returns its signal, its cards and its one main button. */
function step_view() {
  const v = verdict;
  const q = quote();
  const unsettled = is_unsettled() ? `${v.why} Not settled yet.` : "";
  if (saved.step === 0) {
    const o = offer();
    const about = !o ? "None yet" : `${written_date(o.date)}, ${o.itemized ? "every line" : "total only"}. ${o.financing_words}`;
    return [
      signal("ASK FOR THE PAPERWORK", "Don't talk price until you have it.", words().arrive),
      tiles(vin_card() + card("Their quote", `${o ? `${money(o.quote_total)}. ` : ""}${about}`)) + lower_total_card(),
      main_btn("go", "I have the paperwork", 1),
    ];
  }
  if (saved.step === 1) {
    if (copying_lines()) {
      // Copying the lines of a price that is too high settles nothing, so only another price does.
      if (q.new_total && v.code === "over_own_total") return [v, not_saved_card() + tiles(refuse_tile(), "one") + lower_total_card(), main_btn("sheet", "They gave a new price", "price")];
      if (!is_unsettled()) return [v, lower_total_card() + copied_html(), main_btn("sheet", "Add a line", "line")];
      return [v, tiles(refuse_tile() + tile("sheet", "Add a line", "One more from their sheet", "line")) + copied_html(), main_btn("fixed", "They fixed it")];
    }
    if (is_unsettled()) return [v, not_saved_card() + tiles(refuse_tile() + tile("sheet", "Something else extra", "Add another charge", "extra")) + lower_total_card() + rows_html(), main_btn("fixed", "They fixed it")];
    const left = lines_left();
    const cards = lower_total_card() + rows_html() + tiles(tile("sheet", "Something extra on it?", "Fees or add-ons that aren't in the quote", "extra"), "one");
    const settled = !left && !v.stale && !v.unchecked && !["every_line", "too_high", "spoken", "spoken_no_beat", "over_own_total"].includes(v.code);
    // Lines copied off a new sheet have no earlier quote to match, only its total.
    const [word, why] = v.new_sheet ? ["EVERY LINE ADDS UP", `It adds up to their new total, ${money(v.total)}.`] : ["EVERY LINE MATCHES", `The total is ${money(v.total)}.`];
    const shown = settled ? signal(word, why, words().matches, "sign") : v;
    return [shown, cards, left ? main_btn("next_line", `${left} left to check`) : main_btn("go", "Next: test drive", 2)];
  }
  if (saved.step === 2) {
    return [
      signal("TEST DRIVE", unsettled || "Drive the car you're buying, not one like it.", words().drive),
      tiles(vin_card() + tile("sheet", "Add-ons on it?", "Add what they charge", "extra")),
      main_btn("go", "Done driving", 3),
    ];
  }
  if (saved.step === 3) {
    if (is_unsettled()) return [v, "", main_btn("go", "Back to the paperwork", 1)];
    const not_asked = brief.incentives.filter((i) => !i.asked && !i.offered).length;
    return [
      signal("PUSH ONCE", "Say it, then stay quiet.", v.push_line, "counter"),
      tiles(tile("pushed", "They said no", "See what to do") + tile("sheet", "Offers to ask about", `${not_asked} not asked yet`, "offers")),
      main_btn("sheet", "They gave a price", "price"),
    ];
  }
  const leave = tile("sheet", "Leave", "What to say", "leave");
  const extras = tile("sheet", "They added extras", "Add the charge", "extra");
  if (v.cls === "leave") {
    const other = is_unsettled() ? tile("fixed", "They fixed it", "Check the lines again") : card("Nothing is signed", "You can go");
    return [v, tiles(tile("sheet", "They gave a new price", "Before you go", "price") + other), main_btn("finish", "I left", "Left without signing")];
  }
  if (v.cls === "sign") return [v, tiles(extras + leave), main_btn("finish", "I signed", "Signed")];
  if (v.cls === "call") return [v, tiles(tile("finish", "I signed", "Save it to notes", "Signed") + leave), main_btn("limits", "Show my limits")];
  if (q.spoken !== null) return [v, tiles(extras + leave), main_btn("sheet", "It's on paper now", "price")];
  const push = v.code === "push";
  return [v, not_saved_card() + tiles(leave, "one"), main_btn("go", push ? "Go to the push" : "Back to the paperwork", push ? 3 : 1)];
}

function leave_by() {
  const at = new Date(saved.leave_at || Date.now() + VISIT_MINUTES * 60000);
  return at.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }).replace(/\s?[AP]M$/i, "");
}

const financing_note = (words) => (words ? `<small>${esc(words)}</small>` : "");

function render() {
  if (!verdict) return;
  const [s, cards, main] = step_view();
  const known = verdict.limits;
  const written = offer()?.quote_total ?? null;
  const lower = offer()?.lower_total?.otd ?? null;
  const on_paper = quote().new_total || (known && known.on_paper);
  const price_label = on_paper ? "On their paper" : lower !== null ? "Their lower total" : "Their quote";
  const price = quote().new_total || (on_paper ? verdict.total : lower ?? written);
  // A price above theirs would show the salesperson that they are the lowest.
  const rival = brief.best_competing;
  const beat = known ? verdict.beat_on_screen : rival?.on_screen ? rival.otd : null;
  const price_words = price === null ? "" : on_paper ? brief.new_price_words : (lower !== null ? offer().lower_total : offer()).financing_words;
  const beat_text = beat !== null ? money(beat) : (known ? known.beat !== null : rival) ? "See limits" : "None yet";
  app.innerHTML = `<header class="top"><span>Leave by <b>${esc(leave_by())}</b></span>${btn("sheet", "More", "", "more")}</header>
    <div class="nums">
      <div><small>${price_label}</small><b>${price === null ? "None yet" : esc(money(price))}</b>${financing_note(price_words)}</div>
      <div><small>Price to beat</small><b>${esc(beat_text)}</b>${financing_note(beat === null ? "" : brief.rival_words)}</div>
      ${btn("limits", `<small>${known?.sold_note || paper_above_total() ? "My limits &bull; note" : "My limits"}</small><b>Show</b>`)}
    </div>
    <main>
      <section class="signal"><div class="verdict ${s.cls}" role="status"><b>${esc(s.word)}</b><span>${esc(s.why)}</span></div>${say(s.line, "huge")}</section>
      ${cards}
    </main>
    <div class="dock">${main}${btn("sheet", `${BUBBLE}<span>They said...</span>`, "said", "said")}</div>
    <nav aria-label="Visit steps">${STEPS.map(([name, icon], i) => `<button type="button" data-a="go" data-v="${i}" ${i === saved.step ? 'aria-current="step"' : ""}>${icon}<span>${name}</span></button>`).join("")}</nav>`;
}

/* ---------- sheets ---------- */

const panel = (title, body, foot = "") => `<div class="sheet" role="dialog" aria-label="${esc(title)}"><div class="head"><h2>${esc(title)}</h2>${btn("close", "Close", "plain")}</div><div class="body">${body}</div>${foot ? `<div class="foot">${foot}</div>` : ""}</div>`;
const amount_field = (extra = "") => `<input class="field" id="amount" inputmode="decimal" autocomplete="off" placeholder="$0" ${extra}>`;
const chips = (names) => `<div class="chips">${names.map((n) => btn("chip", esc(n), sheet_arg === n ? "on" : "", n)).join("")}</div>`;
const their_replies = () => brief.visit_replies.map((r, i) => ({ ...r, i })).filter((r) => sheet_arg === "all" || r.first);
const visit_notes = () => brief.messages.filter((m) => m.channel === "visit" || m.channel === "phone").reverse();

function script_html(s) {
  const beat = brief.best_competing?.on_screen ? money(brief.best_competing.otd) : "[best written number]";
  const fill = (text) => esc(String(text).replaceAll("[best written number]", beat));
  const parts = [["Goal", s.goal], ["If they call", s.opener_incoming], ["If you call", s.opener_callback], ["Ask", s.the_ask], ["Time limit", s.time_limit], ["Push once", s.push_once], ["If they keep pushing", s.if_they_keep_pushing], ["Walking out", (s.walkout || []).join(" ")], ["Before leaving", s.before_leaving], ["Close", s.close]];
  return `<details><summary>${esc(s.title)}</summary>
    ${parts.filter(([, text]) => text).map(([name, text]) => `<p><b>${name}.</b> ${fill(text)}</p>`).join("")}
    ${(s.replies || []).map((r) => `<p><span class="soft">${fill(r.when)}</span><br>${fill(r.say)}</p>`).join("")}</details>`;
}

function about_html() {
  const o = offer();
  const vehicle = brief.vehicles.find((v) => o && v.id === o.vehicle_id);
  const facts = [
    ["Car", vehicle ? [vehicle.year, vehicle.make, vehicle.model, vehicle.trim].filter(Boolean).join(" ") : ""],
    ["VIN ends in", o?.vin?.slice(-6)],
    ["Written", o ? `${written_date(o.date)}, ${o.itemized ? "every line" : "total only"}` : "Nothing yet"],
    ["Financing", o?.financing_words],
    [o?.msrp_source === "sticker" ? "Sticker price" : "Quoted MSRP", o?.msrp ? money(Number(o.msrp)) : ""],
    ["Lower total they wrote", o?.lower_total ? `${money(o.lower_total.otd)}, ${written_date(o.lower_total.date)}, ${mid_sentence(o.lower_total.financing_words)}` : ""],
    ["Days on lot", o?.days_on_lot],
  ];
  const rows = facts.filter(([, value]) => value).map(([name, value]) => `<div class="row fact"><span class="soft">${name}</span><b>${esc(value)}</b></div>`).join("");
  const warning = o?.msrp_note ? `<p>${esc(o.msrp_note)}</p>` : "";
  const others = written_quotes().length > 1;
  return `<div class="rows">${rows}</div>${warning}${others ? btn("sheet", "Check a different quote from this dealer", "", "quotes") : ""}`;
}

const SHEETS = {
  said: () => panel("What did they say?", `<div class="push_down"></div><div class="they">${btn("sheet", "They gave a new price", "price_key", "price")}</div>
    <div class="they">${their_replies().map((r) => btn("reply", `"${esc(r.they)}"`, "", r.i)).join("")}</div>
    ${sheet_arg === "all" ? "" : btn("more_replies", "More things they say", "plain")}`),
  reply: () => {
    const r = brief.visit_replies[sheet_arg];
    return panel(`"${r.they}"`, `${say(r.say, "huge")}${say(r.also, "", "If they push")}<details><summary>Why they say this</summary><p>${esc(r.why)}</p></details>`,
      btn("sheet", "They said something else", "", "said") + btn("log", "Save to notes", "", sheet_arg));
  },
  extra: () => panel("What did they add?", `${chips(Object.keys(EXTRAS))}<label>How much?${amount_field()}</label>${btn("extra_save", "Add it", "primary")}`),
  line: () => panel("Add a line", `${chips(Object.keys(COPIED_LINES))}<label>How much?${amount_field()}</label>${btn("line_save", "Add it", "primary")}`),
  differ: () => {
    const l = quote().rows[sheet_arg];
    return panel(`${l.label} on their paperwork`, `<p class="soft">${copying_lines() ? "Their last sheet said" : "Your quote says"} ${esc(line_money(l.category, l.quoted))}</p>${amount_field('aria-label="Amount on their paperwork"')}${btn("differ_save", "Save", "primary")}${btn("missing", "It's not on there at all")}`);
  },
  price: () => panel("Their new price", `<label>Out-the-door total${amount_field(`value="${esc(quote().spoken ?? "")}"`)}</label><p class="soft">Is it on paper?</p>${btn("price_said", "No, they only said it")}${btn("price_written", "Yes, it's on the buyer's order")}`),
  note: () => panel("Notes", `<textarea id="note" rows="3" placeholder="What they said, who said it" aria-label="Note"></textarea>${btn("note_save", "Save note", "primary")}
    ${visit_notes().map((m) => `<div class="note"><small>${esc(m.date)}</small> ${esc(m.summary)}</div>`).join("")}`),
  offers: () => panel("Offers to ask about", `${say(`Which offers do I qualify for?${current_vehicle ? ` I drive a ${current_vehicle}.` : ""}`)}<p class="soft">Tap to change</p>
    ${brief.incentives.map((i) => btn("incentive", `<b>${esc(INCENTIVE_WORDS[i.name] || i.name)}</b><span>${i.offered ? "They offered it" : i.asked ? "Asked" : "Not asked"}</span>`, "spread", i.name)).join("")}`),
  scripts: () => panel("Phone call scripts", brief.phone_scripts.map(script_html).join("")),
  quote: () => panel("About this quote", about_html()),
  quotes: () => panel("Which quote?", written_quotes().map((o) => btn("pick", `<b>${esc(money(o.quote_total))}</b><span>${esc(written_date(o.date))}, ${o.itemized ? "every line" : "total only"}<br>${esc(o.financing_words)}</span>`, `spread ${o.id === offer_id() ? "on" : ""}`, o.id)).join("")),
  more: () => {
    const d = brief.dealer;
    const call = d.phone ? link(`tel:${d.phone.replace(/[^\d+]/g, "")}`, `Call ${esc(d.contacts || d.name)}`) : "";
    return panel("More", `${btn("sheet", "Notes", "", "note")}${btn("sheet", "About this quote", "", "quote")}${btn("sheet", "Phone call scripts", "", "scripts")}
      ${link(`/brief/${encodeURIComponent(d.id)}`, "Print the cheatsheet")}${call}${link("/", "Dashboard (shows other dealers)")}
      <p class="soft">${esc([d.name, d.contacts, d.phone, d.email].filter(Boolean).join(" | "))}</p>`);
  },
  leave: () => panel("Leave", say(words().email_it, "huge") + say(words().goodbye, "", "Then"), btn("sheet", "They said...", "", "said") + btn("close", "Back")),
};

function show_sheet(name, arg = null) {
  sheet = name;
  sheet_arg = arg;
  sheet_root.innerHTML = name ? SHEETS[name]() : "";
  document.body.classList.toggle("locked", !!name);
}
const close_sheet = () => show_sheet(null);

/* ---------- limits window ---------- */

/* While the server has not answered, the latest price on hand may be the one before. */
function render_limits() {
  const { latest_kind, quote: written, target, beat, financed_beat, financed_beat_sold, walk_away, sold_note } = verdict.limits;
  const latest = verdict.stale ? null : verdict.limits.latest;
  const unknown = verdict.code === "error" ? "not checked" : "checking";
  const gap = (limit, under, over) => (latest === null || limit === null ? "" : latest <= limit ? `${money(limit - latest)} ${under}` : `${money(latest - limit)} ${over}`);
  const how = { spoken: "only spoken", paperwork: "on their paperwork", quoted: "same as the quote" }[latest_kind];
  const change = latest === null || written === null ? "" : latest === written ? "in writing" : latest < written ? `${money(written - latest)} lower now` : `${money(latest - written)} higher now`;
  const row = (label, sub, value, cls = "", missing = "None") => `<div class="limit ${cls}"><div><b>${label}</b><span>${esc(sub)}</span></div><strong>${esc(value === null ? missing : money(value))}</strong></div>`;
  const sentences = (...parts) => parts.filter(Boolean).join(". ");
  const no_beat = financed_beat === null ? "no other written price" : "no price without financing";
  const lower = offer()?.lower_total;
  limits_box.innerHTML = `<div class="limits_body"><h2>My limits</h2>
    ${sold_note ? `<p class="sold_note">${esc(sold_note)}</p>` : ""}
    ${accept_note() ? `<p class="sold_note">${esc(accept_note())}</p>` : ""}
    ${row("Their latest price", verdict.stale ? unknown : latest === null ? "nothing yet" : how, latest, "latest", verdict.stale ? "..." : "None")}
    ${row("My target", target === null ? "not set" : gap(target, "under it", "over it"), target)}
    ${row("Price to beat", beat === null ? no_beat : sentences(gap(beat, "under it", "over it"), brief.rival_words), beat)}
    ${financed_beat === null ? "" : row("Lowest with financing", sentences(gap(financed_beat, "under it", "over it"), financed_beat_sold ? "That car is sold" : ""), financed_beat)}
    ${row("Leave above", walk_away === null ? "not set" : gap(walk_away, "of room left", "too high"), walk_away)}
    ${row("Their quote", written === null ? "nothing in writing" : sentences(change, offer().financing_words), written)}
    ${lower ? row("Their lower total", sentences(lower.expired ? `expired ${written_date(lower.expiry)}` : "the most to sign", lower.financing_words), lower.otd) : ""}
    <button type="button" class="primary" data-a="hide_limits">Hide</button></div>`;
}
function show_limits() {
  if (!verdict?.limits) return;
  render_limits();
  limits_box.showModal();
}
function update_limits() {
  if (limits_box.open && verdict?.limits) render_limits();
}
limits_box.addEventListener("click", (e) => {
  // A tap on the backdrop lands on the dialog element itself.
  if (e.target === limits_box) limits_box.close();
});
function clear_limits() {
  limits_box.innerHTML = "";
}
limits_box.addEventListener("close", clear_limits);
// The browser may bring this page back from its cache, which would reopen the window.
window.addEventListener("pagehide", () => {
  limits_box.close();
  clear_limits();
});

/* ---------- actions ---------- */

let toast_timer = null;
function flash(text) {
  const box = document.getElementById("toast");
  box.textContent = text;
  box.hidden = false;
  clearTimeout(toast_timer);
  toast_timer = setTimeout(() => { box.hidden = true; }, 2200);
}

function typed_amount(allow_zero = false) {
  const text = document.getElementById("amount").value.replace(/[$,\s]/g, "");
  const n = Number(text);
  return text !== "" && Number.isFinite(n) && (allow_zero ? n >= 0 : n > 0) ? n : null;
}

function go(step) {
  saved.step = Number(step);
  close_sheet();
  store();
  render();
  scrollTo(0, 0);
}

/* An extra goes on top where it is seen; a copied line keeps the order of their paperwork. */
function add_row(category, label, amount) {
  const row = { category, label, quoted: null, amount, extra: true };
  if (copying_lines()) quote().rows.push(row);
  else quote().rows.unshift(row);
  close_sheet();
  changed();
}

function set_amount(index, amount) {
  quote().rows[index].amount = amount;
  close_sheet();
  changed();
}

const stamp = () => {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return { date: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`, time: `${pad(d.getHours())}:${pad(d.getMinutes())}` };
};

/* One write at a time, so a double tap cannot record a price or a note twice. */
async function save_once(what, work) {
  if (busy) return;
  busy = true;
  try {
    await work();
  } catch (err) {
    flash(`${what} not saved: ${err.message}`);
  } finally {
    busy = false;
  }
}

async function add_note(text) {
  const at = stamp();
  const row = await api("POST", "/messages", { dealer_id, date: at.date, direction: "in", channel: "visit", round: String(round), subject: "Visit note", summary: `${at.time} ${text}` });
  brief.messages.push(row);
}

function new_offer(o, price, more) {
  const at = stamp();
  return {
    dealer_id,
    vehicle_id: o?.vehicle_id || brief.vehicles[0]?.id || "",
    round: String(round),
    date: at.date,
    otd: price.toFixed(2),
    buyers_order: "no",
    vin: o?.vin || "",
    msrp: o?.msrp || "",
    msrp_source: o?.msrp_source || "",
    days_on_lot: o?.days_on_lot || "",
    ...more,
    notes: `${at.time} ${more.notes}`,
  };
}

function save_spoken(price) {
  return save_once("Price", async () => {
    const q = quote();
    q.spoken = price;
    q.pushed = true;
    saved.step = 4;
    close_sheet();
    changed();
    scrollTo(0, 0);
    await api("POST", "/offers", new_offer(offer(), price, { otd_kind: "estimate", notes: "spoken at the visit" }));
    flash("Saved as spoken");
  });
}

/* A new price on paper only says the total, so its lines are copied again. What was read off the
   last sheet is offered back to be ticked, apart from sale price and tax, which move with the price,
   and anything the page objected to, which has to be added again on purpose. */
function start_new_paper(price) {
  const q = quote();
  const against_quote = !copying_lines();
  const objected_to = (r) => r.category === "add_on" || (against_quote && (r.extra || (r.category === "incentive" ? r.amount < r.quoted : r.amount > r.quoted)));
  // After an earlier new price, lines wait with no amount until they are ticked again.
  const on_sheet = (r) => r.amount ?? (q.new_total ? r.quoted : null);
  const carried = q.rows
    .filter((r) => on_sheet(r) && r.category !== "price" && r.category !== "tax" && !objected_to(r))
    .map((r) => ({ category: r.category, label: r.label, amount: null, quoted: on_sheet(r), extra: false }));
  Object.assign(q, { new_total: price, rows: carried, own_quote: null, every_line: false, spoken: null, pushed: true, refused: false });
  forget_verdict();
  go(1);
  changed();
  return save_once("Note", () => add_note(`New price on paper: ${money(price)}`));
}

/* The offer an earlier try already saved, when only its answer was lost. */
function saved_already(fields) {
  return brief.offers.find((o) => o.date === fields.date
    && o.vehicle_id === fields.vehicle_id
    && o.vin === fields.vin
    && ["otd", "sale_price", "tax"].every((k) => Number(o[k]) === Number(fields[k]))
    && ["fees", "add_ons", "incentives"].every((k) => o[k] === fields[k]));
}

/* `paper` is the state of the quote the price was entered against. */
async function save_paper(paper, lines) {
  if (saving_paper.has(paper)) return;
  saving_paper.add(paper);
  const source_id = offer_id();
  const id = encodeURIComponent(dealer_id);
  const timeout = AbortSignal.timeout(SAVE_TIMEOUT_MS);
  const fields = new_offer(offer(), paper.new_total, { ...lines, otd_kind: "itemized", notes: NEW_SHEET_NOTE });
  try {
    brief = await api("GET", `/brief/${id}`, undefined, timeout);
    let row = saved_already(fields);
    if (!row) {
      row = await api("POST", "/offers", fields, timeout);
      brief = await api("GET", `/brief/${id}`, undefined, timeout);
    }
    if (source_id) saved.quotes[source_id] = fresh_quote(brief.offers.find((o) => o.id === source_id));
    else delete saved.quotes.none;
    const fresh = fresh_quote(brief.offers.find((o) => o.id === row.id));
    // The buyer has just read every one of these lines off the paper.
    fresh.rows.forEach((r) => { r.amount = r.quoted; });
    saved.quotes[row.id] = { ...fresh, pushed: true };
    saved.picked = row.id;
    flash("Saved as their written quote");
    forget_verdict();
  } catch {
    paper.every_line = false;
    flash(`Save not confirmed. Tap "That's every line" to try again.`);
  } finally {
    saving_paper.delete(paper);
  }
  changed();
}

const ACTIONS = {
  close: close_sheet,
  sheet(v) {
    const [name, arg] = v.split(":");
    show_sheet(name, arg === undefined ? null : Number(arg));
  },
  more_replies: () => show_sheet("said", "all"),
  reply: (v) => show_sheet("reply", Number(v)),
  chip(v) {
    const typed = document.getElementById("amount").value;
    show_sheet(sheet, v);
    document.getElementById("amount").value = typed;
  },
  go,
  limits: show_limits,
  hide_limits: () => limits_box.close(),
  same(i) {
    quote().rows[i].amount = quote().rows[i].quoted;
    changed();
  },
  differ_save() {
    const n = typed_amount(true);
    if (n !== null) set_amount(sheet_arg, n);
  },
  missing: () => set_amount(sheet_arg, 0),
  drop(i) {
    quote().rows.splice(Number(i), 1);
    Object.assign(quote(), { every_line: false, refused: false });
    changed();
  },
  extra_save() {
    const n = typed_amount();
    if (n === null) return;
    const name = sheet_arg || "Something else";
    add_row(EXTRAS[name], name === "Something else" ? "Extra charge" : name, n);
  },
  line_save() {
    const n = typed_amount();
    if (n === null) return;
    const name = sheet_arg || "Other fee";
    add_row(COPIED_LINES[name], name, n);
  },
  async lines_done() {
    const q = quote();
    q.every_line = true;
    const result = await changed();
    if (result?.code !== "every_line") return;
    q.every_line = false;
    store();
    const listed = q.rows.reduce((t, l) => t + (l.category === "incentive" ? -l.amount : l.amount), 0);
    flash(result.unchecked ? result.why : `${money(Math.round(((q.new_total || (q.lower_total ?? q.total)) - listed) * 100) / 100)} is still missing`);
  },
  /* They hand over a new sheet, so nothing read off the old one still counts. */
  fixed() {
    // The rows to remove are only known once the server has judged the rows as they are now.
    if (verdict.stale) return;
    const q = quote();
    if (copying_lines()) {
      q.rows = q.rows
        .filter((_, i) => !verdict.bad_rows.includes(i))
        .map((r) => ({ ...r, quoted: r.amount ?? r.quoted, amount: null, extra: false }));
    } else {
      q.rows = q.rows.filter((r) => !r.extra).map((r) => ({ ...r, amount: null }));
    }
    Object.assign(q, { every_line: false, refused: false });
    go(1);
    changed();
  },
  refuse() {
    quote().refused = true;
    go(4);
    changed();
  },
  pushed() {
    quote().pushed = true;
    go(4);
    changed();
  },
  next_line: () => document.querySelector(".row.todo")?.scrollIntoView({ block: "center" }),
  price_said() {
    const n = typed_amount();
    if (n !== null) save_spoken(n);
  },
  price_written() {
    const n = typed_amount();
    if (n !== null) start_new_paper(n);
  },
  log: (i) => save_once("Note", async () => {
    await add_note(`They said: "${brief.visit_replies[i].they}"`);
    close_sheet();
    flash("Saved to notes");
  }),
  note_save: () => save_once("Note", async () => {
    const text = document.getElementById("note").value.trim();
    if (!text) return;
    await add_note(text);
    close_sheet();
    flash("Note saved");
  }),
  finish: (what) => save_once("Note", async () => {
    const price = verdict.limits?.latest;
    await add_note(price === null || price === undefined ? what : `${what} at ${money(price)}`);
    flash("Saved to notes");
  }),
  incentive: (name) => save_once("Offer", async () => {
    const list = brief.incentives.map((i) => ({ ...i }));
    const item = list.find((i) => i.name === name);
    // Not asked, then asked, then offered, then back to not asked.
    if (item.offered) item.asked = item.offered = false;
    else if (item.asked) item.offered = true;
    else item.asked = true;
    const names = (key) => list.filter((i) => i[key]).map((i) => i.name).join("; ");
    await api("PATCH", `/dealers/${encodeURIComponent(dealer_id)}`, { incentives_asked: names("asked"), incentives_offered: names("offered") });
    brief.incentives = list;
    show_sheet("offers");
    render();
  }),
  pick(id) {
    saved.picked = id;
    // Picking a quote by hand drops a new price that was never completed against it.
    if (saved.quotes[id]?.new_total) delete saved.quotes[id];
    saved.quotes[id] = reconcile(offer(), saved.quotes[id]);
    forget_verdict();
    go(1);
    changed();
  },
};

document.addEventListener("click", (e) => {
  const button = e.target.closest("[data-a]");
  if (!button || reload_if_old()) return;
  if (saving_paper.size && EDITS.has(button.dataset.a)) flash("Still saving. Try again in a moment.");
  else ACTIONS[button.dataset.a](button.dataset.v);
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  // Closed here as well as by the dialog itself, which not every engine does for every key press.
  if (limits_box.open) limits_box.close();
  else if (sheet) close_sheet();
});

(async () => {
  try {
    const [loaded, state] = await Promise.all([api("GET", `/brief/${encodeURIComponent(dealer_id)}`), api("GET", "/state")]);
    brief = loaded;
    round = state.round.current;
    current_vehicle = state.config.buyer?.current_vehicle || "";
    document.title = `Visit: ${brief.dealer.name}`;
    load_saved();
    forget_verdict();
    refresh();
  } catch (err) {
    app.innerHTML = `<p class="loading">Could not load this dealer (${esc(dealer_id)}): ${esc(err.message)}</p><p class="loading"><a href="/">Back to the dashboard</a></p>`;
  }
})();
