"""Offer analysis, derived next actions and line-item checks.

Everything is judged on the out-the-door (OTD) price. Vehicle rank is display-only
and never changes which offer is best.
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta

from carshop.schema import INCENTIVES, car_id, split_list
from carshop.workspace import Workspace

CITABLE_SIGNED = "signed"  # signed buyer's order with a VIN
CITABLE_WRITTEN = "written"  # itemized written OTD on an accepted payment method, weaker
CITABLE_NONE = "none"  # estimates, advertised prices and unclear financing are never cited

# Whether an offer's price holds only if the buyer finances through that dealer.
FINANCING_BY_METHOD = {"cash": "without", "outside_loan": "without", "dealer_financing": "with"}
FINANCING_PHRASES = {
    "without": "without a financing condition",
    "with": "only with financing through the dealer who quoted it",
}
# Read by the salesperson, so "their" is always the dealer being visited, never a rival.
VISIT_FINANCING_WORDS = {
    "without": "Without their financing",
    "with": "With their financing",
    "": "Financing not said",
}

# How far down the best-deals lists on the Offers page go.
BEST_DEAL_PLACES = 3

# A dealer who owes an answer is left to chase the buyer until a due date is this close.
REMIND_WITHIN_DAYS = 3

LOG_AS_CONFIRM = "Log it with purpose=confirm."

# The one step that may open a round 1 draft in a later round; see overview.
FIRST_REQUEST = "Send your first price request"

# Said beside a price to beat whose car is gone. The price still counts; the owner decided that.
SOLD_WARNING = "The car behind this price is marked sold, so there may be no car to buy at it."

# The page writes this into the notes of a quote whose lines it copied off a new sheet at the desk.
NEW_SHEET_NOTE = "on the buyer's order at the visit"
# Quoted lines are rounded by dealers, so sums this close to the total count as adding up.
ROUNDING_SLACK = 1.0

# Every other discount label is read as maker money, so a new name for a rebate never counts.
DEALER_DISCOUNT_LABELS = {"dealer discount", "discount"}
# Percent of MSRP: below the first is weak, above the second is strong, both ends included in fair.
DEALER_DISCOUNT_FAIR_FROM = 4.0
DEALER_DISCOUNT_STRONG_OVER = 7.0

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


def _in_log_order(rows: list[dict], *columns: str) -> list[dict]:
    """Rows sorted by `columns`, ties in table order. A blank cell counts as the highest value above
    it, since rows are added as things happen."""
    keys, reached = [], dict.fromkeys(columns, "")
    for row in rows:
        for column in columns:
            reached[column] = max(reached[column], row[column])
        keys.append([row[column] or reached[column] for column in columns])
    return [rows[i] for i in sorted(range(len(rows)), key=lambda i: keys[i])]


def vehicle_name(vehicle: dict | None) -> str:
    """Year, make, model and trim, which is how a car is named to a dealer."""
    vehicle = vehicle or {}
    parts = [str(vehicle[k]) for k in ("year", "make", "model", "trim") if vehicle.get(k)]
    return " ".join(parts) or vehicle.get("id", "")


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
    if not method or (accepted and method not in accepted):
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
    """The offer row plus computed fields: otd_number, dealer_discount (see dealer_discount),
    msrp_flag, msrp_note, financing ("with", "without" or "" when nobody said), citable,
    target_status. The flag never changes the ranking.
    """
    otd = to_number(offer.get("otd"))
    msrp_flag, msrp_note = msrp_check(offer, vehicle, peers or [])
    return {
        **offer,
        "otd_number": otd,
        "dealer_discount": dealer_discount(offer),
        "msrp_flag": msrp_flag,
        "msrp_note": msrp_note,
        "financing": FINANCING_BY_METHOD.get(offer.get("payment_method", ""), ""),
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


# --- which price to cite -----------------------------------------------------


def _is_itemized_total(offer: dict) -> bool:
    return offer["otd_number"] is not None and offer["otd_kind"] == "itemized"


def _offered_together(one: dict, other: dict) -> bool:
    """Whether two quotes are a choice of APR the dealer gave at once, so neither revises the other.
    A quote that leaves out its date, vehicle, financing or APR is not taken as one of a choice."""
    rates = to_number(one.get("apr")), to_number(other.get("apr"))
    cars = car_id(one["vin"]), car_id(other["vin"])
    return bool(
        one["date"]
        and one["date"] == other["date"]
        and one["round"] == other["round"]
        and one["vehicle_id"]
        and one["vehicle_id"] == other["vehicle_id"]
        and one["financing"]
        and one["financing"] == other["financing"]
        and (not all(cars) or cars[0] == cars[1])
        and None not in rates
        and rates[0] != rates[1]
    )


def _same_car(one: dict, other: dict) -> bool:
    """Whether two quotes may be about one car: a blank vehicle or VIN may be any."""
    cars = car_id(one["vin"]), car_id(other["vin"])
    vehicles = one["vehicle_id"], other["vehicle_id"]
    same_model = not all(vehicles) or vehicles[0] == vehicles[1] or (all(cars) and cars[0] == cars[1])
    return bool(same_model and (not all(cars) or cars[0] == cars[1]))


def _replaces(new: dict, old: dict) -> bool:
    """Whether a dealer's later itemized quote takes the place of an earlier one. Quotes for two known
    VINs both stand, and so do a price with and a price without financing. A quote that leaves out its
    vehicle or its financing may be about either, so it replaces both rather than leave an outdated
    price to cite. Quotes offered together at different APRs both stand."""
    new_car, old_car = car_id(new["vin"]), car_id(old["vin"])
    may_be_same_model = new["vehicle_id"] in ("", old["vehicle_id"]) or (new_car and new_car == old_car)
    return bool(
        may_be_same_model
        and (not new_car or not old_car or new_car == old_car)
        and (new["financing"] == old["financing"] or not new["financing"] or not old["financing"])
        and not _offered_together(new, old)
    )


def is_written_total(offer: dict) -> bool:
    """A total in writing with no breakdown. A spoken price is saved as an estimate, so it is not one."""
    return offer["otd_number"] is not None and not offer["otd_kind"]


def _is_spoken_or_advertised(offer: dict) -> bool:
    return offer["otd_kind"] in ("estimate", "advertised")


def _surely_same_terms(total: dict, quote: dict, raises: list[dict]) -> bool:
    """Whether a lower total is certainly about the car and financing condition of a quote that
    `raises` outdated, so that the quote may be cited again."""
    car = car_id(quote["vin"])
    return bool(
        quote["financing"]
        and total["financing"] == quote["financing"]
        and total["vehicle_id"] == quote["vehicle_id"]
        and car_id(total["vin"]) == car
        and all(car_id(r["vin"]) in ("", car) for r in raises)
    )


def _outdating_total(quote: dict, later_totals: list[dict]) -> dict | None:
    """The latest higher written total still in the way of citing an itemized quote, if any."""
    # Of a choice of APRs only the cheapest says where the dealer's price went.
    totals = [
        t
        for t in later_totals
        if not any(_offered_together(o, t) and o["otd_number"] < t["otd_number"] for o in later_totals)
    ]
    raises: list[dict] = []
    for total in totals:
        if total["otd_number"] > quote["otd_number"]:
            raises.append(total)
        elif _surely_same_terms(total, quote, raises):
            raises = []
    return raises[-1] if raises else None


def _replacements(analyzed: list[dict]) -> tuple[set[str], dict[str, str]]:
    """(ids of the quotes that no longer stand, {itemized quote id: id of the newer higher written total
    that took its place}).

    An itemized quote gives way to a later itemized one, and to a later higher written total. A lower
    total is not yet a quote to cite, so the itemized price stays citable, and becomes citable again
    after a higher one only when the lower total is surely about the same thing.
    Any other quote gives way to any later priced one, except that a spoken or advertised price never
    replaces a written total."""
    replaced: set[str] = set()
    outdated: dict[str, str] = {}
    for dealer_id in {o["dealer_id"] for o in analyzed}:
        mine = [o for o in analyzed if o["dealer_id"] == dealer_id]
        # Ordered apart from the rest, so that an undated estimate never moves an itemized quote.
        itemized = _in_log_order([o for o in mine if _is_itemized_total(o)], "date", "round")
        for index, old in enumerate(itemized):
            if any(_replaces(new, old) for new in itemized[index + 1 :]):
                replaced.add(old["id"])
        everything = _in_log_order(mine, "date", "round")
        for index, old in enumerate(everything):
            if old["id"] in replaced:
                continue
            later = [n for n in everything[index + 1 :] if _replaces(n, old)]
            if not _is_itemized_total(old):
                written = is_written_total(old)
                if any(
                    n["otd_number"] is not None and not (written and _is_spoken_or_advertised(n))
                    for n in later
                ):
                    replaced.add(old["id"])
                continue
            raised = _outdating_total(old, [n for n in later if is_written_total(n)])
            if raised:
                replaced.add(old["id"])
                outdated[old["id"]] = raised["id"]
    return replaced, outdated


def current_offers(analyzed: list[dict]) -> list[dict]:
    """The offers that still stand, without the quotes their dealer has since replaced."""
    replaced, _ = _replacements(analyzed)
    return [o for o in analyzed if o["id"] not in replaced]


def competing_prices(analyzed: list[dict], dealer_id: str, vehicle_id: str) -> dict[str, dict | None]:
    """The other dealers' lowest citable offer on the same car, `without` and `with` a financing
    condition. The same car is the same vehicle entry; an offer that names none matches nothing."""
    same_car = [
        o
        for o in current_offers(analyzed)
        if vehicle_id and o["vehicle_id"] == vehicle_id and o["dealer_id"] != dealer_id
    ]
    return {
        condition: pick_best([o for o in same_car if o["financing"] == condition], citable_only=True)
        for condition in ("without", "with")
    }


def comparable_total(offer: dict | None) -> float | None:
    """A quote with unwanted add-ons is compared as if they were already off, so that a dealer who is
    lowest without them is not told to beat a higher price."""
    total = quote_total(offer)
    if total is None or offer["citable"] != CITABLE_NONE:
        return total
    return total - sum(line["amount"] for line in parse_lines(offer["add_ons"]))


def _may_be_on(offer: dict, vehicle_id: str, same_dealer: list[dict]) -> bool:
    """Whether an offer may be about this vehicle: it says so, or it names none and its VIN is not
    known from that dealer's other offers as another vehicle."""
    if offer["vehicle_id"] == vehicle_id:
        return True
    car = car_id(offer["vin"])
    named = {o["vehicle_id"] for o in same_dealer if o["vehicle_id"] and car and car_id(o["vin"]) == car}
    return vehicle_id in named or not (offer["vehicle_id"] or named)


def own_totals(analyzed: list[dict], dealer_id: str, vehicle_id: str) -> list[dict]:
    """The dealer's standing written totals with no breakdown that may be about one car. They limit
    what this dealer is asked to beat, confirm or honor, and are never cited to anyone else."""
    mine = [o for o in analyzed if o["dealer_id"] == dealer_id]
    return [o for o in current_offers(mine) if is_written_total(o) and _may_be_on(o, vehicle_id, mine)]


def cars_with_totals(analyzed: list[dict], dealer_id: str) -> list[str]:
    """The vehicles a dealer's standing written totals may be about, the lowest total first. [""] when
    they have named no vehicle in any offer."""
    named = dict.fromkeys(
        o["vehicle_id"] for o in analyzed if o["dealer_id"] == dealer_id and o["vehicle_id"]
    )
    lowest = {v: pick_best(own_totals(analyzed, dealer_id, v)) for v in named or [""]}
    return sorted((v for v in lowest if lowest[v]), key=lambda v: lowest[v]["otd_number"])


def _totals_for_quote(
    analyzed: list[dict], quote: dict | None, dealer_id: str, vehicle_id: str
) -> list[dict]:
    """The dealer's standing written totals that may be about the car of `quote`. A quote that names no
    vehicle may be for any of theirs."""
    if quote and quote["vehicle_id"]:
        totals = own_totals(analyzed, dealer_id, vehicle_id)
    else:
        totals = [o for o in current_offers(analyzed) if o["dealer_id"] == dealer_id and is_written_total(o)]
    return [o for o in totals if not quote or _same_car(o, quote)]


def _is_for_another_apr(total: dict, quote: dict, totals: list[dict]) -> bool:
    """Whether a total is the other half of an APR choice: sent together with the quote, or with a
    total at the quote's own rate."""
    rate = to_number(quote["apr"])
    return _offered_together(total, quote) or any(
        rate is not None and to_number(t["apr"]) == rate and _offered_together(total, t) for t in totals
    )


def own_total_for(analyzed: list[dict], quote: dict | None, dealer_id: str, vehicle_id: str) -> dict | None:
    """The dealer's lowest standing written total for the car, financing condition and APR of `quote`:
    the most a visit may accept. A detail that either side leaves out may be the same. Counters go by
    the lowest total on any VIN instead, but a buyer signs for one car."""
    totals = _totals_for_quote(analyzed, quote, dealer_id, vehicle_id)
    if quote:
        totals = [
            o
            for o in totals
            if _may_share_condition(o, quote["financing"]) and not _is_for_another_apr(o, quote, totals)
        ]
    return pick_best(totals)


def _may_share_condition(offer: dict, financing: str) -> bool:
    return not financing or offer["financing"] in ("", financing)


def _own_itemized(analyzed: list[dict], dealer_id: str, vehicle_id: str) -> list[dict]:
    return [
        o
        for o in current_offers(analyzed)
        if vehicle_id
        and o["vehicle_id"] == vehicle_id
        and o["dealer_id"] == dealer_id
        and _is_itemized_total(o)
    ]


def _lowest_by_condition(own: list[dict]) -> tuple[float | None, float | None]:
    """A dealer's lowest price (without, with) a financing condition. One that does not say is taken as
    one without: a price below it is then lower whichever way the dealer answers."""
    without = min((comparable_total(o) for o in own if o["financing"] != "with"), default=None)
    financed = min((comparable_total(o) for o in own if o["financing"] == "with"), default=None)
    return without, financed


def beat_limit(analyzed: list[dict], quote: dict | None, dealer_id: str, vehicle_id: str) -> float | None:
    """The dealer's own written price, itemized or not, that a rival's price without financing must not
    be above to be shown to them, or None. One that needs their financing counts only when no price of
    theirs does without it, the rule `price_step` cites by. When `quote` names no vehicle, it and the
    totals that limit it count beside the prices on `vehicle_id`, which is then only a guess."""
    own = _own_itemized(analyzed, dealer_id, vehicle_id) + own_totals(analyzed, dealer_id, vehicle_id)
    if not (quote and quote["vehicle_id"]):
        own += _totals_for_quote(analyzed, quote, dealer_id, vehicle_id)
        own += [quote] if quote and _is_itemized_total(quote) else []
    without, financed = _lowest_by_condition(own)
    return financed if without is None else without


def _lowest_written_for(analyzed: list[dict], quote: dict | None, vehicle_id: str) -> float | None:
    """What a visit on `quote` starts from: the quote without unwanted add-ons, or the lower total the
    dealer wrote on the same terms."""
    if quote is None:
        return None
    total = own_total_for(analyzed, quote, quote["dealer_id"], vehicle_id)
    return min(comparable_total(quote), total["otd_number"] if total else math.inf)


def financed_rival(analyzed: list[dict], quote: dict | None, dealer_id: str, vehicle_id: str) -> dict | None:
    """The other dealers' lowest price that needs financing, when it is below what this dealer wrote.
    For the buyer's limits only: no verdict uses it and the salesperson never sees it."""
    rival = competing_prices(analyzed, dealer_id, vehicle_id)["with"]
    written = _lowest_written_for(analyzed, quote, vehicle_id)
    return rival if rival and (written is None or rival["otd_number"] < written) else None


def _totals_to_itemize(quotes: list[dict], totals: list[dict]) -> list[dict]:
    """The lowest total on each financing condition, lowest first, unless an itemized quote is as low
    there once its unwanted add-ons are off. One that states no condition may be on either, so it is
    left out when anything they wrote is lower."""
    lowest_written = min((t["otd_number"] for t in totals), default=math.inf)
    lowest = []
    for financing in ("without", "with", ""):
        candidates = [
            t for t in totals if (_may_share_condition(t, financing) if financing else not t["financing"])
        ]
        total = pick_best(candidates)
        if total and not total["financing"] and total["otd_number"] > lowest_written:
            continue
        quoted = [
            comparable_total(q)
            for q in quotes
            if total and (not q["financing"] or _may_share_condition(q, total["financing"]))
        ]
        if total and total not in lowest and total["otd_number"] < min(quoted, default=math.inf):
            lowest.append(total)
    return sorted(lowest, key=lambda t: t["otd_number"])


def price_step(analyzed: list[dict], dealer_id: str, vehicle_id: str) -> dict:
    """What a dealer's price on one car calls for: {kind, vehicle_id, cite, own, unconfirmed, itemize,
    hold}.

    kind is `counter` (cite the offers in `cite`), `confirm_financing`, `confirm_quote` (nobody is
    lower on the same terms, so no price is cited) or `ask_itemized`. `own` is the dealer's quote to
    confirm or their written total to itemize, and `unconfirmed` their quote that does not say whether
    it depends on financing. `itemize` is their totals with no better itemized price, one per financing
    condition, `own` first when that is what the step asks for. `hold` is the lowest written price to
    hold them to after a visit when there is none to cite, or None when a quote or total of theirs
    stands below it, on either financing condition.
    """
    quotes = _own_itemized(analyzed, dealer_id, vehicle_id)
    totals = own_totals(analyzed, dealer_id, vehicle_id)
    total = pick_best(totals)
    unconfirmed = pick_best([o for o in quotes if not o["financing"]])
    if unconfirmed and total and total["otd_number"] < unconfirmed["otd_number"]:
        # Asking about the higher price would offer to pay it.
        unconfirmed = None
    itemize = _totals_to_itemize(quotes, totals)
    step = {
        "vehicle_id": vehicle_id,
        "cite": [],
        "own": None,
        "unconfirmed": unconfirmed,
        "itemize": itemize,
        "hold": None,
    }
    if not quotes:
        return {**step, "kind": "ask_itemized", "own": total, "hold": total}

    own_without, own_with = _lowest_by_condition(quotes + totals)
    rival = competing_prices(analyzed, dealer_id, vehicle_id)
    without, financed = rival["without"], rival["with"]
    if without and without["otd_number"] < (own_with if own_without is None else own_without):
        step["cite"].append(without)
    # A price that needs financing is no answer to a dealer who quoted only a price that does not,
    # so it goes to them only beside one on their own terms.
    if financed and (step["cite"] or own_with is not None):
        lower_than = [own_without, own_with, without["otd_number"] if without else None]
        if all(financed["otd_number"] < limit for limit in lower_than if limit is not None):
            step["cite"].append(financed)

    if step["cite"]:
        return {**step, "kind": "counter"}
    if unconfirmed:
        return {**step, "kind": "confirm_financing", "own": unconfirmed}
    quote = pick_best(quotes, citable_only=True)
    if quote and any(
        t["otd_number"] < quote["otd_number"] and _may_share_condition(t, quote["financing"]) for t in totals
    ):
        quote = None
    hold = pick_best([o for o in (*itemize, quote) if o])
    lower_stands = hold and any(o["otd_number"] < hold["otd_number"] for o in totals + quotes)
    step["hold"] = None if lower_stands else hold
    if itemize:
        return {**step, "kind": "ask_itemized", "own": itemize[0]}
    return {**step, "kind": "confirm_quote" if quote else "ask_itemized", "own": quote}


def _known_when_sent(offer: dict, sent_at: int, messages: list[dict], if_unsure: bool = False) -> bool:
    """Whether the buyer already had `offer` when message number `sent_at` went out. Dates decide;
    on one day, or without a date, the order of the log does. `if_unsure` is the answer when the log
    cannot tell; callers pick the one that keeps a counter listed, since one missed is not seen."""
    sent = messages[sent_at]
    if offer["date"] and sent["date"] and offer["date"] != sent["date"]:
        return offer["date"] < sent["date"]
    replies = [
        i for i, m in enumerate(messages) if m["dealer_id"] == offer["dealer_id"] and m["direction"] == "in"
    ]
    same_mail = [i for i in replies if offer["mail_id"] and messages[i]["mail_id"] == offer["mail_id"]]
    arrived = same_mail or [i for i in replies if messages[i]["date"] == offer["date"]]
    if not arrived and not offer["date"]:
        arrived = replies
    if arrived and arrived[-1] < sent_at:
        return True
    if arrived and arrived[0] > sent_at:
        return False
    return if_unsure


def _cars_named(message: dict, vehicles: dict[str, dict]) -> set[str]:
    """The vehicles a message names by model and trim. A year in front must be the vehicle's own, and
    is needed when two vehicles differ only by year."""
    by_label: dict[str, list[dict]] = {}
    for vehicle in vehicles.values():
        label = " ".join(str(vehicle[k]) for k in ("model", "trim") if vehicle.get(k)).lower()
        by_label.setdefault(label, []).append(vehicle)
    text = f"{message['subject']} {message['summary']}".lower()
    named = set()
    # Longest first, and taken out once found, so that "Sportage EX-L" does not also name an EX.
    for label in sorted(filter(None, by_label), key=len, reverse=True):
        sharing = by_label[label]
        makes = "|".join(re.escape(str(v.get("make", "")).lower()) for v in sharing)
        pattern = rf"(?:\b(\d{{4}})\s+(?:(?:{makes})\s+)?)?(?<!\w){re.escape(label)}(?!-?\w)"
        for year in re.findall(pattern, text):
            named |= {
                v["id"]
                for v in sharing
                if (year and year == str(v.get("year", ""))) or (not year and len(sharing) == 1)
            }
        text = re.sub(pattern, " ", text)
    return named


def _only_confirms(message: dict) -> bool:
    """With no purpose recorded, a confirmation is told from a counter by its own words, because an offer edited after the dealer
    answers looks as if it could have been cited all along."""
    text = f"{message['subject']} {message['summary']}".lower()
    return "confirm" in text and "counter" not in text


def price_steps(
    analyzed: list[dict], messages: list[dict], dealer_id: str, vehicles: dict[str, dict]
) -> list[dict]:
    """`price_step` for each car the dealer has an itemized quote on, plus `done`: whether a message
    already said it, and `guessed_from`: the id of the message when that is only a guess.

    A message's `purpose` settles it. Without one, a counter is a round 2 message sent when there was a
    lower price to cite, unless it says it only confirms. A message that names another car never counts,
    and with several cars quoted it must name this one.
    """
    quotes = [o for o in current_offers(analyzed) if o["dealer_id"] == dealer_id and _is_itemized_total(o)]
    quoted_cars = list(dict.fromkeys(o["vehicle_id"] for o in quotes if o["vehicle_id"]))
    sent = [i for i, m in enumerate(messages) if m["dealer_id"] == dealer_id and m["direction"] == "out"]
    steps = []
    for vehicle_id in quoted_cars:
        step = {**price_step(analyzed, dealer_id, vehicle_id), "done": False, "guessed_from": ""}
        for i in sent:
            named = _cars_named(messages[i], vehicles)
            if vehicle_id not in named and (named or len(quoted_cars) > 1):
                continue
            purpose, in_round_two = messages[i]["purpose"], messages[i]["round"] == "2"
            if step["kind"] == "counter":
                recorded = purpose == "counter"
                guessed = (
                    not purpose
                    and in_round_two
                    and not _only_confirms(messages[i])
                    and _step_when_sent(analyzed, messages, i, dealer_id, vehicle_id)["kind"] == "counter"
                )
            elif step["kind"] == "ask_itemized":
                # Asked again after every answer that still is not itemized.
                continue
            else:
                known = bool(step["own"]) and _known_when_sent(
                    step["own"], i, messages, if_unsure=purpose == "confirm"
                )
                recorded = known and in_round_two and purpose == "confirm"
                guessed = known and in_round_two and not purpose
            if recorded:
                step.update(done=True, guessed_from="")
                break
            if guessed:
                step.update(done=True, guessed_from=messages[i]["id"])
        steps.append(step)
    return steps


def guessed_counters(
    analyzed: list[dict], messages: list[dict], dealers: list[dict], vehicles: dict[str, dict]
) -> list[dict]:
    """[{dealer_id, message_id}] for each counter taken as sent from a message with no purpose."""
    return [
        {"dealer_id": dealer["id"], "message_id": step["guessed_from"]}
        for dealer in _active_dealers(dealers)
        for step in price_steps(analyzed, messages, dealer["id"], vehicles)
        if step["kind"] == "counter" and step["guessed_from"]
    ]


def _step_when_sent(
    analyzed: list[dict],
    messages: list[dict],
    sent_at: int,
    dealer_id: str,
    vehicle_id: str,
    if_unsure: bool = False,
) -> dict:
    known = [o for o in analyzed if _known_when_sent(o, sent_at, messages, if_unsure)]
    return price_step(known, dealer_id, vehicle_id)


# --- rounds and next actions -------------------------------------------------


def on_hold(dealer: dict, today: date) -> bool:
    """Whether the buyer is keeping this dealer waiting on purpose, through `hold_until` inclusive."""
    return dealer.get("hold_until", "") >= today.isoformat()


def who_owes(dealers: list[dict], messages: list[dict], today: date) -> dict[str, dict]:
    """{dealer id: {owes: "dealer" or "buyer", since}} from each dealer's latest logged message. `since`
    is that message's date, empty when it has none. Dealers with no messages are left out, and so is
    a dealer on hold whom the buyer owes."""
    waiting = {}
    for dealer in _active_dealers(dealers):
        log = _in_log_order([m for m in messages if m["dealer_id"] == dealer["id"]], "date")
        if log:
            owes = "dealer" if log[-1]["direction"] == "out" else "buyer"
            if owes == "buyer" and on_hold(dealer, today):
                continue
            waiting[dealer["id"]] = {"owes": owes, "since": log[-1]["date"]}
    return waiting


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


def _close_date(config: dict, current: int, today: date) -> str:
    """Why it is time to write to a dealer who owes an answer, or "" while they can be left to it."""
    dates = (
        (f"round {current} is due", config["rounds"].get(f"due_{current}", "")),
        ("the buying deadline is", config["buyer"].get("deadline", "")),
    )
    for what, day in dates:
        if day and (date.fromisoformat(day) - today).days <= REMIND_WITHIN_DAYS:
            return f"{what} {day}"
    return ""


def _expired_suffix(offer: dict) -> str:
    return f" (expired {offer['expiry']})" if offer["expired"] else ""


def _total_details(total: dict) -> str:
    condition = {"with": " with their financing", "without": " without their financing"}
    return condition.get(total["financing"], "") + _expired_suffix(total)


def _itemize_text(total: dict) -> str:
    """What to ask about a dealer's written total."""
    text = f"Ask for their written total of ${total['otd_number']:,.2f}{_total_details(total)} itemized"
    text += ", with the VIN" if total["financing"] else ", with the VIN and whether it depends on financing"
    text += ". Cite no other price."
    if not total["vehicle_id"]:
        text += f" It names no vehicle; set vehicle_id on offer {total['id']} once they say."
    return f"{text} Log it with purpose=price_request."


def _dollars(amount: float) -> str:
    return f"${amount:,.2f}".removesuffix(".00")


def _day(iso: str) -> str:
    """'Dec 7', as the dashboard writes a date."""
    day = date.fromisoformat(iso)
    return f"{day:%b} {day.day}"


def car_labels(vehicles: dict[str, dict]) -> dict[str, dict[str, str]]:
    """{vehicle id: {short: model, long: make and model}}, the full name where two would read the same."""
    labels = {vid: {} for vid in vehicles}
    for size, columns in (("short", ("model",)), ("long", ("make", "model"))):
        plain = {vid: " ".join(str(v[k]) for k in columns if v.get(k)) for vid, v in vehicles.items()}
        for vid, name in plain.items():
            unique = name and list(plain.values()).count(name) == 1
            labels[vid][size] = name if unique else vehicle_name(vehicles[vid])
    return labels


def _counter_step(cite: list[dict], on_car: str) -> str:
    prices = [
        _dollars(o["otd_number"])
        + (" with their financing" if o["financing"] == "with" else "")
        + (" (that car is marked sold)" if o.get("car_sold") else "")
        for o in cite
    ]
    return f"ask them to beat {', or '.join(prices)}{on_car}."


def _cited(offer: dict) -> str:
    return f"${offer['otd_number']:,.2f} {FINANCING_PHRASES[offer['financing']]}{_sold_suffix(offer)}"


def derive_actions(
    rows: dict, config: dict, analyzed: list[dict], today: date, vehicles: dict[str, dict]
) -> list[dict]:
    """Next actions per dealer for the current round, then open tasks.

    Each action: dealer_id, round, kind, text (the full instruction), step (the same in one short line,
    naming a price only where text does) and vehicle_id ("" when it is not about one car). Kinds: first_contact, follow_up, set_vehicle,
    ask_itemized, confirm_financing, confirm_quote, counter, final_bid, buyers_order, task.

    A dealer on hold gets no message to write until the hold ends.

    While a dealer owes the next reply nothing but a counter or a new round is suggested, until the
    round's due date or the buying deadline is close.
    """
    current = int(config["rounds"]["current"])
    actions: list[dict] = []
    messages = rows["messages"]
    standing = current_offers(analyzed)
    best = pick_best(standing, citable_only=True)
    best_dealer = best["dealer_id"] if best else None
    waiting = who_owes(rows["dealers"], messages, today)
    close_date = _close_date(config, current, today)
    labels = car_labels(vehicles)
    for dealer in _active_dealers(rows["dealers"]):
        did = dealer["id"]
        mine = [m for m in messages if m["dealer_id"] == did]
        out_now = [m for m in mine if m["direction"] == "out" and m["round"] == str(current)]
        in_now = [m for m in mine if m["direction"] == "in" and m["round"] == str(current)]
        offers = [o for o in standing if o["dealer_id"] == did]
        steps = price_steps(analyzed, messages, did, vehicles)
        unplaced = [o for o in offers if _is_itemized_total(o) and not o["vehicle_id"]]
        since = waiting.get(did, {}).get("since", "")
        dealer_owes = waiting.get(did, {}).get("owes") == "dealer"
        reminder_due = dealer_owes and bool(close_date) and since != today.isoformat()
        # Round 3 opens with its own request, so only round 2 needs this for its first message.
        opens_round_two = current == 2 and not out_now
        may_write = not dealer_owes or opens_round_two or reminder_due
        listed_before = len(actions)
        held = on_hold(dealer, today)
        # (car, financing condition) whose raised price has a written total standing but no itemized quote.
        # A raise that a later itemized quote replaced leaves no total to ask about.
        raised = dict.fromkeys(
            (o["vehicle_id"], o["financing"])
            for o in analyzed
            if o["dealer_id"] == did
            and o["outdated_by"]
            and any(
                is_written_total(t) and _same_car(t, o) and _may_share_condition(t, o["financing"])
                for t in offers
            )
            and not any(
                _is_itemized_total(s)
                and (s["vehicle_id"], s["financing"]) == (o["vehicle_id"], o["financing"])
                and _same_car(s, o)
                for s in offers
            )
        )
        asked: set[str] = set()
        # A short step names its car only when the dealer has quoted more than one.
        several = len({o["vehicle_id"] for o in offers if o["vehicle_id"]}) > 1

        def on_car(vehicle_id: str, several=several) -> str:
            return f" on the {labels[vehicle_id]['short']}" if several and vehicle_id in labels else ""

        def add(
            kind: str,
            step: str,
            text: str,
            round_number: int = current,
            vehicle_id: str = "",
            did=did,
            held=held,
        ) -> None:
            # Naming the vehicle of an offer is bookkeeping, so it is not held back.
            if held and kind != "set_vehicle":
                return
            actions.append(
                {
                    "dealer_id": did,
                    "round": round_number,
                    "kind": kind,
                    "text": text,
                    "step": step,
                    "vehicle_id": vehicle_id,
                }
            )

        for offer in unplaced:
            add(
                "set_vehicle",
                "Set which car their quote is for.",
                f"Offer {offer['id']} does not say which vehicle it is for, so it is never compared or cited. "
                f"Set it with `carshop set offers {offer['id']} vehicle_id=...`.",
            )
        if may_write:
            for vehicle_id, financing in raised:
                car = vehicle_name(vehicles.get(vehicle_id, {"id": vehicle_id})) or "car"
                step = price_step(analyzed, did, vehicle_id)
                total = pick_best(
                    [o for o in own_totals(analyzed, did, vehicle_id) if _may_share_condition(o, financing)]
                )
                # None when the VIN on the total is known as another model, which asks for it itself.
                if not total or total["id"] in asked:
                    continue
                asked.add(total["id"])
                # Beside a counter, or an itemized price as low, the amount would undo a better one.
                named = step["kind"] != "counter" and total in step["itemize"]
                if not vehicle_id:
                    # The raised price may be on any of their cars, so a lower total on one counts too.
                    named = named and not any(
                        is_written_total(o)
                        and o["otd_number"] < total["otd_number"]
                        and _may_share_condition(o, total["financing"])
                        for o in offers
                    )
                add(
                    "ask_itemized",
                    f"Ask for every line of their {_dollars(total['otd_number'])} total{on_car(vehicle_id)}."
                    if named
                    else f"Ask for their latest total{on_car(vehicle_id)}, itemized.",
                    f"A newer, higher total on the {car} means their itemized price is no longer cited. "
                    + (
                        _itemize_text(total)
                        if named
                        else f"Ask for their latest total{_total_details(total)} itemized."
                    ),
                    vehicle_id=vehicle_id,
                )

        def ask_for_totals(
            vehicle_id: str, totals: list[dict], did=did, asked=asked, add=add, on_car=on_car
        ) -> None:
            car = vehicle_name(vehicles.get(vehicle_id))
            for total in totals:
                if total["id"] not in asked:
                    asked.add(total["id"])
                    about = f" on the {car}" if car else ""
                    add(
                        "ask_itemized",
                        f"Ask for every line of their {_dollars(total['otd_number'])} total{on_car(vehicle_id)}.",
                        f"They wrote a total{about} with no breakdown. {_itemize_text(total)}",
                        vehicle_id=vehicle_id,
                    )

        for step in steps:
            car = vehicle_name(vehicles.get(step["vehicle_id"], {"id": step["vehicle_id"]}))
            unconfirmed = step["unconfirmed"]
            question = (
                f"ask whether their ${unconfirmed['otd_number']:,.2f} on the {car} depends on financing "
                f"through them, then record payment_method on offer {unconfirmed['id']}; it is not cited until then."
                if unconfirmed
                else ""
            )
            missed = current > 2 and _was_missed(analyzed, messages, did, step["vehicle_id"])
            if step["kind"] == "counter" and not step["done"] and (current == 2 or missed):
                text = f"citing a written OTD on a {car} of {' and one of '.join(map(_cited, step['cite']))}."
                text = (
                    f"Missed in round 2 (draft it with --round 2): counter, {text}"
                    if missed
                    else f"Counter, {text}"
                )
                if question:
                    text += f" Also {question}"
                if len(steps) > 1:
                    text += " They quoted more than one car, so name this one in the message you log."
                text += " Log it with purpose=counter."
                lead = "Counter missed in round 2" if missed else "Counter"
                short = f"{lead}: {_counter_step(step['cite'], on_car(step['vehicle_id']))}"
                if question:
                    short += " Also ask about financing."
                add("counter", short, text, 2, step["vehicle_id"])
            elif question and may_write:
                add(
                    "confirm_financing",
                    f"Ask whether their {_dollars(unconfirmed['otd_number'])}{on_car(step['vehicle_id'])} "
                    "depends on financing.",
                    f"{question[0].upper()}{question[1:]} {LOG_AS_CONFIRM}",
                    vehicle_id=step["vehicle_id"],
                )
            elif step["kind"] == "confirm_quote" and current == 2 and not step["done"] and may_write:
                whose = (
                    f"their {labels[step['vehicle_id']]['short']}" if on_car(step["vehicle_id"]) else "that"
                )
                add(
                    "confirm_quote",
                    f"Ask them to confirm {whose} quote.",
                    f"Confirm their quote on the {car}: the VIN, the full total, no add-ons and any financing "
                    "condition. Say when you will write again, and cite no other price. " + LOG_AS_CONFIRM,
                    vehicle_id=step["vehicle_id"],
                )
            elif step["kind"] == "ask_itemized" and current == 2 and may_write:
                if step["own"]:
                    ask_for_totals(step["vehicle_id"], step["itemize"])
                elif step["vehicle_id"] not in {vehicle_id for vehicle_id, _ in raised}:
                    add(
                        "ask_itemized",
                        f"Ask for the itemized total{on_car(step['vehicle_id'])} again, without add-ons.",
                        f"Ask for the itemized total on the {car} again, without add-ons.",
                        vehicle_id=step["vehicle_id"],
                    )

        if current == 1:
            has_quote = any(o["citable"] != CITABLE_NONE for o in offers) or unplaced
            has_quote = has_quote or any(step["unconfirmed"] for step in steps)
            if not mine and not offers:
                how = {"phone": " by phone", "form": " through their web form"}.get(
                    dealer["contact_method"], ""
                )
                add(
                    "first_contact",
                    f"{FIRST_REQUEST}{how}.",
                    f"Send the round 1 request via {dealer['contact_method'] or 'email'}.",
                )
            elif (in_now or offers) and not has_quote and may_write and not raised:
                add(
                    "ask_itemized",
                    "Ask for a written, itemized price.",
                    "Ask for a written itemized OTD or buyer's order and every incentive.",
                )
        elif current == 2 and not steps and not unplaced and may_write:
            for vehicle_id in cars_with_totals(analyzed, did):
                ask_for_totals(vehicle_id, price_step(analyzed, did, vehicle_id)["itemize"])
            if not any(is_written_total(o) for o in offers):
                add(
                    "ask_itemized",
                    "Ask for a written, itemized price." if mine or offers else f"{FIRST_REQUEST}.",
                    "No itemized price from them yet, so there is nothing to counter. "
                    "Ask for a written itemized OTD or buyer's order.",
                )
        elif current == 3 and not out_now:
            add(
                "final_bid",
                "Ask for their best written price by a firm date.",
                "Ask for their best written price by a firm deadline. The totals decide which dealer to visit.",
            )
        elif current == 4 and best_dealer == did and not in_now:
            add(
                "buyers_order",
                "Visit with the best written number."
                + (" That car is marked sold." if best.get("car_sold") else ""),
                "Visit with the best written number; after the visit, get their in-store number as a buyer's order by email."
                + _sold_suffix(best),
                vehicle_id=best["vehicle_id"],
            )
        nothing_listed = len(actions) == listed_before
        if reminder_due and nothing_listed and current < 4:
            add(
                "follow_up",
                "Send one follow-up.",
                f"No reply{f' since {since}' if since else ' yet'} and {close_date}; send one follow-up.",
            )
    for task in rows["tasks"]:
        if task["status"] != "done":
            due = f" (due {task['due']})" if task["due"] else ""
            when = f", due {_day(task['due'])}" if task["due"] else ""
            actions.append(
                {
                    "dealer_id": task["dealer_id"],
                    "round": int(task["round"]) if task["round"] else current,
                    "kind": "task",
                    "text": task["title"] + due,
                    "step": f"Your task: {task['title'].rstrip('.')}{when}.",
                    "vehicle_id": "",
                    "due": task["due"],
                }
            )
    return actions


def _was_missed(analyzed: list[dict], messages: list[dict], dealer_id: str, vehicle_id: str) -> bool:
    """Whether a counter was already due when round 3 reached this dealer. A lower price that arrives
    after their final request is a result of that round, not a counter somebody forgot."""
    for index, m in enumerate(messages):
        if m["dealer_id"] == dealer_id and m["direction"] == "out" and m["round"] in ("3", "4"):
            step = _step_when_sent(analyzed, messages, index, dealer_id, vehicle_id, if_unsure=True)
            return step["kind"] == "counter"
    return True


def _sold_suffix(offer: dict) -> str:
    return " (The car behind that number is marked sold.)" if offer.get("car_sold") else ""


# --- state -------------------------------------------------------------------


def build_state(ws: Workspace, today: date | str | None = None) -> dict:
    """Everything the CLI and the dashboard show, as plain JSON-serializable data.

    Keys: today, config, vehicles, dealers (each with on_hold), offers (analyzed, each with car_id,
    car_sold, superseded, outdated_by and expired), board (see offer_board), best_deals (see best_deals),
    holds, trade_offers, messages, tasks,
    best {overall, overall_citable, by_vehicle; all three are citable offers only}, trade {best, net_cost_best_offer},
    round {current, due, complete, overdue, awaiting_dealers}, waiting (see who_owes),
    guessed_counters, actions, incentive_names, overview (see overview).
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
    replaced, outdated = _replacements(analyzed)
    for o in analyzed:
        o["superseded"] = o["id"] in replaced
        o["outdated_by"] = outdated.get(o["id"], "")
        o["expired"] = bool(o["expiry"]) and o["expiry"] < now.isoformat()
    standing = [o for o in analyzed if not o["superseded"]]
    dealers = [{**d, "on_hold": on_hold(d, now)} for d in rows["dealers"]]
    waiting = who_owes(rows["dealers"], rows["messages"], now)
    best_citable = pick_best(standing, citable_only=True)
    by_vehicle = {}
    for vid in vehicles:
        winner = pick_best([o for o in standing if o["vehicle_id"] == vid], citable_only=True)
        by_vehicle[vid] = winner["id"] if winner else None
    trade = best_trade(rows["trade_offers"], now)
    current = int(config["rounds"]["current"])
    due = config["rounds"].get(f"due_{current}", "")
    visited = (best_citable["dealer_id"] if best_citable else "") if current == 4 else None
    progress = round_progress(rows, current, due, now, only_dealer=visited)
    state = {
        "today": now.isoformat(),
        "config": {k: v for k, v in config.items() if k != "vehicles"},
        "vehicles": list(vehicles.values()),
        "dealers": dealers,
        "offers": analyzed,
        "board": offer_board(
            analyzed, dealers, vehicles, waiting, config["preferences"], config["payment_plan"]
        ),
        "best_deals": best_deals(analyzed, dealers, vehicles, config["payment_plan"], now),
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
        "waiting": waiting,
        "holds": [
            {"dealer_id": d["id"], "until": d["hold_until"]} for d in _active_dealers(dealers) if d["on_hold"]
        ],
        "guessed_counters": guessed_counters(analyzed, rows["messages"], rows["dealers"], vehicles)
        if current > 1
        else [],
        "actions": derive_actions(rows, config, analyzed, now, vehicles),
        "incentive_names": list(INCENTIVES),
    }
    state["overview"] = overview(state, now)
    return state


# --- the offers page ---------------------------------------------------------

_CONDITIONS = ("with", "without", "")


def _solidity(offer: dict) -> str:
    if offer["otd_kind"] == "itemized":
        return "signed" if offer["buyers_order"] == "yes" and offer["vin"] else "itemized"
    return offer["otd_kind"] or "total only"


def _vin_label(offer: dict) -> str:
    return f"VIN ...{offer['car_id'][-6:]}" if offer["car_id"] else "no VIN"


def _cell_order(offer: dict) -> tuple[int, float]:
    """A written total goes on top of the itemized price it followed. A spoken or advertised price
    never does, and an outdated price is last."""
    if offer["outdated_by"]:
        rank = 3
    elif is_written_total(offer):
        rank = 0
    else:
        rank = 1 if _is_itemized_total(offer) else 2
    return rank, offer["otd_number"]


def _board_cell(quotes: list[dict], preferences: dict, payment_plan: dict) -> list[dict]:
    """The prices of one car on one financing condition, the one the row goes by first."""
    quotes = sorted(quotes, key=_cell_order)
    apr_choices = {
        to_number(o["apr"]) for o in quotes if _is_itemized_total(o) and not o["outdated_by"] and o["apr"]
    }
    has_itemized = any(_is_itemized_total(o) for o in quotes)
    cell = []
    for offer in quotes:
        add_ons = (
            sum(line["amount"] for line in parse_lines(offer["add_ons"]))
            if preferences.get("exclude_add_ons", "yes") == "yes"
            else 0
        )
        note = ""
        if offer["outdated_by"]:
            note = "not cited: newer total is higher"
        elif _is_itemized_total(offer) and offer["financing"] and offer["citable"] == CITABLE_NONE:
            note = "not cited"
        cell.append(
            {
                "id": offer["id"],
                "otd": offer["otd_number"],
                "solid": _solidity(offer),
                "lines_missing": _is_itemized_total(offer) and not is_itemized(offer),
                "not_itemized": is_written_total(offer) and has_itemized,
                "vin_label": _vin_label(offer),
                "apr": offer["apr"] if len(apr_choices) > 1 and _is_itemized_total(offer) else "",
                "add_ons": add_ons,
                "dealer_discount": offer["dealer_discount"],
                # Only here and in `status`: the offer rows also feed drafts and the visit page.
                "loan_sentences": loan_sentences(loan_terms(offer, payment_plan))
                if offer["financing"] == "with"
                else [],
                "car_sold": offer["car_sold"],
                "expiry": offer["expiry"],
                "expired": offer["expired"],
                "outdated": bool(offer["outdated_by"]),
                "note": note,
            }
        )
    return cell


def _board_line(quotes: list[dict], vehicle: dict | None, preferences: dict, payment_plan: dict) -> dict:
    """One car at one dealer: its cells, and how solid, how long and how far from target each of the
    prices the row goes by is. `price` is the lowest of those, None when every quote is outdated;
    `firm` says that it is an itemized or written total."""
    cells = {
        condition: _board_cell([o for o in quotes if o["financing"] == condition], preferences, payment_plan)
        for condition in _CONDITIONS
    }
    leading = [(c, cell[0]) for c, cell in cells.items() if cell and not cell[0]["outdated"]]
    # A spoken or advertised price ranks the line only when no column holds anything better.
    firm = [pair for pair in leading if pair[1]["solid"] not in ("estimate", "advertised")]
    lowest = min(firm or leading, key=lambda pair: pair[1]["otd"], default=None)
    price = lowest[1]["otd"] if lowest else None
    target = to_number((vehicle or {}).get("target_otd"))
    return {
        "cells": {"with": cells["with"], "without": cells["without"], "unconfirmed": cells[""]},
        "id": lowest[1]["id"] if lowest else None,
        "price": price,
        "firm": bool(firm),
        "solid": [
            {
                "condition": condition or "unconfirmed",
                "text": quote["solid"],
                "lines_missing": quote["lines_missing"],
            }
            for condition, quote in leading
        ],
        "expires": [
            {"condition": condition or "unconfirmed", "date": quote["expiry"], "expired": quote["expired"]}
            for condition, quote in leading
        ],
        "to_target": None
        if price is None or target is None
        else {
            "amount": round(price - target, 2),
            "status": target_status(price, vehicle),
            "condition": lowest[0] or "unconfirmed",
            "of": len(leading),
        },
    }


def _lowest_first(price: float | None) -> tuple[bool, float]:
    return price is None, price or 0


def _vehicle_order(vehicle_id: str, vehicles: dict[str, dict]) -> tuple:
    """By rank, then as configured, with offers naming no vehicle last."""
    rank = to_number(vehicles.get(vehicle_id, {}).get("rank"))
    config_position = list(vehicles).index(vehicle_id) if vehicle_id in vehicles else len(vehicles)
    return not vehicle_id, rank is None, rank or 0, config_position, vehicle_id


def offer_board(
    analyzed: list[dict],
    dealers: list[dict],
    vehicles: dict[str, dict],
    waiting: dict[str, dict],
    preferences: dict,
    payment_plan: dict,
) -> dict:
    """What the Offers page shows, so that it has one definition and is tested.

    {tables: [{vehicle_id, has_unconfirmed, rows: [{dealer_id, price, lines: [see _board_line],
    reply: {owes, since} or None, hold_until}]}], unpriced: [{dealer_id, offer_ids}],
    history: [offer id]}. Tables follow vehicle rank, with offers naming no vehicle last; rows go
    lowest price first. `unpriced` is the dealers with no price and every standing offer with no
    total; `history` is the replaced offers shown in neither place.
    """
    # An outdated itemized quote stays beside what took its place; any other replaced one is history.
    shown = [o for o in analyzed if o["otd_number"] is not None and (not o["superseded"] or o["outdated_by"])]

    tables = []
    for vehicle_id in sorted({o["vehicle_id"] for o in shown}, key=lambda vid: _vehicle_order(vid, vehicles)):
        rows = []
        for dealer in dealers:
            quotes = [o for o in shown if o["dealer_id"] == dealer["id"] and o["vehicle_id"] == vehicle_id]
            if not quotes:
                continue
            cars = sorted({o["car_id"] for o in quotes} - {""})
            # With one known car, a quote that gives no VIN is read as that car rather than a second one.
            groups = (
                [quotes]
                if len(cars) < 2
                else [[o for o in quotes if o["car_id"] == car] for car in [*cars, ""]]
            )
            lines = [_board_line(g, vehicles.get(vehicle_id), preferences, payment_plan) for g in groups if g]
            # A car with only a spoken or advertised price never leads over one with a written price.
            lines.sort(key=lambda line: (not line["firm"], _lowest_first(line["price"])))
            rows.append(
                {
                    "dealer_id": dealer["id"],
                    "price": lines[0]["price"],
                    "lines": lines,
                    "reply": waiting.get(dealer["id"]),
                    "hold_until": dealer["hold_until"] if dealer["on_hold"] else "",
                }
            )
        rows.sort(key=lambda row: _lowest_first(row["price"]))
        tables.append(
            {
                "vehicle_id": vehicle_id,
                "has_unconfirmed": any(line["cells"]["unconfirmed"] for r in rows for line in r["lines"]),
                "rows": rows,
            }
        )

    priced = {o["dealer_id"] for o in shown}
    unpriced = []
    for dealer in dealers:
        offer_ids = [
            o["id"]
            for o in analyzed
            if o["dealer_id"] == dealer["id"] and o["otd_number"] is None and not o["superseded"]
        ]
        if offer_ids or dealer["id"] not in priced:
            unpriced.append({"dealer_id": dealer["id"], "offer_ids": offer_ids})
    listed = {o["id"] for o in shown} | {i for entry in unpriced for i in entry["offer_ids"]}
    history = _in_log_order([o for o in analyzed if o["id"] not in listed], "date", "round")
    return {"tables": tables, "unpriced": unpriced, "history": [o["id"] for o in reversed(history)]}


# --- the best deals on the offers page ---------------------------------------


def _kept_out_reasons(offer: dict) -> list[str]:
    """Why a written total takes no place, empty when it may take one."""
    return [
        words
        for words, applies in (
            ("estimate", offer["otd_kind"] == "estimate"),
            ("advertised price", offer["otd_kind"] == "advertised"),
            ("expired", offer["expired"]),
            ("financing not stated", not offer["financing"]),
        )
        if applies
    ]


def _lowest_per_dealer(quotes: list[dict]) -> list[dict]:
    """Each dealer's lowest quote, lowest first. Of equal totals the itemized one stands for the
    dealer."""
    lowest = {}
    for offer in sorted(quotes, key=lambda o: (o["otd_number"], not _is_itemized_total(o))):
        lowest.setdefault(offer["dealer_id"], offer)
    return list(lowest.values())


def _worth_naming(kept_out: list[dict]) -> list[dict]:
    """The quotes kept out of one list, without those that a lower one of the same dealer covers: one
    held back for nothing more. One that states no financing is on both lists, so only another such
    quote covers it."""
    named = []
    for offer in sorted(kept_out, key=lambda o: (o["otd_number"], len(_kept_out_reasons(o)))):
        if not any(
            lower["dealer_id"] == offer["dealer_id"]
            and lower["financing"] == offer["financing"]
            and set(_kept_out_reasons(lower)) <= set(_kept_out_reasons(offer))
            for lower in named
        ):
            named.append(offer)
    return named


def _place(total: float, rivals: list[dict]) -> int:
    """Equal totals share a place, and the place after them is skipped."""
    return 1 + sum(rival["otd_number"] < total for rival in rivals)


def _deal_entry(offer: dict, ranked: list[dict], today: date, payment_plan: dict) -> dict:
    terms = loan_terms(offer, payment_plan)
    estimate = terms["estimate"] if offer["financing"] == "with" else None
    soon = offer["expiry"] and (date.fromisoformat(offer["expiry"]) - today).days <= REMIND_WITHIN_DAYS
    real = None
    if estimate:
        real = {
            "total": estimate["real_total"],
            "unconfirmed": bool(terms["not_confirmed"]),
            "fee_not_included": estimate["fee_not_included"],
        }
    return {
        "offer_id": offer["id"],
        "dealer_id": offer["dealer_id"],
        "place": _place(offer["otd_number"], ranked),
        "otd": offer["otd_number"],
        "behind": round(offer["otd_number"] - ranked[0]["otd_number"], 2),
        "not_itemized": not _is_itemized_total(offer),
        "expires_soon": offer["expiry"] if soon else "",
        "real": real,
    }


def _real_words(real: dict) -> str:
    return f"about {dollars(real['total'])}"


def _flip_flags(financed: list[dict], unfinanced: list[dict], names: dict[str, str]) -> list[str]:
    """Where going by real total would order two ranked prices the other way, or part two that are
    written the same."""
    known = [entry for entry in financed if entry["real"]]
    flags = []
    for index, lower in enumerate(known):
        for higher in known[index + 1 :]:
            cheaper, dearer = sorted((lower, higher), key=lambda entry: entry["real"]["total"])
            if lower["otd"] == higher["otd"] and cheaper["real"]["total"] < dearer["real"]["total"]:
                flags.append(
                    f"With financing, {names[cheaper['dealer_id']]} is cheaper than "
                    f"{names[dearer['dealer_id']]} once interest is counted, though both are written "
                    f"the same: real total {_real_words(cheaper['real'])} against "
                    f"{_real_words(dearer['real'])}."
                )
            if lower["otd"] < higher["otd"] and lower["real"]["total"] > higher["real"]["total"]:
                flags.append(
                    f"With financing, {names[lower['dealer_id']]} is written lower than "
                    f"{names[higher['dealer_id']]}, but its real total is higher: "
                    f"{_real_words(lower['real'])} against {_real_words(higher['real'])}."
                )
    for entry in known:
        beaten = [
            f"{names[cash['dealer_id']]} ({dollars(cash['otd'])})"
            for cash in unfinanced
            if entry["otd"] < cash["otd"] < entry["real"]["total"]
        ]
        if beaten:
            flags.append(
                f"{names[entry['dealer_id']]} with financing is written lower than these without it, but "
                f"its real total of {_real_words(entry['real'])} is higher: {', '.join(beaten)}."
            )
    return flags


def _vehicle_deals(quotes: list[dict], names: dict, today: date, payment_plan: dict) -> dict:
    """The two lists of one vehicle, and the quotes kept out that would have made one of them."""
    valid = [o for o in quotes if not _kept_out_reasons(o)]
    kept_out = [o for o in quotes if _kept_out_reasons(o)]
    lists, not_ranked = {}, {}
    for condition in ("with", "without"):
        ranked = _lowest_per_dealer([o for o in valid if o["financing"] == condition])
        entries = [_deal_entry(o, ranked, today, payment_plan) for o in ranked]
        lists[condition] = [e for e in entries if e["place"] <= BEST_DEAL_PLACES]
        own = {o["dealer_id"]: o["otd_number"] for o in ranked}
        # One that states no financing may turn out to belong to either list.
        for offer in _worth_naming([o for o in kept_out if o["financing"] in (condition, "")]):
            # The dealer's own ranked price is already as good as anything this one could get them.
            if offer["otd_number"] >= own.get(offer["dealer_id"], math.inf):
                continue
            place = _place(offer["otd_number"], [o for o in ranked if o["dealer_id"] != offer["dealer_id"]])
            if place > BEST_DEAL_PLACES:
                continue
            held = not_ranked.setdefault(
                offer["id"],
                {
                    "offer_id": offer["id"],
                    "dealer_id": offer["dealer_id"],
                    "otd": offer["otd_number"],
                    "reasons": _kept_out_reasons(offer),
                    "would": [],
                },
            )
            held["would"].append({"condition": condition, "place": place})
    return {
        "lists": lists,
        "flags": _flip_flags(lists["with"], lists["without"], names),
        "not_ranked": sorted(not_ranked.values(), key=lambda held: held["otd"]),
    }


def best_deals(
    analyzed: list[dict],
    dealers: list[dict],
    vehicles: dict[str, dict],
    payment_plan: dict,
    today: date,
) -> dict:
    """Who is 1st, 2nd and 3rd on each vehicle, by written total.

    {plan_set, vehicles: [{vehicle_id, lists: {with, without}, flags: [sentence], not_ranked}]}. A
    list entry is {offer_id, dealer_id, place, otd, behind, not_itemized, expires_soon, real}, where
    `real` is {total, unconfirmed, fee_not_included} or None when the interest is unknown. A not_ranked
    entry is {offer_id, dealer_id, otd, reasons, would: [{condition, place}]}. Real totals and flags
    give the buyer's payment plan away, so this belongs only where the buyer alone reads.
    """
    names = {d["id"]: d["name"] for d in dealers}
    standing = [
        o
        for o in analyzed
        if o["dealer_id"] in names
        and o["vehicle_id"]
        and o["otd_number"] is not None
        and not o["superseded"]
        and not o["car_sold"]
    ]
    vehicle_ids = sorted({o["vehicle_id"] for o in standing}, key=lambda vid: _vehicle_order(vid, vehicles))
    return {
        "plan_set": all(
            to_number(payment_plan.get(key)) is not None for key in ("down_payment", "payoff_months")
        ),
        "vehicles": [
            {
                "vehicle_id": vehicle_id,
                **_vehicle_deals(
                    [o for o in standing if o["vehicle_id"] == vehicle_id], names, today, payment_plan
                ),
            }
            for vehicle_id in vehicle_ids
        ],
    }


# --- the overview page -------------------------------------------------------

# Which of a dealer's actions is their one next step. The round 4 visit leads everything. Naming the car
# comes next, because a quote is not compared until then, which can change every step after it.
_STEP_ORDER = (
    "buyers_order",
    "set_vehicle",
    "counter",
    "confirm_financing",
    "confirm_quote",
    "ask_itemized",
    "first_contact",
    "final_bid",
    "follow_up",
    "task",
)
# The steps that are a message to write, so that an unsent draft belongs beside them.
_DRAFTED = {
    "counter",
    "confirm_financing",
    "confirm_quote",
    "ask_itemized",
    "first_contact",
    "final_bid",
    "follow_up",
}
# Rows of "Your move" drawn before "Show more", unless overdue tasks need more room.
_ROWS_SHOWN = 8
_ASKED = {
    "price_request": "Asked for a price",
    "counter": "Countered",
    "confirm": "Asked them to confirm",
}


def _uncitable_words(offer: dict, preferences: dict) -> str:
    """Why a price is never cited, in the order citable_level rejects it."""
    if offer["otd_kind"] != "itemized":
        return {"estimate": "spoken", "advertised": "advertised"}.get(offer["otd_kind"], "total only")
    if preferences.get("exclude_add_ons", "yes") == "yes" and split_list(offer["add_ons"]):
        return "add-ons"
    return "not citable" if offer["payment_method"] else "ask about financing"


def _price_notes(offer: dict) -> list[str]:
    return [
        words
        for words, applies in (
            ("needs their financing", offer["financing"] == "with"),
            ("expired", offer["expired"]),
            ("car sold", offer["car_sold"]),
        )
        if applies
    ]


def _car_prices(state: dict, labels: dict, vehicles: dict[str, dict]) -> list[dict]:
    """Per car, the price on the top row of its Offers table and what to cite if that one cannot be."""
    offers = {o["id"]: o for o in state["offers"]}
    declined = {d["id"] for d in state["dealers"] if d["status"] == "declined"}
    preferences = state["config"]["preferences"]
    tables = {t["vehicle_id"]: t for t in state["board"]["tables"]}
    prices = []
    for vehicle_id in sorted(vehicles, key=lambda vid: _vehicle_order(vid, vehicles)):
        rows = tables[vehicle_id]["rows"] if vehicle_id in tables else []
        entry = {"vehicle_id": vehicle_id, "car": labels[vehicle_id]["long"], "price": None}
        if rows and rows[0]["price"] is not None:
            line = rows[0]["lines"][0]
            offer = offers[line["id"]]
            citable = offer["citable"] != CITABLE_NONE
            instead = state["best"]["by_vehicle"][vehicle_id]
            notes = _price_notes(offer) + (["dealer declined"] if offer["dealer_id"] in declined else [])
            entry.update(
                price=line["price"],
                dealer_id=rows[0]["dealer_id"],
                to_target=line["to_target"],
                citable=citable,
                notes=notes if citable else [_uncitable_words(offer, preferences), *notes],
                cite=None
                if citable or not instead
                else {"otd": offers[instead]["otd_number"], "notes": _price_notes(offers[instead])},
            )
        prices.append(entry)
    return prices


def _their_price(state: dict, dealer_id: str, vehicle_id: str, labels: dict) -> dict | None:
    """The dealer's own row on the Offers page, for the car of the step when they have it."""
    offers = {o["id"]: o for o in state["offers"]}
    found = [
        (table["vehicle_id"], row["lines"][0])
        for table in state["board"]["tables"]
        for row in table["rows"]
        if row["dealer_id"] == dealer_id and row["price"] is not None
    ]
    if not found:
        return None
    car, line = next((f for f in found if f[0] == vehicle_id), found[0])
    offer = offers[line["id"]]
    words = (
        [] if offer["citable"] != CITABLE_NONE else [_uncitable_words(offer, state["config"]["preferences"])]
    )
    return {
        "car": labels.get(car, {}).get("short", ""),
        "otd": line["price"],
        "notes": words + _price_notes(offer),
    }


def _own_amounts(state: dict, dealer_id: str, vehicle_id: str) -> list[float]:
    """The dealer's own prices a message to them may name: the ones price_step, and so a draft, works
    from. With no vehicle the message may be about any car they quoted."""
    offers = state["offers"]
    cars = [vehicle_id] if vehicle_id else {o["vehicle_id"] for o in offers if o["dealer_id"] == dealer_id}
    used = []
    for car in cars:
        step = price_step(offers, dealer_id, car)
        used += [step["own"], step["unconfirmed"], step["hold"], *step["itemize"]]
    return sorted({o["otd_number"] for o in used if o})


def _needs_doing_now(action: dict, today: date) -> bool:
    """A task with no date, or one that is close, is the owner's move now."""
    due = action.get("due", "")
    return not due or (date.fromisoformat(due) - today).days <= REMIND_WITHIN_DAYS


def _waiting_step(state: dict, dealer_id: str, today: date) -> str:
    """What the dealer was last asked, and the day a reminder is suggested."""
    # Ordered before filtering, as who_owes does: an undated message takes its place from the one above it.
    mine = [m for m in state["messages"] if m["dealer_id"] == dealer_id]
    last = [m for m in _in_log_order(mine, "date") if m["direction"] == "out"][-1]
    said = _ASKED.get(last["purpose"], "You wrote")
    step = f"{said} {_day(last['date'])}." if last["date"] else f"{said}."
    current = state["round"]["current"]
    closing = [d for d in (state["round"]["due"], state["config"]["buyer"].get("deadline", "")) if d]
    # Round 4 has no follow-ups; see derive_actions.
    if current < 4 and closing:
        remind = date.fromisoformat(min(closing)) - timedelta(days=REMIND_WITHIN_DAYS)
        remind = max(remind, today + timedelta(days=1))
        step += f" Remind them {_day(remind.isoformat())}."
    return step


def _days_until(iso: str, today: date) -> int | None:
    return (date.fromisoformat(iso) - today).days if iso else None


def overview(state: dict, today: date) -> dict:
    """What the dashboard's Overview page says, so that it is decided and tested here.

    {days_left, round_ends_in, cars, your_move, your_move_shown, waiting, on_hold, declined,
    not_contacted, quiet}.
    `cars` has one entry per configured car: {vehicle_id, car, price} plus, when it has a price,
    {dealer_id, to_target, citable, notes, cite}. The three groups hold rows {dealer_id, kind, step,
    more, theirs, draft_rounds, own_amounts}; a task with no dealer is a row with a blank dealer_id, and a declined
    dealer has a row only for a task that is due. Each dealer is in exactly one of the groups or the last
    three lists, which hold ids of dealers with no row. `your_move_shown` is how many of those rows are
    drawn before "Show more", which never hides an overdue task that has a row of its own (no dealer, or a
    declined one). A dealer's overdue task keeps that dealer's place in the order.
    """
    vehicles = {v["id"]: v for v in state["vehicles"]}
    labels = car_labels(vehicles)
    by_dealer: dict[str, list[dict]] = {}
    for action in state["actions"]:
        by_dealer.setdefault(action["dealer_id"], []).append(action)

    result = {
        "days_left": _days_until(state["config"]["buyer"].get("deadline", ""), today),
        "round_ends_in": _days_until(state["round"]["due"], today),
        "cars": _car_prices(state, labels, vehicles),
        "your_move": [],
        "waiting": [],
        "on_hold": [],
        "declined": [],
        "not_contacted": [],
        "quiet": [],
    }
    sort_keys: dict[str, tuple] = {}

    # `actions` are the dealer's, led by the one `step` words when the row is about that action.
    def row(dealer_id: str, kind: str, step: str, actions: list[dict], vehicle_id: str = "") -> dict:
        shown = actions[0] if actions and actions[0]["kind"] == kind else None
        draft_rounds = []
        if shown and kind in _DRAFTED:
            # A dealer never written to may still have only the round 1 draft waiting. No other step may
            # open it: it is not the message they call for.
            first_request = [1] if step.startswith(FIRST_REQUEST) else []
            draft_rounds = list(dict.fromkeys([shown["round"], *first_request]))
        others = actions[1:] if shown else actions
        return {
            "dealer_id": dealer_id,
            "kind": kind,
            "step": step,
            "more": list(dict.fromkeys(a["step"] for a in others if a["step"] != step)),
            "theirs": _their_price(state, dealer_id, vehicle_id, labels) if dealer_id else None,
            "draft_rounds": draft_rounds,
            "own_amounts": _own_amounts(state, dealer_id, shown["vehicle_id"]) if draft_rounds else [],
        }

    # (due date, row) for tasks that no dealer's place in the groups stands for.
    task_rows: list[tuple[str, dict]] = []
    for position, dealer in enumerate(state["dealers"]):
        did = dealer["id"]
        actions = sorted(by_dealer.get(did, []), key=lambda a: _STEP_ORDER.index(a["kind"]))
        owes = state["waiting"].get(did, {}).get("owes")
        since = state["waiting"].get(did, {}).get("since", "")
        pressing = [a for a in actions if a["kind"] != "task" or _needs_doing_now(a, today)]
        if dealer["status"] == "declined":
            # Only tasks are left for them.
            if not pressing:
                result["declined"].append(did)
                continue
            first = pressing[0]
            others = [first, *(a for a in actions if a is not first)]
            due_dates = sorted(a["due"] for a in pressing if a["due"])
            task_rows.append((due_dates[0] if due_dates else "", row(did, "task", first["step"], others)))
        elif dealer["on_hold"]:
            tasks = [a["step"] for a in pressing if a["kind"] == "task"]
            step = " ".join([f"Until {_day(dealer['hold_until'])}.", *tasks])
            rest = [a for a in actions if a["step"] not in tasks]
            result["on_hold"].append(row(did, "hold", step, rest))
            sort_keys[did] = (dealer["hold_until"], position)
        elif pressing or owes == "buyer":
            # A task never stands in for a reply they are waiting on.
            if pressing and not (owes == "buyer" and all(a["kind"] == "task" for a in pressing)):
                first = pressing[0]
                later = [a for a in actions if a is not first]
                entry = row(did, first["kind"], first["step"], [first, *later], first["vehicle_id"])
            else:
                entry = row(did, "reply", "Reply to them.", actions)
            result["your_move"].append(entry)
            turn = {"buyer": 0, "dealer": 1, None: 2}[owes]
            has_counter = any(a["kind"] == "counter" for a in actions)
            visiting = entry["kind"] == "buyers_order"
            sort_keys[did] = (not visiting, not has_counter, turn, since or "9999", position)
        elif owes == "dealer":
            result["waiting"].append(row(did, "waiting", _waiting_step(state, did, today), actions))
            sort_keys[did] = (since or "9999", position)
        elif any(entry["dealer_id"] == did for entry in (*state["offers"], *state["messages"])):
            result["quiet"].append(did)
        else:
            result["not_contacted"].append(did)

    for group in ("your_move", "waiting", "on_hold"):
        result[group].sort(key=lambda r: sort_keys[r["dealer_id"]])

    for action in by_dealer.get("", []):
        if _needs_doing_now(action, today):
            # The page already labels these rows as the owner's task.
            step = action["step"].removeprefix("Your task: ")
            task_rows.append((action["due"], row("", "task", step, [action])))
    task_rows.sort(key=lambda task: (not task[0], task[0]))
    overdue = [entry for due, entry in task_rows if due and due < state["today"]]
    moves = result["your_move"]
    # Overdue tasks go under the visit and the counters, ahead of everything else.
    leading = sum(1 for r in moves if not sort_keys[r["dealer_id"]][0] or not sort_keys[r["dealer_id"]][1])
    moves[leading:leading] = overdue
    moves += [entry for _, entry in task_rows if entry not in overdue]
    result["your_move_shown"] = max(_ROWS_SHOWN, leading + len(overdue) if overdue else 0)
    return result


# --- line-item checker -------------------------------------------------------


def _norm(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()


def _recorded_lines(offer: dict) -> list[dict]:
    lines = []
    if to_number(offer.get("sale_price")) is not None:
        lines.append({"category": "price", "label": "Sale price", "amount": to_number(offer["sale_price"])})
    if to_number(offer.get("tax")) is not None:
        lines.append({"category": "tax", "label": "Tax", "amount": to_number(offer["tax"])})
    for category, column in (("fee", "fees"), ("add_on", "add_ons"), ("incentive", "incentives")):
        lines += [{"category": category, **line} for line in parse_lines(offer.get(column, ""))]
    return lines


def _discount_total(lines: list[dict]) -> float:
    return sum(line["amount"] for line in lines if line["category"] == "incentive")


def price_reading(offer: dict) -> str | None:
    """Whether the recorded sale price is the one "before" or "after" the discount lines, judged by
    which adds up to the total. None when neither does or either figure is blank."""
    total = to_number(offer.get("otd"))
    if total is None or to_number(offer.get("sale_price")) is None:
        return None
    lines = _recorded_lines(offer)
    # "before" goes first: with next to no discounts both fit, and then nothing needs raising.
    if abs(lines_total(lines) - total) < ROUNDING_SLACK:
        return "before"
    discounts = _discount_total(lines)
    if discounts > 0 and abs(lines_total(lines) + discounts - total) < ROUNDING_SLACK:
        return "after"
    return None


def quote_lines(offer: dict) -> list[dict]:
    """The written quote as category/label/amount lines. A price recorded after discounts is raised to
    the one before them, which dealer paper leads with, so they are subtracted only once."""
    lines = _recorded_lines(offer)
    if price_reading(offer) == "after":
        price = lines[0]
        price["amount"] = round(price["amount"] + _discount_total(lines), 2)
        price["label"] = "Price before discounts"
    return lines


def dealer_discount(offer: dict) -> dict | None:
    """What the dealer took off MSRP themselves, before maker rebates: {amount, pct, rating,
    may_include_rebates, dealer_msrp}. pct is rounded as shown and rating is "weak", "fair" or
    "strong"; all three are None when the dealer took nothing off. may_include_rebates: the gap from
    MSRP may hold rebates, as no rebate line says otherwise. dealer_msrp: the MSRP was not read from
    the window sticker. The whole result is None when the quote cannot tell: no MSRP, no written
    price whose lines add up, or lines that leave it open whether the dealer took something off."""
    msrp = to_number(offer.get("msrp"))
    if not msrp or not is_written_quote(offer) or price_reading(offer) is None:
        return None
    lines = quote_lines(offer)
    dealer_lines, other_lines = [], []
    for line in lines:
        if line["category"] == "incentive":
            is_dealers = _norm(line["label"]) in DEALER_DISCOUNT_LABELS
            (dealer_lines if is_dealers else other_lines).append(line)
    # The price line leads and, after quote_lines, is the one before any discount line.
    gap = msrp - lines[0]["amount"]
    amount = round(gap + sum(line["amount"] for line in dealer_lines), 2)
    found = {
        "amount": None,
        "pct": None,
        "rating": None,
        "may_include_rebates": False,
        "dealer_msrp": offer.get("msrp_source") != "sticker",
    }
    if amount <= 0:
        # A "Manager discount" may well be the dealer's money, so "nothing off" could be untrue.
        unsure = any(line["amount"] > 0 for line in dealer_lines) or any(
            "discount" in _norm(line["label"]) for line in other_lines
        )
        return None if unsure else found
    pct = round(amount / msrp * 100, 1)
    if pct < DEALER_DISCOUNT_FAIR_FROM:
        rating = "weak"
    else:
        rating = "strong" if pct > DEALER_DISCOUNT_STRONG_OVER else "fair"
    unlisted = gap > ROUNDING_SLACK and not any(line["amount"] > 0 for line in other_lines)
    return {**found, "amount": amount, "pct": pct, "rating": rating, "may_include_rebates": unlisted}


def loan_terms(offer: dict, payment_plan: dict) -> dict:
    """The loan behind a financed price, as recorded, and what it costs under the buyer's own plan.

    {apr, months, min_financed, payoff_after_months, not_recorded, not_confirmed, estimate}. A term
    is None when blank, since a recorded 0 is an answer. estimate is {borrowed, payoff_month,
    interest, real_total, min_above_total, fee_not_included}, or None without an APR, a length, a
    total and both plan settings. The estimate gives the buyer's plan away, so it belongs only where
    the buyer alone reads.
    """
    apr = to_number(offer.get("apr"))
    months = to_number(offer.get("term_months"))
    # A loan of no months is a typo rather than an answer.
    months = int(months) if months is not None and months > 0 else None
    minimum = to_number(offer.get("min_financed"))
    required_payments = to_number(offer.get("payoff_after_months"))
    required_payments = None if required_payments is None else int(required_payments)
    terms = {
        "apr": apr,
        "months": months,
        "min_financed": minimum,
        "payoff_after_months": required_payments,
        "not_recorded": [name for name, value in (("APR", apr), ("length", months)) if value is None],
        "not_confirmed": [
            name
            for name, value in (("minimum financed", minimum), ("early payoff", required_payments))
            if value is None
        ],
        "estimate": None,
    }
    total = to_number(offer.get("otd"))
    down_payment = to_number(payment_plan.get("down_payment"))
    planned_month = to_number(payment_plan.get("payoff_months"))
    if None in (apr, months, total, down_payment, planned_month) or apr < 0:
        return terms
    borrowed = min(total, max(total - down_payment, minimum or 0, 0))
    payoff_month = min(months, max(int(planned_month), required_payments or 0, 0))
    interest = round(_interest_paid(borrowed, apr / 1200, months, payoff_month))
    terms["estimate"] = {
        "borrowed": round(borrowed, 2),
        "payoff_month": payoff_month,
        "interest": interest,
        "real_total": round(total + interest, 2),
        "min_above_total": minimum is not None and minimum > total,
        # The offer records only that there is a fee, never its amount.
        "fee_not_included": offer.get("prepayment_penalty") == "yes"
        and payoff_month < months
        and borrowed > 0,
    }
    return terms


def _interest_paid(borrowed: float, monthly_rate: float, months: int, payoff_month: int) -> float:
    """Interest on regular monthly payments up to `payoff_month`, when the rest is paid off at once."""
    if monthly_rate == 0 or borrowed == 0:
        return 0.0
    payment = borrowed * monthly_rate / (1 - (1 + monthly_rate) ** -months)
    balance = payment * (1 - (1 + monthly_rate) ** -(months - payoff_month)) / monthly_rate
    return payoff_month * payment - (borrowed - balance)


def loan_sentences(terms: dict) -> list[str]:
    """loan_terms in words, so that the Offers page and `status` say the same thing."""
    apr, months = terms["apr"], terms["months"]
    minimum, required_payments = terms["min_financed"], terms["payoff_after_months"]
    if apr is None:
        parts = ["APR and length not recorded" if months is None else f"APR not recorded, {months} months"]
    elif months is None:
        parts = [f"{apr:g}%, length not recorded"]
    else:
        parts = [f"{apr:g}% for {months} months"]
    if minimum is not None:
        parts.append(f"{dollars(minimum)} minimum financed" if minimum else "no minimum financed")
    if required_payments is not None:
        parts.append(
            f"early payoff after {_months(required_payments)}"
            if required_payments
            else "early payoff any time"
        )
    sentences = [", ".join(parts) + "."]

    estimate = terms["estimate"]
    if estimate:
        if not estimate["borrowed"]:
            when = "with nothing to borrow"
        elif estimate["payoff_month"]:
            when = f"if paid off after {_months(estimate['payoff_month'])}"
        else:
            when = "if paid off right away"
        sentences.append(
            f"Interest about {dollars(estimate['interest'])} {when}, "
            f"real total about {dollars(estimate['real_total'])}."
        )
        if estimate["min_above_total"]:
            sentences.append("The minimum is above this total, so only the total is counted.")
        if estimate["fee_not_included"]:
            sentences.append("Early payoff fee not included.")
    if terms["not_confirmed"]:
        sentences.append(f"Not confirmed: {', '.join(terms['not_confirmed'])}.")
    return sentences


def _months(count: int) -> str:
    return f"{count} month" if count == 1 else f"{count} months"


def lines_total(lines: list[dict]) -> float:
    total = sum(-item["amount"] if item["category"] in _SUBTRACTED else item["amount"] for item in lines)
    return round(total, 2)


def _pair_key(line: dict) -> tuple[str, str]:
    """What a paperwork line must share with a quoted one to be the same line. The price line goes by
    its category alone, as its label changes with how the sale price was recorded."""
    return line["category"], "" if line["category"] == "price" else _norm(line["label"])


def check_line_items(offer: dict, paperwork: list[dict]) -> dict:
    """Compare a dealer's paperwork lines with the written quote in `offer`.

    `paperwork` items: {category, label, amount}. Returns flags (kind: new_fee, new_add_on,
    new_line, price_change, changed, removed, with category, label and amounts), the quote and paperwork
    OTD, and the change between them.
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
        unmatched.setdefault(_pair_key(item), []).append(item)
    flags = []
    for line in clean:
        candidates = unmatched.get(_pair_key(line), [])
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
    return {
        "flags": flags,
        "quote_otd": quote_otd,
        "paperwork_otd": paperwork_otd,
        "otd_change": round(paperwork_otd - quote_otd, 2),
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
    """The offer a visit is checked against. When the dealer has a price with and a price without their
    financing standing for one car, that is the lower, and of two equal ones the one without."""
    latest = _latest_quote(offers)
    if latest is None or latest["superseded"] or not latest["financing"]:
        return latest
    other = _latest_quote(
        [
            o
            for o in offers
            if not o["superseded"]
            and o["financing"] not in ("", latest["financing"])
            and _same_car(o, latest)
        ]
    )
    return min(
        [latest, other] if other else [latest],
        key=lambda o: (_lowest_written_for(offers, o, o["vehicle_id"]), o["financing"] == "with"),
    )


def _latest_quote(offers: list[dict]) -> dict | None:
    """The latest itemized quote, else the latest written one.
    Of a choice of APRs, the cheapest. An outdated itemized one gives way to a quote that stands."""
    written = [o for o in offers if is_written_quote(o)]
    pool = [o for o in written if o.get("otd_kind") == "itemized"] or written
    # The order current_offers uses, so a visit is never checked against a quote that was replaced.
    if not pool:
        return None
    latest = _in_log_order(pool, "date", "round")[-1]
    # A choice of APR is logged in no meaningful order, so the last row may be the dearer one.
    if not _is_itemized_total(latest):
        return latest
    choices = [latest, *(o for o in pool if _is_itemized_total(o) and _offered_together(o, latest))]
    standing = [o for o in choices if not o["superseded"]]
    if standing:
        return min(standing, key=quote_total)
    # The latest quote standing on the same terms, else on the same car, else on any.
    standing = _in_log_order([o for o in written if not o["superseded"]], "date", "round")
    for pool in (
        [o for o in standing if _replaces(o, latest)],
        [o for o in standing if _same_car(o, latest)],
        standing,
    ):
        if pool:
            return pool[-1]
    return next((o for o in written if o["id"] == latest["outdated_by"]), latest)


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
        unmatched.setdefault(_pair_key(item), []).append(item)
    pairs: list[dict | None] = [None] * len(rows)
    for equal_only in (True, False):
        for index, row in enumerate(rows):
            if row["extra"] or pairs[index] is not None:
                continue
            candidates = unmatched.get(_pair_key(row), [])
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


def _add_ons_in_price(
    offer: dict | None, rows: list[dict], pairs: list[dict | None], quote: list[dict] | None
) -> float:
    """What the add-ons in the latest price come to: those on the paper, plus the quoted ones not
    checked yet. With no list to check, the add-ons saved with the offer stand in for the paper's."""

    def add_ons(lines: list[dict]) -> float:
        return sum(x["amount"] for x in lines if x["category"] == "add_on" and x["amount"] is not None)

    if quote is None:
        return max(add_ons(rows), add_ons(quote_lines(offer)) if offer else 0)
    checked = [q for row, q in zip(rows, pairs, strict=True) if q and row["amount"] is not None]
    return add_ons(rows) + add_ons(quote) - add_ons(checked)


def can_show_beat(beat: float | None, their_price: float | None) -> bool:
    """Whether the price to beat may be on a page or sheet the salesperson can see. `their_price` is
    without the add-ons the buyer will have taken off."""
    return beat is not None and (their_price is None or beat <= their_price + 0.005)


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
    own_total: float | None = None,
    beat_limit: float | None = None,
) -> dict:
    """Sign, counter, your call or leave, and the one line to say about it.

    `offer` is the written quote and `beat` the lowest competing written price on the same car that
    does not depend on financing. `paperwork` rows are
    what the buyer has confirmed on the dealer's paper. A quote that is only a total has no lines to
    confirm: the buyer copies them in, says `every_line`, and once they reach the total the caller
    gets them back as `adopted` and passes them as `own_quote` from then on.

    `new_total` is a new price on paper that is not saved yet. It says nothing about which lines
    moved, so it is judged like a total-only quote and `offer` stays the written quote until the
    copied lines reach it.

    `own_total` is the lowest total the dealer has standing in writing on the same terms, with no
    breakdown. The quote's lines still say which fees were added, but no price above this total is
    signed, taken down or saved. A quote with no lines to check gives way to it. `beat` is kept off the
    screen above `beat_limit` (see the function of that name).

    The salesperson may read the result, so no wording in it names or hints at target or walk-away, or
    says that theirs is the lowest price.
    """
    rows = _paperwork_rows(paperwork)
    quote = quote_lines(offer) if new_total is None and is_itemized(offer) else None
    # The price the check starts from while no new one is on paper.
    in_writing = quote_total(offer)
    if quote is None and own_total is not None:
        in_writing = own_total if in_writing is None else min(in_writing, own_total)
    written = new_total if new_total is not None else in_writing
    new_total_too_high = new_total is not None and own_total is not None and new_total > own_total + 0.005
    if new_total is None and quote is None and own_quote and written is not None:
        own = _paperwork_rows(own_quote)
        if all(line["amount"] is not None for line in own):
            listed = sum(_signed(line["category"], line["amount"]) for line in own)
            quote = own if abs(listed - written) < ROUNDING_SLACK else None

    # What the paperwork rows add up to, which is all there is to go on when the quote has no lines.
    listed = round(sum(_signed(r["category"], r["amount"]) for r in rows if r["amount"] is not None), 2)
    adopted = None
    if quote is None and every_line and written is not None and rows and not new_total_too_high:
        if all(r["amount"] is not None for r in rows) and abs(listed - written) < ROUNDING_SLACK:
            adopted = [{k: r[k] for k in ("category", "label", "amount")} for r in rows]
            quote = adopted
            rows = [{**r, "extra": False} for r in rows]

    # Paper may also show the price with the discounts already off. Typed as the price while a discount
    # line counts too, it takes them off twice and the total comes out low enough to sign. That figure
    # may have moved since it was recorded, so anything nearer to it than to the raised price is held;
    # a real cut that large still goes through as a new price.
    counted_twice = False
    if new_total is None and offer is not None and price_reading(offer) == "after":
        typed = [r["amount"] for r in rows if r["category"] == "price" and r["amount"] is not None]
        typed_price = sum(typed)
        halfway = to_number(offer["sale_price"]) + _discount_total(quote_lines(offer)) / 2
        counted_twice = (
            bool(typed)
            and typed_price < halfway
            and any(r["category"] == "incentive" and r["amount"] for r in rows)
        )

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
    on_paper = total not in (quote_total(offer), in_writing)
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

    latest_price = spoken if spoken is not None else total
    comparable_price = latest_price
    if latest_price is not None and exclude_add_ons:
        comparable_price -= _add_ons_in_price(offer, rows, pairs, quote)
    # A higher price would tell the salesperson that theirs is the lowest, so the page leaves it to
    # the limits window.
    beat_on_screen = (
        beat if can_show_beat(beat, comparable_price) and can_show_beat(beat, beat_limit) else None
    )
    push_line = (
        words["push_no_rival"]
        if beat_on_screen is None
        else words["push"].format(beat=dollars(beat_on_screen))
    )

    def sold_note(code: str) -> str:
        """For the limits window only, so it names no dealer and no limit."""
        if not beat_sold or beat is None:
            return ""
        if code in ("no_beat", "spoken_no_beat"):
            return "The other car has been sold, so there may be nothing to go back to if you leave."
        return "The other car has been sold."

    def verdict(code: str, cls: str, word: str, why: str, line: str, unsettled: bool = False) -> dict:
        return {
            "code": code,
            "cls": cls,
            "word": word,
            "why": why,
            "line": line,
            "push_line": push_line,
            "beat_on_screen": beat_on_screen,
            "bad_rows": bad_rows,
            "unchecked": unchecked,
            "itemized": quote is not None,
            "new_sheet": new_sheet,
            "unsettled": bool(bad_rows) or over_total or unsettled,
            "adopted": adopted,
            "total": total,
            "limits": {
                "latest": latest_price,
                "latest_kind": "spoken" if spoken is not None else "paperwork" if on_paper else "quoted",
                "on_paper": on_paper,
                "quote": quote_total(offer),
                "own_total": own_total,
                "target": target,
                "beat": beat,
                "walk_away": walk_away,
                "sold_note": sold_note(code),
            },
        }

    def over_own_total(price: float, unsettled: bool) -> dict:
        why = f"{dollars(price)} is above the {dollars(own_total)} they already wrote."
        if unsettled and refused:
            line = words["wont_match_own_total"].format(total=dollars(own_total))
            return verdict("wont_fix", "leave", "LEAVE", why, line, unsettled=True)
        line = words["over_own_total"].format(total=dollars(own_total))
        return verdict("over_own_total", "counter", "DON'T SIGN", why, line, unsettled)

    # The first rule that applies wins: paper that must not be signed outranks anything about price.
    if (bad_rows or over_total or counted_twice) and refused:
        why = "They won't fix the paperwork."
        return verdict("wont_fix", "leave", "LEAVE", why, words["wont_fix"], unsettled=counted_twice)
    if over_total:
        compared = "their new price"
        if new_total is None:
            compared = "the quote" if in_writing == quote_total(offer) else "the total they wrote"
        why = f"Their lines add up to {dollars(listed - written)} more than {compared}."
        line = words["over_total" if new_total is None else "over_new_total"]
        return verdict("over_total", "counter", "DON'T SIGN", why, line)
    # Ahead of the price rules, which would be judging a total that is too low.
    if counted_twice:
        close_to = f"{dollars(typed_price)} is close to their price with them already off"
        why = f"Discounts counted twice: {close_to}. Enter the price before them."
        return verdict("counted_twice", "counter", "DON'T SIGN", why, words["read"], unsettled=True)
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
        if own_total is not None and spoken > own_total + 0.005:
            return over_own_total(spoken, unsettled=False)
        if beat is not None and spoken >= beat - 0.005:
            why = f"{dollars(spoken)} doesn't beat the other written price."
            return verdict("spoken_no_beat", "leave", "LEAVE", why, words["email_it"])
        why = f"{dollars(spoken)} is only spoken so far."
        line = words["put_in_writing"].format(price=dollars(spoken))
        return verdict("spoken", "", "GET IT IN WRITING", why, line)
    if written is None:
        why = "There is no written price from them yet."
        return verdict("no_quote", "", "GET IT IN WRITING", why, words["no_quote"])
    if new_total_too_high:
        return over_own_total(new_total, unsettled=True)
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
    if own_total is not None and total > own_total + 0.005:
        return over_own_total(total, unsettled=True)
    # Nothing lower to cite leaves the push to the buyer's own number.
    if beat_on_screen is not None:
        worth_pushing = total >= beat - 0.005
    else:
        # A lower price kept off the screen is still worth a push, or a price within target would be
        # judged below before anyone asked for less.
        hidden_beat_is_as_low = beat is not None and total >= beat - 0.005
        worth_pushing = target is None or total > target + 0.005 or hidden_beat_is_as_low
    if worth_pushing and not pushed:
        if beat is None:
            why = "No other written price yet."
        elif beat_on_screen is None:
            why = "Say my own number once."
        elif total - beat < 0.005:
            why = "The other written price is the same."
        else:
            why = f"The other written price is {dollars(total - beat)} lower."
        return verdict("push", "counter", "PUSH ONCE", why, push_line)
    did_not_beat = beat is not None and total >= beat - 0.005
    if did_not_beat and can_show_beat(beat, beat_limit):
        why = "They didn't beat the other written price."
        return verdict("no_beat", "leave", "LEAVE", why, words["email_it"])
    # Above `beat_limit` the dealer did beat it, with another price of their own, so leaving is not a given.
    if did_not_beat or target is None or total > target + 0.005:
        return verdict("your_call", "call", "YOUR CALL", "Look at my limits.", words["think"])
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
    """The quoted vehicle; with no quote, one of the make in the dealer's name, else the first configured."""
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
    rival = competing_prices(state["offers"], dealer_id, vehicle.get("id", ""))["without"]
    own_total = own_total_for(state["offers"], offer, dealer_id, vehicle.get("id", ""))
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
        own_total=own_total["otd_number"] if own_total else None,
        beat_limit=beat_limit(state["offers"], offer, dealer_id, vehicle.get("id", "")),
    )
    financed = financed_rival(state["offers"], offer, dealer_id, vehicle.get("id", ""))
    result["limits"]["financed_beat"] = financed["otd_number"] if financed else None
    result["limits"]["financed_beat_sold"] = bool(financed and financed["car_sold"])
    result["limits"]["own_total_expired"] = own_total["expiry"] if own_total and own_total["expired"] else ""
    if price("new_total") is not None and result["adopted"]:
        result["new_offer"] = offer_fields(result["adopted"])
    return result


def incentive_checklist(dealer: dict) -> list[dict]:
    asked = set(split_list(dealer.get("incentives_asked", "")))
    offered = set(split_list(dealer.get("incentives_offered", "")))
    return [{"name": n, "asked": n in asked, "offered": n in offered} for n in INCENTIVES]
