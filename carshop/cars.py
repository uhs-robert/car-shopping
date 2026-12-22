"""The cars section: every car with a VIN, what is known about it, and the same per model.

The list is built on every read from the VINs on offers and the rows of `cars`, `specs` and
`pictures`, so a workspace from before those tables existed shows its cars without anything being
written.
"""

from __future__ import annotations

from datetime import date

from carshop import analysis, schema
from carshop.analysis import to_number
from carshop.workspace import Workspace

STALE_AFTER_DAYS = 3
VIN_LENGTH = 17


def with_cars(ws: Workspace, state: dict) -> dict:
    """`state` (from analysis.build_state) plus `spec_list`, `cars` and `models`.

    No value here is guessed: what nobody recorded is None or "".
    """
    saved_rows = {schema.car_id(r["id"]): r for r in ws.read_table("cars") if schema.car_id(r["id"])}
    car_facts: dict[str, dict] = {}
    model_facts: dict[str, dict] = {}
    for fact in ws.read_table("specs"):
        vin = schema.car_id(fact["vin"])
        target = car_facts.setdefault(vin, {}) if vin else model_facts.setdefault(fact["vehicle_id"], {})
        target[fact["name"]] = fact
    offers: dict[str, list[dict]] = {}
    for offer in state["offers"]:
        if offer["car_id"]:
            offers.setdefault(offer["car_id"], []).append(offer)
    today = date.fromisoformat(state["today"])
    car_pictures: dict[str, list[dict]] = {}
    model_pictures: dict[str, list[dict]] = {}
    for row in ws.read_table("pictures"):
        vin = schema.car_id(row["vin"])
        target = car_pictures.setdefault(vin, []) if vin else model_pictures.setdefault(row["vehicle_id"], [])
        target.append(row)
    vins = dict.fromkeys([*offers, *saved_rows, *car_facts, *car_pictures])
    all_cars = [
        {
            **_car(vin, saved_rows.get(vin), offers.get(vin, []), car_facts.get(vin, {}), model_facts, today),
            "pictures": _pictures(car_pictures.get(vin, []), schema.CAR_PICTURE_VIEWS),
        }
        for vin in vins
    ]
    offers_by_id = {o["id"]: o for o in state["offers"]}
    # Sorted before the models take their car ids, so a model's page lists them in the same order.
    all_cars.sort(key=lambda c: _price_order(offers_by_id, c))
    return {
        **state,
        "spec_list": list(schema.SPECS.values()),
        "cars": all_cars,
        "models": [
            {
                **_model(v["id"], state, all_cars, model_facts.get(v["id"], {})),
                "pictures": _pictures(model_pictures.get(v["id"], []), schema.MODEL_PICTURE_VIEWS),
            }
            for v in state["vehicles"]
        ],
    }


def _pictures(rows: list[dict], views: tuple[str, ...]) -> list[dict]:
    """In the order of `views`, then as saved. A row edited by hand into another view is left out,
    so a maker's photo is never drawn as the actual car."""
    return [
        {
            "id": row["id"],
            "view": view,
            "source_url": row["source_url"] if schema.is_web_url(row["source_url"]) else "",
            "credit": row["credit"],
            "saved_on": row["saved_on"],
        }
        for view in views
        for row in rows
        if row["view"] == view
    ]


def _newest_first(offers: list[dict]) -> list[dict]:
    return sorted(offers, key=lambda o: (o["date"], o["round"]), reverse=True)


def _prices(offers: list[dict]) -> dict:
    """The offer ids and advertised price shown for a car or a model. `best_offer` uses the same
    function as the offers page, so the two cannot disagree; `other_offer` is a price nobody can cite."""
    standing = [o for o in offers if not o["superseded"]]
    best = analysis.pick_best(standing, citable_only=True)
    other = analysis.pick_best([o for o in standing if o["citable"] == analysis.CITABLE_NONE])
    advertised = [to_number(o["advertised_price"]) for o in offers if o["advertised_price"]]
    return {
        "offer_ids": [o["id"] for o in _newest_first(offers)],
        "best_offer": best["id"] if best else None,
        "other_offer": other["id"] if other else None,
        "advertised": min(advertised, default=None),
    }


def _msrp(offers: list[dict]) -> dict:
    """A window sticker wins, then the newest quote."""
    quoted = [o for o in _newest_first(offers) if to_number(o["msrp"]) is not None]
    chosen = next((o for o in quoted if o["msrp_source"] == "sticker"), quoted[0] if quoted else None)
    values = sorted({to_number(o["msrp"]) for o in quoted})
    return {
        "msrp": to_number(chosen["msrp"]) if chosen else None,
        "msrp_source": chosen["msrp_source"] if chosen else "",
        "msrp_disagrees": values if len(values) > 1 else [],
    }


def _fact(row: dict, from_model: bool = False) -> dict:
    url = row["source_url"] if schema.is_web_url(row["source_url"]) else ""
    varies = row["value"] == schema.VARIES
    return {
        "value": None if varies else row["value"],
        "varies": varies,
        "source": row["source"],
        "source_url": url,
        "checked_on": row["checked_on"],
        "note": row["note"],
        "from_model": from_model,
    }


def _no_fact(varies: bool = False) -> dict:
    return {
        "value": None,
        "varies": varies,
        "source": "",
        "source_url": "",
        "checked_on": "",
        "note": "",
        "from_model": False,
    }


def _model_spec(spec: dict, facts: dict) -> dict:
    if spec.get("car_only"):
        return _no_fact(varies=True)
    row = facts.get(spec["key"])
    return _fact(row) if row and row["value"] else _no_fact()


def _car_spec(spec: dict, own: dict, model: dict) -> dict:
    """The car's own fact wins, else the model's, unless that one differs from car to car.

    A model's agency rating also replaces a car's own fact from a weaker source.
    """
    row = own.get(spec["key"])
    shared = model.get(spec["key"])
    if spec.get("car_only") or (shared and shared["value"] in ("", schema.VARIES)):
        shared = None
    if row and row["value"] and (row["source"] in ("agency", "owner") or not shared or shared["source"] != "agency"):
        return _fact(row)
    return _fact(shared, from_model=True) if shared else _no_fact()


def _car(
    vin: str,
    row: dict | None,
    offers: list[dict],
    own_facts: dict,
    model_facts: dict,
    today: date,
) -> dict:
    saved = row or {c: "" for c in schema.TABLES["cars"].columns}
    newest = _newest_first(offers)
    vehicle_id = saved["vehicle_id"] or next((o["vehicle_id"] for o in newest if o["vehicle_id"]), "")
    quoted = {o["dealer_id"] for o in offers}
    availability = saved["availability"]
    age = (today - date.fromisoformat(saved["checked_on"])).days if saved["checked_on"] else None
    url = saved["listing_url"]
    days = next((o["days_on_lot"] for o in newest if o["days_on_lot"]), "")
    return {
        "id": vin,
        "vin_complete": len(vin) == VIN_LENGTH,
        "vehicle_id": vehicle_id,
        "dealer_id": saved["dealer_id"],
        "quoted_by": next(iter(quoted)) if len(quoted) == 1 and not saved["dealer_id"] else "",
        "listing_url": url if schema.is_web_url(url) else "",
        "availability": availability,
        "checked_on": saved["checked_on"],
        "checked_days": age,
        "stale": availability not in ("", "sold") and (age is None or age > STALE_AFTER_DAYS),
        "interest": saved["interest"],
        "pros": schema.split_list(saved["pros"]),
        "cons": schema.split_list(saved["cons"]),
        "drive_notes": saved["drive_notes"],
        "notes": saved["notes"],
        "saved": saved,
        "days_on_lot": days,
        "specs": {
            key: _car_spec(spec, own_facts, model_facts.get(vehicle_id, {}))
            for key, spec in schema.SPECS.items()
        },
        **_prices(offers),
        **_msrp(offers),
    }


def _model(vehicle_id: str, state: dict, all_cars: list[dict], facts: dict) -> dict:
    car_ids = [c["id"] for c in all_cars if c["vehicle_id"] == vehicle_id]
    # An offer with a VIN is about that car, whose model may have been corrected since the offer.
    offers = [
        o
        for o in state["offers"]
        if (o["car_id"] in car_ids if o["car_id"] else o["vehicle_id"] == vehicle_id)
    ]
    return {
        "id": vehicle_id,
        "car_ids": car_ids,
        "loose_offer_ids": [o["id"] for o in _newest_first(offers) if not o["car_id"]],
        "specs": {key: _model_spec(spec, facts) for key, spec in schema.SPECS.items()},
        **_prices(offers),
    }


def _price_order(offers: dict, car: dict) -> tuple:
    """Lowest out-the-door price first, by the one the dashboard shows for the car (`headline` in
    cars.js): a price nobody can cite counts when there is no other."""
    shown = offers.get(car["best_offer"] or car["other_offer"])
    return (
        shown["otd_number"] if shown else float("inf"),
        car["advertised"] if car["advertised"] is not None else float("inf"),
        car["id"],
    )


# --- text for the terminal ----------------------------------------------------


def _vehicle_name(state: dict, vehicle_id: str) -> str:
    vehicle = next((v for v in state["vehicles"] if v["id"] == vehicle_id), None)
    if vehicle is None:
        return "model not recorded"
    return " ".join(str(vehicle[k]) for k in ("year", "make", "model", "trim") if vehicle[k])


def summary_line(state: dict, car: dict) -> str:
    unknown = sum(s["value"] is None for s in car["specs"].values())
    parts = [
        car["id"] + ("" if car["vin_complete"] else " (VIN incomplete)"),
        _vehicle_name(state, car["vehicle_id"]),
        car["availability"] or "availability unknown",
        f"{len(car['offer_ids'])} offers",
        f"{unknown} specs unknown",
    ]
    if car["interest"]:
        parts.append(car["interest"])
    return "  ".join(parts)


def render_car_text(state: dict, car: dict) -> str:
    lines = [summary_line(state, car)]
    if car["listing_url"]:
        lines.append(f"listing: {car['listing_url']}")
    if car["notes"]:
        lines += ["notes:", *(f"  {line}" for line in car["notes"].splitlines())]
    for key, fact in car["specs"].items():
        if fact["value"] is None:
            value = "unknown (varies between cars)" if fact["varies"] else "unknown"
        else:
            value = fact["value"] + f"  [{fact['source']}{', model' if fact['from_model'] else ''}]"
        if fact["note"]:
            value += f"  ({fact['note']})"
        lines.append(f"  {key:<18}{value}")
    return "\n".join(lines)
