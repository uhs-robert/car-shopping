"use strict";
/* Plain-JS dashboard. All validation and price math live in the Python core; this file only
   renders what the API returns and shows the server's error messages. */

const NAV = [
  ["overview", "Overview"], ["offers", "Offers"], ["cars", "Cars"], ["dealers", "Dealers"], ["trade", "Trade-ins"],
  ["actions", "Actions"], ["messages", "Messages"], ["drafts", "Drafts"], ["playbook", "Playbook"], ["settings", "Settings"],
];
const TABLE_TITLES = {
  dealers: "dealer", offers: "offer", trade_offers: "trade-in", messages: "message", tasks: "task", vehicles: "vehicle",
};
const MULTILINE = new Set(["notes", "summary", "contacts", "drive_notes"]);
// List columns typed one item per line and stored as "a; b".
const ONE_PER_LINE = new Set(["pros", "cons"]);
// Pages reached from the Cars section, which stays highlighted on them.
const UNDER_CARS = new Set(["models", "compare"]);
const PURPOSE_LABELS = { price_request: "asked for a price", counter: "counter", confirm: "asked to confirm their quote", other: "something else" };
const SOLD_WARNING = "The car behind this price is marked sold, so there may be no car to buy at it.";

let state = null;
let schema = null;
let tactics = null;
let drafts = [];
const DRAFT_STATUSES = ["draft", "approved", "saved", "sent"];

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const money = (v) => {
  if (v === "" || v === null || v === undefined) return "";
  const n = Number(v);
  return (n < 0 ? "-$" : "$") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
};
const by_id = (rows, id) => rows.find((r) => r.id === id);
const dealer_name = (id) => (by_id(state.dealers, id) || { name: id || "" }).name;
const vehicle_label = (id) => {
  const v = by_id(state.vehicles, id);
  return v ? [v.year, v.make, v.model, v.trim].filter(Boolean).join(" ") : id || "";
};

async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const res = await fetch("/api" + path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw { status: res.status, errors: data.errors || ["request failed"] };
  return data;
}

async function reload() {
  [state, drafts] = await Promise.all([api("GET", "/state"), api("GET", "/drafts?body=1")]);
}

/* ---------- small renderers ---------- */

function waiting_tag(dealer_id) {
  const w = state.waiting[dealer_id];
  if (!w) return "";
  return `<span class="tag ${w.owes === "buyer" ? "warn" : ""}">${w.owes === "buyer" ? "you owe a reply" : "they owe a reply"} since ${esc(w.since || "an undated message")}</span>`;
}
function waiting_html() {
  const names = (owes) => Object.entries(state.waiting).filter(([, w]) => w.owes === owes)
    .map(([id, w]) => `<li>${esc(dealer_name(id))} <span class="muted">since ${esc(w.since || "an undated message")}</span></li>`).join("");
  const card = (owes, title) => `<div class="card"><div class="muted">${title}</div>${names(owes) ? `<ul>${names(owes)}</ul>` : '<div class="muted">Nobody</div>'}</div>`;
  return `<h2>Who owes the next reply</h2><div class="grid">${card("buyer", "You owe")}${card("dealer", "They owe")}</div>`;
}
/* ---------- sorting ---------- */

// Kept here, not in the page, because render() rebuilds every table after an edit.
const sorts = {}; // table key -> { column, direction: 1 | -1 }
const is_blank = (v) => v === null || v === undefined || v === "";
const number_or_null = (v) => (is_blank(v) ? null : Number(v));
const compare_values = (a, b) => (typeof a === "number" && typeof b === "number" ? a - b : String(a).localeCompare(String(b), "en", { numeric: true, sensitivity: "base" }));
const least = (values) => values.filter((v) => !is_blank(v)).sort(compare_values)[0] ?? null;

// A value in parts is ordered part by part, and blanks stay last in both directions.
function order_values(a, b, direction) {
  const x = [a].flat(), y = [b].flat();
  for (let i = 0; i < x.length; i++) {
    const order = is_blank(x[i]) || is_blank(y[i]) ? is_blank(x[i]) - is_blank(y[i]) : direction * compare_values(x[i], y[i]);
    if (order) return order;
  }
  return 0;
}

/* One table's `items` in the chosen order, with its heading cells and the "Sort by" menu for when
   the headings are hidden. A column is { label, value(item), words? }; without `value` it cannot be
   sorted. `initial` names the column and direction the items already arrive in. */
function sort_table(key, columns, items, initial) {
  const sort = sorts[key] || initial;
  const chosen = sort && columns.find((c) => c.value && c.label === sort.column);
  const sorted = !chosen ? items : [...items].sort((a, b) => order_values(chosen.value(a), chosen.value(b), sort.direction));
  const heads = columns.map((c) => {
    if (!c.value) return `<th>${esc(c.label)}</th>`;
    const on = c === chosen ? sort.direction : 0;
    const [aria, arrow] = { 1: ["ascending", "&#9650;"], 0: ["none", ""], "-1": ["descending", "&#9660;"] }[on];
    return `<th aria-sort="${aria}"><button type="button" class="sort" data-sort="${esc(key)}" data-column="${esc(c.label)}" data-direction="${on === 1 ? -1 : 1}">${esc(c.label)}<span class="arrow" aria-hidden="true">${arrow}</span></button></th>`;
  }).join("");
  return { items: sorted, heads, menu: items.length > 1 ? sort_menu(key, columns, items, chosen && sort, initial) : "" };
}

function sort_menu(key, columns, items, sort, initial) {
  const words = (c) => {
    const first = items.map(c.value).find((v) => !is_blank(v));
    if (first === undefined) return ["ascending", "descending"];
    if (typeof first === "number" || /^\d+$/.test(first)) return ["low to high", "high to low"];
    return /^\d{4}-\d\d-\d\d$/.test(first) ? ["earliest first", "latest first"] : ["A to Z", "Z to A"];
  };
  // The applied column stays listed even when blank in every row, or the menu would name another one.
  const offered = (c) => c.value && (c.label === sort?.column || items.some((item) => !is_blank(c.value(item))));
  const options = columns.filter(offered).flatMap((c) => (c.words || words(c)).map((text, i) => {
    const direction = i ? -1 : 1;
    const selected = sort && sort.column === c.label && sort.direction === direction;
    return `<option value="${direction}:${esc(c.label)}" ${selected ? "selected" : ""}>${esc(c.label)}: ${text}</option>`;
  }));
  return `<label class="sort_menu">Sort by <select data-sort_menu="${esc(key)}">${initial ? "" : '<option value="">Default order</option>'}${options.join("")}</select></label>`;
}

// The control that was used gets the focus back, so the keyboard stays where it was.
function render_keeping_focus(control, selector) {
  const at = [...document.querySelectorAll(selector)].indexOf(control);
  render();
  document.querySelectorAll(selector)[at]?.focus();
}

/* ---------- tables ---------- */

// With "stack", a phone shows each row as a card, naming every value by its column. A column with
// no heading holds buttons and is not sortable.
function table_html(key, headers, rows, cls = "", initial) {
  if (!rows.length) return '<p class="muted">Nothing here yet.</p>';
  const cell = (c) => (c && c.html !== undefined ? c.html : esc(c && c.text !== undefined ? c.text : c));
  const sort_value = (c) => (c && typeof c === "object" ? (c.sort !== undefined ? c.sort : c.text) : c);
  const columns = headers.map((label, i) => ({ label, value: label ? (cells) => sort_value(cells[i]) : null }));
  const sorted = sort_table(key, columns, rows, initial);
  const td = (c, i) => `<td${c && c.num ? ' class="num"' : ""}${cls && headers[i] && i ? ` data-label="${esc(headers[i])}"` : ""}>${cls ? `<span>${cell(c)}</span>` : cell(c)}</td>`;
  return `${cls ? sorted.menu : ""}<div class="table_wrap"><table class="${cls}"><thead><tr>${sorted.heads}</tr></thead><tbody>${sorted.items
    .map((cells) => `<tr>${cells.map(td).join("")}</tr>`)
    .join("")}</tbody></table></div>`;
}
// `sort` is the value to order by when what is shown would order wrongly.
const num = (text, sort) => ({ num: true, text, sort });
const raw = (html, sort) => ({ html, sort });
function row_buttons(table, id) {
  return `<div class="row_actions"><button data-edit="${table}:${esc(id)}">Edit</button><button class="danger" data-delete="${table}:${esc(id)}">Delete</button></div>`;
}
function value_html(v) {
  if (v === null || v === undefined || v === "") return "";
  if (Array.isArray(v)) return `<ul>${v.map((x) => `<li>${value_html(x)}</li>`).join("")}</ul>`;
  if (typeof v === "object") {
    return `<dl>${Object.entries(v).map(([k, x]) => `<dt class="muted">${esc(k.replace(/_/g, " "))}</dt><dd>${value_html(x)}</dd>`).join("")}</dl>`;
  }
  return `<span>${esc(v)}</span>`;
}

/* ---------- the offers board ---------- */

const CONDITION_LABELS = { with: "With their financing", without: "Without", unconfirmed: "Not confirmed" };

const SHORT_LABELS = { with: "With", without: "Without", unconfirmed: "Not confirmed" };

const price_button = (id, text) => `<button class="price_link" data-edit="offers:${esc(id)}">${esc(text)}</button>`;

function dealer_discount_html(discount) {
  if (!discount) return "";
  const marks = [discount.dealer_msrp ? "dealer's MSRP" : "", discount.may_include_rebates ? "may include rebates" : ""].filter(Boolean);
  const words = discount.rating ? `Dealer discount ${money(discount.amount)} (${discount.pct.toFixed(1)}%), ${esc(discount.rating)}` : "No dealer discount";
  return `<div class="small">${words}</div>${marks.length ? `<div class="small muted">${marks.join(", ")}</div>` : ""}`;
}

function quote_html(quote, index) {
  const offer = by_id(state.offers, quote.id);
  const car = offer.car_id && car_of(offer.car_id);
  const vin = car ? `<a class="vin" href="${car_href(car.id)}">${esc(quote.vin_label)}</a>` : esc(quote.vin_label);
  // An outdated price is never drawn as the main one, even when nothing else is left in its column.
  const under = index > 0 || quote.outdated;
  const beside = [
    quote.apr ? `${esc(quote.apr)}% APR` : "",
    under ? esc(quote.solid) : "",
    under && quote.expiry ? esc(`${quote.expired ? "expired" : "expires"} ${short_date(quote.expiry)}`) : "",
  ].filter(Boolean).join(", ");
  const tags = [
    quote.not_itemized ? '<span class="tag warn">not itemized</span>' : "",
    quote.add_ons ? `<span class="tag warn">add-ons ${money(quote.add_ons)}</span>` : "",
    quote.car_sold ? '<span class="tag bad">car sold</span>' : "",
  ].join("");
  return `<div class="quote${under ? " under" : ""}${quote.outdated ? " outdated" : ""}">
    <div>${price_button(quote.id, money(quote.otd))} <span class="small muted">${beside}</span></div>
    ${dealer_discount_html(quote.dealer_discount)}
    ${quote.loan_sentences.length ? `<div class="small loan">${quote.loan_sentences.map(esc).join(" ")}</div>` : ""}
    <div class="small muted">${vin}</div>${tags ? `<div>${tags}</div>` : ""}${quote.note ? `<div class="small muted">${esc(quote.note)}</div>` : ""}</div>`;
}

// One value when every price on the line agrees, else one per price, named by its column.
function per_price(items, show) {
  const shown = items.map(show);
  if (new Set(shown).size < 2) return shown[0] || "";
  return items.map((item, i) => (shown[i] ? `<div><span class="small muted">${SHORT_LABELS[item.condition]}:</span> ${shown[i]}</div>` : "")).join("");
}

const solid_html = (s) => `${esc(s.text)}${s.lines_missing ? ' <div class="small muted">lines not recorded</div>' : ""}`;
const expiry_html = (e) => {
  if (!e.date) return "";
  return e.expired ? `<span class="tag bad">expired ${esc(short_date(e.date))}</span>` : esc(short_date(e.date));
};

function target_distance_html(line) {
  const t = line.to_target;
  if (!t) return "";
  const cls = { at_or_below_target: "good", between: "warn", above_walk_away: "bad" }[t.status] || "";
  const text = t.amount === 0 ? "at target" : `${money(Math.abs(t.amount))} ${t.amount > 0 ? "over" : "under"}`;
  return `<span class="tag ${cls}">${text}</span>${t.of > 1 ? `<div class="small muted">${SHORT_LABELS[t.condition].toLowerCase()}</div>` : ""}`;
}

function reply_html(reply, hold_until) {
  const owed = reply ? `<div><span class="tag ${reply.owes === "buyer" ? "warn" : ""}">${reply.owes === "buyer" ? "you owe" : "they owe"}</span> <span class="small muted">since ${esc(short_date(reply.since) || "an undated message")}</span></div>` : "";
  return owed + (hold_until ? `<div><span class="tag">on hold until ${esc(short_date(hold_until))}</span></div>` : "");
}

const declined_tag = (dealer_id) => (by_id(state.dealers, dealer_id)?.status === "declined" ? ' <span class="tag bad">declined</span>' : "");

const SOLIDITY_ORDER = ["signed", "itemized", "total only", "estimate", "advertised"];

// A dealer with several lines moves as one row, by the lowest or earliest value among them.
function board_columns(conditions) {
  const price = (condition) => (row) => least(row.lines.map((line) => line.cells[condition].find((q) => !q.outdated)?.otd));
  return [
    { label: "Dealer", value: (row) => dealer_name(row.dealer_id) },
    ...conditions.map((c) => ({ label: CONDITION_LABELS[c], value: price(c) })),
    { label: "How solid", words: ["strongest first", "weakest first"], value: (row) => least(row.lines.flatMap((line) => line.solid.map((s) => SOLIDITY_ORDER.indexOf(s.text)))) },
    { label: "Expires", value: (row) => least(row.lines.flatMap((line) => line.expires.map((e) => e.date))) },
    {
      label: "Next reply", words: ["you owe first", "you owe last"],
      value: (row) => (row.reply ? `${row.reply.owes === "buyer" ? 0 : 1} ${row.reply.since || ""}` : row.hold_until ? `2 ${row.hold_until}` : null),
    },
    { label: "To target", value: (row) => least(row.lines.map((line) => line.to_target?.amount)) },
  ];
}

// A tbody per dealer keeps their cars together, as rows on a wide screen and as one card on a phone.
function board_table(table) {
  const conditions = Object.keys(CONDITION_LABELS).filter((c) => c !== "unconfirmed" || table.has_unconfirmed);
  const sorted = sort_table(`offers:${table.vehicle_id}`, board_columns(conditions), table.rows);
  const td = (label, html, cls = "") => `<td class="${cls}${html ? "" : " empty"}" data-label="${esc(label)}"><div>${html}</div></td>`;
  const bodies = sorted.items.map((row) => {
    const span = `rowspan="${row.lines.length}"`;
    const reply = reply_html(row.reply, row.hold_until);
    const lines = row.lines.map((line, i) => `<tr>
      ${i ? '<td class="line_break"></td>' : `<td class="dealer" ${span}><a href="#/dealers/dealer_${esc(row.dealer_id)}">${esc(dealer_name(row.dealer_id))}</a>${declined_tag(row.dealer_id)}</td>`}
      ${conditions.map((c) => td(CONDITION_LABELS[c], line.cells[c].map(quote_html).join(""))).join("")}
      ${td("How solid", per_price(line.solid, solid_html))}
      ${td("Expires", per_price(line.expires, expiry_html))}
      ${i ? "" : `<td class="reply${reply ? "" : " empty"}" data-label="Next reply" ${span}><div>${reply}</div></td>`}
      ${td("To target", target_distance_html(line))}</tr>`);
    return `<tbody>${lines.join("")}</tbody>`;
  });
  return `${sorted.menu}<div class="table_wrap"><table class="offer_table"><thead><tr>${sorted.heads}</tr></thead>${bodies.join("")}</table></div>`;
}

function unpriced_quote(o) {
  const price = price_button(o.id, o.advertised_price ? `advertised ${money(o.advertised_price)}` : "quote with no total");
  return o.vehicle_id ? `${price} <span class="small muted">${esc(vehicle_label(o.vehicle_id))}</span>` : price;
}

function unpriced_html(entries) {
  if (!entries.length) return "";
  const items = entries.map((e) => {
    const hold = by_id(state.dealers, e.dealer_id);
    const reply = reply_html(state.waiting[e.dealer_id], hold.on_hold ? hold.hold_until : "");
    const quotes = e.offer_ids.map((id) => unpriced_quote(by_id(state.offers, id))).join(" ");
    return `<li><strong>${esc(dealer_name(e.dealer_id))}</strong>${declined_tag(e.dealer_id)} ${quotes}${reply}</li>`;
  });
  return `<h2>No price yet</h2><ul class="card unpriced">${items.join("")}</ul>`;
}

function history_html(ids) {
  if (!ids.length) return "";
  const rows = ids.map((id) => {
    const o = by_id(state.offers, id);
    return [dealer_name(o.dealer_id), vehicle_label(o.vehicle_id), num(money(o.otd_number), o.otd_number), o.otd_kind || "total only", o.date, raw(row_buttons("offers", o.id))];
  });
  return fold("offer_history", `Show history (${ids.length} replaced)`, table_html("history", ["Dealer", "Car", "OTD", "Kind", "Date", ""], rows, "stack"));
}

/* ---------- the best deals ---------- */

// Who holds which place is decided in analysis.best_deals; this only words it.
const PLACES = ["1st", "2nd", "3rd"];
const DEAL_TITLES = { with: "With their financing", without: "Without their financing" };

const dealer_link = (id) => {
  const city = by_id(state.dealers, id)?.city;
  return `<a href="#/dealers/dealer_${esc(id)}">${esc(dealer_name(id))}</a>${city ? ` <span class="small muted">${esc(city)}</span>` : ""}`;
};

function real_total_html(real) {
  if (!real) return "Interest unknown";
  const total = `Real total ${real.estimate ? "about " : ""}${money(real.total)}${real.estimate ? " (estimate: terms not confirmed)" : ""}`;
  return `${total}${real.fee_not_included ? ", early payoff fee not included" : ""}`;
}

function deal_html(entry, show_real) {
  const tags = [
    entry.not_itemized ? '<span class="tag warn">not itemized</span>' : "",
    entry.expires_soon ? `<span class="tag warn">expires soon: ${esc(short_date(entry.expires_soon))}</span>` : "",
    declined_tag(entry.dealer_id),
  ].join("");
  return `<li><span class="place">${PLACES[entry.place - 1]}</span><div>${dealer_link(entry.dealer_id)}
    <div>${price_button(entry.offer_id, money(entry.otd))}${entry.behind ? ` <span class="small muted">${money(entry.behind)} behind 1st</span>` : ""}</div>
    ${show_real ? `<div class="small">${real_total_html(entry.real)}</div>` : ""}${tags ? `<div>${tags}</div>` : ""}</div></li>`;
}

function not_ranked_html(held) {
  const would = held.would.map((w) => `${PLACES[w.place - 1]} ${DEAL_TITLES[w.condition].toLowerCase()}`).join(", ");
  return `<li>${dealer_link(held.dealer_id)} ${price_button(held.offer_id, money(held.otd))}
    <div class="small muted">${esc(capitalize(held.reasons.join(", ")))}. Would be ${would}.</div></li>`;
}

function vehicle_deals_html(deals, plan_set) {
  const lists = Object.entries(DEAL_TITLES).map(([condition, title]) => {
    const entries = deals.lists[condition].map((e) => deal_html(e, plan_set && condition === "with")).join("");
    return `<div><h3>${title}</h3>${entries ? `<ol>${entries}</ol>` : '<p class="muted">No price takes a place.</p>'}</div>`;
  });
  return `<section class="card deals"><h2>Best deals: ${esc(vehicle_label(deals.vehicle_id))}</h2>
    <div class="deal_lists">${lists.join("")}</div>
    ${deals.flags.map((flag) => `<p class="notice">${esc(flag)}</p>`).join("")}
    ${deals.not_ranked.length ? `<h3>Not ranked</h3><ul>${deals.not_ranked.map(not_ranked_html).join("")}</ul>` : ""}</section>`;
}

// A server that was not restarted sends no best_deals.
function best_deals_html() {
  const best = state.best_deals;
  if (!best?.vehicles.length) return "";
  const no_plan = best.plan_set ? "" : '<p class="muted small">No real totals with interest: set your payment plan in <a href="#/settings">Settings</a>.</p>';
  return no_plan + best.vehicles.map((deals) => vehicle_deals_html(deals, best.plan_set)).join("");
}

/* ---------- the overview ---------- */

// What it says is decided in analysis.overview; this only words the numbers and draws the rows.
const ROWS_SHOWN = 8;
const DRAFT_BUTTONS = { draft: "Review draft", approved: "Open draft", saved: "Send from mail" };

const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const count_of = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function deadline_html(days) {
  if (days === null) return '<a class="big" href="#/settings">No deadline set</a>';
  const text = days > 0 ? `${count_of(days, "day")} left` : days === 0 ? "Deadline is today" : "Deadline passed";
  return `<div><span class="big">${text}</span> <span class="small muted">${esc(short_date(state.config.buyer.deadline))}</span></div>`;
}

function round_words() {
  const r = state.round, days = state.overview.round_ends_in;
  if (r.complete) return `Round ${r.current} is complete`;
  if (r.overdue) return `Round ${r.current} is overdue`;
  if (days === null || days < 0) return `Round ${r.current}`;
  return `Round ${r.current} ends ${days === 0 ? "today" : `in ${count_of(days, "day")}`}`;
}

function distance_html(to_target) {
  if (!to_target) return "";
  const cls = { at_or_below_target: "good", between: "warn", above_walk_away: "bad" }[to_target.status] || "";
  const amount = to_target.amount;
  const text = amount === 0 ? "at target" : `${money(Math.abs(amount))} ${amount > 0 ? "over" : "under"} target`;
  return `<span class="distance ${cls}">${text}</span>`;
}

function cite_warning_html(car) {
  const notes = car.notes.join(", ");
  if (car.citable) return notes ? `<div class="small">${esc(capitalize(notes))}</div>` : "";
  const instead = car.cite
    ? ` Cite <strong>${money(car.cite.otd)}</strong> instead${car.cite.notes.length ? ` (${esc(car.cite.notes.join(", "))})` : ""}`
    : "";
  return `<div class="small">${esc(capitalize(notes))}: don't cite it.${instead}</div>`;
}

function strip_html() {
  const r = state.round;
  const cars = state.overview.cars.map((car) => `<a class="car_price" href="#/offers"><div class="car_name">${esc(car.car)}</div>${
    car.price === null
      ? '<div class="muted">No price yet</div>'
      : `<div class="car_numbers"><span class="big">${money(car.price)}</span> ${distance_html(car.to_target)}</div>
        <div class="small muted">${esc(dealer_name(car.dealer_id))}</div>${cite_warning_html(car)}`}</a>`);
  const advance = r.current < 4 && (r.complete || r.overdue) ? `<button id="advance_round">Advance to round ${r.current + 1}</button>` : "";
  return `<div class="card strip"><div class="strip_time">${deadline_html(state.overview.days_left)}<div class="muted">${esc(round_words())}</div>${advance}</div>
    ${cars.join("") || '<a class="car_price" href="#/settings">No cars yet: add one in Settings</a>'}</div>`;
}

// "_" is escaped too, so that no two paths share an anchor.
const draft_anchor = (path) => `draft_${path.replace(/[^a-zA-Z0-9-]/g, (c) => `_${c.charCodeAt(0).toString(16)}_`)}`;

const amounts_in = (text) => (text.match(/\$\d[\d,]*(\.\d+)?/g) || []).map((found) => Number(found.replace(/[$,]/g, "")));

// A draft matches on dealer and round only, so it can predate a price. It is taken as current when it names
// no amount beyond the step's and the dealer's own, and, for a counter, every price the step says to beat.
// Other steps' drafts need not repeat the dealer's price back to them.
function draft_is_current(draft, row) {
  const in_step = amounts_in(row.step), in_draft = amounts_in(`${draft.subject || ""} ${draft.body || ""}`);
  if (row.kind === "counter" && !in_step.every((n) => in_draft.includes(n))) return false;
  return in_draft.every((n) => in_step.includes(n) || row.own_amounts.includes(n));
}

// The unsent draft for the first of the row's rounds that has one. Phone scripts are not sent.
function draft_to_open(row) {
  const mine = drafts.filter((x) => x.dealer_id === row.dealer_id && x.status !== "sent" && x.kind !== "phone_script");
  const preferred = by_id(state.dealers, row.dealer_id)?.contact_method === "form" ? "web_form" : "email";
  for (const round of row.draft_rounds) {
    const found = mine.filter((x) => x.round === round);
    if (found.length) return found.find((x) => x.kind === preferred) || found[0];
  }
  return null;
}

function move_button(row, first) {
  const cls = first ? "btn primary" : "btn";
  if (row.kind === "buyers_order") return `<a class="${cls}" href="/visit/${encodeURIComponent(row.dealer_id)}">Visit mode</a>`;
  const draft = draft_to_open(row);
  if (!draft) return "";
  const link = (classes, text) => `<a class="${classes}" href="#/drafts/${draft_anchor(draft.path)}">${text}</a>`;
  return draft_is_current(draft, row) ? link(cls, DRAFT_BUTTONS[draft.status] || "Review draft") : link("btn", "Check draft: price changed");
}

function move_html(row, first) {
  const who = row.dealer_id
    ? `<a class="who" href="#/dealers/dealer_${esc(row.dealer_id)}">${esc(dealer_name(row.dealer_id))}</a>`
    : '<span class="who">Your task</span>';
  const theirs = row.theirs
    ? `<div class="theirs">${esc([`${row.theirs.car} ${money(row.theirs.otd)}`.trim(), ...row.theirs.notes].join(", "))}</div>`
    : "";
  const more = row.more.length
    ? `<details class="small"><summary>${row.more.length} more</summary>${row.more.map((step) => `<div>${esc(step)}</div>`).join("")}</details>`
    : "";
  return `<li${first ? ' class="first"' : ""}><div class="top">${who}${theirs}</div>
    <div class="step">${esc(row.step)}${more}</div><div class="act">${move_button(row, first)}</div></li>`;
}

function group_html(title, rows, cls = "", empty = "", shown = ROWS_SHOWN) {
  if (!rows.length && !empty) return "";
  const list = (part, start) => `<ul class="moves">${part.map((row, i) => move_html(row, !cls && start + i === 0)).join("")}</ul>`;
  const rest = rows.slice(shown);
  const body = rows.length
    ? list(rows.slice(0, shown), 0) + (rest.length ? `<details class="rest"><summary>Show ${rest.length} more</summary>${list(rest, shown)}</details>` : "")
    : `<p class="muted nothing">${empty}</p>`;
  return `<section class="${cls}"><h2>${title} <span class="muted">${rows.length}</span></h2><div class="card move_card">${body}</div></section>`;
}

function unlisted_html(title, ids) {
  return ids.length ? `<p class="muted small">${title}: ${esc(ids.map(dealer_name).join(", "))}</p>` : "";
}

/* ---------- views ---------- */

const views = {
  overview() {
    const o = state.overview;
    const nothing = state.dealers.length ? "Nothing to do right now." : 'No dealers yet. <a href="#/dealers">Add one</a>.';
    return `${strip_html()}
    ${group_html("Your move", o.your_move, "", nothing, o.your_move_shown)}
    ${group_html("Waiting on them", o.waiting, "quiet")}
    ${group_html("On hold", o.on_hold, "quiet")}
    ${unlisted_html("Declined", o.declined)}
    ${unlisted_html("Not contacted", o.not_contacted)}
    ${unlisted_html("Nothing to do now", o.quiet)}
    <p><a href="#/actions">All actions and tasks</a></p>`;
  },

  offers() {
    const board = state.board;
    const tables = board.tables.map((t) => `<h2>${esc(t.vehicle_id ? vehicle_label(t.vehicle_id) : "Vehicle not recorded")}</h2>${board_table(t)}`);
    return `<h1>Offers</h1>
    ${sold_notice(by_id(state.offers, state.best.overall))}
    ${best_deals_html()}
    <div class="toolbar"><span class="muted">Lowest price first unless you sort a column. Tap a price to edit or delete it.</span><span class="spacer"></span><button class="primary" data-add="offers">Add offer</button></div>
    ${tables.join("") || '<p class="muted">No prices yet.</p>'}
    ${unpriced_html(board.unpriced)}
    ${history_html(board.history)}`;
  },

  dealers() {
    const cards = state.dealers.map((d) => {
      const checklist = schema.incentives.map((name) => {
        const asked = (d.incentives_asked || "").split(";").map((s) => s.trim()).includes(name);
        const offered = (d.incentives_offered || "").split(";").map((s) => s.trim()).includes(name);
        const cls = offered ? "good" : asked ? "warn" : "";
        return `<span class="tag ${cls}">${esc(name.replace(/_/g, " "))}: ${offered ? "offered" : asked ? "asked" : "not asked"}</span>`;
      }).join("");
      const contact = [d.email && `<a href="mailto:${esc(d.email)}">${esc(d.email)}</a>`, d.phone && `<a href="tel:${esc(d.phone)}">${esc(d.phone)}</a>`, d.form_url && (/^https?:\/\//i.test(d.form_url) ? `<a href="${esc(d.form_url)}" target="_blank" rel="noopener">web form</a>` : esc(d.form_url))].filter(Boolean).join(" - ");
      return `<div class="card" id="dealer_${esc(d.id)}">
        <div class="toolbar"><strong>${esc(d.name)}</strong><span class="tag">${esc(d.status)}</span>${waiting_tag(d.id)}${d.on_hold ? `<span class="tag">on hold until ${esc(d.hold_until)}</span>` : ""}<span class="muted">${esc(d.city)}</span><span class="spacer"></span>
          <a class="btn" href="/visit/${encodeURIComponent(d.id)}">Visit mode</a><a class="btn" href="/brief/${encodeURIComponent(d.id)}">Printable brief</a>
          <button data-edit="dealers:${esc(d.id)}">Edit</button><button class="danger" data-delete="dealers:${esc(d.id)}">Delete</button></div>
        <div>Prefers ${esc(d.contact_method || "?")}${contact ? " - " + contact : ""}</div>
        ${d.contacts ? `<div class="muted"><pre class="wrap">${esc(d.contacts)}</pre></div>` : ""}
        <div class="checklist" style="margin-top:.4rem">${checklist}</div>
        ${d.notes ? `<p class="muted">${esc(d.notes)}</p>` : ""}
        ${dealer_drafts_html(d.id)}</div>`;
    });
    return `<h1>Dealers</h1><div class="toolbar"><span class="spacer"></span><button class="primary" data-add="dealers">Add dealer</button></div>${cards.join("") || '<p class="muted">No dealers yet.</p>'}`;
  },

  trade() {
    const t = state.trade;
    return `<h1>Trade-ins</h1>
    <div class="notice">Negotiate the trade-in only after the OTD is locked. Net cost is the best OTD minus the best trade or private-sale value.</div>
    ${t.best ? `<div class="card"><div class="muted">Best trade value</div><div class="big">${money(t.best.amount)}</div><div>${esc(t.best.source)}</div><div class="muted">Net cost with the best offer: ${money(t.net_cost_best_offer)}</div>${sold_notice(by_id(state.offers, state.best.overall))}</div>` : ""}
    <div class="toolbar"><span class="spacer"></span><button class="primary" data-add="trade_offers">Add trade-in value</button></div>
    ${table_html("trade", ["Kind", "Source", "Dealer", "Amount", "Date", "Expires", "Notes", ""], state.trade_offers.map((t2) => [t2.kind, t2.source, dealer_name(t2.dealer_id), num(money(t2.amount), number_or_null(t2.amount)), t2.date, t2.expiry, t2.notes, raw(row_buttons("trade_offers", t2.id))]))}`;
  },

  actions() {
    return `<h1>Next actions</h1>${actions_table("actions", state.actions)}
    ${state.holds.map((h) => `<p>${esc(dealer_name(h.dealer_id))}: on hold until ${esc(h.until)}; no message suggested</p>`).join("")}
    ${state.guessed_counters.map((g) => `<p class="muted">${esc(dealer_name(g.dealer_id))} counts as countered by a guess from message ${esc(g.message_id)}. Set its purpose on the Messages page to be sure.</p>`).join("")}
    ${waiting_html()}
    <h2>Tasks</h2><div class="toolbar"><span class="spacer"></span><button class="primary" data-add="tasks">Add task</button></div>
    ${table_html("tasks", ["Task", "Dealer", "Due", "Round", "Status", ""], state.tasks.map((k) => [k.title, dealer_name(k.dealer_id), k.due, k.round, raw(`<span class="tag ${k.status === "done" ? "good" : ""}">${esc(k.status)}</span>`, k.status), raw(row_buttons("tasks", k.id))]))}`;
  },

  messages() {
    const sorted = [...state.messages].sort((a, b) => (b.date || "").localeCompare(a.date || ""));
    return `<h1>Messages</h1><div class="toolbar"><span class="spacer"></span><button class="primary" data-add="messages">Add message</button></div>
    ${table_html("messages", ["Date", "Dealer", "Dir", "Channel", "Round", "Purpose", "Subject", "Summary", ""], sorted.map((m) => [m.date, dealer_name(m.dealer_id), m.direction, m.channel, m.round, PURPOSE_LABELS[m.purpose] || m.purpose, m.subject, m.summary, raw(row_buttons("messages", m.id))]))}`;
  },

  drafts() {
    const dealers_known = new Set(state.dealers.map((d) => d.id));
    const rounds = [...new Set(drafts.map((x) => x.round))].sort();
    const section = (round) => {
      const in_round = drafts.filter((x) => x.round === round);
      const keys = [...new Set(in_round.map((x) => x.dealer_id || x.dealer || "(no dealer)"))];
      return `<h2>Round ${esc(round)}</h2>${keys.map((key) => `<h3>${esc(dealers_known.has(key) ? dealer_name(key) : key)}</h3>${in_round.filter((x) => (x.dealer_id || x.dealer || "(no dealer)") === key).map(draft_card).join("")}`).join("")}`;
    };
    return `<h1>Drafts</h1>
    <div class="toolbar"><span class="muted">Files in the workspace drafts folder. Edit the text in your editor; status and new drafts are managed here.</span><span class="spacer"></span>
      <select id="new_draft_dealer"><option value="">Dealer...</option>${state.dealers.map((d) => `<option value="${esc(d.id)}">${esc(d.name)}</option>`).join("")}</select>
      <button class="primary" id="new_draft">New draft for current round</button></div>
    <div id="drafts_errors"></div>
    ${rounds.map(section).join("") || '<p class="muted">No drafts yet.</p>'}`;
  },

  playbook() {
    if (!tactics) return "<h1>Playbook</h1><p>Loading...</p>";
    const block = (title, text) => (text ? `<p><strong>${esc(title)}:</strong> ${esc(text)}</p>` : "");
    const script = (s) => `<details class="card"><summary><strong>${esc(s.title || `Round ${s.round}`)}</strong></summary>
      ${block("Goal", s.goal)}${block("If they call you", s.opener_incoming)}${block("If you call them back", s.opener_callback)}${block("The ask", s.the_ask)}
      ${(s.replies || []).length ? `<p><strong>If they say:</strong></p><ul>${s.replies.map((r) => `<li><span class="muted">${esc(r.when)}</span><br>${esc(r.say)}</li>`).join("")}</ul>` : ""}
      ${block("If they keep pushing", s.if_they_keep_pushing)}${block("Close", s.close)}</details>`;
    const tactic = (t) => `<details class="card"><summary><strong>${esc(t.name)}</strong></summary>
      <p class="muted">${esc(t.what_they_do)}</p><ul>${(t.replies || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul></details>`;
    return `<h1>Playbook</h1>
    ${tactics.call_rules ? `<div class="notice"><strong>Rules for every call:</strong> ${esc(tactics.call_rules)}</div>` : ""}
    <h2>Phone scripts</h2><p class="muted">Goal: get the dealer to commit to written email and an itemized OTD without a visit.</p>
    ${(tactics.phone_scripts || []).map(script).join("") || '<p class="muted">No phone scripts in carshop/data/tactics.json yet.</p>'}
    <h2>Tactic cards</h2>
    ${(tactics.tactics || []).map(tactic).join("") || '<p class="muted">No tactic cards in carshop/data/tactics.json yet.</p>'}`;
  },

  settings() {
    const c = state.config;
    const section = (name, about = "") => `<div class="card"><h2 style="margin-top:0">${esc(name.replace(/_/g, " "))}</h2>${about ? `<p class="small muted">${esc(about)}</p>` : ""}<div class="form_grid">${Object.keys(schema.config[name]).map((key) => setting_input(name, key, c[name][key])).join("")}</div></div>`;
    return `<h1>Settings</h1>
    <form id="settings_form"><div id="settings_errors"></div>${section("buyer")}${section("preferences")}${section("payment_plan", "Private. Used for the interest estimate on Offers and in the terminal; never put in drafts, visit pages or cheatsheets.")}${section("rounds")}
    <button class="primary" type="submit">Save settings</button> <span id="settings_saved" class="muted"></span></form>
    <h2>Vehicles</h2><div class="toolbar"><span class="muted">Target and walk-away OTD drive the colors on the offers page.</span><span class="spacer"></span><button class="primary" data-add="vehicles">Add vehicle</button></div>
    ${table_html("vehicles", ["Id", "Vehicle", "Rank", "Base MSRP", "Target OTD", "Walk-away OTD", ""], state.vehicles.map((v) => [v.id, vehicle_label(v.id), v.rank, num(money(v.base_msrp), number_or_null(v.base_msrp)), num(money(v.target_otd), number_or_null(v.target_otd)), num(money(v.walk_away_otd), number_or_null(v.walk_away_otd)), raw(row_buttons("vehicles", v.id))]))}
    <h2>Export</h2><p><a class="btn" href="/api/export.zip">Download all tables as CSV (zip)</a></p>`;
  },
};

function status_select(path, status) {
  return `<select data-draft_status="${esc(path)}">${DRAFT_STATUSES.map((s) => `<option ${s === status ? "selected" : ""}>${s}</option>`).join("")}</select>`;
}

const DRAFT_KIND_TITLES = { phone_script: "Phone script", web_form: "Web form" };

function draft_card(x) {
  const problems = (x.errors || []).length ? `<div class="errors"><ul>${x.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></div>` : "";
  const email = x.kind === "email";
  const web_form = x.kind === "web_form";
  const title = email ? x.subject || "(no subject)" : DRAFT_KIND_TITLES[x.kind] || x.kind;
  // The server validates form_url, but a bad file is still listed with its errors, so only link http(s).
  const link = web_form && /^https?:\/\//i.test(x.form_url || "") ? `<a href="${esc(x.form_url)}" target="_blank" rel="noopener noreferrer">Open the dealer's form</a>` : "";
  const form_facts = web_form ? `<div class="muted">${esc([x.vehicle, x.vin].filter(Boolean).join(" - "))}</div>` : "";
  const copy = web_form ? `<button type="button" data-copy_draft="${esc(x.path)}">Copy text</button>` : "";
  return `<details class="card" id="${esc(draft_anchor(x.path))}"><summary><strong>${esc(title)}</strong> <span class="tag">${esc(x.status)}</span>
    <span class="muted">${esc(x.path)}</span></summary>
    <div class="toolbar">Status ${status_select(x.path, x.status)} ${link} ${copy}</div>
    ${form_facts}
    ${email ? `<div class="muted">To: ${esc((x.to || []).join(", ") || "(reply in thread)")}${x.reply_to !== "" ? " - replying to mail " + esc(x.reply_to) : ""}</div>` : ""}
    ${problems}<pre class="wrap">${esc(x.body)}</pre></details>`;
}

function dealer_drafts_html(dealer_id) {
  const mine = drafts.filter((x) => x.dealer_id === dealer_id);
  if (!mine.length) return "";
  return `<div style="margin-top:.4rem"><span class="muted">Drafts:</span> ${mine.map((x) => `<a href="#/drafts" class="tag">round ${esc(x.round)}: ${esc(x.status)}</a>`).join(" ")}</div>`;
}

function actions_table(key, actions) {
  const rows = actions.map((a) => [a.round, dealer_name(a.dealer_id), a.kind.replace(/_/g, " "), a.text]);
  return table_html(key, ["Round", "Dealer", "Kind", "What to do"], rows);
}

function setting_input(section, key, value) {
  const spec = schema.config[section][key];
  const name = `${section}.${key}`;
  const label = key.replace(/_/g, " ");
  if (spec.kind === "list") {
    const chosen = new Set(Array.isArray(value) ? value : []);
    return `<div class="field"><label>${esc(label)}</label>${spec.choices.map((ch) => `<label style="display:inline-block;margin-right:.7rem;color:inherit"><input type="checkbox" style="width:auto" data-list="${name}" value="${esc(ch)}" ${chosen.has(ch) ? "checked" : ""}> ${esc(ch.replace(/_/g, " "))}</label>`).join("")}</div>`;
  }
  if (spec.kind === "yesno") {
    return `<div class="field"><label>${esc(label)}</label><select name="${name}"><option value="yes" ${value === "yes" ? "selected" : ""}>yes</option><option value="no" ${value === "no" ? "selected" : ""}>no</option></select></div>`;
  }
  const type = spec.kind === "date" ? "date" : "text";
  return `<div class="field"><label>${esc(label)}</label><input type="${type}" name="${name}" value="${esc(value)}"></div>`;
}

/* ---------- row forms ---------- */

function field_input(col, value) {
  const label = col.name.replace(/_/g, " ") + (col.required ? " *" : "");
  const name = esc(col.name);
  let control;
  if (col.kind === "choice") {
    control = `<select name="${name}"><option value=""></option>${col.choices.map((ch) => `<option value="${esc(ch)}" ${ch === value ? "selected" : ""}>${esc((col.name === "purpose" && PURPOSE_LABELS[ch]) || ch)}</option>`).join("")}</select>`;
  } else if (col.kind === "yesno") {
    control = `<select name="${name}"><option value=""></option><option value="yes" ${value === "yes" ? "selected" : ""}>yes</option><option value="no" ${value === "no" ? "selected" : ""}>no</option></select>`;
  } else if (col.kind === "ref_dealer") {
    control = `<select name="${name}"><option value=""></option>${state.dealers.map((d) => `<option value="${esc(d.id)}" ${d.id === value ? "selected" : ""}>${esc(d.name)}</option>`).join("")}</select>`;
  } else if (col.kind === "ref_vehicle") {
    control = `<select name="${name}"><option value=""></option>${state.vehicles.map((v) => `<option value="${esc(v.id)}" ${v.id === value ? "selected" : ""}>${esc(vehicle_label(v.id))}</option>`).join("")}</select>`;
  } else if (col.kind === "date") {
    control = `<input type="date" name="${name}" value="${esc(value)}">`;
  } else if (ONE_PER_LINE.has(col.name)) {
    control = `<textarea name="${name}" rows="3" placeholder="One per line">${esc(String(value ?? "").split("; ").join("\n"))}</textarea>`;
  } else if (MULTILINE.has(col.name)) {
    control = `<textarea name="${name}" rows="3">${esc(value)}</textarea>`;
  } else {
    const hint = col.kind === "list" ? ' placeholder="a; b; c"' : "";
    control = `<input type="text" name="${name}" value="${esc(value)}"${hint}>`;
  }
  return `<div class="field"><label>${esc(label)}</label>${control}</div>`;
}

function show_errors(target, errors) {
  target.innerHTML = errors && errors.length ? `<div class="errors"><ul>${errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></div>` : "";
}

// A dialog around `fields`; `save` gets the typed values, and its errors are shown in the dialog.
function open_form(title, fields, save, extra_buttons = "") {
  document.getElementById("dialog_root").innerHTML = `<div class="modal"><div class="card"><h2 style="margin-top:0">${esc(title)}</h2>
    <form id="row_form"><div id="form_errors"></div><div class="form_grid">${fields}</div>
    <div class="toolbar"><button class="primary" type="submit">Save</button><button type="button" id="cancel_form">Cancel</button><span class="spacer"></span>${extra_buttons}</div></form></div></div>`;
  const form = document.getElementById("row_form");
  document.getElementById("cancel_form").onclick = close_dialog;
  form.onsubmit = async (event) => {
    event.preventDefault();
    const body = {};
    for (const el of form.elements) {
      if (!el.name) continue;
      body[el.name] = ONE_PER_LINE.has(el.name) ? el.value.split("\n").map((line) => line.replace(/;/g, ",").trim()).filter(Boolean).join("; ") : el.value;
    }
    try {
      await save(body);
      close_dialog();
      await refresh();
    } catch (err) {
      show_errors(document.getElementById("form_errors"), err.errors || [String(err)]);
    }
  };
}

function open_row_form(table, row_id) {
  const cols = schema.tables[table].columns;
  const existing = row_id ? by_id(state[table], row_id) : null;
  const fields = cols
    .filter((c) => !(c.name === "id" && !existing && table !== "vehicles"))
    .map((c) => (c.name === "id" && existing ? `<div class="field"><label>id</label><input type="text" value="${esc(row_id)}" disabled></div>` : field_input(c, existing ? existing[c.name] : "")))
    .join("");
  open_form(`${existing ? "Edit" : "Add"} ${TABLE_TITLES[table]}`, fields, async (body) => {
    if (!existing && !body.id) delete body.id;
    if (existing) await api("PATCH", `/${table}/${encodeURIComponent(row_id)}`, body);
    else await api("POST", `/${table}`, body);
  }, existing && table === "offers" ? `<button type="button" class="danger" data-delete="offers:${esc(row_id)}">Delete</button>` : "");
}
function close_dialog() { document.getElementById("dialog_root").innerHTML = ""; }

/* ---------- wiring ---------- */

function current_view() {
  const name = (location.hash.replace(/^#\//, "") || "overview").split("/")[0];
  return views[name] ? name : "overview";
}

function render() {
  const view = current_view();
  const section = UNDER_CARS.has(view) ? "cars" : view;
  document.getElementById("nav").innerHTML = NAV.map(([id, label]) => `<a href="#/${id}" class="${id === section ? "active" : ""}">${label}</a>`).join("");
  document.getElementById("main").innerHTML = views[view]();
  render_tray(section === "cars" && view !== "compare");
  const anchor = location.hash.split("/")[2];
  const target = anchor && document.getElementById(anchor);
  if (target?.tagName === "DETAILS") target.open = true;
  target?.scrollIntoView();
}

async function refresh() {
  await reload();
  render();
}

document.addEventListener("change", async (event) => {
  const key = event.target.dataset?.sort_menu;
  if (key !== undefined) {
    const [direction, ...column] = event.target.value.split(":");
    if (direction) sorts[key] = { column: column.join(":"), direction: Number(direction) };
    else delete sorts[key];
    render_keeping_focus(event.target, "[data-sort_menu]");
    return;
  }
  const path = event.target.dataset?.draft_status;
  if (!path) return;
  try { await api("PATCH", `/drafts/${path.split("/").map(encodeURIComponent).join("/")}`, { status: event.target.value }); await refresh(); }
  catch (err) { alert((err.errors || [String(err)]).join("\n")); await refresh(); }
});

document.addEventListener("click", async (event) => {
  const target = event.target.closest("button");
  if (!target) return;
  if (target.dataset.sort !== undefined) {
    const { sort, column, direction } = target.dataset;
    sorts[sort] = { column, direction: Number(direction) };
    render_keeping_focus(target, `[data-sort="${CSS.escape(sort)}"][data-column="${CSS.escape(column)}"]`);
  } else if (target.id === "new_draft") {
    const dealer_id = document.getElementById("new_draft_dealer").value;
    if (!dealer_id) { show_errors(document.getElementById("drafts_errors"), ["Pick a dealer first."]); return; }
    try { await api("POST", "/drafts", { dealer_id }); await refresh(); }
    catch (err) { show_errors(document.getElementById("drafts_errors"), err.errors || [String(err)]); }
  } else if (target.dataset.copy_draft) {
    const found = drafts.find((x) => x.path === target.dataset.copy_draft);
    try { await navigator.clipboard.writeText((found?.body || "").trim()); target.textContent = "Copied"; }
    catch (err) { alert("Could not copy: select the text below and copy it by hand."); }
  } else if (target.dataset.add) open_row_form(target.dataset.add, null);
  else if (target.dataset.edit) { const [t, id] = target.dataset.edit.split(":"); open_row_form(t, id); }
  else if (target.dataset.delete) {
    const [t, id] = target.dataset.delete.split(":");
    if (!confirm(`Delete this ${TABLE_TITLES[t]} (${id})?`)) return;
    try { await api("DELETE", `/${t}/${encodeURIComponent(id)}`); close_dialog(); await refresh(); }
    catch (err) { alert((err.errors || [String(err)]).join("\n")); }
  } else if (target.id === "advance_round") {
    try { await api("PUT", "/config", { "rounds.current": state.round.current + 1 }); await refresh(); }
    catch (err) { alert((err.errors || [String(err)]).join("\n")); }
  }
});

document.addEventListener("submit", async (event) => {
  if (event.target.id !== "settings_form") return;
  event.preventDefault();
  const body = {};
  for (const el of event.target.elements) {
    if (el.dataset.list) { body[el.dataset.list] ??= []; if (el.checked) body[el.dataset.list].push(el.value); }
    else if (el.name) body[el.name] = el.value;
  }
  try {
    await api("PUT", "/config", body);
    await refresh();
    document.getElementById("settings_saved").textContent = "Saved.";
  } catch (err) {
    show_errors(document.getElementById("settings_errors"), err.errors || [String(err)]);
  }
});

window.addEventListener("hashchange", () => {
  if (!state) return;
  render();
  if (current_view() === "cars" || UNDER_CARS.has(current_view())) scrollTo(0, 0);
});

// cars.js adds its views after this file, so nothing is rendered until both have run.
document.addEventListener("DOMContentLoaded", async () => {
  try {
    [schema, tactics] = await Promise.all([api("GET", "/schema"), api("GET", "/tactics")]);
    await refresh();
  } catch (err) {
    document.getElementById("main").innerHTML = `<div class="notice bad">Could not load data: ${esc((err.errors || [String(err)]).join("; "))}</div>`;
  }
});
