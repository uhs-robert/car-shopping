"""Command line interface: carshop <command>. Output is plain text; --json gives raw JSON where noted."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from carshop import analysis, cars, draft, drafts, export, pictures, schema
from carshop.schema import TABLES, ValidationError
from carshop.workspace import Workspace, WorkspaceError, resolve_workspace_path

VEHICLE_HELP = "the car to write about, for a dealer who quoted more than one"


def _money(value) -> str:
    return "n/a" if value is None else f"${value:,.2f}"


def _parse_pairs(pairs: list[str]) -> dict[str, str]:
    fields = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep:
            raise ValidationError([f"expected key=value, got {pair!r}"])
        fields[key.strip()] = value
    return fields


def _workspace(args) -> Workspace:
    return Workspace(resolve_workspace_path(args.workspace)).require()


def cmd_init(args) -> int:
    ws = Workspace(resolve_workspace_path(args.workspace))
    ws.init(sample=args.sample)
    print(f"Created workspace at {ws.path}")
    return 0


def _dealer_discount_words(discount: dict | None) -> tuple[str, str]:
    """The figure and its caveats, apart so that the figure keeps to its column."""
    if discount is None:
        return "dealer discount n/a", ""
    words = (
        f"dealer discount {analysis.dollars(discount['amount'])} ({discount['pct']:.1f}%), {discount['rating']}"
        if discount["rating"]
        else "no dealer discount"
    )
    marks = [
        mark
        for mark, on in (
            ("dealer's MSRP", discount["dealer_msrp"]),
            ("may include rebates", discount["may_include_rebates"]),
        )
        if on
    ]
    return words, ", ".join(marks)


def cmd_status(args) -> int:
    state = analysis.build_state(_workspace(args))
    rnd = state["round"]
    flags = [f for f, on in (("looks complete", rnd["complete"]), ("overdue", rnd["overdue"])) if on]
    print(
        f"Round {rnd['current']}"
        + (f" (due {rnd['due']})" if rnd["due"] else "")
        + (f": {', '.join(flags)}" if flags else "")
    )
    vehicles = {v["id"]: v for v in state["vehicles"]}
    offers = sorted(
        (o for o in state["offers"] if o["otd_number"] is not None), key=lambda o: o["otd_number"]
    )
    dealers = {d["id"]: d["name"] for d in state["dealers"]}
    print("\nOffers by OTD (lowest first)")
    for o in offers:
        v = vehicles.get(o["vehicle_id"])
        discount, marks = _dealer_discount_words(o["dealer_discount"])
        marker = "*" if o["id"] == state["best"]["overall_citable"] else " "
        print(
            f" {marker}{o['id']:<5}{dealers.get(o['dealer_id'], o['dealer_id']):<26}{_money(o['otd_number']):>12}"
            f"  {discount:<40}{o['citable']:<8}{o['target_status']}"
            + (f"  ({v['model']})" if v else "")
            + ("  needs their financing" if o["financing"] == "with" else "")
            + (f"  [{marks}]" if marks else "")
        )
        if o["msrp_flag"]:
            print(f"        ! {o['msrp_note']}")
        if o["car_sold"]:
            print(f"        ! {analysis.SOLD_WARNING}")
        if o["financing"] == "with":
            terms = analysis.loan_terms(o, state["config"]["payment_plan"])
            print(f"        {' '.join(analysis.loan_sentences(terms))}")
        if o["expired"]:
            print(f"        ! Expired {o['expiry']}")
        if o["outdated_by"]:
            print("        ! A newer total from this dealer is higher, so it is not cited.")
        elif o["superseded"]:
            print("        ! Replaced by a later quote from this dealer, so it is not cited.")
        elif o["otd_kind"] == "itemized" and not o["financing"]:
            print("        ! Not cited until they say whether it depends on financing through them.")
    if not offers:
        print("  none yet")
    print("  (* = best citable offer)")
    trade = state["trade"]
    if trade["best"]:
        print(
            f"\nBest trade/private value {_money(analysis.to_number(trade['best']['amount']))}; net cost of best offer {_money(trade['net_cost_best_offer'])}"
        )
    _print_waiting(state)
    _print_holds(state)
    print(f"\n{len(state['actions'])} next action(s); run `carshop next`.")
    return 0


def _print_waiting(state: dict) -> None:
    dealers = {d["id"]: d["name"] for d in state["dealers"]}
    for owes, title in (("dealer", "They owe the next reply"), ("buyer", "You owe the next reply")):
        waiting = [(dealers[did], w["since"]) for did, w in state["waiting"].items() if w["owes"] == owes]
        if waiting:
            print(f"\n{title}")
        for name, since in waiting:
            print(f"  {name} since {since or 'an undated message'}")


def _print_holds(state: dict) -> None:
    dealers = {d["id"]: d["name"] for d in state["dealers"]}
    for hold in state["holds"]:
        print(f"{dealers[hold['dealer_id']]}: on hold until {hold['until']}; no message suggested")


def cmd_next(args) -> int:
    state = analysis.build_state(_workspace(args))
    dealers = {d["id"]: d["name"] for d in state["dealers"]}
    if not state["actions"]:
        print("Nothing outstanding.")
    for a in state["actions"]:
        who = dealers.get(a["dealer_id"], a["dealer_id"] or "-")
        print(f"[round {a['round']}] {who}: {a['text']}")
    _print_holds(state)
    for guess in state["guessed_counters"]:
        print(
            f"{dealers[guess['dealer_id']]} counts as countered by a guess from message {guess['message_id']}; "
            "set its purpose to be sure."
        )
    _print_waiting(state)
    return 0


def cmd_context(args) -> int:
    result = draft.draft_context(_workspace(args), args.dealer_id, args.round, vehicle_id=args.vehicle)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    d = result["dealer"]
    print(f"DEALER {d['name']} ({d['id']}) status={d['status']} contact={d['contact_method']}")
    print(f"ROUND {result['round']}")
    for o in result["offers"]:
        print(
            f"OFFER {o['id']}: OTD {_money(o['otd_number'])} vehicle={o['vehicle_id'] or 'none'}"
            f" citable={'replaced' if o['superseded'] else o['citable']}"
            f" financing={o['financing'] or 'not said'} vin={o['vin'] or 'none'}"
        )
    for price in result["cite"]:
        condition = analysis.FINANCING_PHRASES.get(price["financing"], "financing condition not said")
        print(f"CITE: {_money(price['otd'])} on a {price['description']}, {condition}")
    if not result["cite"]:
        print("CITE: nothing")
    for w in result["warnings"]:
        print(f"WARNING: {w}")
    for m in result["messages"]:
        purpose = f" ({m['purpose']})" if m["purpose"] else ""
        print(f"MESSAGE {m['date']} {m['direction']} {m['channel']}{purpose}: {m['subject'] or m['summary']}")
    print("\n--- DRAFT ---")
    print(result["draft"])
    if result["web_form"]:
        print("--- WEB FORM ---")
        print(result["web_form"])
    return 0


def cmd_config(args) -> int:
    ws = _workspace(args)
    if args.config_command == "get":
        if args.key:
            print(json.dumps(ws.get_setting(args.key)))
        else:
            config = ws.read_config()
            print(json.dumps({k: v for k, v in config.items() if k != "vehicles"}, indent=2))
    else:
        print(json.dumps(ws.set_setting(args.key, args.value)))
    return 0


def cmd_round(args) -> int:
    ws = _workspace(args)
    current = int(ws.get_setting("rounds.current"))
    if current >= 4:
        raise ValidationError(["already in round 4"])
    ws.set_setting("rounds.current", current + 1)
    print(f"Advanced to round {current + 1}")
    return 0


def cmd_dash(args) -> int:
    try:
        from carshop.web import server
    except ImportError:
        raise WorkspaceError("the dashboard is not installed in this checkout") from None
    ws = _workspace(args)
    server.serve(ws, port=args.port)
    return 0


def cmd_export(args) -> int:
    ws = _workspace(args)
    out = args.out or str(ws.path / "export")
    names = export.export_csv(ws, out)
    print(f"Wrote {len(names)} files to {out}")
    return 0


def cmd_brief(args) -> int:
    ws = _workspace(args)
    try:
        brief = export.visit_brief(ws, args.dealer_id)
    except KeyError:
        raise ValidationError([f"no dealer {args.dealer_id!r}"]) from None
    print(
        json.dumps(brief, indent=2) if args.json else export.render_brief_text(brief),
        end="" if not args.json else "\n",
    )
    return 0


def cmd_list(args) -> int:
    rows = _workspace(args).read_table(args.table)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    columns = [c for c in TABLES[args.table].columns if any(r[c] for r in rows)] or ["id"]
    for r in rows:
        print("  ".join(f"{c}={r[c]}" for c in columns if r[c]))
    if not rows:
        print("(empty)")
    return 0


def cmd_cars(args) -> int:
    ws = _workspace(args)
    if args.cars_command == "rename":
        print(f"Renamed to {ws.rename_car(args.old, args.new)}")
        return 0
    state = cars.with_cars(ws, analysis.build_state(ws))
    if args.cars_command == "show":
        car = next((c for c in state["cars"] if c["id"] == schema.car_id(args.vin)), None)
        if car is None:
            raise ValidationError([f"no car has VIN {args.vin!r}"])
        print(json.dumps(car, indent=2) if args.json else cars.render_car_text(state, car))
        return 0
    if args.json:
        print(json.dumps(state["cars"], indent=2))
        return 0
    for car in state["cars"]:
        print(cars.summary_line(state, car))
    if not state["cars"]:
        print("(no cars)")
    return 0


def cmd_specs(args) -> int:
    if args.specs_command == "names":
        for key, spec in schema.SPECS.items():
            allowed = " | ".join(spec.get("choices", [])) or spec["kind"]
            print(
                f"{key:<18}{spec['label']:<34}{allowed}" + ("  (cars only)" if spec.get("car_only") else "")
            )
        return 0
    ws = _workspace(args)
    written, skipped = ws.set_specs(
        _parse_pairs(args.fields),
        args.source,
        vin=args.vin or "",
        vehicle_id=args.vehicle or "",
        source_url=args.url or "",
        checked_on=args.date or "",
        note=args.note or "",
    )
    for row in written:
        print(f"Set {row['name']}={row['value']} ({row['source']})")
    for note in skipped:
        print(f"Skipped {note}")
    return 0


def cmd_pictures(args) -> int:
    ws = _workspace(args)
    if args.pictures_command == "add":
        add = pictures.add_picture if args.url is None else pictures.add_picture_from_url
        row = add(
            ws,
            args.file if args.url is None else args.url,
            args.view,
            vin=args.vin or "",
            vehicle_id=args.vehicle or "",
            source_url=args.page or "",
            credit=args.credit or "",
        )
        print(f"Added picture {row['id']} ({row['file']})")
    elif args.pictures_command == "remove":
        row, warning = pictures.remove_picture(ws, args.id)
        print(f"Removed picture {row['id']}")
        if warning:
            print(f"WARNING: {warning}")
    else:
        rows = pictures.list_pictures(ws, vin=args.vin or "", vehicle_id=args.vehicle or "")
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        for r in rows:
            parts = [r["id"], r["vin"] or r["vehicle_id"], r["view"], r["file"], r["credit"], r["source_url"]]
            print("  ".join(p for p in parts if p) + ("  FILE MISSING" if r["missing"] else ""))
        if not rows:
            print("(no pictures)")
    return 0


def cmd_add(args) -> int:
    row = _workspace(args).add_row(args.table, _parse_pairs(args.fields))
    print(f"Added {args.table} {row['id']}")
    return 0


def cmd_set(args) -> int:
    ws, changes = _workspace(args), _parse_pairs(args.fields)
    # A plain edit could replace the owner's value and leave "owner" as the source of the new one.
    if args.table == "specs":
        raise ValidationError(["record facts with `specs set --source ...`, which keeps the owner's values"])
    # A car known only from offers has no row yet, and setting something on it adds one.
    if args.table == "cars":
        row = ws.save_car(args.id, changes)
    else:
        row = ws.update_row(args.table, args.id, changes)
    print(f"Updated {args.table} {row['id']}")
    return 0


def cmd_delete(args) -> int:
    _workspace(args).delete_row(args.table, args.id)
    print(f"Deleted {args.table} {args.id}")
    return 0


def _draft_pair(args) -> tuple[Workspace, str]:
    """Accept a path relative to the drafts folder, or the full path to a draft file."""
    ws = _workspace(args)
    root = drafts.drafts_dir(ws).resolve()
    path = Path(args.path).expanduser()
    if path.is_absolute() or path.exists():
        try:
            return ws, path.resolve().relative_to(root).as_posix()
        except ValueError:
            raise ValidationError([f"{args.path} is not inside {root}"]) from None
    return ws, args.path


def cmd_drafts(args) -> int:
    ws = _workspace(args)
    action = args.drafts_command
    if action == "list":
        rows = drafts.list_drafts(ws, args.round, args.dealer or "", args.status or "")
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        for r in rows:
            problems = f"  PROBLEMS: {'; '.join(r['errors'])}" if r["errors"] else ""
            print(
                f"round {r.get('round')}  {r.get('status') or '?':<9}{r.get('dealer_id') or r.get('dealer') or '-':<24}"
                f"{r['path']}  {r.get('subject') or r.get('form_url', '')}{problems}"
            )
        if not rows:
            print("(no drafts)")
    elif action == "new":
        created = drafts.new_draft(ws, args.dealer_id, args.round, args.reply_to, vehicle_id=args.vehicle)
        print(f"Created {drafts.drafts_dir(ws) / created['path']}")
        for warning in created["warnings"]:
            print(f"WARNING: {warning}")
    elif action == "show":
        _, relative = _draft_pair(args)
        shown = drafts.show_draft(ws, relative)
        print(json.dumps(shown, indent=2) if args.json else _render_draft(shown))
    elif action == "set":
        _, relative = _draft_pair(args)
        updated = drafts.update_draft(ws, relative, _parse_pairs(args.fields))
        print(f"Updated {updated['path']}: status={updated['status']}")
    elif action == "args":
        _, relative = _draft_pair(args)
        print(json.dumps(drafts.draft_args(ws, relative), indent=2))
    return 0


def _render_draft(shown: dict) -> str:
    header = "\n".join(f"{k}: {drafts.format_value(v)}" for k, v in shown["front"].items())
    problems = "".join(f"\nPROBLEM: {e}" for e in shown["errors"])
    return f"{header}{problems}\n\n{shown['body'].strip(chr(10))}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="carshop", description="Car-negotiation tracker.")
    parser.add_argument(
        "--workspace", help="workspace folder (default: $CARSHOP_WORKSPACE, then ./workspace)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a workspace")
    p.add_argument("--sample", action="store_true", help="fill it with the fictional sample data")
    p.set_defaults(func=cmd_init)
    sub.add_parser("status", help="rounds, offers and trade value").set_defaults(func=cmd_status)
    sub.add_parser("next", help="outstanding next actions").set_defaults(func=cmd_next)

    p = sub.add_parser("context", help="facts and a filled template for the next message to a dealer")
    p.add_argument("dealer_id")
    p.add_argument("--round", type=int, choices=schema.ROUNDS)
    p.add_argument("--vehicle", metavar="ID", default="", help=VEHICLE_HELP)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("config", help="read or change settings (section.key)")
    cs = p.add_subparsers(dest="config_command", required=True)
    g = cs.add_parser("get")
    g.add_argument("key", nargs="?")
    s = cs.add_parser("set")
    s.add_argument("key")
    s.add_argument("value")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("round", help="round control")
    rs = p.add_subparsers(dest="round_command", required=True)
    rs.add_parser("advance", help="move to the next round")
    p.set_defaults(func=cmd_round)

    p = sub.add_parser("dash", help="start the localhost dashboard")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_dash)

    p = sub.add_parser("export", help="export data")
    es = p.add_subparsers(dest="export_command", required=True)
    c = es.add_parser("csv", help="write every table to CSV (folder, or .zip)")
    c.add_argument("--out")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("brief", help="print the visit brief for a dealer")
    p.add_argument("dealer_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("cars", help="every car with a VIN, from offers and from what you saved")
    cs = p.add_subparsers(dest="cars_command", required=True)
    c = cs.add_parser("list", help="one line per car")
    c.add_argument("--json", action="store_true")
    c = cs.add_parser("show", help="one car's facts, each with its source")
    c.add_argument("vin")
    c.add_argument("--json", action="store_true")
    c = cs.add_parser("rename", help="correct a mistyped VIN on the car, its specs and its offers")
    c.add_argument("old")
    c.add_argument("new")
    p.set_defaults(func=cmd_cars)

    p = sub.add_parser("specs", help="facts about a car or a model, each with its source")
    ss = p.add_subparsers(dest="specs_command", required=True)
    ss.add_parser("names", help="the specs that can be recorded")
    c = ss.add_parser("set", help="record name=value facts; a stronger source is never overwritten")
    subject = c.add_mutually_exclusive_group(required=True)
    subject.add_argument("--vin", help="the facts are about this one car")
    subject.add_argument("--vehicle", metavar="ID", help="the facts are about every car of this model")
    c.add_argument("--source", required=True, choices=schema.SPEC_SOURCES)
    c.add_argument("--url", help="page the facts were read from")
    c.add_argument("--date", help="when they were read (default: today)")
    c.add_argument("--note", help="shown under each value set here, e.g. the engine a test used")
    c.add_argument("fields", nargs="+", metavar="name=value")
    p.set_defaults(func=cmd_specs)

    p = sub.add_parser("pictures", help="pictures of a car or a model, kept in the workspace")
    ps = p.add_subparsers(dest="pictures_command", required=True)
    c = ps.add_parser("add", help="save a JPEG, PNG or WebP picture in the workspace")
    subject = c.add_mutually_exclusive_group(required=True)
    subject.add_argument("--vin", help="a picture of this one car")
    subject.add_argument("--vehicle", metavar="ID", help="a picture of the model")
    origin = c.add_mutually_exclusive_group(required=True)
    origin.add_argument("--file", help="the picture to copy")
    origin.add_argument("--url", help="web address of the picture to download")
    c.add_argument("--view", required=True, choices=schema.PICTURE_VIEWS)
    c.add_argument("--page", help="address of the page the picture came from")
    c.add_argument("--credit", help="who the picture is from, e.g. the dealer or the maker")
    c = ps.add_parser("remove", help="delete a picture and its file")
    c.add_argument("id")
    c = ps.add_parser("list", help="one line per picture")
    subject = c.add_mutually_exclusive_group()
    subject.add_argument("--vin")
    subject.add_argument("--vehicle", metavar="ID")
    c.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pictures)

    p = sub.add_parser("drafts", help="email and phone-script drafts (files in the workspace)")
    ds = p.add_subparsers(dest="drafts_command", required=True)
    d = ds.add_parser("list", help="list drafts")
    d.add_argument("--round", type=int, choices=schema.ROUNDS)
    d.add_argument("--dealer", metavar="ID")
    d.add_argument("--status", choices=drafts.STATUSES)
    d.add_argument("--json", action="store_true")
    d = ds.add_parser("new", help="write a dealer's round draft from the round template")
    d.add_argument("dealer_id")
    d.add_argument("--round", type=int, choices=schema.ROUNDS)
    d.add_argument("--vehicle", metavar="ID", default="", help=VEHICLE_HELP)
    d.add_argument("--reply-to", type=int, metavar="ID", help="mail message id of the message being answered")
    d = ds.add_parser("show", help="print a draft")
    d.add_argument("path")
    d.add_argument("--json", action="store_true")
    d = ds.add_parser("set", help="change tracking fields or status")
    d.add_argument("path")
    d.add_argument("fields", nargs="+", metavar="key=value")
    d = ds.add_parser("args", help="JSON fields for a mail tool's draft command")
    d.add_argument("path")
    p.set_defaults(func=cmd_drafts)

    for name, func, text in (
        ("list", cmd_list, "list rows"),
        ("add", cmd_add, "add a row from key=value fields"),
        ("set", cmd_set, "change fields of a row"),
        ("delete", cmd_delete, "delete a row"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("table", choices=list(TABLES))
        if name in ("set", "delete"):
            p.add_argument("id")
        if name in ("add", "set"):
            p.add_argument("fields", nargs="*", metavar="key=value")
        if name == "list":
            p.add_argument("--json", action="store_true")
        p.set_defaults(func=func)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ValidationError as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 2
    except WorkspaceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyError as exc:
        print(f"error: not found: {exc}", file=sys.stderr)
        return 1
