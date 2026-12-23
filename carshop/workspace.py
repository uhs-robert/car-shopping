"""Workspace storage: CSV tables, the TOML config, and round templates."""

from __future__ import annotations

import contextlib
import csv
import json
import os
import re
import shutil
import tomllib
from datetime import date, datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

from carshop import schema
from carshop.schema import TABLES, ValidationError

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_WORKSPACE = REPO_ROOT / "examples" / "workspace"
DEFAULT_TEMPLATES = Path(__file__).resolve().parent / "data" / "templates"
CONFIRM_TEMPLATE = "round-2-confirm"
ITEMIZE_TEMPLATE = "round-2-itemize"
NO_PRICE_TEMPLATE = "round-4-no-price"
WEB_FORM_TEMPLATE = "web-form"
EXTRA_TEMPLATES = (CONFIRM_TEMPLATE, ITEMIZE_TEMPLATE, NO_PRICE_TEMPLATE, WEB_FORM_TEMPLATE)
ENV_VAR = "CARSHOP_WORKSPACE"


class WorkspaceError(Exception):
    """A workspace problem the CLI should print without a traceback."""


def resolve_workspace_path(flag: str | None = None) -> Path:
    """Workspace location: --workspace flag, then CARSHOP_WORKSPACE, then ./workspace in the repo."""
    if flag:
        return Path(flag).expanduser()
    if os.environ.get(ENV_VAR):
        return Path(os.environ[ENV_VAR]).expanduser()
    return REPO_ROOT / "workspace"


# --- TOML writer -----------------------------------------------------------
# Python only reads TOML, so this writes the config's fixed shape: sections of
# scalars and string lists, plus arrays of tables. Comments are not preserved.


def _toml_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_scalar(v) for v in value) + "]"
    # JSON leaves DEL bare and TOML rejects it, which would make the whole config unreadable.
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def dumps_toml(data: dict) -> str:
    lines: list[str] = []
    top = {k: v for k, v in data.items() if not isinstance(v, dict) and not _is_table_list(v)}
    for key, value in top.items():
        lines.append(f"{_toml_key(key)} = {_toml_scalar(value)}")
    for key, value in data.items():
        if isinstance(value, dict):
            lines.append("")
            lines.append(f"[{_toml_key(key)}]")
            for sub_key, sub_value in value.items():
                lines.append(f"{_toml_key(sub_key)} = {_toml_scalar(sub_value)}")
        elif _is_table_list(value):
            for item in value:
                lines.append("")
                lines.append(f"[[{_toml_key(key)}]]")
                for sub_key, sub_value in item.items():
                    lines.append(f"{_toml_key(sub_key)} = {_toml_scalar(sub_value)}")
    return "\n".join(lines).strip() + "\n"


def _is_table_list(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)


def _plain(value):
    """Turn TOML dates into ISO strings so the rest of the code sees one date type."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


# --- Workspace -------------------------------------------------------------


class Workspace:
    """One purchase: config.toml, one CSV per table, and templates/round-N.md."""

    def __init__(self, path: Path | str):
        self.path = Path(path)

    # config
    @property
    def config_path(self) -> Path:
        return self.path / "config.toml"

    def exists(self) -> bool:
        return self.config_path.is_file()

    def require(self) -> Workspace:
        if not self.exists():
            raise WorkspaceError(f"no workspace at {self.path}; run `carshop init` first")
        return self

    def read_config(self) -> dict:
        """Config with defaults filled in for any missing section or key."""
        raw = {}
        if self.config_path.is_file():
            with self.config_path.open("rb") as handle:
                raw = _plain(tomllib.load(handle))
        config: dict = {}
        for section, defaults in schema.DEFAULT_CONFIG.items():
            config[section] = {**defaults, **raw.get(section, {})}
        config["vehicles"] = raw.get("vehicles", [])
        return config

    def write_config(self, config: dict) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.config_path, dumps_toml(config))

    def get_setting(self, dotted: str):
        section, _, key = dotted.partition(".")
        config = self.read_config()
        if key not in config.get(section, {}) or section == "vehicles":
            raise ValidationError([f"unknown setting {dotted}"])
        return config[section][key]

    def set_setting(self, dotted: str, raw) -> object:
        section, _, key = dotted.partition(".")
        value = schema.validate_config_value(section, key, raw)
        config = self.read_config()
        config[section][key] = value
        self.write_config(config)
        return value

    # pictures
    @property
    def pictures_dir(self) -> Path:
        return self.path / "pictures"

    @contextlib.contextmanager
    def pictures_lock(self):
        """Hold while changing pictures.csv or the folder: the CLI and the dashboard are separate
        processes, so the server's thread lock does not cover them. No-op without fcntl."""
        with (self.path / ".pictures.lock").open("a") as handle:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    # tables
    def table_path(self, table: str) -> Path:
        return self.path / f"{table}.csv"

    def read_table(self, table: str) -> list[dict[str, str]]:
        spec = _table_spec(table)
        if spec.storage == "config":
            rows = self.read_config().get(table, [])
            return [{c: _cell(row.get(c, "")) for c in spec.columns} for row in rows]
        path = self.table_path(table)
        if not path.is_file():
            return []
        with path.open(newline="", encoding="utf-8") as handle:
            return [{c: (row.get(c) or "") for c in spec.columns} for row in csv.DictReader(handle)]

    def write_table(self, table: str, rows: list[dict[str, str]]) -> None:
        spec = _table_spec(table)
        self.path.mkdir(parents=True, exist_ok=True)
        if spec.storage == "config":
            config = self.read_config()
            config[table] = [_typed_vehicle(r) for r in rows]
            self.write_config(config)
            return
        tmp = self.table_path(table).with_suffix(".csv.tmp")
        with tmp.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=spec.columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        tmp.replace(self.table_path(table))

    # row operations: every write goes through schema.validate_row
    def _ref_ids(self) -> tuple[set[str], set[str]]:
        dealers = {r["id"] for r in self.read_table("dealers")}
        vehicles = {r["id"] for r in self.read_table("vehicles")}
        return dealers, vehicles

    def next_id(self, table: str, hint: str = "") -> str:
        spec = _table_spec(table)
        existing = {r["id"] for r in self.read_table(table)}
        slug = re.sub(r"[^a-z0-9]+", "-", hint.lower()).strip("-")
        if slug and slug not in existing:
            return slug
        number = 1
        while f"{spec.id_prefix}{number}" in existing:
            number += 1
        return f"{spec.id_prefix}{number}"

    def add_row(self, table: str, fields: dict) -> dict[str, str]:
        _table_spec(table)
        if table == "pictures":
            raise ValidationError(["add a picture with `pictures add`, which stores its file too"])
        fields = dict(fields)
        if _table_spec(table).id_prefix and not str(fields.get("id", "")).strip():
            hint = str(fields.get("name", "")) if table in ("dealers",) else ""
            fields["id"] = self.next_id(table, hint)
        dealers, vehicles = self._ref_ids()
        row = schema.validate_row(table, fields, dealers, vehicles)
        rows = self.read_table(table)
        if any(_row_key(table, r["id"]) == row["id"] for r in rows):
            raise ValidationError([f"{table} already has id {row['id']!r}"])
        if table == "specs":
            _require_one_fact(rows, row)
        rows.append(row)
        self.write_table(table, rows)
        return row

    def update_row(self, table: str, row_id: str, changes: dict) -> dict[str, str]:
        _table_spec(table)
        lock = self.pictures_lock() if table == "pictures" else contextlib.nullcontext()
        with lock:
            return self._update_row(table, row_id, changes)

    def _update_row(self, table: str, row_id: str, changes: dict) -> dict[str, str]:
        rows = self.read_table(table)
        row_id = _row_key(table, row_id)
        for index, current in enumerate(rows):
            if _row_key(table, current["id"]) == row_id:
                merged = {**current, **changes, "id": row_id}
                dealers, vehicles = self._ref_ids()
                rows[index] = schema.validate_row(table, merged, dealers, vehicles)
                if table == "pictures" and any(
                    rows[index][c] != current[c] for c in ("vehicle_id", "vin", "file", "saved_on")
                ):
                    raise ValidationError(["only a picture's view, source_url and credit can change"])
                if table == "specs":
                    _require_one_fact(rows[:index] + rows[index + 1 :], rows[index])
                    # A note describes the value it was written for.
                    if rows[index]["value"] != current["value"] and "note" not in changes:
                        rows[index]["note"] = ""
                self.write_table(table, rows)
                return rows[index]
        raise ValidationError([f"{table} has no id {row_id!r}"])

    def delete_row(self, table: str, row_id: str) -> None:
        _table_spec(table)
        if table == "pictures":
            raise ValidationError(["remove a picture with `pictures remove`, which deletes its file too"])
        # So that no picture of the model is added between the check for one and the delete.
        lock = self.pictures_lock() if table == "vehicles" else contextlib.nullcontext()
        with lock:
            self._delete_row(table, row_id)

    def _delete_row(self, table: str, row_id: str) -> None:
        rows = self.read_table(table)
        row_id = _row_key(table, row_id)
        kept = [r for r in rows if _row_key(table, r["id"]) != row_id]
        if len(kept) == len(rows):
            raise ValidationError([f"{table} has no id {row_id!r}"])
        if table == "dealers":
            for dependent in ("offers", "messages", "tasks", "trade_offers", "cars"):
                if any(r["dealer_id"] == row_id for r in self.read_table(dependent)):
                    raise ValidationError([f"dealer {row_id!r} still has {dependent}; delete those first"])
        if table == "vehicles":
            for dependent in ("offers", "cars", "specs", "pictures"):
                if any(r["vehicle_id"] == row_id for r in self.read_table(dependent)):
                    raise ValidationError([f"vehicle {row_id!r} still has {dependent}; delete those first"])
        self.write_table(table, kept)

    # cars and specs
    def save_car(self, vin: str, changes: dict, today: date | None = None) -> dict[str, str]:
        """Change one car, adding its row on the first save: a car known only from offers has none."""
        key = schema.car_id(vin)
        rows = self.read_table("cars")
        current = next((r for r in rows if schema.car_id(r["id"]) == key), None)
        changes = {k: v for k, v in changes.items() if k != "id"}
        before = current or {}
        if "availability" in changes:
            availability = str(changes["availability"] or "")
            checked = str(changes.get("checked_on") or "")
            if not availability:
                changes["checked_on"] = ""
            # A form sends back the old date with a new status, and that date vouched for the old one.
            elif availability != before.get("availability", "") and checked in ("", before.get("checked_on")):
                changes["checked_on"] = (today or date.today()).isoformat()
        if current:
            return self.update_row("cars", key, changes)
        return self.add_row("cars", {**changes, "id": vin})

    def set_specs(
        self,
        values: dict[str, str],
        source: str,
        vin: str = "",
        vehicle_id: str = "",
        source_url: str = "",
        checked_on: str = "",
        note: str = "",
        today: date | None = None,
    ) -> tuple[list[dict], list[str]]:
        """Record facts about one car or model from one source. Returns (rows written, skip notes).

        A fact from a stronger source stays (the owner's above all), so filling from a listing cannot
        undo a correction. An empty value removes a fact, which only the owner may do. Nothing is
        written unless every value is valid.
        """
        vin_key = schema.car_id(vin) if vin else ""
        # Rows are stored stripped, so an unstripped id would miss the fact it is meant to replace.
        vehicle_id = vehicle_id.strip()
        if vin and not vin_key:
            raise ValidationError([f"vin must be a VIN, got {vin!r}"])
        rows = self.read_table("specs")
        dealers, vehicles = self._ref_ids()
        checked_on = checked_on or (today or date.today()).isoformat()
        taken = {r["id"] for r in rows}
        number = 1
        written, skipped, errors = [], [], []
        for name, value in values.items():
            old = next((r for r in rows if r["name"] == name and _subject(r) == (vin_key, vehicle_id)), None)
            if str(value).strip() == "":
                if source != "owner":
                    errors.append(f"{name}: leave an unknown value out; only the owner removes a fact")
                elif old:
                    rows.remove(old)
                # A removal skips validate_row, so a typo here would otherwise pass as done.
                elif name not in schema.SPECS:
                    errors.append(f"unknown spec {name!r}; specs: {', '.join(schema.SPECS)}")
                elif vehicle_id and vehicle_id not in vehicles:
                    errors.append(f"vehicle_id {vehicle_id!r} is not a known vehicle")
                continue
            while f"s{number}" in taken:
                number += 1
            fact = {
                "id": old["id"] if old else f"s{number}",
                "vehicle_id": vehicle_id,
                "vin": vin_key,
                "name": name,
                "value": value,
                "source": source,
                "source_url": source_url,
                "checked_on": checked_on,
                "note": note,
            }
            try:
                row = schema.validate_row("specs", fact, dealers, vehicles)
            except ValidationError as exc:
                errors += exc.errors
                continue
            if old and _source_rank(old["source"]) > _source_rank(row["source"]):
                skipped.append(f"{name}: kept {old['value']!r} from {old['source']}")
                continue
            if old:
                rows[rows.index(old)] = row
            else:
                taken.add(row["id"])
                rows.append(row)
            written.append(row)
        if errors:
            raise ValidationError(errors)
        self.write_table("specs", rows)
        return written, skipped

    def rename_car(self, old: str, new: str) -> str:
        """Correct a mistyped VIN on the car, its specs, offers and pictures together."""
        old_key, new_key = schema.car_id(old), schema.car_id(new)
        if not old_key or not new_key:
            raise ValidationError(["give the old and the new VIN"])
        with self.pictures_lock():
            return self._rename_car(old_key, new_key)

    def _rename_car(self, old_key: str, new_key: str) -> str:
        tables, columns = ("cars", "specs", "offers", "pictures"), ("id", "vin", "vin", "vin")
        cars, specs, offers, pictures = (self.read_table(t) for t in tables)
        matches_by_table = [
            [r for r in rows if schema.car_id(r[column]) == old_key]
            for rows, column in zip((cars, specs, offers, pictures), columns, strict=True)
        ]
        if not any(matches_by_table):
            raise ValidationError([f"no car has VIN {old_key}"])
        if old_key != new_key:
            old_cars, old_specs = matches_by_table[0], matches_by_table[1]
            new_cars = [r for r in cars if schema.car_id(r["id"]) == new_key]
            new_names = {r["name"] for r in specs if schema.car_id(r["vin"]) == new_key}
            # Only what both VINs hold collides. A rename that stopped between two files leaves each
            # table under one VIN, so running it again is never refused.
            clashes = sorted(new_names & {r["name"] for r in old_specs})
            if any(map(_has_saved_data, old_cars)) and any(map(_has_saved_data, new_cars)):
                clashes.insert(0, "car notes")
            old_pictures = len(matches_by_table[3])
            new_pictures = sum(schema.car_id(r["vin"]) == new_key for r in pictures)
            if old_pictures and new_pictures and old_pictures + new_pictures > schema.MAX_PICTURES:
                clashes.append(f"pictures (more than {schema.MAX_PICTURES} together)")
            if clashes:
                raise ValidationError(
                    [
                        f"{old_key} and {new_key} both have their own {', '.join(clashes)}; "
                        f"move what you want to keep onto {new_key}, then rename again"
                    ]
                )
            if old_cars and new_cars:
                blank = old_cars if not any(map(_has_saved_data, old_cars)) else new_cars
                cars = [r for r in cars if r not in blank]
        for matches, column in zip(matches_by_table, columns, strict=True):
            for row in matches:
                row[column] = new_key
        for table, rows, matches in zip(
            tables, (cars, specs, offers, pictures), matches_by_table, strict=True
        ):
            if matches:
                self.write_table(table, rows)
        return new_key

    # templates
    def template_path(self, name: int | str) -> Path:
        """`name` is a round number or one of EXTRA_TEMPLATES."""
        return self.path / "templates" / _template_file(name)

    def read_template(self, name: int | str) -> str:
        path = self.template_path(name)
        if path.is_file():
            return path.read_text(encoding="utf-8")
        fallback = DEFAULT_TEMPLATES / _template_file(name)
        return fallback.read_text(encoding="utf-8") if fallback.is_file() else ""

    # creation
    def init(self, sample: bool = False) -> None:
        if self.exists():
            raise WorkspaceError(f"workspace already exists at {self.path}")
        self.path.mkdir(parents=True, exist_ok=True)
        if sample:
            if not SAMPLE_WORKSPACE.is_dir():
                raise WorkspaceError(f"sample workspace missing at {SAMPLE_WORKSPACE}")
            shutil.copytree(SAMPLE_WORKSPACE, self.path, dirs_exist_ok=True)
            self._copy_default_templates()
            return
        self.write_config(self.read_config())
        for name in TABLES:
            if TABLES[name].storage == "csv":
                self.write_table(name, [])
        self._copy_default_templates()

    def _copy_default_templates(self) -> None:
        """Templates always come from carshop/data/templates, never from sample copies."""
        (self.path / "templates").mkdir(exist_ok=True)
        for name in (*schema.ROUNDS, *EXTRA_TEMPLATES):
            source = DEFAULT_TEMPLATES / _template_file(name)
            if source.is_file():
                shutil.copyfile(source, self.template_path(name))


def _template_file(name: int | str) -> str:
    return f"round-{name}.md" if isinstance(name, int) else f"{name}.md"


def _table_spec(table: str) -> schema.Table:
    if table not in TABLES:
        raise ValidationError([f"unknown table {table!r}; tables: {', '.join(TABLES)}"])
    return TABLES[table]


def _row_key(table: str, row_id: str) -> str:
    """Car ids are VINs, typed in any case and with spaces."""
    return schema.car_id(row_id) if table == "cars" else row_id


def _has_saved_data(car_row: dict) -> bool:
    return any(value for column, value in car_row.items() if column != "id")


def _subject(spec_row: dict) -> tuple[str, str]:
    return schema.car_id(spec_row["vin"]), spec_row["vehicle_id"]


def _require_one_fact(others: list[dict], row: dict) -> None:
    if any(r["name"] == row["name"] and _subject(r) == _subject(row) for r in others):
        raise ValidationError([f"{row['name']} is already recorded there; change that row instead"])


def _source_rank(source: str) -> int:
    return schema.SPEC_SOURCES.index(source) if source in schema.SPEC_SOURCES else -1


def _cell(value) -> str:
    return "" if value is None else str(value)


def _typed_vehicle(row: dict) -> dict:
    """Vehicles are stored in TOML with numbers as numbers and empty fields omitted."""
    typed: dict = {}
    for field in TABLES["vehicles"].fields:
        raw = row.get(field.name, "")
        if raw == "":
            continue
        if field.kind == schema.INT:
            typed[field.name] = int(raw)
        elif field.kind == schema.MONEY:
            typed[field.name] = float(raw)
        else:
            typed[field.name] = raw
    return typed
