"""Context for drafting a dealer message: facts to cite plus the filled round template."""

from __future__ import annotations

import re
from datetime import date

from carshop import analysis
from carshop.schema import ValidationError
from carshop.workspace import (
    CONFIRM_TEMPLATE,
    ITEMIZE_TEMPLATE,
    NO_PRICE_TEMPLATE,
    WEB_FORM_TEMPLATE,
    Workspace,
)

NO_CITABLE = "(no citable offer yet)"

_DEALER_FACING_CONDITION = {
    "without": "that price doesn't depend on financing through the dealer who quoted it",
    "with": "that price depends on financing through the dealer who quoted it",
}


def fill_template(template: str, values: dict[str, str]) -> str:
    """Replace {{name}} placeholders; unknown names are left visible so a draft never hides a gap."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values.get(m.group(1), m.group(0)), template)


def _price(offer: dict) -> str:
    """The number with its condition, for templates that print it alone."""
    if not offer["financing"]:
        return f"${offer['otd_number']:,.2f}"
    return f"${offer['otd_number']:,.2f} ({offer['financing']} financing through the dealer who quoted it)"


def _cited_offers(cite: list[dict], vehicle: str) -> str:
    """The sentences that cite one or two prices on the same car, each with its financing condition."""
    if not cite:
        return NO_CITABLE
    if cite[0]["otd_kind"] != "itemized":
        # Only a dealer's own total gets here: nobody else's is cited before it is itemized.
        return f"I'm holding your written out-the-door total of ${cite[0]['otd_number']:,.2f} on a {vehicle}."
    sentences = [
        f"I'm holding a written, itemized out-the-door offer of ${cite[0]['otd_number']:,.2f} on a {vehicle}, "
        f"and {_DEALER_FACING_CONDITION[cite[0]['financing']]}."
    ]
    sentences += [
        f"I also have one of ${offer['otd_number']:,.2f} on the same model and trim, "
        f"but {_DEALER_FACING_CONDITION[offer['financing']]}."
        for offer in cite[1:]
    ]
    return " ".join(sentences)


def _focus_step(steps: list[dict]) -> dict | None:
    """The car a round 2 message is about: a counter still to send, else anything else to send."""
    waiting = [s for s in steps if not s["done"]]
    counters = [s for s in waiting if s["kind"] == "counter"]
    return next(iter(counters or waiting or steps), None)


def draft_context(
    ws: Workspace,
    dealer_id: str,
    round_number: int | None = None,
    today: date | str | None = None,
    vehicle_id: str = "",
) -> dict:
    """What Claude needs to write the next message to one dealer about one car.

    The car is `vehicle_id`, else the quoted one that still needs a round 2 message, else the first
    one quoted. Keys: dealer, round, step (what round 2 calls for, see analysis.price_step), contact
    (first contact, full name), offers (this dealer's, analyzed), cite (up to two prices, each {otd,
    description, financing, citable, sold}, never the rival dealer's name), best_competing (the first
    of them or None), messages, warnings, values (the placeholder values), template (raw), draft
    (template filled in), web_form (the short form text, round 1 only).
    """
    state = analysis.build_state(ws, today)
    dealer = next((d for d in state["dealers"] if d["id"] == dealer_id), None)
    if dealer is None:
        raise KeyError(dealer_id)
    config = state["config"]
    vehicles = {v["id"]: v for v in state["vehicles"]}
    if vehicle_id and vehicle_id not in vehicles:
        raise ValidationError([f"no vehicle {vehicle_id!r}"])
    offers = [o for o in state["offers"] if o["dealer_id"] == dealer_id]
    current = round_number or int(config["rounds"]["current"])

    steps = analysis.price_steps(state["offers"], state["messages"], dealer_id, vehicles)
    focus = vehicle_id
    if not focus and current == 2 and steps:
        focus = _focus_step(steps)["vehicle_id"]
    if not focus and current == 4:
        focus = (analysis.default_quote(offers) or {}).get("vehicle_id", "")
    if not focus and current == 2:
        # With no itemized quote standing, the message is about the lowest total they did write.
        focus = next(iter(analysis.cars_with_totals(state["offers"], dealer_id)), "")
    focus = focus or next((o["vehicle_id"] for o in offers if o["vehicle_id"]), "")
    step = analysis.price_step(state["offers"], dealer_id, focus)
    cite = step["cite"]
    if current == 4 and step["hold"]:
        # With no price to cite, the only written number to hold a visited dealer to is their own.
        cite = [step["hold"]]
    named = step["own"] if current == 2 else step["hold"] if current == 4 else None
    # The dealer's own written total, when that is what the message is about.
    own_total = named if named and analysis.is_written_total(named) else None
    vehicle = vehicles.get(focus) or analysis.visit_vehicle(state, dealer, None)
    vehicle_name = analysis.vehicle_name(vehicle)

    confirming = current == 2 and step["kind"] in ("confirm_quote", "confirm_financing")
    itemizing = current == 2 and own_total is not None
    template_name = current
    if confirming:
        template_name = CONFIRM_TEMPLATE
    elif itemizing:
        template_name = ITEMIZE_TEMPLATE
    elif current == 4 and not cite:
        # A file of its own, so a workspace holding an older round-4.md still gets this message.
        template_name = NO_PRICE_TEMPLATE
    template = ws.read_template(template_name)
    due = config["rounds"].get(f"due_{current}", "")
    warnings = []
    if confirming or itemizing:
        warnings.append("Cite no other price to this dealer, and do not say where their price stands.")
    elif current in (2, 4) and not cite:
        warnings.append("There is no price to cite to this dealer; do not cite any number.")
    warnings += [f"${o['otd_number']:,.2f}: {analysis.SOLD_WARNING}" for o in cite if o["car_sold"]]
    if own_total:
        written = f"Their written total of ${own_total['otd_number']:,.2f}"
        if own_total["expired"]:
            warnings.append(f"{written} expired {own_total['expiry']}. It still counts; tell the owner.")
        if not own_total["financing"]:
            warnings.append(f"{written} does not say whether it depends on financing through them; ask.")
        warnings += [
            f"They also wrote a total of ${t['otd_number']:,.2f} {analysis.FINANCING_PHRASES[t['financing']]}; "
            "ask for that one itemized too."
            for t in step["itemize"][1:]
            if itemizing and t["financing"]
        ]
    warnings += [
        f"${o['otd_number']:,.2f}: this price expired {o['expiry']}. It is still cited; tell the owner."
        for o in cite
        if o["expired"] and o is not own_total
    ]
    if step["unconfirmed"]:
        warnings.append(
            f"Their ${step['unconfirmed']['otd_number']:,.2f} does not say whether it depends on financing "
            "through them; ask, and do not cite it to anyone until they answer."
        )
    if "{{deadline}}" in template and (not due or due < state["today"]):
        problem = f"has passed ({due})" if due else "is not set"
        warnings.append(f"The round {current} due date {problem}; set rounds.due_{current} before sending.")
    others = [s["vehicle_id"] for s in steps if s["vehicle_id"] != focus]
    if others:
        warnings.append(
            f"This is about the {vehicle_name} only. They also quoted {', '.join(others)}; "
            "write about that separately with --vehicle."
        )

    contact = dealer["contacts"].split(";")[0].strip()
    own = step["own"]
    values = {
        "first_name": config["buyer"]["first_name"],
        "from_email": config["buyer"]["from_email"],
        "dealer_name": dealer["name"],
        "contact_name": (contact.split()[0] if contact else "there"),
        "vehicle": vehicle_name,
        "best_otd": _price(cite[0]) if cite else NO_CITABLE,
        "cited_offers": _cited_offers(cite, vehicle_name),
    }
    if due:
        values["deadline"] = due
    if own:
        values["their_otd"] = f"${own['otd_number']:,.2f}"
        values["their_car"] = f"VIN {own['vin']}" if own["vin"] else "the car you quoted (and its VIN)"
    cited = [
        {
            "otd": o["otd_number"],
            "description": vehicle_name,
            "financing": o["financing"],
            "citable": o["citable"],
            "sold": o["car_sold"],
        }
        for o in cite
    ]
    return {
        "dealer": dealer,
        "round": current,
        "step": step["kind"],
        "offers": offers,
        "cite": cited,
        "best_competing": cited[0] if cited else None,
        "messages": [m for m in state["messages"] if m["dealer_id"] == dealer_id],
        "warnings": warnings,
        "contact": contact,
        "values": values,
        "template": template,
        "draft": fill_template(template, values),
        "web_form": fill_template(ws.read_template(WEB_FORM_TEMPLATE), values) if current == 1 else "",
    }
