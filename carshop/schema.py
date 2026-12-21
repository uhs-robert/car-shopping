"""Table definitions, allowed values and row validation shared by the CLI and the server."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

MONEY = "money"
INT = "int"
DATE = "date"
TEXT = "text"
CHOICE = "choice"
YESNO = "yesno"
LIST = "list"
REF_DEALER = "ref_dealer"
REF_VEHICLE = "ref_vehicle"

INCENTIVES = ("loyalty", "conquest", "military", "first_responder", "graduate", "finance_rebates")
PAYMENT_METHODS = ("cash", "outside_loan", "dealer_financing")
MSRP_SOURCES = ("sticker", "quoted", "unknown")
ROUNDS = (1, 2, 3, 4)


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
                _f("days_on_lot", INT),
                _f("mail_id"),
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
            ),
            storage="config",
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
    "rounds": {"current": 1, "due_1": "", "due_2": "", "due_3": "", "due_4": ""},
}

_MONEY_RE = re.compile(r"^-?\d+(\.\d+)?$")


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
    if (
        table_name == "dealers"
        and clean["form_url"]
        and not clean["form_url"].lower().startswith(("http://", "https://"))
    ):
        errors.append("form_url must start with http:// or https://")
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
    if kind == INT and value != "":
        number = int(value)
        if (section, key) == ("rounds", "current") and number not in ROUNDS:
            raise ValidationError(["rounds.current must be 1, 2, 3 or 4"])
        return number
    return value
