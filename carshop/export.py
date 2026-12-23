"""CSV export of every table, and the per-dealer visit brief."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import date
from pathlib import Path

from carshop import analysis
from carshop.schema import TABLES
from carshop.workspace import Workspace

RIVAL_FINANCING_WORDS = "No financing needed"
SIGN_IF_FINANCING = {
    "with": "It still needs their financing, as quoted",
    "without": "It doesn't need their financing",
    "": "I asked whether it needs their financing",
}

TACTICS_FILE = Path(__file__).resolve().parent / "data" / "tactics.json"


def load_tactics_data() -> dict:
    """Contents of carshop/data/tactics.json, or an empty shell while that file does not exist.

    Expected keys: `tactics` (list of cards) and `phone_scripts` (per-round scripts).
    """
    if not TACTICS_FILE.is_file():
        return {"tactics": [], "phone_scripts": []}
    return json.loads(TACTICS_FILE.read_text(encoding="utf-8"))


def _csv_text(table: str, rows: list[dict]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=TABLES[table].columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def export_csv(ws: Workspace, out: Path | str) -> list[str]:
    """Write one CSV per table (vehicles included) to a folder, or a zip when `out` ends in .zip.

    Returns the file names written.
    """
    out = Path(out)
    files = {f"{name}.csv": _csv_text(name, ws.read_table(name)) for name in TABLES}
    if out.suffix == ".zip":
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, text in files.items():
                archive.writestr(name, text)
    else:
        out.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (out / name).write_text(text, encoding="utf-8", newline="")
    return list(files)


def visit_brief(ws: Workspace, dealer_id: str, today: date | str | None = None) -> dict:
    """Everything needed to print or show one dealer visit.

    Keys: dealer, vehicles (with target/walk-away), offers (this dealer's, analyzed, each with its
    lines, itemized, quote_total, is_written_quote, financing_words and lower_total {otd, date, expiry,
    expired, financing_words} or None, the lowest total they wrote for less on the same terms),
    quote_id (the written quote to check against, or ""), new_price_words and rival_words (what to say
    about financing beside a price new on their paper and beside a price to beat that is shown),
    best_competing {otd, vehicle_id, citable, sold, on_screen} or None (the lowest price on the same car
    that needs no financing; on_screen is false when it is above a price of their own, add-ons taken off), incentives (checklist), messages,
    trade {best, net_cost_best_offer}, round (the current one), current_vehicle, tactics,
    phone_scripts, visit_lines, visit_replies, cheatsheet (see build_cheatsheet). The visit page reads
    only this, never the state, which holds the buyer's private payment plan.
    """
    state = analysis.build_state(ws, today)
    dealer = next((d for d in state["dealers"] if d["id"] == dealer_id), None)
    if dealer is None:
        raise KeyError(dealer_id)

    def lower_total(offer: dict) -> dict | None:
        car = analysis.visit_vehicle(state, dealer, offer) or {}
        total = analysis.own_total_for(state["offers"], offer, dealer_id, car.get("id", ""))
        quoted = analysis.quote_total(offer)
        if total is None or quoted is None or total["otd_number"] >= quoted:
            return None
        return {
            "otd": total["otd_number"],
            "financing": total["financing"],
            "financing_words": analysis.VISIT_FINANCING_WORDS[total["financing"]],
            **{k: total[k] for k in ("date", "expiry", "expired")},
        }

    offers = [
        {
            **o,
            "lines": analysis.quote_lines(o),
            "itemized": analysis.is_itemized(o),
            "quote_total": analysis.quote_total(o),
            "is_written_quote": analysis.is_written_quote(o),
            "financing_words": analysis.VISIT_FINANCING_WORDS[o["financing"]],
            "lower_total": lower_total(o),
        }
        for o in state["offers"]
        if o["dealer_id"] == dealer_id
    ]
    vehicle_ids = {o["vehicle_id"] for o in offers if o["vehicle_id"]}
    vehicles = [v for v in state["vehicles"] if not vehicle_ids or v["id"] in vehicle_ids]
    quote = analysis.default_quote(offers)
    vehicle = analysis.visit_vehicle(state, dealer, quote)
    vehicle_id = (vehicle or {}).get("id", "")
    rival = analysis.competing_prices(state["offers"], dealer_id, vehicle_id)["without"]
    limit = analysis.beat_limit(state["offers"], quote, dealer_id, vehicle_id)
    on_screen = bool(rival) and all(
        analysis.can_show_beat(rival["otd_number"], own) for own in (analysis.comparable_total(quote), limit)
    )
    financed = analysis.financed_rival(state["offers"], quote, dealer_id, vehicle_id)
    data = load_tactics_data()
    return {
        "today": state["today"],
        "dealer": dealer,
        "vehicles": vehicles,
        "offers": offers,
        "quote_id": quote["id"] if quote else "",
        "new_price_words": analysis.VISIT_FINANCING_WORDS[""],
        "rival_words": RIVAL_FINANCING_WORDS,
        "best_competing": (
            {
                "otd": rival["otd_number"],
                "vehicle_id": rival["vehicle_id"],
                "citable": rival["citable"],
                "sold": rival["car_sold"],
                "on_screen": on_screen,
            }
            if rival
            else None
        ),
        "incentives": analysis.incentive_checklist(dealer),
        "messages": [m for m in state["messages"] if m["dealer_id"] == dealer_id],
        "trade": state["trade"],
        "round": state["round"]["current"],
        "current_vehicle": state["config"]["buyer"]["current_vehicle"],
        "tactics": data.get("tactics", []),
        "phone_scripts": data.get("phone_scripts", []),
        "visit_lines": data.get("visit_lines", {}),
        "visit_replies": data.get("visit_replies", []),
        "cheatsheet": build_cheatsheet(
            dealer,
            vehicle,
            quote,
            rival["otd_number"] if rival else None,
            data,
            beat_on_screen=on_screen,
            beat_sold=bool(rival and rival["car_sold"]),
            financed_rival=financed,
        ),
    }


def build_cheatsheet(
    dealer: dict,
    vehicle: dict | None,
    quote: dict | None,
    beat: float | None,
    data: dict,
    beat_on_screen: bool = False,
    beat_sold: bool = False,
    financed_rival: dict | None = None,
) -> dict:
    """The one-page desk sheet as ready-made text, so paper and terminal say the same thing.

    Target and walk-away are apart under `limits`: the printed page puts them below a fold. A price to
    beat that is above a price of their own goes there too, since it would tell them that theirs is the lowest.
    """
    words = data["visit_lines"]
    vehicle = vehicle or {}

    def money(amount: float | None, missing: str) -> str:
        return missing if amount is None else analysis.dollars(amount)

    total = analysis.quote_total(quote)
    lines = None
    if analysis.is_itemized(quote):
        lines = [
            {
                "label": line["label"],
                "amount": analysis.dollars(
                    -line["amount"] if line["category"] == "incentive" else line["amount"]
                ),
            }
            for line in analysis.quote_lines(quote)
        ]
    target = analysis.to_number(vehicle.get("target_otd"))
    walk_away = analysis.to_number(vehicle.get("walk_away_otd"))
    if target is None:
        call_note = "No target set: my call."
    elif beat is None:
        call_note = "Over my target after one push: my call."
    else:
        call_note = f"Beats {analysis.dollars(beat)} but over my target: my call."
    vin = (quote or {}).get("vin", "")
    shown_beat = beat if beat_on_screen else None
    lower_total = (quote or {}).get("lower_total")
    lower = analysis.dollars(lower_total["otd"]) if lower_total else ""
    price_to_sign = lower_total or quote
    financed_beat = money(financed_rival["otd_number"], "") if financed_rival else ""
    beats = (
        "The price is on paper"
        if shown_beat is None
        else f"It beats {analysis.dollars(shown_beat)}, on paper"
    )
    refusals = ["They won't fix a line", *([] if shown_beat is None else ["won't beat it"])]
    return {
        "dealer": dealer["name"],
        "car": " ".join(str(vehicle[k]) for k in ("year", "model", "trim") if vehicle.get(k)),
        "vin_end": vin[-6:],
        "quote": money(total, "None yet"),
        "quote_financing": quote["financing_words"] if quote else "",
        "lower_total": lower,
        "lower_total_financing": lower_total["financing_words"] if lower_total else "",
        "beat": money(shown_beat, "None yet" if beat is None else "See my limits"),
        "beat_financing": "" if shown_beat is None else RIVAL_FINANCING_WORDS,
        "lines": lines,
        "total": money(total, ""),
        "steps": [
            {"title": "Arrive", "say": words["arrive"]},
            {"title": "Check every line", "say": words["read"]},
            {"title": "Drive", "say": words["drive"]},
            {
                "title": "Push once, then stay quiet",
                "say": words["push_no_rival"]
                if shown_beat is None
                else words["push"].format(beat=analysis.dollars(shown_beat)),
            },
        ],
        "replies": [{"they": r["they"], "say": r["say"]} for r in data["visit_replies"] if r["first"]],
        "refuse": "NO: extras, deposits, payment talk, how I'll pay",
        "sign_if": [
            "Every line matches, or is lower" if lower else "Every line matches",
            *([f"The total is {lower} or less"] if lower else []),
            beats,
            SIGN_IF_FINANCING[price_to_sign["financing"] if price_to_sign else ""],
            "No extras",
        ],
        "leave_if": f"{', '.join(refusals)}, or the total is over my limit.",
        "leave_say": words["email_it"],
        "limits": {
            "note": call_note,
            "target": money(target, "not set"),
            "walk_away": money(walk_away, "not set"),
            "beat": "" if beat == shown_beat else money(beat, ""),
            "beat_financing": "" if beat == shown_beat else RIVAL_FINANCING_WORDS,
            "financed_beat": financed_beat,
            "financed_beat_sold": bool(financed_rival and financed_rival["car_sold"]),
            "expired_note": f"Their {lower} total expired {lower_total['expiry']}."
            if lower_total and lower_total["expired"]
            else "",
            # Below the fold with the limits: the salesperson sees the top of the sheet.
            "sold_note": "The other car has been sold." if beat_sold else "",
        },
    }


def render_brief_text(brief: dict) -> str:
    """The cheatsheet as plain text for the terminal."""
    sheet = brief["cheatsheet"]

    def with_words(price: str, words: str) -> str:
        return f"{price} ({words[0].lower()}{words[1:]})" if words else price

    quote = with_words(sheet["quote"], sheet["quote_financing"])
    beat = with_words(sheet["beat"], sheet["beat_financing"])
    lower_total = with_words(sheet["lower_total"], sheet["lower_total_financing"])
    car = sheet["car"] + (f", VIN ends {sheet['vin_end']}" if sheet["vin_end"] else "")
    lines = [
        f"VISIT BRIEF: {sheet['dealer']} ({brief['today']})",
        car,
        "Leave by ______",
        "",
        f"Their quote: {quote}    Price to beat: {beat}    Their new price: ______",
        *([f"Lower total they wrote: {lower_total}"] if sheet["lower_total"] else []),
    ]
    for number, step in enumerate(sheet["steps"], 1):
        lines += ["", f"{number}. {step['title']}", f"   {step['say']}"]
        if number == 2:
            lines += [f"     {line['label']}: {line['amount']}  ______" for line in sheet["lines"] or []]
            if sheet["lines"] is None:
                lines.append("     (no itemized quote: copy every line from their paperwork)")
            if sheet["total"]:
                lines.append(f"     Total: {sheet['total']}  ______")
            if sheet["lower_total"]:
                lines.append(f"     Lower total they wrote: {lower_total}")
    lines += ["", "If they say..."]
    for reply in sheet["replies"]:
        lines += [f'  "{reply["they"]}"', f"     {reply['say']}"]
    lines += ["", sheet["refuse"], "", "5. Decide", "   SIGN only if:"]
    lines += [f"     [ ] {check}" for check in sheet["sign_if"]]
    limits = sheet["limits"]
    lines += [
        f"   LEAVE if: {sheet['leave_if']}",
        f"     {sheet['leave_say']}",
        "",
        "---- fold back at the desk: my limits ----",
        limits["note"],
        f"Target {limits['target']}    Leave above {limits['walk_away']}"
        + (
            f"    Price to beat {with_words(limits['beat'], limits['beat_financing'])}"
            if limits["beat"]
            else ""
        )
        + (
            f"    Lowest with financing {with_words(limits['financed_beat'], 'sold' * limits['financed_beat_sold'])}"
            if limits["financed_beat"]
            else ""
        ),
        *([limits["expired_note"]] if limits["expired_note"] else []),
        *([limits["sold_note"]] if limits["sold_note"] else []),
    ]
    return "\n".join(lines) + "\n"
