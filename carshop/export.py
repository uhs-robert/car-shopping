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

    Keys: dealer, vehicles (with target/walk-away), offers (this dealer's, analyzed),
    best_competing {otd, vehicle_id, citable} or None, incentives (checklist), messages,
    trade {best, net_cost_best_offer}, tactics, phone_scripts.
    """
    state = analysis.build_state(ws, today)
    dealer = next((d for d in state["dealers"] if d["id"] == dealer_id), None)
    if dealer is None:
        raise KeyError(dealer_id)
    offers = [o for o in state["offers"] if o["dealer_id"] == dealer_id]
    vehicle_ids = {o["vehicle_id"] for o in offers if o["vehicle_id"]}
    vehicles = [v for v in state["vehicles"] if not vehicle_ids or v["id"] in vehicle_ids]
    focus_vehicle = offers[0]["vehicle_id"] if offers else ""
    rival = analysis.best_competing_citable(state, dealer_id, focus_vehicle)
    data = load_tactics_data()
    return {
        "today": state["today"],
        "dealer": dealer,
        "vehicles": vehicles,
        "offers": offers,
        "best_competing": (
            {"otd": rival["otd_number"], "vehicle_id": rival["vehicle_id"], "citable": rival["citable"]}
            if rival
            else None
        ),
        "incentives": analysis.incentive_checklist(dealer),
        "messages": [m for m in state["messages"] if m["dealer_id"] == dealer_id],
        "trade": state["trade"],
        "tactics": data.get("tactics", []),
        "phone_scripts": data.get("phone_scripts", []),
    }


def _money(value) -> str:
    return "n/a" if value is None else f"${value:,.2f}"


def render_brief_text(brief: dict) -> str:
    """Plain-text version of the visit brief for the terminal."""
    dealer = brief["dealer"]
    lines = [f"VISIT BRIEF: {dealer['name']} ({brief['today']})", ""]
    contact = ", ".join(x for x in (dealer["contacts"], dealer["phone"], dealer["email"]) if x)
    if contact:
        lines += [f"Contact: {contact}", ""]
    lines.append("Targets")
    for vehicle in brief["vehicles"]:
        name = " ".join(str(vehicle[k]) for k in ("year", "make", "model", "trim") if vehicle[k])
        lines.append(
            f"  {name}: target {_money(analysis.to_number(vehicle['target_otd']))},"
            f" walk away above {_money(analysis.to_number(vehicle['walk_away_otd']))}"
        )
    rival = brief["best_competing"]
    lines.append(
        f"  Best competing written OTD (comparable vehicle): {_money(rival['otd'])}"
        if rival
        else "  No competing citable OTD yet."
    )
    lines += ["", "This dealer's offers"]
    for offer in brief["offers"]:
        lines.append(
            f"  {offer['id']}: OTD {_money(offer['otd_number'])} [{offer['citable']}]"
            f" VIN {offer['vin'] or 'none'}, fees: {offer['fees'] or 'none'},"
            f" add-ons: {offer['add_ons'] or 'none'}, vs target: {offer['target_status']}"
        )
        if offer["msrp_flag"]:
            lines.append(f"      ! {offer['msrp_note']}")
    if not brief["offers"]:
        lines.append("  none recorded")
    lines += ["", "Incentives (asked / offered)"]
    for item in brief["incentives"]:
        lines.append(
            f"  [{'x' if item['asked'] else ' '}] asked [{'x' if item['offered'] else ' '}] offered  {item['name']}"
        )
    best_trade = brief["trade"]["best"]
    if best_trade:
        lines += [
            "",
            f"Best trade/private value: {_money(analysis.to_number(best_trade['amount']))} ({best_trade['source']})",
        ]
    lines += [
        "",
        "Rules: never reveal the payment method before the OTD is locked; decline finance-office add-ons; no nonrefundable deposits.",
    ]
    if brief["tactics"]:
        lines += ["", "Tactic cards"]
        lines += [f"  - {card.get('name', '?')}" for card in brief["tactics"]]
    return "\n".join(lines) + "\n"
