/* Printable visit brief for one dealer. Reads the same builder the CLI `brief` command uses. */
"use strict";

const dealer_id = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
const root = document.getElementById("brief_root");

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
async function get(path) {
  const res = await fetch("/api" + path);
  const data = await res.json();
  if (!res.ok) throw new Error((data.errors || ["request failed"]).join("; "));
  return data;
}
function vehicle_name(v) {
  return [v.year, v.make, v.model, v.trim].filter(Boolean).join(" ");
}
function list_items(text) {
  return String(text || "").split(";").map((s) => s.trim()).filter(Boolean).map((item) => {
    const cut = item.lastIndexOf(":");
    return cut < 0 ? item : `${item.slice(0, cut).trim()}: ${money(item.slice(cut + 1))}`;
  });
}

function offers_html(brief) {
  if (!brief.offers.length) return '<p class="muted">No written offer from this dealer yet. Ask for an itemized out-the-door price on one VIN.</p>';
  const rows = brief.offers.map((o) => `<tr><td>${esc(o.date)}<br><span class="muted">${esc(o.id)}, round ${esc(o.round)}</span></td>
    <td>${esc(o.vin || "no VIN")}<br><span class="muted">${esc(o.citable === "signed" ? "signed buyer's order" : o.citable === "written" ? "written, no signed order" : "not citable")}</span></td>
    <td class="num">${money(o.msrp)}${o.msrp_flag ? `<br><b>${esc(o.msrp_note)}</b>` : ""}<br><span class="muted">${esc(o.msrp_source || "unknown")}</span></td><td class="num"><b>${money(o.otd_number)}</b></td>
    <td class="num">${o.discount === null || o.discount === undefined ? "n/a" : money(o.discount)}${o.discount_pct === null || o.discount_pct === undefined ? "" : `<br>${esc(o.discount_pct)}%`}<br><span class="muted">${esc(o.discount_basis)}</span></td>
    <td>${esc(o.sale_price ? "Sale price: " + money(o.sale_price) : "")}${o.tax ? `<br>Tax: ${esc(money(o.tax))}` : ""}
      ${list_items(o.fees).map((f) => `<br>Fee: ${esc(f)}`).join("")}${list_items(o.incentives).map((f) => `<br>Discount: ${esc(f)}`).join("")}
      ${list_items(o.add_ons).map((f) => `<br><b>Add-on: ${esc(f)}</b>`).join("")}</td></tr>`);
  return `<table><thead><tr><th>Date</th><th>VIN</th><th class="num">MSRP</th><th class="num">OTD</th><th class="num">Off MSRP</th><th>Written lines</th></tr></thead><tbody>${rows.join("")}</tbody></table>`;
}

function addons_html(brief, tactics) {
  const theirs = brief.offers.flatMap((o) => list_items(o.add_ons));
  const finance = (brief.tactics || []).find((t) => /finance-office/i.test(t.name));
  return `<ul>${theirs.map((a) => `<li><b>${esc(a)}</b> is in their quote. Ask for it to be removed.</li>`).join("")}
    <li>Decline every add-on offered in the finance office (warranties, paint and fabric coating, GAP, theft etch, nitrogen, anything pre-installed).</li>
    ${finance ? `<li class="muted">${esc(finance.replies?.[0] || "")}</li>` : ""}</ul>`;
}

function script_html(script) {
  const block = (title, text) => (text ? `<div class="script_block"><b>${esc(title)}</b>${esc(text)}</div>` : "");
  const replies = (script.replies || []).map((r) => `<div><span class="muted">${esc(r.when)}</span><div class="say">${esc(r.say)}</div></div>`).join("");
  return `<div class="script_block" style="break-inside:auto"><b>${esc(script.title)}</b></div>${block("Goal", script.goal)}${block("If they call you", script.opener_incoming)}${block("If you call them back", script.opener_callback)}${block("The ask", script.the_ask)}
    ${replies ? `<div class="script_block" style="break-inside:auto"><b>If they say</b>${replies}</div>` : ""}${block("If they keep pushing", script.if_they_keep_pushing)}${block("Close", script.close)}`;
}

function render(brief, tactics, state) {
  const d = brief.dealer;
  const rival = brief.best_competing;
  const contact = [d.contacts, d.phone, d.email, d.address].filter(Boolean).join(" | ");
  const round = state?.round?.current;
  const visit_script = (brief.phone_scripts || []).find((s) => s.round === "visit");
  const round_script = (brief.phone_scripts || []).find((s) => String(s.round) === String(round));
  document.title = `Visit brief - ${d.name}`;
  root.innerHTML = `
    <h1>Visit brief: ${esc(d.name)}</h1>
    <div class="muted">${esc(brief.today)}${contact ? " | " + esc(contact) : ""}</div>
    ${tactics.call_rules ? `<div class="rules"><b>Rules:</b> ${esc(tactics.call_rules)}</div>` : ""}
    <h2>Targets</h2>
    ${brief.vehicles.map((v) => `<div style="margin-bottom:.4em"><b>${esc(vehicle_name(v))}</b>
      <div class="targets"><div><b>${money(v.target_otd)}</b><span>Your target OTD</span></div><div><b>${money(v.walk_away_otd)}</b><span>Walk away above</span></div>
      <div><b>${rival ? money(rival.otd) : "none yet"}</b><span>Best competing written OTD (say "a comparable vehicle")</span></div>
      <div><b>${brief.trade?.best ? money(brief.trade.best.amount) : "none"}</b><span>Best trade-in or private value (talk about it only after the price is locked)</span></div></div></div>`).join("")}
    <h2>Their written offer</h2>${offers_html(brief)}
    <h2>Ask about these incentives</h2>
    <div>${brief.incentives.map((i) => `<span style="margin-right:1em;white-space:nowrap"><span class="box">${i.offered ? "&#10003;" : ""}</span>${esc(incentive_label(i.name))}${i.asked && !i.offered ? " (asked, not offered)" : ""}</span>`).join(" ")}</div>
    <h2>Add-ons to refuse</h2>${addons_html(brief, tactics)}
    <h2>Phone script and replies</h2>
    <div class="cols">${[visit_script, round_script].filter(Boolean).map((s) => `<div>${script_html(s)}</div>`).join("") || '<p class="muted">No scripts in the data file.</p>'}</div>
    <h2>When they use a tactic</h2>
    <div class="cards">${(brief.tactics || []).map((t) => `<div class="card"><b>${esc(t.name)}</b><span class="muted">${esc(t.what_they_do)}</span>
      ${(t.replies || []).slice(0, 2).map((r) => `<div class="say">&ldquo;${esc(r)}&rdquo;</div>`).join("")}</div>`).join("")}</div>
    <h2>Notes</h2><div style="min-height:5em;border:1px solid #bbb"></div>`;
}

document.getElementById("print_btn").addEventListener("click", () => window.print());
(async () => {
  try {
    const [brief, tactics, state] = await Promise.all([get(`/brief/${encodeURIComponent(dealer_id)}`), get("/tactics"), get("/state")]);
    render(brief, tactics, state);
  } catch (err) {
    root.innerHTML = `<p class="errors">Could not load the brief for ${esc(dealer_id)}: ${esc(err.message)}</p>`;
  }
})();
