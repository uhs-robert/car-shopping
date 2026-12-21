"""Workspace storage: CSV tables, the TOML config, and round templates."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import tomllib
from datetime import date, datetime
from pathlib import Path

from carshop import schema
from carshop.schema import TABLES, ValidationError

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_WORKSPACE = REPO_ROOT / "examples" / "workspace"
DEFAULT_TEMPLATES = Path(__file__).resolve().parent / "data" / "templates"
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
    return json.dumps(str(value), ensure_ascii=False)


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
        fields = dict(fields)
        if not str(fields.get("id", "")).strip():
            hint = str(fields.get("name", "")) if table in ("dealers",) else ""
            fields["id"] = self.next_id(table, hint)
        dealers, vehicles = self._ref_ids()
        row = schema.validate_row(table, fields, dealers, vehicles)
        rows = self.read_table(table)
        if any(r["id"] == row["id"] for r in rows):
            raise ValidationError([f"{table} already has id {row['id']!r}"])
        rows.append(row)
        self.write_table(table, rows)
        return row

    def update_row(self, table: str, row_id: str, changes: dict) -> dict[str, str]:
        _table_spec(table)
        rows = self.read_table(table)
        for index, current in enumerate(rows):
            if current["id"] == row_id:
                merged = {**current, **changes, "id": row_id}
                dealers, vehicles = self._ref_ids()
                rows[index] = schema.validate_row(table, merged, dealers, vehicles)
                self.write_table(table, rows)
                return rows[index]
        raise ValidationError([f"{table} has no id {row_id!r}"])

    def delete_row(self, table: str, row_id: str) -> None:
        _table_spec(table)
        rows = self.read_table(table)
        kept = [r for r in rows if r["id"] != row_id]
        if len(kept) == len(rows):
            raise ValidationError([f"{table} has no id {row_id!r}"])
        if table == "dealers":
            for dependent in ("offers", "messages", "tasks", "trade_offers"):
                if any(r["dealer_id"] == row_id for r in self.read_table(dependent)):
                    raise ValidationError([f"dealer {row_id!r} still has {dependent}; delete those first"])
        if table == "vehicles" and any(r["vehicle_id"] == row_id for r in self.read_table("offers")):
            raise ValidationError([f"vehicle {row_id!r} still has offers; delete those first"])
        self.write_table(table, kept)

    # templates
    def template_path(self, round_number: int) -> Path:
        return self.path / "templates" / f"round-{round_number}.md"

    def read_template(self, round_number: int) -> str:
        path = self.template_path(round_number)
        if path.is_file():
            return path.read_text(encoding="utf-8")
        fallback = DEFAULT_TEMPLATES / f"round-{round_number}.md"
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
        """Round templates always come from carshop/data/templates, never from sample copies."""
        (self.path / "templates").mkdir(exist_ok=True)
        for number in schema.ROUNDS:
            source = DEFAULT_TEMPLATES / f"round-{number}.md"
            if source.is_file():
                shutil.copyfile(source, self.template_path(number))


def _table_spec(table: str) -> schema.Table:
    if table not in TABLES:
        raise ValidationError([f"unknown table {table!r}; tables: {', '.join(TABLES)}"])
    return TABLES[table]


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
