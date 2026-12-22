"""Email, web-form and phone-script drafts as Markdown files with front matter, grouped by channel:
<workspace>/drafts/round-N/{emails,phone,website}/*.md. Files placed directly in round-N/ (older
workspaces) are still read.

The email keys map one-to-one onto a mail tool's draft command, so an agent can pass them on
unchanged. This module never calls a mail program.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from carshop import draft as draft_context_module
from carshop.schema import ROUNDS, ValidationError
from carshop.workspace import Workspace, _atomic_write

STATUSES = ("draft", "approved", "saved", "sent")
NO_RECIPIENT = "an email draft needs a to address or a reply_to message id"
EMAIL_KEYS = ("to", "cc", "from", "subject", "reply_to", "markdown")
TRACKING_KEYS = ("round", "dealer_id", "dealer", "contact", "reply_to_date", "status")
# Phone-script files carry only round, kind and status; email keys are edited in the file, not by the tool.
SETTABLE_KEYS = TRACKING_KEYS
MAX_SUBJECT = 998
DRAFTS_DIR = "drafts"
CHANNEL_DIRS = ("emails", "phone", "website")
EMAIL_DIR = "emails"
KINDS = ("email", "phone_script", "web_form")
WEB_FORM_KEYS = ("vehicle", "vin", "form_url")
BODY_COPY_DIR = ".body"

_ADDRESS = re.compile(r"^(?:[^<>@,\"]*<)?[^\s<>@,\"]+@[^\s<>@,\"]+\.[^\s<>@,\"]+>?$")
_HTTP_URL = re.compile(r"^https?://[^\s<>\"]+$", re.IGNORECASE)
_INT = re.compile(r"^-?\d+$")
_PLAIN_VALUE = re.compile(r"^[A-Za-z0-9_.@/ -]+$")
_KEY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):(.*)$")


# --- front matter reader and writer ------------------------------------------


def _split_text(text: str) -> tuple[list[str], str]:
    """Return (front matter lines, body exactly as stored). Raises ValidationError without a header."""
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        raise ValidationError(["draft must start with a --- front matter line"])
    for index in range(1, len(lines)):
        if lines[index].rstrip() == "---":
            return lines[1:index], "\n".join(lines[index + 1 :])
    raise ValidationError(["front matter is not closed by a --- line"])


def _unquote(raw: str):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise ValidationError([f"bad quoted string: {raw}"]) from None
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return None


def _split_flow_items(inner: str) -> list[str]:
    """Split on commas that are outside quotes."""
    items, current, quote = [], "", ""
    for char in inner:
        if quote:
            current += char
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
            current += char
        elif char == ",":
            items.append(current)
            current = ""
        else:
            current += char
    items.append(current)
    return [i.strip() for i in items if i.strip()]


def _parse_scalar(raw: str):
    raw = raw.strip()
    quoted = _unquote(raw)
    if quoted is not None:
        return quoted
    if raw == "":
        return ""
    if raw.startswith("[") and raw.endswith("]"):
        return [_parse_scalar(item) for item in _split_flow_items(raw[1:-1])]
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    if _INT.match(raw):
        return int(raw)
    return raw


def parse_front_matter(lines: list[str]) -> dict:
    front: dict = {}
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _KEY_LINE.match(line)
        if not match:
            raise ValidationError([f"cannot read front matter line: {line!r}"])
        front[match.group(1)] = _parse_scalar(match.group(2))
    return front


def format_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(format_value(v) for v in value) + "]"
    text = str(value)
    if text == "" or (
        _PLAIN_VALUE.match(text) and text.lower() not in ("true", "false") and not _INT.match(text)
    ):
        return text
    return json.dumps(text, ensure_ascii=False)


# --- the draft record ----------------------------------------------------------


@dataclass
class Draft:
    path: Path
    relative: str
    front: dict
    body: str

    @property
    def kind(self) -> str:
        kind = self.front.get("kind")
        return kind if kind in ("phone_script", "web_form") else "email"

    @property
    def is_phone_script(self) -> bool:
        return self.kind == "phone_script"


def drafts_dir(ws: Workspace) -> Path:
    return ws.path / DRAFTS_DIR


def read_draft(ws: Workspace, relative: str) -> Draft:
    """Read one draft by its path under the drafts folder, e.g. round-1/01-harbor-kia.md."""
    root = drafts_dir(ws).resolve()
    path = (root / relative).resolve()
    if root not in path.parents or path.suffix != ".md" or not path.is_file():
        raise KeyError(relative)
    lines, body = _split_text(path.read_text(encoding="utf-8"))
    return Draft(path, path.relative_to(root).as_posix(), parse_front_matter(lines), body)


def _draft_paths(ws: Workspace) -> list[Path]:
    root = drafts_dir(ws)
    if not root.is_dir():
        return []
    patterns = ["round-*/*.md", *(f"round-*/{channel}/*.md" for channel in CHANNEL_DIRS)]
    return sorted({p for pattern in patterns for p in root.glob(pattern) if p.is_file()})


def _resolve_dealer_id(front: dict, dealers: list[dict]) -> str:
    """Match by dealer_id, else by dealer name (case-insensitive); empty when neither matches."""
    dealer_id = str(front.get("dealer_id") or "")
    if dealer_id and any(d["id"] == dealer_id for d in dealers):
        return dealer_id
    name = str(front.get("dealer") or "").strip().lower()
    if name:
        for d in dealers:
            if d["name"].strip().lower() == name:
                return d["id"]
    return ""


def validate_front_matter(front: dict) -> list[str]:
    errors: list[str] = []
    if front.get("status") not in STATUSES:
        errors.append(f"status must be one of {', '.join(STATUSES)}, got {front.get('status')!r}")
    if front.get("round") not in ROUNDS:
        errors.append(f"round must be 1, 2, 3 or 4, got {front.get('round')!r}")
    if front.get("kind") == "phone_script":
        return errors
    if front.get("kind") == "web_form":
        url = front.get("form_url", "")
        if not isinstance(url, str) or not _HTTP_URL.match(url):
            errors.append(f"form_url must be an http or https link, got {url!r}")
        return errors
    for key in ("to", "cc"):
        value = front.get(key, [])
        if not isinstance(value, list):
            errors.append(f"{key} must be a list like [a@example.com]")
            continue
        errors += [f"{key} entry is not an address: {v!r}" for v in value if not _ADDRESS.match(str(v))]
    if not front.get("to") and front.get("reply_to", "") == "":
        errors.append(NO_RECIPIENT)
    sender = front.get("from", "")
    if not isinstance(sender, str) or not _ADDRESS.match(sender):
        errors.append(f"from is not an address: {sender!r}")
    subject = front.get("subject", "")
    if not isinstance(subject, str) or not subject.strip():
        errors.append("subject must not be empty")
    elif len(subject) >= MAX_SUBJECT or "\n" in subject:
        errors.append(f"subject must be a single line under {MAX_SUBJECT} characters")
    reply_to = front.get("reply_to", "")
    if reply_to != "" and (not isinstance(reply_to, int) or isinstance(reply_to, bool)):
        errors.append(f"reply_to must be a mail message id (integer) or empty, got {reply_to!r}")
    if "markdown" in front and not isinstance(front["markdown"], bool):
        errors.append("markdown must be true or false")
    return errors


def draft_summary(ws_dealers: list[dict], item: Draft, with_body: bool = False) -> dict:
    front = item.front
    summary = {
        "path": item.relative,
        "kind": item.kind,
        "round": front.get("round"),
        "dealer_id": _resolve_dealer_id(front, ws_dealers),
        "dealer": front.get("dealer", ""),
        "contact": front.get("contact", ""),
        "status": front.get("status", ""),
        "subject": front.get("subject", ""),
        "to": front.get("to", []),
        "reply_to": front.get("reply_to", ""),
        "vehicle": front.get("vehicle", ""),
        "vin": front.get("vin", ""),
        "form_url": front.get("form_url", ""),
        "errors": validate_front_matter(front),
    }
    if with_body:
        summary["front"] = front
        summary["body"] = item.body
    return summary


def list_drafts(
    ws: Workspace,
    round_number: int | None = None,
    dealer_id: str = "",
    status: str = "",
    with_body: bool = False,
) -> list[dict]:
    dealers = ws.read_table("dealers")
    found = []
    for path in _draft_paths(ws):
        try:
            item = read_draft(ws, path.relative_to(drafts_dir(ws)).as_posix())
            summary = draft_summary(dealers, item, with_body)
        except ValidationError as exc:
            found.append(
                {"path": path.relative_to(drafts_dir(ws)).as_posix(), "errors": exc.errors, "status": ""}
            )
            continue
        if round_number is not None and summary["round"] != round_number:
            continue
        if dealer_id and summary["dealer_id"] != dealer_id:
            continue
        if status and summary["status"] != status:
            continue
        found.append(summary)
    return found


def show_draft(ws: Workspace, relative: str) -> dict:
    return draft_summary(ws.read_table("dealers"), read_draft(ws, relative), with_body=True)


# --- change tracking fields in place -------------------------------------------


def update_draft(ws: Workspace, relative: str, changes: dict) -> dict:
    """Change tracking keys and status. Only the changed front matter lines are touched; the
    body and every other line are written back byte for byte."""
    unknown = [k for k in changes if k not in SETTABLE_KEYS]
    if unknown:
        raise ValidationError([f"cannot set {', '.join(unknown)}; allowed: {', '.join(SETTABLE_KEYS)}"])
    item = read_draft(ws, relative)
    typed = {k: (int(v) if k == "round" and _INT.match(str(v)) else v) for k, v in changes.items()}
    errors = validate_front_matter({**item.front, **typed})
    if errors:
        raise ValidationError(errors)
    all_lines = item.path.read_text(encoding="utf-8").split("\n")
    closing = next(i for i in range(1, len(all_lines)) if all_lines[i].rstrip() == "---")
    # A key repeated in the header is rewritten on every line, since the parser keeps the last one.
    new_header, pending, written = [], dict(typed), set()
    for line in all_lines[1:closing]:
        match = _KEY_LINE.match(line)
        if match and match.group(1) in pending:
            key = match.group(1)
            written.add(key)
            new_header.append(f"{key}: {format_value(pending[key])}".rstrip())
        else:
            new_header.append(line)
    new_header += [f"{key}: {format_value(value)}" for key, value in pending.items() if key not in written]
    text = "\n".join([all_lines[0], *new_header, *all_lines[closing:]])
    _atomic_write(item.path, text)
    return show_draft(ws, relative)


# --- create ----------------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "dealer"


def new_draft(
    ws: Workspace,
    dealer_id: str,
    round_number: int | None = None,
    reply_to: int | None = None,
    today: date | str | None = None,
    vehicle_id: str = "",
) -> dict:
    """Create round N's draft for a dealer from the filled round template, status draft."""
    context = draft_context_module.draft_context(ws, dealer_id, round_number, today, vehicle_id)
    current = context["round"]
    dealer = context["dealer"]
    # A sent draft does not block the next one: the extra round after a walkout sends a second
    # round 2 counter to dealers that already got one.
    for existing in list_drafts(ws, current, dealer_id):
        if existing.get("kind") == "email" and existing.get("status") != "sent":
            problem = f"{dealer_id} already has a round {current} draft: {existing['path']}"
            quoted_cars = {o["vehicle_id"] for o in context["offers"] if o["otd_kind"] == "itemized"}
            if current == 2 and len(quoted_cars - {""}) > 1:
                problem += (
                    ". Only one can wait at a time, also when it is about another car: send that one, run "
                    f"`carshop drafts set {existing['path']} status=sent`, then write the next"
                )
            raise ValidationError([problem])
    if current == 2 and context["step"] == "ask_itemized" and "their_otd" not in context["values"]:
        raise ValidationError(
            [
                f"{dealer_id} has no itemized price without add-ons to "
                "counter or confirm, and no lower written total to itemize; ask for one first (--round 1 has the request)"
            ]
        )
    values = context["values"]
    subject, body = _split_subject(context["draft"])
    if not subject:
        subject = f"{values['vehicle']} out-the-door price".strip()
    front = {
        "to": [dealer["email"]] if dealer["email"] and reply_to is None else [],
        "cc": [],
        "from": values["from_email"],
        "subject": subject,
        "reply_to": reply_to if reply_to is not None else "",
        "markdown": False,
        "round": current,
        "dealer_id": dealer_id,
        "dealer": dealer["name"],
        "contact": context["contact"],
        "reply_to_date": "",
        "status": "draft",
    }
    # A web-form or phone dealer has no email, so its new draft starts without a recipient; the
    # listing keeps flagging it until the owner adds one.
    errors = [e for e in validate_front_matter(front) if e != NO_RECIPIENT]
    if errors:
        raise ValidationError(errors)
    round_dir = drafts_dir(ws) / f"round-{current}" / EMAIL_DIR
    round_dir.mkdir(parents=True, exist_ok=True)
    number = len(list(round_dir.glob("*.md"))) + 1
    while (path := round_dir / f"{number:02d}-{_slug(dealer['name'])}.md").exists():
        number += 1
    lines = [f"{key}: {format_value(front[key])}".rstrip() for key in (*EMAIL_KEYS, *TRACKING_KEYS)]
    _atomic_write(path, "---\n" + "\n".join(lines) + "\n---\n\n" + body.strip("\n") + "\n")
    return {
        **show_draft(ws, path.relative_to(drafts_dir(ws)).as_posix()),
        "warnings": context["warnings"],
    }


def _split_subject(filled: str) -> tuple[str, str]:
    """Round templates open with a 'Subject: ...' line; it becomes the subject, not the body."""
    first, _, rest = filled.partition("\n")
    if first.startswith("Subject:"):
        return first[len("Subject:") :].strip(), rest
    return "", filled


# --- arguments for a mail tool -----------------------------------------------------


def draft_args(ws: Workspace, relative: str) -> dict:
    """The fields a mail tool's draft command takes. The body goes to a body-only copy, because
    the draft file itself starts with front matter that must not end up in the email."""
    item = read_draft(ws, relative)
    if item.kind != "email":
        raise ValidationError([f"a {item.kind.replace('_', ' ')} is not an email draft"])
    errors = validate_front_matter(item.front)
    if errors:
        raise ValidationError(errors)
    front = item.front
    body_copy = drafts_dir(ws) / BODY_COPY_DIR / (item.relative.replace("/", "-")[:-3] + ".txt")
    body_copy.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(body_copy, item.body.strip("\n") + "\n")
    return {
        "to": front.get("to", []),
        "cc": front.get("cc", []),
        "from": front["from"],
        "subject": front["subject"],
        "reply_to": front.get("reply_to") if front.get("reply_to", "") != "" else None,
        "markdown": front.get("markdown", False),
        "body_path": str(body_copy),
    }
