"""Context for drafting a dealer message: facts to cite plus the filled round template."""

from __future__ import annotations

import re
from datetime import date

from carshop import analysis
from carshop.workspace import Workspace

NO_CITABLE = "(no citable offer yet)"


def fill_template(template: str, values: dict[str, str]) -> str:
    """Replace {{name}} placeholders; unknown names are left visible so a draft never hides a gap."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values.get(m.group(1), m.group(0)), template)


def draft_context(
    ws: Workspace, dealer_id: str, round_number: int | None = None, today: date | str | None = None
) -> dict:
    """What Claude needs to write the next message to one dealer.

    Keys: dealer, round, contact (first contact, full name), offers (this dealer's, analyzed),
    best_competing (otd number and the phrase 'comparable vehicle', never the rival dealer's name)
    or None, messages, warnings, values (the placeholder values), template (raw), draft (template
    filled in).
    """
    state = analysis.build_state(ws, today)
    dealer = next((d for d in state["dealers"] if d["id"] == dealer_id), None)
    if dealer is None:
        raise KeyError(dealer_id)
    config = state["config"]
    offers = [o for o in state["offers"] if o["dealer_id"] == dealer_id]
    focus_vehicle = next((o["vehicle_id"] for o in offers if o["vehicle_id"]), "")
    current = round_number or int(config["rounds"]["current"])
    if current == 4:
        # The visit round cites the best written number, which may be this dealer's own.
        best_id = state["best"]["overall"]
        rival = next((o for o in state["offers"] if o["id"] == best_id), None)
    else:
        rival = analysis.best_competing_citable(state, dealer_id, focus_vehicle)
    vehicles = {v["id"]: v for v in state["vehicles"]}
    vehicle = vehicles.get(focus_vehicle) or (state["vehicles"][0] if state["vehicles"] else None)
    vehicle_name = (
        " ".join(str(vehicle[k]) for k in ("year", "make", "model", "trim") if vehicle[k]) if vehicle else ""
    )
    warnings = []
    if current in (2, 4) and rival is None:
        warnings.append("No citable competing offer exists; do not cite any number.")
    if rival and rival["car_sold"]:
        warnings.append(f"${rival['otd_number']:,.2f}: {analysis.SOLD_WARNING}")
    contact = dealer["contacts"].split(";")[0].strip()
    values = {
        "first_name": config["buyer"]["first_name"],
        "from_email": config["buyer"]["from_email"],
        "dealer_name": dealer["name"],
        "contact_name": (contact.split()[0] if contact else "there"),
        "vehicle": vehicle_name,
        "best_otd": f"${rival['otd_number']:,.2f}" if rival else NO_CITABLE,
        "deadline": config["rounds"].get(f"due_{current}", ""),
    }
    template = ws.read_template(current)
    return {
        "dealer": dealer,
        "round": current,
        "offers": offers,
        "best_competing": (
            {
                "otd": rival["otd_number"],
                "description": "comparable vehicle",
                "citable": rival["citable"],
                "sold": rival["car_sold"],
            }
            if rival
            else None
        ),
        "messages": [m for m in state["messages"] if m["dealer_id"] == dealer_id],
        "warnings": warnings,
        "contact": contact,
        "values": values,
        "template": template,
        "draft": fill_template(template, values),
    }
