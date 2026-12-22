"""Offer analysis, derived next actions and line-item checks.

Everything is judged on the out-the-door (OTD) price. Vehicle rank is display-only
and never changes which offer is best.
"""

from __future__ import annotations

import math
import re
from datetime import date

from carshop.schema import INCENTIVES, car_id, split_list
from carshop.workspace import Workspace

CITABLE_SIGNED = "signed"  # signed buyer's order with a VIN
CITABLE_WRITTEN = "written"  # itemized written OTD on an accepted payment method, weaker
CITABLE_NONE = "none"  # estimates and advertised prices are never cited

FOLLOW_UP_AFTER_DAYS = 3

# Said beside a price to beat whose car is gone. The price still counts; the owner decided that.
SOLD_WARNING = "The car behind this price is marked sold, so there may be no car to buy at it."

# The page writes this into the notes of a quote whose lines it copied off a new sheet at the desk.
NEW_SHEET_NOTE = "on the buyer's order at the visit"
# Quoted lines are rounded by dealers, so sums this close to the total count as adding up.
ROUNDING_SLACK = 1.0

# Line categories for the line-item checker. Amounts are always entered positive;
# incentives and discounts are subtracted when the OTD is recalculated.
LINE_CATEGORIES = ("price", "tax", "fee", "add_on", "incentive")
_SUBTRACTED = {"incentive"}


def to_number(raw) -> float | None:
    if raw is None or raw == "":
        return None
    return float(raw)


def parse_lines(value: str) -> list[dict]:
    """Parse 'Doc fee:85; Title:30' into [{'label': 'Doc fee', 'amount': 85.0}, ...]."""
    lines = []
    for item in split_list(value):
        label, _, amount = item.rpartition(":")
        lines.append({"label": label.strip(), "amount": float(amount.replace(",", "").strip())})
    return lines


def _today(today: date | str | None) -> date:
    if isinstance(today, str):
        return date.fromisoformat(today)
    return today or date.today()


def _days_since(raw: str, today: date) -> int | None:
    return (today - date.fromisoformat(raw)).days if raw else None


# --- per-offer analysis ------------------------------------------------------


def citable_level(offer: dict, preferences: dict) -> str:
    """'signed', 'written' or 'none'; see the module constants."""
    otd = to_number(offer.get("otd"))
    if otd is None or offer.get("otd_kind") != "itemized":
        return CITABLE_NONE
    if preferences.get("exclude_add_ons", "yes") == "yes" and split_list(offer.get("add_ons", "")):
        return CITABLE_NONE
    accepted = preferences.get("payment_methods") or []
    method = offer.get("payment_method", "")
    if method and accepted and method not in accepted:
        return CITABLE_NONE
    return CITABLE_SIGNED if offer.get("buyers_order") == "yes" and offer.get("vin") else CITABLE_WRITTEN


def target_status(otd: float | None, vehicle: dict | None) -> str:
    """Where an OTD sits against the vehicle's target and walk-away prices."""
    target = to_number((vehicle or {}).get("target_otd"))
    walk_away = to_number((vehicle or {}).get("walk_away_otd"))
    if otd is None or (target is None and walk_away is None):
        return "no_target"
    if target is not None and otd <= target:
        return "at_or_below_target"
    if walk_away is not None and otd > walk_away:
        return "above_walk_away"
    return "between"


def msrp_check(offer: dict, vehicle: dict | None, peers: list[dict]) -> tuple[str, str]:
    """(flag, note) when this offer's MSRP disagrees with the trim's factory MSRP, or, with no
    base_msrp set, with another offer on the same vehicle. Both are empty when nothing disagrees."""
    msrp = to_number(offer.get("msrp"))
    if msrp is None:
        return "", ""
    base = to_number((vehicle or {}).get("base_msrp"))
    if base is not None:
        if abs(msrp - base) > 0.5:
            return (
                "differs_from_base",
                f"MSRP ${msrp:,.2f} differs from the trim's base MSRP ${base:,.2f}. "
                + (
                    "This is the window sticker, so factory options such as paint or packages are a likely cause."
                    if offer.get("msrp_source") == "sticker"
                    else "Factory options such as paint or packages are a likely cause; ask for the window sticker to confirm."
                ),
            )
        return "", ""
    others = sorted(
        {
            to_number(p.get("msrp"))
            for p in peers
            if p["id"] != offer["id"]
            and p.get("vehicle_id") == offer.get("vehicle_id")
            and to_number(p.get("msrp")) is not None
            and abs(to_number(p.get("msrp")) - msrp) > 0.5
        }
    )
    if others:
        listed = ", ".join(f"${v:,.2f}" for v in others)
        return (
            "differs_from_other_offers",
            f"MSRP ${msrp:,.2f} differs from other offers on this vehicle ({listed}). "
            + (
                "This is the window sticker, so factory options such as paint or packages are a likely cause."
                if offer.get("msrp_source") == "sticker"
                else "Factory options such as paint or packages are a likely cause; ask for the window sticker to confirm."
            ),
        )
    return "", ""


def analyze_offer(
    offer: dict, vehicle: dict | None, preferences: dict, peers: list[dict] | None = None
) -> dict:
    """The offer row plus computed fields: otd_number, discount, discount_pct, discount_basis,
    msrp_flag, msrp_note, citable, target_status.

    discount_basis is "vs sticker" only when msrp_source is sticker; any other MSRP is the
    dealer's say-so, so the discount is "vs quoted MSRP". The flag never changes the ranking.

    Discount is MSRP minus OTD, so it understates the true price cut by the tax and fees
    inside the OTD; it is a floor, comparable across dealers.
    """
    otd = to_number(offer.get("otd"))
    msrp = to_number(offer.get("msrp"))
    discount = round(msrp - otd, 2) if (msrp is not None and otd is not None) else None
    discount_pct = round(discount / msrp * 100, 2) if discount is not None and msrp else None
    msrp_flag, msrp_note = msrp_check(offer, vehicle, peers or [])
    return {
        **offer,
        "otd_number": otd,
        "discount": discount,
        "discount_pct": discount_pct,
        "discount_basis": "vs sticker" if offer.get("msrp_source") == "sticker" else "vs quoted MSRP",
        "msrp_flag": msrp_flag,
        "msrp_note": msrp_note,
        "citable": citable_level(offer, preferences),
        "target_status": target_status(otd, vehicle),
    }


def pick_best(analyzed: list[dict], citable_only: bool = False) -> dict | None:
    """Lowest OTD wins. Ties go to the stronger citable level, then the earlier row."""
    pool = [o for o in analyzed if o["otd_number"] is not None]
    if citable_only:
        pool = [o for o in pool if o["citable"] != CITABLE_NONE]
    if not pool:
        return None
    order = {CITABLE_SIGNED: 0, CITABLE_WRITTEN: 1, CITABLE_NONE: 2}
    return min(pool, key=lambda o: (o["otd_number"], order[o["citable"]]))


def best_trade(trade_offers: list[dict], today: date) -> dict | None:
    """Highest unexpired trade-in or private-sale value."""
    live = [
        t
        for t in trade_offers
        if to_number(t["amount"]) is not None and (not t["expiry"] or t["expiry"] >= today.isoformat())
    ]
    return max(live, key=lambda t: to_number(t["amount"]), default=None)


def net_cost(otd: float | None, trade: dict | None) -> float | None:
    """OTD minus the best trade value; with no trade value, the OTD itself."""
    if otd is None:
        return None
    return round(otd - (to_number(trade["amount"]) if trade else 0), 2)


# --- rounds and next actions -------------------------------------------------


def _active_dealers(dealers: list[dict]) -> list[dict]:
    return [d for d in dealers if d["status"] not in ("declined",)]


def round_progress(
    state_rows: dict, current: int, due: str, today: date, only_dealer: str | None = None
) -> dict:
    """Whether the current round looks complete or overdue. The owner still decides to advance.

    Round 4 is the visit to one dealer, so the caller passes that dealer as only_dealer (empty
    string when nobody has a citable offer to visit yet) and no other dealer is awaited.
    """
    dealers = _active_dealers(state_rows["dealers"])
    if only_dealer is not None:
        dealers = [d for d in dealers if d["id"] == only_dealer]
    pending = []
    for dealer in dealers:
        replied = any(
            m["dealer_id"] == dealer["id"] and m["direction"] == "in" and m["round"] == str(current)
            for m in state_rows["messages"]
        ) or any(o["dealer_id"] == dealer["id"] and o["round"] == str(current) for o in state_rows["offers"])
        if not replied:
            pending.append(dealer["id"])
    complete = bool(dealers) and not pending
    overdue = bool(due) and due < today.isoformat() and not complete
    return {
        "current": current,
        "due": due,
        "complete": complete,
        "overdue": overdue,
        "awaiting_dealers": pending,
    }


def derive_actions(rows: dict, config: dict, analyzed: list[dict], today: date) -> list[dict]:
    """Next actions per dealer for the current round, then open tasks.

    Each action: dealer_id, round, kind, text. Kinds: first_contact, follow_up, ask_itemized,
    counter, final_bid, buyers_order, task.
    """
    current = int(config["rounds"]["current"])
    actions: list[dict] = []
    best = pick_best(analyzed, citable_only=True)
    best_dealer = best["dealer_id"] if best else None
    for dealer in _active_dealers(rows["dealers"]):
        did = dealer["id"]
        msgs = [m for m in rows["messages"] if m["dealer_id"] == did]
        out_now = [m for m in msgs if m["direction"] == "out" and m["round"] == str(current)]
        in_now = [m for m in msgs if m["direction"] == "in" and m["round"] == str(current)]
        offers = [o for o in rows["offers"] if o["dealer_id"] == did]
        has_citable = any(citable_level(o, config["preferences"]) != CITABLE_NONE for o in offers)
        focus_vehicle = next((o["vehicle_id"] for o in offers if o["vehicle_id"]), "")
        rival = best_competing_citable({"offers": analyzed}, did, focus_vehicle) if current == 2 else None
        channel = dealer["contact_method"] or "email"

        def add(kind: str, text: str, did=did) -> None:
            actions.append({"dealer_id": did, "round": current, "kind": kind, "text": text})

        if current == 1:
            if not out_now and not msgs:
                add("first_contact", f"Send the round 1 request via {channel}.")
            elif in_now or offers:
                if not has_citable:
                    add(
                        "ask_itemized", "Ask for a written itemized OTD or buyer's order and every incentive."
                    )
            else:
                last = max((m["date"] for m in out_now if m["date"]), default="")
                age = _days_since(last, today)
                if age is None or age >= FOLLOW_UP_AFTER_DAYS:
                    add("follow_up", "No reply yet; send a follow-up asking for a written itemized OTD.")
        elif current == 2:
            if not out_now:
                if rival is None:
                    add(
                        "ask_itemized",
                        "No other dealer has a citable offer to counter with yet; get a written itemized OTD.",
                    )
                else:
                    add(
                        "counter",
                        f"Counter, citing a written OTD of ${rival['otd_number']:,.2f} on a comparable vehicle."
                        + _sold_suffix(rival),
                    )
            elif not in_now and _stale(out_now, today):
                add("follow_up", "Counter sent with no reply yet; send a follow-up.")
        elif current == 3 and not out_now:
            add("final_bid", "Request a sealed final bid with a firm deadline.")
        elif current == 4 and best_dealer == did and not in_now:
            add(
                "buyers_order",
                "Visit with the best written number; after the visit, get their in-store number as a buyer's order by email."
                + _sold_suffix(best),
            )
    for task in rows["tasks"]:
        if task["status"] != "done":
            due = f" (due {task['due']})" if task["due"] else ""
            actions.append(
                {
                    "dealer_id": task["dealer_id"],
                    "round": int(task["round"]) if task["round"] else current,
                    "kind": "task",
                    "text": task["title"] + due,
                }
            )
    return actions


def _sold_suffix(offer: dict) -> str:
    return " (The car behind that number is marked sold.)" if offer.get("car_sold") else ""


def _stale(out_msgs: list[dict], today: date) -> bool:
    last = max((m["date"] for m in out_msgs if m["date"]), default="")
    age = _days_since(last, today)
    return age is None or age >= FOLLOW_UP_AFTER_DAYS


# --- state -------------------------------------------------------------------


def build_state(ws: Workspace, today: date | str | None = None) -> dict:
    """Everything the CLI and the dashboard show, as plain JSON-serializable data.

    Keys: today, config, vehicles, dealers, offers (analyzed, each with car_id and car_sold),
    trade_offers, messages, tasks,
    best {overall, overall_citable, by_vehicle; all three are citable offers only}, trade {best, net_cost_best_offer},
    round {current, due, complete, overdue, awaiting_dealers}, actions, incentive_names.
    """
    now = _today(today)
    config = ws.read_config()
    rows = {name: ws.read_table(name) for name in ("dealers", "offers", "trade_offers", "messages", "tasks")}
    vehicles = {v["id"]: v for v in ws.read_table("vehicles")}
    analyzed = [
        analyze_offer(o, vehicles.get(o["vehicle_id"]), config["preferences"], rows["offers"])
        for o in rows["offers"]
    ]
    sold = {car_id(c["id"]) for c in ws.read_table("cars") if c["availability"] == "sold"}
    for o in analyzed:
        o["car_id"] = car_id(o["vin"])
        o["car_sold"] = o["car_id"] in sold
    best_citable = pick_best(analyzed, citable_only=True)
    by_vehicle = {}
    for vid in vehicles:
        winner = pick_best([o for o in analyzed if o["vehicle_id"] == vid], citable_only=True)
        by_vehicle[vid] = winner["id"] if winner else None
    trade = best_trade(rows["trade_offers"], now)
    current = int(config["rounds"]["current"])
    due = config["rounds"].get(f"due_{current}", "")
    visited = (best_citable["dealer_id"] if best_citable else "") if current == 4 else None
    progress = round_progress(rows, current, due, now, only_dealer=visited)
    return {
        "today": now.isoformat(),
        "config": {k: v for k, v in config.items() if k != "vehicles"},
        "vehicles": list(vehicles.values()),
        "dealers": rows["dealers"],
        "offers": analyzed,
        "trade_offers": rows["trade_offers"],
        "messages": rows["messages"],
        "tasks": rows["tasks"],
        "best": {
            "overall": best_citable["id"] if best_citable else None,
            "overall_citable": best_citable["id"] if best_citable else None,
            "by_vehicle": by_vehicle,
        },
        "trade": {
            "best": trade,
            "net_cost_best_offer": net_cost(best_citable["otd_number"], trade) if best_citable else None,
        },
        "round": progress,
        "actions": derive_actions(rows, config, analyzed, now),
        "incentive_names": list(INCENTIVES),
    }


def best_competing_citable(state: dict, dealer_id: str, vehicle_id: str = "") -> dict | None:
    """Best citable offer from any other dealer, preferring the same vehicle when it has one."""
    others = [o for o in state["offers"] if o["dealer_id"] != dealer_id and o["citable"] != CITABLE_NONE]
    same = [o for o in others if vehicle_id and o["vehicle_id"] == vehicle_id]
    return pick_best(same) or pick_best(others)


# --- line-item checker -------------------------------------------------------


def _norm(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()


def quote_lines(offer: dict) -> list[dict]:
    """The written quote as category/label/amount lines."""
    lines = []
    if to_number(offer.get("sale_price")) is not None:
        lines.append({"category": "price", "label": "Sale price", "amount": to_number(offer["sale_price"])})
    if to_number(offer.get("tax")) is not None:
        lines.append({"category": "tax", "label": "Tax", "amount": to_number(offer["tax"])})
    for category, column in (("fee", "fees"), ("add_on", "add_ons"), ("incentive", "incentives")):
        lines += [{"category": category, **line} for line in parse_lines(offer.get(column, ""))]
    return lines


def lines_total(lines: list[dict]) -> float:
    total = sum(-item["amount"] if item["category"] in _SUBTRACTED else item["amount"] for item in lines)
    return round(total, 2)


def check_line_items(offer: dict, paperwork: list[dict]) -> dict:
    """Compare a dealer's paperwork lines with the written quote in `offer`.

    `paperwork` items: {category, label, amount}. Returns flags (kind: new_fee, new_add_on,
    new_line, price_change, changed, removed, with category, label and amounts), the quote and paperwork
    OTD, the change between them, and the discount from MSRP at the paperwork OTD.
    """
    quote = quote_lines(offer)
    clean = []
    for line in paperwork:
        if line.get("category") not in LINE_CATEGORIES:
            raise ValueError(f"category must be one of {', '.join(LINE_CATEGORIES)}")
        clean.append(
            {
                "category": line["category"],
                "label": str(line["label"]).strip(),
                "amount": float(line["amount"]),
            }
        )
    # Each quoted line can be matched once, so a repeated fee and a repeated rebate of the same
    # amount cannot hide behind one quoted line each.
    unmatched: dict[tuple[str, str], list[dict]] = {}
    for item in quote:
        unmatched.setdefault((item["category"], _norm(item["label"])), []).append(item)
    flags = []
    for line in clean:
        candidates = unmatched.get((line["category"], _norm(line["label"])), [])
        match = next((c for c in candidates if abs(c["amount"] - line["amount"]) <= 0.005), None)
        match = match or (candidates[0] if candidates else None)
        if match is None:
            kind = {"fee": "new_fee", "add_on": "new_add_on"}.get(line["category"], "new_line")
            if line["category"] == "price":
                kind = "price_change"
            flags.append(
                {
                    "kind": kind,
                    "category": line["category"],
                    "label": line["label"],
                    "quoted": None,
                    "paperwork": line["amount"],
                }
            )
            continue
        candidates.remove(match)
        if abs(match["amount"] - line["amount"]) > 0.005:
            kind = "price_change" if line["category"] == "price" else "changed"
            flags.append(
                {
                    "kind": kind,
                    "category": line["category"],
                    "label": line["label"],
                    "quoted": match["amount"],
                    "paperwork": line["amount"],
                }
            )
    for leftovers in unmatched.values():
        for line in leftovers:
            flags.append(
                {
                    "kind": "removed",
                    "category": line["category"],
                    "label": line["label"],
                    "quoted": line["amount"],
                    "paperwork": None,
                }
            )
    quote_otd = to_number(offer.get("otd"))
    if quote_otd is None:
        quote_otd = lines_total(quote)
    paperwork_otd = lines_total(clean)
    msrp = to_number(offer.get("msrp"))
    discount = round(msrp - paperwork_otd, 2) if msrp is not None else None
    return {
        "flags": flags,
        "quote_otd": quote_otd,
        "paperwork_otd": paperwork_otd,
        "otd_change": round(paperwork_otd - quote_otd, 2),
        "discount": discount,
        "discount_pct": round(discount / msrp * 100, 2) if discount is not None and msrp else None,
        "matches_quote": not flags and abs(paperwork_otd - quote_otd) < 0.005,
    }


def check_line_items_for_offer(ws: Workspace, offer_id: str, paperwork: list[dict]) -> dict:
    """Server entry point: look up the offer by id and run check_line_items."""
    for offer in ws.read_table("offers"):
        if offer["id"] == offer_id:
            return check_line_items(offer, paperwork)
    raise KeyError(offer_id)


# --- the visit ---------------------------------------------------------------


def quote_total(offer: dict | None) -> float | None:
    if offer is None:
        return None
    total = to_number(offer.get("otd"))
    if total is not None:
        return total
    lines = quote_lines(offer)
    return lines_total(lines) if lines else None


def is_itemized(offer: dict | None) -> bool:
    """Whether the quoted lines add up to the quoted total. A partial list counts as no list, since
    confirming it would leave the rest of the price unchecked."""
    if offer is None:
        return False
    lines = quote_lines(offer)
    return bool(lines) and abs(lines_total(lines) - quote_total(offer)) < ROUNDING_SLACK


def is_written_quote(offer: dict) -> bool:
    """A price a visit can be checked against. A price said out loud is saved as an estimate, and an
    estimate or an advertised price is nothing they can be held to."""
    return quote_total(offer) is not None and offer.get("otd_kind") not in ("estimate", "advertised")


def default_quote(offers: list[dict]) -> dict | None:
    """The offer a visit is checked against: the latest itemized one, else the latest written one."""
    written = [o for o in offers if is_written_quote(o)]
    pool = [o for o in written if o.get("otd_kind") == "itemized"] or written
    # The sort is stable, so offers of one date keep their row order and the later row wins.
    return sorted(pool, key=lambda o: o.get("date") or "")[-1] if pool else None


def dollars(amount: float) -> str:
    text = f"{abs(amount):,.2f}".removesuffix(".00")
    return f"-${text}" if amount < 0 else f"${text}"


def _signed(category: str, amount: float) -> float:
    return -amount if category in _SUBTRACTED else amount


def _paperwork_rows(raw: list) -> list[dict]:
    """Validate {category, label, amount, extra}. An amount of None is a line not checked yet."""
    rows = []
    for line in raw:
        if not isinstance(line, dict) or line.get("category") not in LINE_CATEGORIES:
            raise ValueError(f"every line needs a category, one of {', '.join(LINE_CATEGORIES)}")
        amount = line.get("amount")
        if amount is not None:
            amount = float(amount)
            if not math.isfinite(amount):
                raise ValueError("line amounts must be numbers")
        rows.append(
            {
                "category": line["category"],
                "label": str(line.get("label", "")).strip(),
                "amount": amount,
                "extra": bool(line.get("extra")),
            }
        )
    return rows


def _pair_lines(quote: list[dict], rows: list[dict]) -> list[dict | None]:
    """The quoted line each paperwork row confirms, or None for a row that is extra.

    Lines sharing a label pair by equal amount before order, since paper may list them the other way
    round from the quote.
    """
    unmatched: dict[tuple[str, str], list[dict]] = {}
    for item in quote:
        unmatched.setdefault((item["category"], _norm(item["label"])), []).append(item)
    pairs: list[dict | None] = [None] * len(rows)
    for equal_only in (True, False):
        for index, row in enumerate(rows):
            if row["extra"] or pairs[index] is not None:
                continue
            candidates = unmatched.get((row["category"], _norm(row["label"])), [])
            for position, item in enumerate(candidates):
                amount = row["amount"]
                if not equal_only or (amount is not None and abs(item["amount"] - amount) <= 0.005):
                    pairs[index] = candidates.pop(position)
                    break
    return pairs


def _is_worse(row: dict, quoted: dict | None) -> bool:
    """Whether a checked line costs the buyer more than the quote did."""
    before = _signed(row["category"], quoted["amount"]) if quoted else 0
    return _signed(row["category"], row["amount"]) > before + 0.005


def visit_verdict(
    offer: dict | None,
    paperwork: list,
    *,
    words: dict[str, str],
    target: float | None = None,
    walk_away: float | None = None,
    beat: float | None = None,
    own_quote: list | None = None,
    every_line: bool = False,
    spoken: float | None = None,
    pushed: bool = False,
    refused: bool = False,
    exclude_add_ons: bool = True,
    new_total: float | None = None,
    beat_sold: bool = False,
) -> dict:
    """Sign, counter, your call or leave, and the one line to say about it.

    `offer` is the written quote and `beat` the best competing written price. `paperwork` rows are
    what the buyer has confirmed on the dealer's paper. A quote that is only a total has no lines to
    confirm: the buyer copies them in, says `every_line`, and once they reach the total the caller
    gets them back as `adopted` and passes them as `own_quote` from then on.

    `new_total` is a new price on paper that is not saved yet. It says nothing about which lines
    moved, so it is judged like a total-only quote and `offer` stays the written quote until the
    copied lines reach it.

    The salesperson may read the result, so no wording in it names or hints at target or walk-away.
    """
    rows = _paperwork_rows(paperwork)
    written = new_total if new_total is not None else quote_total(offer)
    quote = quote_lines(offer) if new_total is None and is_itemized(offer) else None
    if new_total is None and quote is None and own_quote and written is not None:
        own = _paperwork_rows(own_quote)
        if all(line["amount"] is not None for line in own):
            listed = sum(_signed(line["category"], line["amount"]) for line in own)
            quote = own if abs(listed - written) < ROUNDING_SLACK else None

    # What the paperwork rows add up to, which is all there is to go on when the quote has no lines.
    listed = round(sum(_signed(r["category"], r["amount"]) for r in rows if r["amount"] is not None), 2)
    adopted = None
    if quote is None and every_line and written is not None and rows:
        if all(r["amount"] is not None for r in rows) and abs(listed - written) < ROUNDING_SLACK:
            adopted = [{k: r[k] for k in ("category", "label", "amount")} for r in rows]
            quote = adopted
            rows = [{**r, "extra": False} for r in rows]

    pairs = _pair_lines(quote or [], rows)
    bad_rows, added, add_on_quoted, missing = [], 0.0, False, []
    total = written
    for index, (row, quoted) in enumerate(zip(rows, pairs, strict=True)):
        if row["amount"] is None:
            continue
        if quote is not None:
            worse = _is_worse(row, quoted)
            before = _signed(row["category"], quoted["amount"]) if quoted else 0
            total += _signed(row["category"], row["amount"]) - before
        else:
            worse = False
        if worse:
            added += _signed(row["category"], row["amount"]) - before
            if row["category"] == "incentive" and quoted:
                missing.append(quoted["amount"] - row["amount"])
        unwanted = exclude_add_ons and row["category"] == "add_on" and row["amount"] > 0.005
        add_on_quoted = add_on_quoted or (unwanted and not worse)
        if worse or unwanted:
            bad_rows.append(index)
    total = None if total is None else round(total, 2)
    unchecked = sum(r["amount"] is None for r in rows)
    # Its lines came from the sheet itself, so they add up to a total but were never checked against a quote.
    new_sheet = new_total is None and offer is not None and NEW_SHEET_NOTE in (offer.get("notes") or "")
    # An unticked line may be a discount, so the lines ticked so far can overshoot a correct total.
    over_total = (
        quote is None
        and every_line
        and not unchecked
        and written is not None
        and listed - written >= ROUNDING_SLACK
    )
    if quote is not None:
        confirmed = [q for r, q in zip(rows, pairs, strict=True) if q and r["amount"] is not None]
        unchecked = len(quote) - len(confirmed)

    push_line = words["push_no_rival"] if beat is None else words["push"].format(beat=dollars(beat))

    def sold_note(code: str) -> str:
        """For the limits window only, so it names no dealer and no limit."""
        if not beat_sold or beat is None:
            return ""
        if code in ("no_beat", "spoken_no_beat"):
            return "The other car has been sold, so there may be nothing to go back to if you leave."
        return "The other car has been sold."

    def verdict(code: str, cls: str, word: str, why: str, line: str) -> dict:
        return {
            "code": code,
            "cls": cls,
            "word": word,
            "why": why,
            "line": line,
            "push_line": push_line,
            "bad_rows": bad_rows,
            "unchecked": unchecked,
            "itemized": quote is not None,
            "new_sheet": new_sheet,
            "unsettled": bool(bad_rows) or over_total,
            "adopted": adopted,
            "total": total,
            "limits": {
                "latest": spoken if spoken is not None else total,
                "latest_kind": "spoken"
                if spoken is not None
                else "quoted"
                if total == quote_total(offer)
                else "paperwork",
                "quote": quote_total(offer),
                "target": target,
                "beat": beat,
                "walk_away": walk_away,
                "sold_note": sold_note(code),
            },
        }

    # The first rule that applies wins: paper that must not be signed outranks anything about price.
    if (bad_rows or over_total) and refused:
        why = "They won't fix the paperwork."
        return verdict("wont_fix", "leave", "LEAVE", why, words["wont_fix"])
    if over_total:
        compared = "the quote" if new_total is None else "their new price"
        why = f"Their lines add up to {dollars(listed - written)} more than {compared}."
        line = words["over_total" if new_total is None else "over_new_total"]
        return verdict("over_total", "counter", "DON'T SIGN", why, line)
    latest_price = spoken if spoken is not None else total
    if walk_away is not None and latest_price is not None and latest_price > walk_away + 0.005:
        return verdict("too_high", "leave", "LEAVE", "This price is too high.", words["too_high"])
    if bad_rows:
        line = words["mismatch"]
        if add_on_quoted and added <= 0:
            why, line = "There are add-ons on it.", words["add_ons"]
        elif missing and len(missing) == len(bad_rows):
            why = f"A {dollars(sum(missing))} discount is missing."
        elif added > 0:
            why = f"They added {dollars(added)}."
            only = rows[bad_rows[0]]
            if len(bad_rows) == 1 and pairs[bad_rows[0]] is None:
                line = words["added_one"].format(label=only["label"])
        else:
            why, line = "There are add-ons on it.", words["add_ons"]
        return verdict("mismatch", "counter", "DON'T SIGN", why, line)
    if spoken is not None:
        if beat is not None and spoken >= beat - 0.005:
            why = f"{dollars(spoken)} doesn't beat the other written price."
            return verdict("spoken_no_beat", "leave", "LEAVE", why, words["email_it"])
        why = f"{dollars(spoken)} is only spoken so far."
        line = words["put_in_writing"].format(price=dollars(spoken))
        return verdict("spoken", "", "GET IT IN WRITING", why, line)
    if written is None:
        why = "There is no written price from them yet."
        return verdict("no_quote", "", "GET IT IN WRITING", why, words["no_quote"])
    if quote is None:
        if unchecked:
            why = f"{unchecked} {'line' if unchecked == 1 else 'lines'} left to check."
        elif new_total is not None and listed <= 0:
            # Carried fees and discounts alone can sum below zero, which reads as nonsense.
            why = f"Copy every line of their new price: {dollars(written)}."
        elif not rows:
            why = f"Their quote is only a total: {dollars(written)}."
        elif listed > written:
            why = f"{dollars(listed - written)} over their total so far. Any rebate to add?"
        else:
            why = f"{dollars(listed)} of {dollars(written)} listed so far."
        return verdict("every_line", "", "GET EVERY LINE", why, words["every_line"])
    if unchecked:
        word = "CHECK EVERY LINE" if unchecked == len(quote) else "KEEP CHECKING"
        why = f"{unchecked} {'line' if unchecked == 1 else 'lines'} left to check."
        return verdict("unchecked", "", word, why, words["read"])
    if beat is not None:
        worth_pushing = total >= beat - 0.005
    else:
        worth_pushing = target is None or total > target + 0.005
    if worth_pushing and not pushed:
        if beat is None:
            why = "No other written price yet."
        elif total - beat < 0.005:
            why = "The other written price is the same."
        else:
            why = f"The other written price is {dollars(total - beat)} lower."
        return verdict("push", "counter", "PUSH ONCE", why, push_line)
    if beat is not None and total >= beat - 0.005:
        why = "They didn't beat the other written price."
        return verdict("no_beat", "leave", "LEAVE", why, words["email_it"])
    if target is None or total > target + 0.005:
        compared = "There's no other price to compare." if beat is None else "It beats the other price."
        return verdict("your_call", "call", "YOUR CALL", f"{compared} Look at my limits.", words["think"])
    if new_sheet:
        why = "Every line adds up to their new total and the price is right."
        return verdict("sign", "sign", "OK TO SIGN", why, words["sign_new_sheet"])
    why = "Every line matches and the price is right."
    return verdict("sign", "sign", "OK TO SIGN", why, words["sign"])


def offer_fields(lines: list[dict]) -> dict:
    """Offer columns holding lines copied from paper. An offer has one sale price and one tax, so
    several rows of either are added up."""

    def amounts(category: str) -> list[float]:
        return [line["amount"] for line in lines if line["category"] == category]

    def summed(category: str) -> str:
        return f"{sum(amounts(category)):.2f}" if amounts(category) else ""

    def joined(category: str) -> str:
        return "; ".join(
            f"{re.sub(r'[;:]+', ' ', line['label'])}:{line['amount']:.2f}"
            for line in lines
            if line["category"] == category and line["amount"]
        )

    return {
        "sale_price": summed("price"),
        "tax": summed("tax"),
        "fees": joined("fee"),
        "add_ons": joined("add_on"),
        "incentives": joined("incentive"),
    }


def visit_vehicle(state: dict, dealer: dict, offer: dict | None) -> dict | None:
    """The quoted vehicle; with no quote, one of the dealer's make, else the first configured."""
    if offer is not None:
        quoted = next((v for v in state["vehicles"] if v["id"] == offer.get("vehicle_id")), None)
        if quoted:
            return quoted
    of_make = [v for v in state["vehicles"] if str(v["make"]).lower() in dealer["name"].lower()]
    return next(iter(of_make or state["vehicles"]), None)


def visit_decision(ws: Workspace, dealer_id: str, request: dict, words: dict[str, str]) -> dict:
    """Server entry point: judge the visit state the phone holds against the workspace's prices.

    `request` keys: offer_id (the written quote, empty when there is none), paperwork, own_quote,
    every_line, spoken, pushed, refused, and new_total while a new price is being copied. Once those
    lines reach it, the answer carries `new_offer`, the columns to save it with.
    """
    state = build_state(ws)
    dealer = next((d for d in state["dealers"] if d["id"] == dealer_id), None)
    if dealer is None:
        raise KeyError(dealer_id)
    offer_id = request.get("offer_id") or ""
    offer = next((o for o in state["offers"] if o["id"] == offer_id and o["dealer_id"] == dealer_id), None)
    if offer_id and (offer is None or not is_written_quote(offer)):
        raise KeyError(offer_id)
    paperwork, own_quote = request.get("paperwork", []), request.get("own_quote") or []
    if not isinstance(paperwork, list) or not isinstance(own_quote, list):
        raise ValueError("paperwork and own_quote must be lists of {category, label, amount}")

    def price(key: str) -> float | None:
        if request.get(key) in (None, ""):
            return None
        value = float(request[key])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be a positive number")
        return value

    vehicle = visit_vehicle(state, dealer, offer) or {}
    rival = best_competing_citable(state, dealer_id, vehicle.get("id", ""))
    result = visit_verdict(
        offer,
        paperwork,
        words=words,
        target=to_number(vehicle.get("target_otd")),
        walk_away=to_number(vehicle.get("walk_away_otd")),
        beat=rival["otd_number"] if rival else None,
        own_quote=own_quote,
        every_line=bool(request.get("every_line")),
        spoken=price("spoken"),
        pushed=bool(request.get("pushed")),
        refused=bool(request.get("refused")),
        exclude_add_ons=state["config"]["preferences"].get("exclude_add_ons", "yes") == "yes",
        new_total=price("new_total"),
        beat_sold=bool(rival and rival["car_sold"]),
    )
    if price("new_total") is not None and result["adopted"]:
        result["new_offer"] = offer_fields(result["adopted"])
    return result


def incentive_checklist(dealer: dict) -> list[dict]:
    asked = set(split_list(dealer.get("incentives_asked", "")))
    offered = set(split_list(dealer.get("incentives_offered", "")))
    return [{"name": n, "asked": n in asked, "offered": n in offered} for n in INCENTIVES]
