/* The Cars section: the list, one car, one model and the comparison. It adds its views to app.js,
   which loads first. Which price is which and what is unknown were decided by the server. */
"use strict";

const AVAILABILITY = {
  for_sale: ["good", "For sale"], in_transit: ["warn", "In transit"], not_listed: ["warn", "No longer listed"], sold: ["bad", "Sold"],
};
const SOURCES = { sticker: "Window sticker", listing: "Dealer listing", brochure: "Maker's spec sheet", magazine: "Magazine test", dealer: "The dealer", agency: "Safety agency", owner: "You" };
const MAX_PICKS = 4;
// In the order drawn. The first is the main table; the others fold and start open.
const SPEC_GROUPS = {
  deciding: "What decides it", performance: "Performance", size: "Size and practicality", safety: "Safety and ownership", comfort: "Comfort and tech",
};
// Vehicle ids are fold keys too, so the groups' keys are prefixed to keep the two apart.
const group_fold = (group) => `spec:${group}`;
// Compared even when nobody knows it, so the gap stays in sight.
const ALWAYS_COMPARED = "zero_to_sixty";

// Picks are tokens, "car-<VIN>" or "model-<encoded vehicle id>", so a comparison's address holds them.
const picked = new Set();
const open_folds = new Set(Object.keys(SPEC_GROUPS).map(group_fold));
// Maker's-photo folds already opened by default once, so closing one sticks.
const opened_by_default = new Set();
const PICTURE_KINDS = { listing: "Listing photo", exterior: "Maker's photo", interior: "Maker's photo" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// Listing photos past these go in an even grid below, or the wide first column would repeat on every row.
const LEAD_PICTURES = 3;
let car_filter = "all";
// "" is every model, NO_MODEL the cars without one, else a model_token, which no vehicle id can turn into either.
let car_model = "";
const NO_MODEL = "none";
let show_same = false;

const car_token = (id) => `car-${id}`;
const model_token = (id) => `model-${encodeURIComponent(id)}`;
const car_href = (id) => `#/cars/${encodeURIComponent(id)}`;
const model_href = (id) => `#/models/${encodeURIComponent(id)}`;
const car_of = (id) => by_id(state.cars, id);
const model_of = (id) => by_id(state.models, id);
const offer_of = (id) => (id ? by_id(state.offers, id) : null);
const unknown = (text = "Unknown") => `<span class="unknown">${esc(text)}</span>`;
const muted = (text) => `<span class="muted">${esc(text)}</span>`;
const vin_tail = (id) => `VIN ...${id.slice(-6)}`;

function car_name(car) {
  return `${car.specs.exterior_color?.value || "Color unknown"}, ${car.specs.drivetrain?.value || "drivetrain unknown"}`;
}
const incomplete_tag = (car) => (car.vin_complete ? "" : ' <span class="tag warn">VIN incomplete</span>');

// The Offers page's way into this section: the car, or its model when the dealer gave no VIN.
function offer_car_link(o) {
  const car = o.car_id && car_of(o.car_id);
  if (car) return `<a href="${car_href(car.id)}">${esc(car_name(car))}</a> <span class="small muted">${esc(vin_tail(car.id))}</span>`;
  return model_of(o.vehicle_id) ? `<a href="${model_href(o.vehicle_id)}">Model page</a> <span class="small muted">no VIN given</span>` : muted("No VIN or model");
}

function sold_notice(offer) {
  return offer?.car_sold ? `<div class="notice bad sold_notice">${esc(SOLD_WARNING)}</div>` : "";
}

function kind_tag(o) {
  if (o.superseded) return '<span class="tag">replaced by a later quote</span>';
  if (o.citable !== "none") return `<span class="tag ${o.citable === "signed" ? "good" : "warn"}">${esc(o.citable)}</span>`;
  const text = { estimate: "estimate", advertised: "advertised only" }[o.otd_kind] || "not citable";
  return `<span class="tag">${text}</span>`;
}
const otd_price = (o) => `<span class="price">${money(o.otd_number)}</span> ${kind_tag(o)}${o.car_sold ? ' <span class="tag bad">car sold</span>' : ""}`;
function headline(subject) {
  return offer_of(subject.best_offer) || offer_of(subject.other_offer);
}

function availability_html(car) {
  if (!car.availability) return unknown();
  const [cls, text] = AVAILABILITY[car.availability] || ["", car.availability];
  const days = car.checked_days;
  const when = days === null ? "never checked" : days === 0 ? "checked today" : `checked ${days} day${days === 1 ? "" : "s"} ago`;
  return `<span class="tag ${car.stale ? "warn" : cls}">${esc(text)}</span><span class="small muted">${when}${car.stale ? ", check again" : ""}</span>`;
}
function dealer_html(car) {
  if (car.dealer_id) return esc(dealer_name(car.dealer_id));
  return car.quoted_by ? `${muted("Quoted by")} ${esc(dealer_name(car.quoted_by))}` : unknown();
}
function star(car) {
  const on = car.interest === "favorite";
  return `<button class="star ${on ? "on" : ""}" data-star="${esc(car.id)}" aria-label="Favorite" aria-pressed="${on}">${on ? "&#9733;" : "&#9734;"}</button>`;
}
const pick_box = (token, label) => `<input type="checkbox" data-pick="${esc(token)}" aria-label="Compare ${esc(label)}" ${picked.has(token) ? "checked" : ""}>`;
const fold = (key, title, body, cls = "", summary_cls = "muted") => `<details class="${cls}" data-fold="${esc(key)}" ${open_folds.has(key) ? "open" : ""}><summary class="${summary_cls}">${esc(title)}</summary>${body}</details>`;

/* ---------- pictures ---------- */

const picture_src = (picture) => `/pictures/${encodeURIComponent(picture.id)}`;
const car_alt = (car) => `${car_name(car)}, ${vin_tail(car.id)}`;
const listing_alt = (car, index) => `Listing photo ${index + 1} of ${car.pictures.length}: ${car_alt(car)}`;
const maker_alt = (model_id, picture) => `Maker's ${picture.view} photo of the ${vehicle_label(model_id)}`;
const no_photo = (text = "No photo") => `<div class="no_photo">${esc(text)}</div>`;
// The width and height reserve the box before the file arrives; the stylesheet holds other shapes to it.
const picture_img = (picture, alt, { lazy = true, failed = "No photo" } = {}) =>
  `<img src="${picture_src(picture)}" alt="${esc(alt)}" width="960" height="640" ${lazy ? 'loading="lazy" ' : ""}data-failed="${esc(failed)}">`;

function short_date(iso) {
  const found = /^\d{4}-(\d\d)-(\d\d)$/.exec(iso);
  return found && MONTHS[found[1] - 1] ? `${MONTHS[found[1] - 1]} ${Number(found[2])}` : "";
}

function figure(picture, alt, lazy = true) {
  const text = [PICTURE_KINDS[picture.view], picture.credit].filter(Boolean).join(", ");
  const source = picture.source_url ? `<a href="${esc(picture.source_url)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${esc(text)}</a>` : esc(text);
  const saved = short_date(picture.saved_on);
  return `<figure class="photo"><a href="${picture_src(picture)}">${picture_img(picture, alt, { lazy, failed: "Photo could not be loaded" })}</a><figcaption>${source}${saved ? `, saved ${saved}` : ""}</figcaption></figure>`;
}

const gallery = (cls, figures) => `<div class="gallery ${cls}">${figures.join("")}</div>`;

function car_photos(car) {
  if (!car.pictures.length) return `<section class="photos"><div class="card">${no_photo("No photo of this car yet")}<p class="small muted">Ask Claude to add one from the dealer's listing.</p></div></section>`;
  const figures = car.pictures.map((picture, i) => figure(picture, listing_alt(car, i), i >= LEAD_PICTURES));
  const rest = figures.slice(LEAD_PICTURES);
  return `<section class="photos">${gallery("lead", figures.slice(0, LEAD_PICTURES))}${rest.length ? gallery("rest", rest) : ""}</section>`;
}

const model_figures = (model) => model.pictures.map((picture) => figure(picture, maker_alt(model.id, picture)));

// Kept apart from the car's own photos, and open from the start only when it has none.
function maker_fold(car, model) {
  if (!model?.pictures.length) return "";
  const key = `maker:${car.id}`;
  if (!car.pictures.length && !opened_by_default.has(key)) {
    opened_by_default.add(key);
    open_folds.add(key);
  }
  return fold(key, `Maker's photos of the ${vehicle_label(model.id)}`,
    `<p class="small muted">The model, not this car. Color and options may differ.</p>${gallery("", model_figures(model))}`, "card group_card", "");
}

function list_thumb(car) {
  const [first] = car.pictures;
  return `<a href="${car_href(car.id)}"${first ? "" : ` aria-label="${esc(`No photo: ${car_alt(car)}`)}"`}>${first ? picture_img(first, listing_alt(car, 0)) : no_photo()}</a>`;
}

// A model column shows the maker's exterior photo and says so, since the car columns carry no label.
function compare_photo(s) {
  if (s.is_car) return s.pictures.length ? picture_img(s.pictures[0], listing_alt(s, 0), { lazy: false }) : no_photo();
  const picture = s.pictures.find((p) => p.view === "exterior");
  if (!picture) return no_photo();
  return `${picture_img(picture, maker_alt(s.id, picture), { lazy: false })}<div class="small muted">${esc([PICTURE_KINDS[picture.view], picture.credit].filter(Boolean).join(", "))}</div>`;
}

/* ---------- list ---------- */

// `mixed_models` is the Cars page, whose one table holds every model, so each row names its own.
function car_table(cars, mixed_models = false) {
  const offer_price = (car) => headline(car)?.otd_number;
  const model_name = (car) => (model_of(car.vehicle_id) ? vehicle_label(car.vehicle_id) : "");
  const columns = [
    { label: "" }, { label: "Photo" },
    { label: "Car", value: (car) => [...(mixed_models ? [model_name(car)] : []), car.specs.exterior_color?.value, car.specs.drivetrain?.value] },
    { label: "Dealer", value: (car) => dealer_name(car.dealer_id || car.quoted_by) },
    { label: "Out the door", words: ["low to high", "high to low"], value: offer_price },
    { label: "Advertised", value: (car) => car.advertised },
    { label: "MSRP", value: (car) => car.msrp },
    { label: "Availability", value: (car) => (car.availability ? AVAILABILITY[car.availability]?.[1] || car.availability : null) },
  ];
  // The server sends cars cheapest first; see _price_order.
  const sorted = sort_table(mixed_models ? "cars" : "model_cars", columns, cars, { column: "Out the door", direction: 1 });
  const model_line = (car) => `<div class="small">${model_name(car) ? `<a href="${model_href(car.vehicle_id)}">${esc(model_name(car))}</a>` : muted("Model not recorded")}</div>`;
  return `${sorted.menu}<table class="car_table stack"><colgroup><col style="width:92px"><col style="width:112px"><col style="width:22%"><col style="width:14%"><col style="width:15%"><col style="width:10%"><col style="width:10%"><col></colgroup><thead><tr>${sorted.heads}</tr></thead><tbody>${sorted.items.map((car) => {
    const offer = headline(car);
    const packages = car.specs.packages?.value;
    return `<tr><td class="pick"><label title="Compare">${pick_box(car_token(car.id), car_name(car))}</label>${star(car)}</td>
      <td class="thumb">${list_thumb(car)}</td>
      <td class="name">${mixed_models ? model_line(car) : ""}<a class="car_name" href="${car_href(car.id)}">${esc(car_name(car))}</a>${packages ? `<div class="small">${esc(packages)}</div>` : ""}<div class="small muted">${esc(vin_tail(car.id))}${incomplete_tag(car)}</div></td>
      <td data-label="Dealer"><span>${dealer_html(car)}</span></td>
      <td data-label="Out the door"><span>${offer ? otd_price(offer) : muted("No quote yet")}</span></td>
      <td data-label="Advertised"><span>${car.advertised === null ? unknown() : money(car.advertised)}</span></td>
      <td data-label="MSRP"><span>${car.msrp === null ? unknown() : money(car.msrp)}</span></td>
      <td data-label="Availability"><span>${availability_html(car)}</span></td></tr>`;
  }).join("")}</tbody></table>`;
}

const loose_count = (n) => `${n} offer${n > 1 ? "s" : ""} without a VIN`;

// What the list says about one model: in full above the list when it is picked, else on one line.
function model_summary(model) {
  const vehicle = by_id(state.vehicles, model.id);
  const best = offer_of(model.best_offer);
  return `<span class="muted">${vehicle.rank ? `Your rank ${esc(vehicle.rank)}` : "Not ranked"}</span>
    <span class="muted">Lowest written price ${best ? `<strong>${money(best.otd_number)}</strong>${best.car_sold ? ' <span class="tag bad">car sold</span>' : ""}` : "none yet"}</span>
    <label class="small check">${pick_box(model_token(model.id), vehicle_label(model.id))} Compare the model</label>`;
}

const model_link = (model) => `<a href="${model_href(model.id)}">${esc(vehicle_label(model.id))}</a>`;

function picked_model_head(model) {
  const loose = model.loose_offer_ids.map(offer_of);
  const loose_text = loose.map((o) => `${esc(dealer_name(o.dealer_id))} ${o.otd_number === null ? "(no total)" : money(o.otd_number)}`).join(", ");
  return `<div class="model_head"><h2>${model_link(model)}</h2>${model_summary(model)}</div>
    ${loose.length ? `<p class="small muted">${loose_count(loose.length)}: ${loose_text}. <a href="${model_href(model.id)}">See the model page</a></p>` : ""}`;
}

function models_overview() {
  if (!state.models.length) return "";
  return `<ul class="card model_list">${state.models.map((model) => {
    const loose = model.loose_offer_ids.length;
    return `<li><strong>${model_link(model)}</strong>${model_summary(model)}${loose ? `<a class="small" href="${model_href(model.id)}">${loose_count(loose)}</a>` : ""}</li>`;
  }).join("")}</ul>`;
}

function list_view() {
  const chip = (id, text) => `<button data-filter="${id}" class="${car_filter === id ? "on" : ""}">${text}</button>`;
  const orphan = (c) => !model_of(c.vehicle_id);
  const picked_model = state.models.find((m) => model_token(m.id) === car_model);
  if (car_model !== NO_MODEL && !picked_model) car_model = "";
  const option = (id, text) => `<option value="${esc(id)}" ${car_model === id ? "selected" : ""}>${esc(text)}</option>`;
  const options = [
    option("", "All models"), ...state.models.map((m) => option(model_token(m.id), vehicle_label(m.id))),
    car_model === NO_MODEL || state.cars.some(orphan) ? option(NO_MODEL, "Model not recorded") : "",
  ];
  const passes = { all: () => true, favorites: (c) => c.interest === "favorite", for_sale: (c) => c.availability === "for_sale" }[car_filter];
  const in_model = (c) => !car_model || (car_model === NO_MODEL ? orphan(c) : c.vehicle_id === picked_model.id);
  const shown = state.cars.filter((c) => in_model(c) && passes(c));
  const live = shown.filter((c) => c.interest !== "ruled_out" && c.availability !== "sold");
  const aside = shown.filter((c) => !live.includes(c));
  const back = '<button data-clear_filters>Show all cars</button>';
  let nothing = `<div class="card"><p class="muted">No cars match these filters.</p>${back}</div>`;
  if (!state.cars.length) nothing = '<p class="muted">No cars yet. A VIN on any offer shows up here.</p>';
  else if (picked_model && !picked_model.car_ids.length) nothing = `<div class="card"><p class="muted">No cars with a VIN yet.</p>${back}</div>`;
  return `<h1>Cars</h1>
    <div class="toolbar"><div class="chips">${chip("all", "All")}${chip("favorites", "Favorites")}${chip("for_sale", "For sale")}</div>
      <select class="model_filter" data-car_model aria-label="Model">${options.join("")}</select>
      <span class="spacer"></span><button class="primary" data-add_car>Add a car</button></div>
    ${!car_model ? models_overview() : picked_model ? picked_model_head(picked_model) : ""}
    ${live.length ? car_table(live, true) : aside.length ? "" : nothing}
    ${aside.length ? fold("cars:aside", `${aside.length} sold or ruled out`, car_table(aside, true)) : ""}`;
}

/* ---------- one car, one model ---------- */

function spec_value(spec, fact) {
  if (fact.value === null) return "";
  if (spec.kind === "yesno") return fact.value === "yes" ? "Yes" : "No";
  if (spec.kind === "number") {
    const number = Number(fact.value).toLocaleString("en-US");
    return spec.unit && spec.unit !== "mpg" && spec.unit !== "miles" ? `${number} ${spec.unit}` : number;
  }
  return fact.value;
}

function source_html(fact) {
  if (!fact.source) return "";
  const name = SOURCES[fact.source] || fact.source;
  const link = /^https?:\/\//i.test(fact.source_url) ? `<a href="${esc(fact.source_url)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${esc(name)}</a>` : esc(name);
  return `${link}${fact.from_model ? ", all of this trim" : ""}${fact.checked_on ? `, ${esc(fact.checked_on)}` : ""}`;
}

const note_html = (fact) => (fact.note ? `<div class="fact_note">${esc(fact.note)}</div>` : "");

// `subject` is a car or a model; "car" decides which of the two a correction is saved on.
function spec_table(subject, is_car) {
  const table = (group) => `<table class="spec_table"><tbody>${state.spec_list.filter((s) => s.group === group).map((spec) => {
    const fact = subject.specs[spec.key];
    const model_varies = !is_car && fact.varies;
    let shown;
    if (model_varies) shown = muted("Varies between cars");
    else if (fact.value === null) {
      const model = is_car && model_of(subject.vehicle_id);
      const hint = model && model.specs[spec.key].varies && !spec.car_only;
      shown = unknown() + (hint ? '<div class="small muted">varies between cars, check the sticker</div>' : "");
    } else shown = esc(spec_value(spec, fact));
    const fix = !is_car && spec.car_only ? "" : `<button data-fix="${esc(spec.key)}" data-on="${is_car ? "car" : "model"}" data-id="${esc(subject.id)}" aria-label="Correct ${esc(spec.label)}">Fix</button>`;
    return `<tr><td>${esc(spec.label)}</td><td>${shown}${note_html(fact)}<div class="source">${source_html(fact)}</div></td><td class="fix">${fix}</td></tr>`;
  }).join("")}</tbody></table>`;
  const [[main_group, main_title], ...more] = Object.entries(SPEC_GROUPS);
  return `<div><div class="card"><h2>${main_title}</h2>${table(main_group)}</div>${more.map(([group, title]) => fold(group_fold(group), title, table(group), "card group_card", "")).join("")}</div>`;
}

function offers_on(ids) {
  if (!ids.length) return '<p class="muted">No offers yet.</p>';
  return table_html("car_offers", ["Dealer", "Out the door", "Advertised", "Round", "Date"], ids.map(offer_of).map((o) => [
    raw(`<span class="car_name">${esc(dealer_name(o.dealer_id))}</span>`, dealer_name(o.dealer_id)),
    raw(o.otd_number === null ? muted("No total") + ` ${kind_tag(o)}` : otd_price(o), o.otd_number),
    raw(o.advertised_price ? money(o.advertised_price) : unknown("Not given"), number_or_null(o.advertised_price)),
    o.round || raw(unknown()), o.date || raw(unknown()),
  ]), "stack", { column: "Date", direction: -1 });
}

const items_html = (rows) => (rows.length ? `<ul class="plain">${rows.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : '<p class="muted">Nothing written yet.</p>');
const free_text_html = (text) => `<p class="free_text ${text ? "" : "muted"}">${esc(text || "Nothing written yet.")}</p>`;
const opinion_html = (x) => `<strong>Pros</strong>${items_html(x.pros)}<strong>Cons</strong>${items_html(x.cons)}
  <strong>Test drive</strong>${free_text_html(x.drive_notes)}`;

function vehicle_opinion(id) {
  const v = by_id(state.vehicles, id);
  const list = (text) => String(text || "").split(";").map((s) => s.trim()).filter(Boolean);
  return { pros: list(v.pros), cons: list(v.cons), drive_notes: v.drive_notes || "" };
}

const price_card = (label, value, note = "") => `<div class="card"><div class="muted">${label}</div><div class="big">${value}</div>${note ? `<div class="small muted">${note}</div>` : ""}</div>`;

function car_view(car) {
  const offer = headline(car);
  const model = model_of(car.vehicle_id);
  const dealers = new Set(car.offer_ids.map((id) => offer_of(id).dealer_id));
  const lot = car.dealer_id ? `At ${esc(dealer_name(car.dealer_id))}` : car.quoted_by ? `Quoted by ${esc(dealer_name(car.quoted_by))}` : "Dealer unknown";
  const msrp_note = { sticker: "From the window sticker", quoted: "The dealer's word" }[car.msrp_source] || "Ask for the window sticker";
  const disagree = car.msrp_disagrees.length ? `<br>Quotes disagree: ${car.msrp_disagrees.map(money).join(", ")}` : "";
  // The link is the dealer's text: no window access and no referrer for their site.
  const listing = /^https?:\/\//i.test(car.listing_url) ? `<a class="btn" href="${esc(car.listing_url)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">Open the dealer's listing</a>` : "";
  const token = car_token(car.id);
  return `<div class="crumbs"><a href="#/cars">Cars</a>${model ? ` / <a href="${model_href(model.id)}">${esc(vehicle_label(model.id))}</a>` : ""}</div>
    <div class="toolbar"><h1>${esc(car_name(car))}</h1>${star(car)}<span class="spacer"></span>
      ${listing}
      <button data-edit_car="${esc(car.id)}">Edit car</button>
      <button data-toggle="${esc(token)}">${picked.has(token) ? "Remove from compare" : "Add to compare"}</button>
      <button data-rule_out="${esc(car.id)}">${car.interest === "ruled_out" ? "Bring back" : "Rule out"}</button></div>
    <p class="muted car_sub">${esc(model ? vehicle_label(model.id) : "Model not recorded")}. VIN ${esc(car.id)}${incomplete_tag(car)}${car.interest === "ruled_out" ? ' <span class="tag">ruled out</span>' : ""}</p>
    ${car.availability === "sold" && offer?.citable !== "none" && car.best_offer ? '<div class="notice bad">This car is sold, but its written price still counts in your offer ranking. There may be no car to buy at it.</div>' : ""}
    ${car_photos(car)}
    <div class="facts">
      ${price_card("Out the door", offer ? money(offer.otd_number) : "No quote yet", offer ? kind_tag(offer) + (offer.car_sold ? ' <span class="tag bad">car sold</span>' : "") : "")}
      ${price_card("Advertised", car.advertised === null ? unknown() : money(car.advertised), "Before tax and fees")}
      ${price_card("MSRP", car.msrp === null ? unknown() : money(car.msrp), msrp_note + disagree)}
      <div class="card"><div class="muted">Availability</div><div class="availability">${availability_html(car)}</div><div class="small muted">${lot}${car.days_on_lot === "" ? "" : `, ${esc(car.days_on_lot)} days on the lot`}</div></div>
    </div>
    <div class="two_col"><div>
      ${spec_table(car, true)}
      ${maker_fold(car, model)}
      <div class="card"><h2>Offers on this car</h2>${dealers.size > 1 ? `<p class="small muted">${dealers.size} dealers have quoted this same car.</p>` : ""}${offers_on(car.offer_ids)}</div>
    </div><div>
      <div class="card"><h2>Notes</h2>${free_text_html(car.notes)}<button data-car_notes="${esc(car.id)}">Edit notes</button></div>
      <div class="card"><h2>What you think</h2>${opinion_html(car)}<button data-car_opinion="${esc(car.id)}">Edit pros, cons and test drive</button></div>
      ${model ? `<div class="card"><h2>About every ${esc(vehicle_label(model.id))}</h2>${opinion_html(vehicle_opinion(model.id))}<a href="${model_href(model.id)}">Open the model page</a></div>` : ""}
    </div></div>`;
}

function availability_counts(cars) {
  const count = {};
  for (const car of cars) count[car.availability || ""] = (count[car.availability || ""] || 0) + 1;
  return Object.entries(count).map(([key, n]) => `${n} ${(AVAILABILITY[key]?.[1] || "unknown").toLowerCase()}`).join(", ");
}

function model_view(model) {
  const vehicle = by_id(state.vehicles, model.id);
  const cars = model.car_ids.map(car_of);
  const best = offer_of(model.best_offer);
  const token = model_token(model.id);
  const price = (v) => (v ? money(v) : "Not set");
  return `<div class="crumbs"><a href="#/cars">Cars</a></div>
    <div class="toolbar"><h1>${esc(vehicle_label(model.id))}</h1>${vehicle.rank ? `<span class="tag">Your rank ${esc(vehicle.rank)}</span>` : ""}<span class="spacer"></span>
      <button data-toggle="${esc(token)}">${picked.has(token) ? "Remove from compare" : "Add to compare"}</button></div>
    ${model.pictures.length ? gallery("pair", model_figures(model)) : ""}
    <div class="facts">
      ${price_card("Lowest written price", best ? money(best.otd_number) : "None yet", best ? esc(dealer_name(best.dealer_id)) + (best.car_sold ? ' <span class="tag bad">car sold</span>' : "") : "")}
      ${price_card("Target", price(vehicle.target_otd), vehicle.walk_away_otd ? `Walk away above ${money(vehicle.walk_away_otd)}` : "No walk-away set")}
      ${price_card("Base MSRP", vehicle.base_msrp ? money(vehicle.base_msrp) : unknown(), "Before options")}
      ${price_card("Cars found", cars.length, availability_counts(cars))}
    </div>
    ${sold_notice(best)}
    <h2>Cars</h2>${cars.length ? car_table(cars) : '<p class="muted">No cars with a VIN yet.</p>'}
    ${model.loose_offer_ids.length ? `<h2>Offers without a VIN</h2>${offers_on(model.loose_offer_ids)}` : ""}
    <div class="two_col">${spec_table(model, false)}<div class="card"><h2>What you think</h2>${opinion_html(vehicle_opinion(model.id))}<button data-edit="vehicles:${esc(model.id)}">Edit model and notes</button></div></div>`;
}

/* ---------- comparison ---------- */

function subject_of(token) {
  const at = token.indexOf("-");
  const kind = token.slice(0, at), id = decodeURIComponent(token.slice(at + 1));
  const found = kind === "car" ? car_of(id) : kind === "model" ? model_of(id) : null;
  return found ? { token, is_car: kind === "car", ...found } : null;
}

/* Each cell is {html, key}. key is what is compared; null means unknown, not written or varying,
   which is neither the same as nor different from anything. */
function compare_rows(subjects) {
  const cell = (html, key) => ({ html, key });
  const blank = (html = unknown()) => cell(html, null);
  const each = (label, fn) => ({ label, cells: subjects.map(fn) });
  const quote = (id) => {
    const o = offer_of(id);
    return o ? cell(otd_price(o), o.otd_number) : blank(muted("None yet"));
  };
  const list = (rows) => (rows.length ? cell(items_html(rows), rows.join("\n").toLowerCase()) : blank(muted("Nothing written")));
  const opinion = (s) => (s.is_car ? s : vehicle_opinion(s.id));
  const free_text = (text) => (text ? cell(`<div class="free_text">${esc(text)}</div>`, text) : blank(muted("Nothing written")));
  const spec_row = (spec) => ({ always: spec.key === ALWAYS_COMPARED, ...each(spec.label, (s) => {
    const fact = s.specs[spec.key];
    if (fact.varies) return blank(muted("Varies between cars") + note_html(fact));
    if (fact.value === null) return blank();
    const shown = spec_value(spec, fact);
    return cell(`${esc(shown)}${note_html(fact)}<div class="source">${source_html(fact)}</div>`, shown.toLowerCase());
  }) });
  const specs = ([group, title]) => [title, state.spec_list.filter((s) => s.group === group).map(spec_row)];
  return [
    ["Price", [
      each("Written out the door", (s) => quote(s.best_offer)),
      each("Other quote, not citable", (s) => quote(s.other_offer)),
      each("Advertised, before tax and fees", (s) => (s.advertised === null ? blank() : cell(`<span class="price">${money(s.advertised)}</span>`, s.advertised))),
      each("MSRP", (s) => {
        const value = s.is_car ? s.msrp : Number(by_id(state.vehicles, s.id).base_msrp) || null;
        return value === null ? blank() : cell(money(value) + (s.is_car ? "" : ' <span class="small muted">base</span>'), value);
      }),
    ]],
    ["Availability", [
      each("Status", (s) => {
        if (!s.is_car) return blank(muted(availability_counts(s.car_ids.map(car_of)) || "No cars yet"));
        return s.availability ? cell(availability_html(s), s.availability) : blank();
      }),
      each("Dealer", (s) => {
        if (!s.is_car) return blank(muted("Varies between cars"));
        return s.dealer_id ? cell(dealer_html(s), s.dealer_id) : blank(dealer_html(s));
      }),
      each("Days on the lot", (s) => {
        if (!s.is_car) return blank(muted("Varies between cars"));
        return s.days_on_lot === "" ? blank() : cell(esc(s.days_on_lot), String(s.days_on_lot));
      }),
    ]],
    ...Object.entries(SPEC_GROUPS).map(specs),
    ["What you think", [
      each("Pros", (s) => list(opinion(s).pros)), each("Cons", (s) => list(opinion(s).cons)),
      each("Test drive", (s) => free_text(opinion(s).drive_notes)),
      each("Notes", (s) => (s.is_car ? free_text(s.notes) : blank(muted("Kept per car")))),
    ]],
  ];
}

function row_kind(row) {
  const known = row.cells.filter((c) => c.key !== null).map((c) => c.key);
  if (!known.length) return "nothing_known";
  if (new Set(known).size > 1) return "differs";
  return known.length === row.cells.length ? "same" : "partly_unknown";
}

function compare_view(subjects) {
  if (subjects.length < 2) return '<h1>Compare</h1><p>Pick two to four cars or models on the <a href="#/cars">Cars page</a>.</p>';
  let hidden = 0;
  const body = compare_rows(subjects).map(([group, rows]) => {
    const shown = rows.filter((row) => {
      const hide = !row.always && ["same", "nothing_known"].includes(row_kind(row));
      if (hide) hidden += 1;
      return show_same || !hide;
    });
    if (!shown.length) return "";
    return `<tr class="group"><td colspan="${subjects.length + 1}">${group}</td></tr>` + shown.map((row) => `<tr class="${row_kind(row)}"><td>${esc(row.label)}</td>${row.cells.map((c) => `<td class="${c.key === null ? "no_value" : ""}">${c.html}</td>`).join("")}</tr>`).join("");
  }).join("");
  const many = subjects.length > 2 ? "many" : "";
  const head = (s) => {
    const name = s.is_car ? car_name(s) : vehicle_label(s.id);
    const sub = s.is_car ? `${model_of(s.vehicle_id) ? vehicle_label(s.vehicle_id) + ", " : ""}${vin_tail(s.id)}` : "The model, not one car";
    return `<th class="col">${compare_photo(s)}<a href="${s.is_car ? car_href(s.id) : model_href(s.id)}">${esc(name)}</a><div class="small muted">${esc(sub)}</div>${s.is_car && s.interest === "favorite" ? '<div class="small">&#9733; Favorite</div>' : ""}<button class="small" data-drop="${esc(s.token)}">Remove</button></th>`;
  };
  return `<div class="crumbs"><a href="#/cars">Cars</a></div><h1>Compare ${subjects.length}</h1>
    <div class="toolbar"><span class="small muted">Shaded rows differ. Unknown means nobody has checked yet, not "no".</span><span class="spacer"></span>
      <button data-toggle_same>${show_same ? "Hide" : "Show"} ${hidden} rows that are the same or unknown for all</button></div>
    <p class="cmp_hint ${many} small muted">Swipe sideways to see every column.</p>
    <div class="table_wrap"><table class="cmp ${many}"><colgroup><col class="label">${subjects.map(() => "<col>").join("")}</colgroup>
      <thead><tr><th></th>${subjects.map(head).join("")}</tr></thead>
      <tbody>${body}</tbody></table></div>`;
}

/* ---------- views ---------- */

const hash_part = () => decodeURIComponent(location.hash.split("/")[2] || "");

views.cars = () => {
  const id = hash_part();
  if (!id) return list_view();
  const car = car_of(id);
  return car ? car_view(car) : '<h1>No such car</h1><p><a href="#/cars">Back to the list</a></p>';
};
views.models = () => {
  const model = model_of(hash_part());
  return model ? model_view(model) : list_view();
};
views.compare = () => {
  // Left encoded here: each token carries its own encoded id.
  const tokens = (location.hash.split("/")[2] || "").split(",").filter(Boolean);
  const subjects = [...new Set(tokens)].map(subject_of).filter(Boolean).slice(0, MAX_PICKS);
  picked.clear();
  subjects.forEach((s) => picked.add(s.token));
  return compare_view(subjects);
};

function render_tray(wanted) {
  for (const token of [...picked]) if (!subject_of(token)) picked.delete(token);
  const show = wanted && picked.size > 0;
  document.getElementById("main").classList.toggle("with_tray", show);
  document.getElementById("tray").innerHTML = show ? `<div class="bar"><div class="inner"><span><strong>${picked.size}</strong> of ${MAX_PICKS} picked</span><span class="spacer"></span><button data-clear_picks>Clear</button><button class="primary" data-go_compare ${picked.size < 2 ? "disabled" : ""}>${picked.size < 2 ? "Pick one more" : "Compare"}</button></div></div>` : "";
}

/* ---------- editing ---------- */

const columns = (table, names) => names.map((name) => schema.tables[table].columns.find((c) => c.name === name));
const save_car = (id, body) => api("PATCH", `/cars/${encodeURIComponent(id)}`, body);

function car_form(car) {
  const names = ["vehicle_id", "dealer_id", "listing_url", "availability", "checked_on"];
  const fields = car
    ? columns("cars", names).map((c) => field_input(c, car.saved[c.name])).join("")
    : `<div class="field"><label>VIN *</label><input type="text" name="id"></div>` + columns("cars", names).map((c) => field_input(c, "")).join("");
  open_form(car ? "Edit car" : "Add a car", fields, async (body) => {
    if (car) await save_car(car.id, body);
    else await api("POST", "/cars", { ...body, checked_on: body.checked_on || (body.availability ? state.today : "") });
  });
}

function car_fields_form(title, car, names) {
  const fields = columns("cars", names).map((c) => field_input(c, car.saved[c.name])).join("");
  open_form(title, fields, (body) => save_car(car.id, body));
}

function fix_form(button) {
  const { fix: key, on, id } = button.dataset;
  const spec = state.spec_list.find((s) => s.key === key);
  const fact = (on === "car" ? car_of(id) : model_of(id)).specs[key];
  const now = fact.varies ? "varies" : fact.value || "";
  const choices = spec.kind === "yesno" ? ["yes", "no"] : spec.choices;
  const options = choices && [...choices, ...(on === "model" ? ["varies"] : [])];
  // An emptied car value is inherited again when the model has one.
  const fallback = on === "car" && !spec.car_only && model_of(car_of(id).vehicle_id)?.specs[key].value != null;
  const empty_label = fallback ? "Use model value" : "Unknown";
  const control = options
    ? `<select name="value"><option value="">${empty_label}</option>${options.map((c) => `<option ${c === now ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`
    : `<input type="text" name="value" value="${esc(now)}">`;
  const emptied = fallback ? "goes back to the model's value" : "removes the value, and it can be filled in again";
  const note = `${options ? `"${empty_label}"` : "Empty"} ${emptied}. A value you save is yours, and Claude will not overwrite it.${on === "model" ? ' "varies" means it differs from car to car.' : ""}`;
  const note_warning = fact.note ? " Saving removes the note shown under this value." : "";
  open_form(`Correct ${spec.label.toLowerCase()}`, `<div class="field"><label>${esc(spec.label)}</label>${control}<p class="small muted">${esc(note + note_warning)}</p></div>`,
    (body) => api("POST", "/spec-facts", { [on === "car" ? "vin" : "vehicle_id"]: id, name: key, value: body.value }));
}

/* ---------- wiring ---------- */

function toggle_pick(token) {
  if (picked.has(token)) picked.delete(token);
  else if (picked.size < MAX_PICKS) picked.add(token);
  else alert("Four at most. Remove one before you add another.");
}

async function set_interest(id, value) {
  try {
    await save_car(id, { interest: car_of(id).interest === value ? "" : value });
    await refresh();
  } catch (err) {
    alert((err.errors || [String(err)]).join("\n"));
  }
}

const compare_address = (tokens) => `#/compare/${tokens.join(",")}`;

document.addEventListener("change", (event) => {
  if (event.target.dataset?.car_model !== undefined) {
    car_model = event.target.value;
    render_keeping_focus(event.target, "[data-car_model]");
    return;
  }
  const token = event.target.dataset?.pick;
  if (!token) return;
  toggle_pick(token);
  render();
});
// Neither "error" nor "toggle" bubbles, so both are caught on the way down.
document.addEventListener("error", (event) => {
  const failed = event.target.dataset?.failed;
  // A gallery's link goes to the failed file itself, so it is replaced along with the picture.
  if (failed) (event.target.closest(".photo > a") || event.target).outerHTML = no_photo(failed);
}, true);
document.addEventListener("toggle", (event) => {
  const key = event.target.dataset?.fold;
  if (key) event.target.open ? open_folds.add(key) : open_folds.delete(key);
}, true);
document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const d = button.dataset;
  if (d.star) set_interest(d.star, "favorite");
  else if (d.rule_out) set_interest(d.rule_out, "ruled_out");
  else if (d.fix) fix_form(button);
  else if (d.add_car !== undefined) car_form(null);
  else if (d.edit_car) car_form(car_of(d.edit_car));
  else if (d.car_notes) car_fields_form("Edit notes", car_of(d.car_notes), ["notes"]);
  else if (d.car_opinion) car_fields_form("Edit pros, cons and test drive", car_of(d.car_opinion), ["pros", "cons", "drive_notes"]);
  else if (d.filter) { car_filter = d.filter; render_keeping_focus(button, "[data-filter]"); }
  else if (d.clear_filters !== undefined) {
    car_filter = "all";
    car_model = "";
    render();
    document.querySelector('[data-filter="all"]').focus();
  }
  else if (d.toggle) { toggle_pick(d.toggle); render(); }
  else if (d.drop) location.hash = compare_address([...picked].filter((t) => t !== d.drop));
  else if (d.toggle_same !== undefined) { show_same = !show_same; render(); }
  else if (d.clear_picks !== undefined) { picked.clear(); render(); }
  else if (d.go_compare !== undefined) location.hash = compare_address([...picked]);
});
