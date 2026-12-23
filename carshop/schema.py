"""Table definitions, allowed values and row validation shared by the CLI and the server."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

MONEY = "money"
INT = "int"
DATE = "date"
TEXT = "text"
CHOICE = "choice"
YESNO = "yesno"
LIST = "list"
REF_DEALER = "ref_dealer"
REF_VEHICLE = "ref_vehicle"
VIN = "vin"

INCENTIVES = ("loyalty", "conquest", "military", "first_responder", "graduate", "finance_rebates")
PAYMENT_METHODS = ("cash", "outside_loan", "dealer_financing")
# What a message was for. Empty means nobody recorded it.
MESSAGE_PURPOSES = ("price_request", "counter", "confirm", "other")
MSRP_SOURCES = ("sticker", "quoted", "unknown")
ROUNDS = (1, 2, 3, 4)
AVAILABILITY = ("for_sale", "in_transit", "not_listed", "sold")
INTEREST = ("favorite", "ruled_out")
# Weakest first: a fact is only replaced by one from the same source or a later one.
SPEC_SOURCES = ("brochure", "magazine", "listing", "dealer", "sticker", "agency", "owner")
# The value of a model-wide fact that differs from car to car, so no car may inherit it.
VARIES = "varies"
# A maker's photo must never pass for the actual car, so a car and a model take different views.
CAR_PICTURE_VIEWS = ("listing",)
MODEL_PICTURE_VIEWS = ("exterior", "interior")
PICTURE_VIEWS = MODEL_PICTURE_VIEWS + CAR_PICTURE_VIEWS
PICTURE_TYPES = ("jpg", "png", "webp")
MAX_PICTURE_BYTES = 5 * 1024 * 1024
# Per car or per model.
MAX_PICTURES = 8
# Only the tool names picture files, so anything else in the table could point outside the folder.
PICTURE_FILE_RE = re.compile(rf"p[1-9][0-9]*\.({'|'.join(PICTURE_TYPES)})")
MAX_SPEC_TEXT = 200
# The specs compared between cars, in the order shown. Adding one here needs no code change.
SPECS: dict[str, dict] = {
    spec["key"]: spec
    for spec in json.loads((Path(__file__).resolve().parent / "data" / "specs.json").read_text("utf-8"))
}


class ValidationError(ValueError):
    """Raised with every problem found in one row, not just the first."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class Field:
    name: str
    kind: str = TEXT
    choices: tuple[str, ...] = ()
    required: bool = False


@dataclass(frozen=True)
class Table:
    name: str
    id_prefix: str
    fields: tuple[Field, ...]
    storage: str = "csv"  # "config" tables live in config.toml as [[name]]

    @property
    def columns(self) -> list[str]:
        return [f.name for f in self.fields]


def _f(name, kind=TEXT, choices=(), required=False):
    return Field(name, kind, tuple(choices), required)


TABLES: dict[str, Table] = {
    t.name: t
    for t in (
        Table(
            "dealers",
            "d",
            (
                _f("id", required=True),
                _f("name", required=True),
                _f("city"),
                _f("contact_method", CHOICE, ("form", "email", "phone")),
                _f("form_url"),
                _f("email"),
                _f("phone"),
                _f("contacts"),
                _f(
                    "status",
                    CHOICE,
                    ("new", "contacted", "replied", "no_response", "declined", "active", "won"),
                ),
                _f("incentives_asked", LIST),
                _f("incentives_offered", LIST),
                _f("hold_until", DATE),
                _f("notes"),
            ),
        ),
        Table(
            "offers",
            "o",
            (
                _f("id", required=True),
                _f("dealer_id", REF_DEALER, required=True),
                _f("vehicle_id", REF_VEHICLE),
                _f("round", INT),
                _f("date", DATE),
                _f("vin"),
                _f("msrp", MONEY),
                _f("msrp_source", CHOICE, MSRP_SOURCES),
                _f("advertised_price", MONEY),
                _f("sale_price", MONEY),
                _f("tax", MONEY),
                _f("fees", LIST),
                _f("incentives", LIST),
                _f("add_ons", LIST),
                _f("otd", MONEY),
                _f("otd_kind", CHOICE, ("itemized", "estimate", "advertised")),
                _f("buyers_order", YESNO),
                _f("payment_method", CHOICE, PAYMENT_METHODS),
                _f("apr", MONEY),
                _f("term_months", INT),
                _f("prepayment_penalty", YESNO),
                _f("min_financed", MONEY),
                _f("payoff_after_months", INT),
                _f("days_on_lot", INT),
                _f("mail_id"),
                _f("expiry", DATE),
                _f("notes"),
            ),
        ),
        Table(
            "trade_offers",
            "t",
            (
                _f("id", required=True),
                _f("kind", CHOICE, ("dealer", "instant", "private"), required=True),
                _f("source", required=True),
                _f("dealer_id", REF_DEALER),
                _f("amount", MONEY, required=True),
                _f("date", DATE),
                _f("expiry", DATE),
                _f("notes"),
            ),
        ),
        Table(
            "messages",
            "m",
            (
                _f("id", required=True),
                _f("dealer_id", REF_DEALER, required=True),
                _f("date", DATE),
                _f("direction", CHOICE, ("in", "out"), required=True),
                _f("channel", CHOICE, ("form", "email", "phone", "visit")),
                _f("round", INT),
                _f("purpose", CHOICE, MESSAGE_PURPOSES),
                _f("subject"),
                _f("summary"),
                _f("mail_id"),
            ),
        ),
        Table(
            "tasks",
            "k",
            (
                _f("id", required=True),
                _f("dealer_id", REF_DEALER),
                _f("title", required=True),
                _f("due", DATE),
                _f("status", CHOICE, ("open", "done")),
                _f("round", INT),
            ),
        ),
        Table(
            "vehicles",
            "v",
            (
                _f("id", required=True),
                _f("year", INT),
                _f("make", required=True),
                _f("model", required=True),
                _f("trim"),
                _f("rank", INT),
                _f("target_otd", MONEY),
                _f("walk_away_otd", MONEY),
                _f("base_msrp", MONEY),
                _f("pros", LIST),
                _f("cons", LIST),
                _f("drive_notes"),
            ),
            storage="config",
        ),
        Table(
            "cars",
            "",  # the id is the VIN, so none is ever assigned
            (
                _f("id", VIN, required=True),
                _f("vehicle_id", REF_VEHICLE),
                _f("dealer_id", REF_DEALER),
                _f("listing_url"),
                _f("availability", CHOICE, AVAILABILITY),
                _f("checked_on", DATE),
                _f("interest", CHOICE, INTEREST),
                _f("pros", LIST),
                _f("cons", LIST),
                _f("drive_notes"),
                _f("notes"),
            ),
        ),
        Table(
            "specs",
            "s",
            (
                _f("id", required=True),
                _f("vehicle_id", REF_VEHICLE),
                _f("vin", VIN),
                _f("name", required=True),
                _f("value", required=True),
                _f("source", CHOICE, SPEC_SOURCES, required=True),
                _f("source_url"),
                _f("checked_on", DATE),
                _f("note"),
            ),
        ),
        Table(
            "pictures",
            "p",
            (
                _f("id", required=True),
                _f("vehicle_id", REF_VEHICLE),
                _f("vin", VIN),
                _f("view", CHOICE, PICTURE_VIEWS, required=True),
                _f("file", required=True),
                _f("source_url"),
                _f("credit"),
                _f("saved_on", DATE),
            ),
        ),
    )
}

# section -> key -> (kind, choices). Lists are stored as TOML arrays.
CONFIG_FIELDS: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {
    "buyer": {
        "first_name": (TEXT, ()),
        "home_zip": (TEXT, ()),
        "search_radius_minutes": (INT, ()),
        "deadline": (DATE, ()),
        "from_email": (TEXT, ()),
        "current_vehicle": (TEXT, ()),
    },
    "preferences": {
        "payment_methods": (LIST, PAYMENT_METHODS),
        "exclude_add_ons": (YESNO, ()),
    },
    # Private to the buyer: nothing a salesperson can see may carry these or a figure made from them.
    "payment_plan": {
        "down_payment": (MONEY, ()),
        "payoff_months": (INT, ()),
    },
    "rounds": {
        "current": (INT, ()),
        "due_1": (DATE, ()),
        "due_2": (DATE, ()),
        "due_3": (DATE, ()),
        "due_4": (DATE, ()),
    },
}

DEFAULT_CONFIG = {
    "buyer": {
        "first_name": "",
        "home_zip": "",
        "search_radius_minutes": 120,
        "deadline": "",
        "from_email": "",
        "current_vehicle": "",
    },
    "preferences": {"payment_methods": list(PAYMENT_METHODS), "exclude_add_ons": "yes"},
    "payment_plan": {"down_payment": "", "payoff_months": ""},
    "rounds": {"current": 1, "due_1": "", "due_2": "", "due_3": "", "due_4": ""},
}

_MONEY_RE = re.compile(r"^-?\d+(\.\d+)?$")


def normalize_vin(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(raw or "").upper())


def car_id(raw: str) -> str:
    """The car a VIN field names, or "" when it names none. Every VIN has digits, so "TBD" or "n/a"
    on two offers never turns them into one car."""
    vin = normalize_vin(raw)
    return vin if any(c.isdigit() for c in vin) else ""


def is_web_url(value: str) -> bool:
    return value.lower().startswith(("http://", "https://"))


def split_list(value: str) -> list[str]:
    return [part.strip() for part in value.split(";") if part.strip()]


def normalize_money(raw: str) -> str:
    cleaned = raw.replace("$", "").replace(",", "").strip()
    if not _MONEY_RE.match(cleaned):
        raise ValueError(f"not a number: {raw!r}")
    text = f"{round(float(cleaned), 2):.2f}"
    return text[:-3] if text.endswith(".00") else text


def _check_value(label: str, kind: str, choices: tuple[str, ...], raw: str) -> str:
    """Return the normalized value or raise ValueError with a one-line reason."""
    if raw == "":
        return ""
    if kind == MONEY:
        return normalize_money(raw)
    if kind == INT:
        if not re.match(r"^-?\d+$", raw):
            raise ValueError(f"{label} must be a whole number, got {raw!r}")
        return str(int(raw))
    if kind == DATE:
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            raise ValueError(f"{label} must be a date like 2026-01-31, got {raw!r}") from None
    if kind == CHOICE and raw not in choices:
        raise ValueError(f"{label} must be one of {', '.join(choices)}, got {raw!r}")
    if kind == YESNO:
        lowered = raw.lower()
        if lowered in ("yes", "y", "true", "1"):
            return "yes"
        if lowered in ("no", "n", "false", "0"):
            return "no"
        raise ValueError(f"{label} must be yes or no, got {raw!r}")
    if kind == LIST:
        return "; ".join(split_list(raw))
    if kind == VIN:
        if not car_id(raw):
            raise ValueError(f"{label} must be a VIN, got {raw!r}")
        return car_id(raw)
    return raw.strip()


def validate_row(
    table_name: str,
    row: dict,
    dealer_ids: set[str] | None = None,
    vehicle_ids: set[str] | None = None,
) -> dict[str, str]:
    """Return the row with every column present and normalized, or raise ValidationError.

    Reference checks run only for the id sets passed in.
    """
    table = TABLES.get(table_name)
    if table is None:
        raise ValidationError([f"unknown table {table_name!r}"])
    errors: list[str] = []
    unknown = sorted(set(row) - set(table.columns))
    if unknown:
        errors.append(f"unknown fields for {table_name}: {', '.join(unknown)}")
    clean: dict[str, str] = {}
    for field in table.fields:
        raw = row.get(field.name, "")
        raw = "" if raw is None else str(raw).strip()
        if field.required and raw == "":
            errors.append(f"{field.name} is required")
            clean[field.name] = ""
            continue
        try:
            if field.kind == REF_DEALER:
                value = raw
                if raw and dealer_ids is not None and raw not in dealer_ids:
                    errors.append(f"{field.name} {raw!r} is not a known dealer")
            elif field.kind == REF_VEHICLE:
                value = raw
                if raw and vehicle_ids is not None and raw not in vehicle_ids:
                    errors.append(f"{field.name} {raw!r} is not a known vehicle")
            else:
                value = _check_value(field.name, field.kind, field.choices, raw)
        except ValueError as exc:
            errors.append(str(exc))
            value = raw
        clean[field.name] = value
    if table_name == "offers":
        _check_offer_fields(clean, errors)
    for name in ("form_url", "listing_url", "source_url"):
        if clean.get(name) and not is_web_url(clean[name]):
            errors.append(f"{name} must start with http:// or https://")
    if table_name == "specs":
        _check_spec_fields(clean, errors)
    if table_name == "pictures":
        _check_picture_fields(clean, errors)
    if table_name == "offers" and clean["msrp_source"] == "":
        clean["msrp_source"] = "unknown"
    if table_name == "tasks" and clean["status"] == "":
        clean["status"] = "open"
    round_text = str(clean.get("round", ""))
    if round_text.lstrip("-").isdigit() and int(round_text) not in ROUNDS:
        errors.append("round must be 1, 2, 3 or 4")
    if errors:
        raise ValidationError(errors)
    return clean


def _check_offer_fields(clean: dict[str, str], errors: list[str]) -> None:
    for name in ("fees", "incentives", "add_ons"):
        for item in split_list(clean[name]):
            label, _, amount = item.rpartition(":")
            if not label.strip():
                errors.append(f"{name} entries must look like 'Label:amount', got {item!r}")
                continue
            try:
                normalize_money(amount)
            except ValueError:
                errors.append(f"{name} entry {item!r} needs a numeric amount after the colon")
    for name in ("min_financed", "payoff_after_months"):
        if clean[name].startswith("-"):
            errors.append(f"{name} cannot be negative")


def _check_picture_fields(clean: dict[str, str], errors: list[str]) -> None:
    view = clean["view"]
    if bool(clean["vehicle_id"]) == bool(clean["vin"]):
        errors.append("a picture is of one model (vehicle_id) or one car (vin): set exactly one")
    elif view in PICTURE_VIEWS:
        subject, allowed = (
            ("a car (vin)", CAR_PICTURE_VIEWS)
            if clean["vin"]
            else ("a model (vehicle_id)", MODEL_PICTURE_VIEWS)
        )
        if view not in allowed:
            errors.append(f"{subject} takes {' or '.join(allowed)} pictures, not {view}")
    if clean["file"] and not PICTURE_FILE_RE.fullmatch(clean["file"]):
        errors.append(f"file must be a name the tool made, like p1.jpg, got {clean['file']!r}")
    clean["credit"] = " ".join(clean["credit"].split())
    if len(clean["credit"]) > MAX_SPEC_TEXT:
        errors.append(f"credit must be at most {MAX_SPEC_TEXT} characters")
    if not (clean["source_url"] or clean["credit"]):
        errors.append("a picture must show its source: give a page address or a credit")


def _check_spec_fields(clean: dict[str, str], errors: list[str]) -> None:
    if bool(clean["vehicle_id"]) == bool(clean["vin"]):
        errors.append("a spec is about one model (vehicle_id) or one car (vin): set exactly one")
    name, value = clean["name"], clean["value"]
    clean["note"] = " ".join(clean["note"].split())
    if len(clean["note"]) > MAX_SPEC_TEXT:
        errors.append(f"note must be at most {MAX_SPEC_TEXT} characters")
    if name and name not in SPECS:
        errors.append(f"unknown spec {name!r}; specs: {', '.join(SPECS)}")
        return
    if not name:
        return
    if clean["vehicle_id"] and SPECS[name].get("car_only"):
        errors.append(f"{name} differs from car to car, so record it on a car (vin)")
    if not value:
        return
    if value.lower() == VARIES:
        if not clean["vehicle_id"]:
            errors.append(f"only a model can say {name} {VARIES}; leave a car's unknown value out")
        clean["value"] = VARIES
        return
    try:
        clean["value"] = _spec_value(SPECS[name], value)
    except ValueError as exc:
        errors.append(str(exc))


def _spec_value(spec: dict, raw: str) -> str:
    name, kind = spec["key"], spec["kind"]
    if raw.lower() in ("unknown", "?", "n/a"):
        raise ValueError(f"{name}: leave an unknown value out instead of recording {raw!r}")
    if kind == "yesno":
        return _check_value(name, YESNO, (), raw)
    if kind == "choice":
        match = next((c for c in spec["choices"] if c.lower() == raw.lower()), None)
        if match is None:
            raise ValueError(f"{name} must be one of {', '.join(spec['choices'])}, got {raw!r}")
        return match
    if kind == "number":
        number = raw.replace(",", "").lower().removesuffix(spec.get("unit", "").lower()).strip()
        if not re.match(r"^\d+(\.\d+)?$", number):
            raise ValueError(f"{name} must be a number, got {raw!r}")
        return number
    text = " ".join(raw.split())
    if len(text) > MAX_SPEC_TEXT:
        raise ValueError(f"{name} must be at most {MAX_SPEC_TEXT} characters")
    return text


def validate_config_value(section: str, key: str, raw) -> object:
    """Return the typed value to store in config.toml for one setting."""
    spec = CONFIG_FIELDS.get(section, {}).get(key)
    if spec is None:
        raise ValidationError([f"unknown setting {section}.{key}"])
    kind, choices = spec
    if kind == LIST:
        items = raw if isinstance(raw, list) else [p.strip() for p in str(raw).split(",")]
        items = [str(i).strip() for i in items if str(i).strip()]
        bad = [i for i in items if i not in choices]
        if bad:
            raise ValidationError([f"{key} allows only {', '.join(choices)}; got {', '.join(bad)}"])
        return items
    text = "" if raw is None else str(raw).strip()
    try:
        value = _check_value(f"{section}.{key}", kind, choices, text)
    except ValueError as exc:
        raise ValidationError([str(exc)]) from None
    if section == "payment_plan" and value.startswith("-"):
        raise ValidationError([f"{section}.{key} cannot be negative"])
    if kind == INT and value != "":
        number = int(value)
        if (section, key) == ("rounds", "current") and number not in ROUNDS:
            raise ValidationError(["rounds.current must be 1, 2, 3 or 4"])
        return number
    return value
