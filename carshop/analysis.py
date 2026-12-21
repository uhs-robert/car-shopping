"""Offer analysis, derived next actions and line-item checks.

Everything is judged on the out-the-door (OTD) price. Vehicle rank is display-only
and never changes which offer is best.
"""

from __future__ import annotations

import re
from datetime import date

from carshop.schema import INCENTIVES, split_list
from carshop.workspace import Workspace

CITABLE_SIGNED = "signed"  # signed buyer's order with a VIN
CITABLE_WRITTEN = "written"  # itemized written OTD on an accepted payment method, weaker
CITABLE_NONE = "none"  # estimates and advertised prices are never cited

FOLLOW_UP_AFTER_DAYS = 3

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
                        f"Counter, citing a written OTD of ${rival['otd_number']:,.2f} on a comparable vehicle.",
                    )
            elif not in_now and _stale(out_now, today):
                add("follow_up", "Counter sent with no reply yet; send a follow-up.")
        elif current == 3 and not out_now:
            add("final_bid", "Request a sealed final bid with a firm deadline.")
        elif current == 4 and best_dealer == did and not in_now:
            add(
                "buyers_order",
                "Visit with the best written number; after the visit, get their in-store number as a buyer's order by email.",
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


def _stale(out_msgs: list[dict], today: date) -> bool:
    last = max((m["date"] for m in out_msgs if m["date"]), default="")
    age = _days_since(last, today)
    return age is None or age >= FOLLOW_UP_AFTER_DAYS


# --- state -------------------------------------------------------------------


def build_state(ws: Workspace, today: date | str | None = None) -> dict:
    """Everything the CLI and the dashboard show, as plain JSON-serializable data.

    Keys: today, config, vehicles, dealers, offers (analyzed), trade_offers, messages, tasks,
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


def incentive_checklist(dealer: dict) -> list[dict]:
    asked = set(split_list(dealer.get("incentives_asked", "")))
    offered = set(split_list(dealer.get("incentives_offered", "")))
    return [{"name": n, "asked": n in asked, "offered": n in offered} for n in INCENTIVES]
