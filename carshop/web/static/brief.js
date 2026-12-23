/* One-page desk cheatsheet for one dealer. The server builds its text, the same one the CLI prints. */
"use strict";

const dealer_id = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
const root = document.getElementById("brief_root");

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

const BLANK_LINES = 8;
const EXTRA_ROWS = 2;
// The height it takes: its own row in the table, a line in SIGN only if, and its price and condition
// under their quote.
const LOWER_TOTAL_ROWS = 4;

function table_html(sheet) {
  const row = (label, quoted, cls = "") => `<tr class="${cls}"><td>${esc(label)}</td><td>${esc(quoted)}</td><td></td></tr>`;
  const lines = sheet.lines
    ? [...sheet.lines.map((l) => row(l.label, l.amount)), ...Array(EXTRA_ROWS).fill(row("Added:", "$0"))]
    : Array(BLANK_LINES).fill(row("", ""));
  return `<table><thead><tr><th>Line</th><th>Quote</th><th>Theirs</th></tr></thead><tbody>${lines.join("")}${row("Total", sheet.total, "total")}${sheet.lower_total ? row("Lower total", sheet.lower_total, "total") : ""}</tbody></table>`;
}

/* Long quotes get tighter rows so the sheet stays one page. */
function density(sheet) {
  const rows = (sheet.lines ? sheet.lines.length + EXTRA_ROWS : BLANK_LINES) + (sheet.lower_total ? LOWER_TOTAL_ROWS : 0);
  return rows > 12 ? "packed" : rows > 6 ? "tight" : "";
}

function render(sheet) {
  const [arrive, check, drive, push] = sheet.steps;
  const step = (s, number, after = "") => `<section><h2><i>${number}</i>${esc(s.title)}</h2><p class="say">${esc(s.say)}</p>${after}</section>`;
  const note = (text) => (text ? `<small>${esc(text)}</small>` : "");
  const price = (amount, financing) => `<div class="price"><b>${esc(amount)}</b>${note(financing)}</div>`;
  const limit = (label, amount, about = "") => `<span>${label} <b>${esc(amount)}</b> ${note(about)}</span>`;
  const { limits } = sheet;
  const notes = ["Fold back at the desk. My limits.", limits.note, limits.expired_note, limits.sold_note].filter(Boolean).join(" ");
  const car = sheet.car + (sheet.vin_end ? `, VIN ends ${sheet.vin_end}` : "");
  document.title = `Cheatsheet - ${sheet.dealer}`;
  root.innerHTML = `<div class="page ${density(sheet)}">
    <div class="head"><span class="who"><b>${esc(sheet.dealer)}</b> &nbsp; ${esc(car)}</span><span class="leave">Leave by <span class="blank"></span></span></div>
    <div class="nums">
      <div><small>Their quote</small>${price(sheet.quote, sheet.quote_financing)}${sheet.lower_total ? `<div class="price"><small>Lower total: <strong>${esc(sheet.lower_total)}</strong></small>${note(sheet.lower_total_financing)}</div>` : ""}</div>
      <div><small>Price to beat</small>${price(sheet.beat, sheet.beat_financing)}</div>
      <div><small>Their new price &nbsp; <span class="sq"></span>on paper</small><b>$</b></div>
    </div>
    <div class="cols">
      <div class="steps">${step(arrive, 1)}${step(check, 2, table_html(sheet))}${step(drive, 3)}${step(push, 4)}</div>
      <div class="they"><h2>If they say...</h2>
        ${sheet.replies.map((r) => `<p>"${esc(r.they)}"<b>${esc(r.say)}</b></p>`).join("")}
        <div class="no">${esc(sheet.refuse)}</div></div>
    </div>
    <h2><i>5</i>Decide</h2>
    <div class="two">
      <div class="box"><h3>SIGN only if</h3>${sheet.sign_if.map((c) => `<p><span class="sq"></span>${esc(c)}</p>`).join("")}</div>
      <div class="box"><h3>LEAVE if</h3><p>${esc(sheet.leave_if)}</p><p><b>"${esc(sheet.leave_say)}"</b></p></div>
    </div>
    <div class="fold">
      <span class="on_screen">My limits are on the printed page only.</span>
      <span class="notes">${esc(notes)}</span>
      ${limit("Target", limits.target)}${limit("Leave above", limits.walk_away)}${limits.beat ? limit("Price to beat", limits.beat, limits.beat_financing) : ""}${limits.financed_beat ? limit("Lowest with financing", limits.financed_beat, limits.financed_beat_sold ? "That car is sold" : "") : ""}
    </div>
  </div>`;
}

document.getElementById("print_btn").addEventListener("click", () => window.print());
document.getElementById("visit_link").href = `/visit/${encodeURIComponent(dealer_id)}`;
(async () => {
  try {
    const res = await fetch(`/api/brief/${encodeURIComponent(dealer_id)}`);
    const data = await res.json();
    if (!res.ok) throw new Error((data.errors || ["request failed"]).join("; "));
    render(data.cheatsheet);
  } catch (err) {
    root.innerHTML = `<p>Could not load the cheatsheet for ${esc(dealer_id)}: ${esc(err.message)}</p>`;
  }
})();
