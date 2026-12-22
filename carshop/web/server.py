"""Localhost JSON API and static dashboard. Every write is validated by the core, never here.

Bound to 127.0.0.1 only; phone access is expected through `tailscale serve`, which proxies to
this loopback port. No auth is built in, so every request must carry an allowed Host (against
DNS rebinding) and writes must be application/json from the server's own origin or no origin
(against cross-site writes).
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from carshop import analysis, cars, draft, drafts, export, pictures, schema
from carshop.schema import TABLES, ValidationError
from carshop.workspace import Workspace

HOST = "127.0.0.1"
STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 1_000_000
WRITE_LOCK = threading.Lock()
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
ALLOWED_HOSTS_ENV = "CARSHOP_ALLOWED_HOSTS"
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
# The per-dealer pages (/visit/<dealer id>, /brief/<dealer id>) are static; the page reads the id from its URL.
PAGES_BY_DEALER = {"visit": "visit.html", "brief": "brief.html"}
PICTURE_CONTENT_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
PICTURE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'",
    # The browser asks every time, since the same address can later name other bytes.
    "Cache-Control": "no-cache",
}


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


def allowed_hosts() -> set[str]:
    """Loopback names plus the comma-separated host names in CARSHOP_ALLOWED_HOSTS (a tailnet name)."""
    extra = os.environ.get(ALLOWED_HOSTS_ENV, "").split(",")
    return {*LOOPBACK_HOSTS, *(h.strip().lower() for h in extra if h.strip())}


def _host_name(netloc: str) -> str:
    """The host part of a Host header or Origin netloc, without port or IPv6 brackets."""
    netloc = netloc.strip().lower()
    if netloc.startswith("["):
        return netloc[1:].partition("]")[0]
    return netloc.partition(":")[0]


def check_request_origin(method: str, host: str, origin: str | None, hosts: set[str]) -> Response | None:
    """A 403 response when the Host is not allowed or a write comes from another origin."""
    if _host_name(host) not in hosts:
        return _error(403, "host not allowed; set CARSHOP_ALLOWED_HOSTS for another host name")
    if (
        method in WRITE_METHODS
        and origin is not None
        and urlsplit(origin).netloc.lower() != host.strip().lower()
    ):
        return _error(403, "cross-origin write refused")
    return None


def _json(payload, status: int = 200) -> Response:
    return Response(status, json.dumps(payload).encode("utf-8"))


def _error(status: int, *messages: str) -> Response:
    return _json({"errors": list(messages)}, status)


def _require_table(name: str) -> None:
    if name not in TABLES:
        raise KeyError(name)


def _require_row(ws: Workspace, table: str, row_id: str) -> None:
    if not any(r["id"] == row_id for r in ws.read_table(table)):
        raise KeyError(f"{table}/{row_id}")


def _require_object(body) -> dict:
    if not isinstance(body, dict):
        raise ValidationError(["request body must be a JSON object"])
    return body


def _update_config(ws: Workspace, body: dict) -> dict:
    """Body maps "section.key" to a value. Validate all first so a bad key changes nothing."""
    for dotted, raw in body.items():
        section, _, key = dotted.partition(".")
        schema.validate_config_value(section, key, raw)
    for dotted, raw in body.items():
        ws.set_setting(dotted, raw)
    return ws.read_config()


def _owner_fact(ws: Workspace, body: dict) -> dict:
    """A correction typed in the dashboard: {vin or vehicle_id, name, value}; empty removes it."""
    value = body.get("value")
    written, _ = ws.set_specs(
        # 0 and false are answers; only a missing or empty value clears.
        {str(body.get("name", "")): "" if value is None else str(value)},
        "owner",
        vin=str(body.get("vin") or ""),
        vehicle_id=str(body.get("vehicle_id") or ""),
    )
    return {"written": written}


def _schema_payload() -> dict:
    """Field metadata so the browser can build forms; the server still validates every write."""
    tables = {
        name: {
            "columns": [
                {"name": f.name, "kind": f.kind, "choices": list(f.choices), "required": f.required}
                for f in table.fields
            ]
        }
        for name, table in TABLES.items()
    }
    config = {
        section: {key: {"kind": kind, "choices": list(choices)} for key, (kind, choices) in keys.items()}
        for section, keys in schema.CONFIG_FIELDS.items()
    }
    return {"tables": tables, "config": config, "incentives": list(schema.INCENTIVES)}


def _round_arg(query: dict) -> int | None:
    raw = query.get("round", [""])[0]
    if raw == "":
        return None
    if raw not in tuple(str(n) for n in schema.ROUNDS):
        raise ValidationError(["round must be 1, 2, 3 or 4"])
    return int(raw)


def _csv_export(ws: Workspace) -> Response:
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "carshop-export.zip"
        export.export_csv(ws, target)
        data = target.read_bytes()
    return Response(
        200,
        data,
        "application/zip",
        {"Content-Disposition": 'attachment; filename="carshop-export.zip"'},
    )


def _static(path: str) -> Response:
    relative = "index.html" if path in ("", "/") else path.lstrip("/")
    target = (STATIC_DIR / relative).resolve()
    if STATIC_DIR not in target.parents or not target.is_file():
        return _error(404, "not found")
    content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if content_type.startswith("text/") or content_type.endswith(("javascript", "json")):
        content_type += "; charset=utf-8"
    return Response(200, target.read_bytes(), content_type, {"Cache-Control": "no-cache"})


def _picture(ws: Workspace, picture_id: str) -> Response:
    """The request only picks a row; the path comes from the table, through pictures.stored_file."""
    row = next((r for r in ws.read_table("pictures") if r["id"] == picture_id), None)
    picture = pictures.read_picture(ws, row) if row else None
    if picture is None:
        return _error(404, "not found")
    data, extension = picture
    etag = f'"{hashlib.sha256(data).hexdigest()}"'
    return Response(200, data, PICTURE_CONTENT_TYPES[extension], {**PICTURE_HEADERS, "ETag": etag})


def _revalidate(response: Response, if_none_match: str) -> Response:
    """A bodyless 304 when the browser already holds what is about to be sent."""
    etag = response.headers.get("ETag")
    if response.status != 200 or etag is None:
        return response
    # Taking only the quoted part drops any W/, which gives the weak comparison this header uses.
    if if_none_match.strip() != "*" and etag not in re.findall(r'"[^"]*"', if_none_match):
        return response
    return Response(304, headers=response.headers)


def _route_api(ws: Workspace, method: str, parts: list[str], query: dict, body) -> Response:
    head = parts[0] if parts else ""
    if method == "GET":
        if parts == ["state"]:
            # Both read the car records, so no save may land between them.
            with WRITE_LOCK:
                return _json(cars.with_cars(ws, analysis.build_state(ws)))
        if parts == ["config"]:
            return _json(ws.read_config())
        if parts == ["schema"]:
            return _json(_schema_payload())
        if parts == ["tactics"]:
            return _json(export.load_tactics_data())
        if parts == ["export.zip"]:
            return _csv_export(ws)
        if len(parts) == 2 and head == "brief":
            return _json(export.visit_brief(ws, parts[1]))
        if len(parts) == 2 and head == "draft":
            _require_row(ws, "dealers", parts[1])
            return _json(draft.draft_context(ws, parts[1], _round_arg(query)))
    if parts == ["config"] and method in ("PUT", "PATCH"):
        return _json(_update_config(ws, _require_object(body)))
    if head == "line-items" and len(parts) == 2 and method == "POST":
        paperwork = _require_object(body).get("paperwork")
        if not isinstance(paperwork, list):
            raise ValidationError(["paperwork must be a list of {category, label, amount}"])
        try:
            return _json(analysis.check_line_items_for_offer(ws, parts[1], paperwork))
        except ValidationError:
            raise
        except ValueError as exc:
            raise ValidationError([str(exc)]) from None
    if head == "verdict" and len(parts) == 2 and method == "POST":
        words = export.load_tactics_data()["visit_lines"]
        try:
            return _json(analysis.visit_decision(ws, parts[1], _require_object(body), words))
        except ValidationError:
            raise
        except (TypeError, ValueError) as exc:
            raise ValidationError([str(exc)]) from None
    if head == "spec-facts" and method == "POST":
        return _json(_owner_fact(ws, _require_object(body)))
    if head == "cars" and len(parts) == 2 and method in ("PATCH", "PUT"):
        return _json(ws.save_car(parts[1], _require_object(body)))
    if head == "drafts":
        return _route_drafts(ws, method, parts, query, body)
    if head in TABLES:
        return _route_table(ws, method, parts, body)
    raise KeyError("/".join(parts))


def _route_drafts(ws: Workspace, method: str, parts: list[str], query: dict, body) -> Response:
    if len(parts) == 1 and method == "GET":
        round_number = _round_arg(query)
        status = query.get("status", [""])[0]
        if status and status not in drafts.STATUSES:
            raise ValidationError([f"status must be one of {', '.join(drafts.STATUSES)}"])
        return _json(
            drafts.list_drafts(
                ws, round_number, query.get("dealer", [""])[0], status, with_body=query.get("body") == ["1"]
            )
        )
    if len(parts) == 1 and method == "POST":
        fields = _require_object(body)
        dealer_id = str(fields.get("dealer_id", ""))
        _require_row(ws, "dealers", dealer_id)
        round_number, reply_to = fields.get("round"), fields.get("reply_to")
        if round_number not in (None, "", *schema.ROUNDS):
            raise ValidationError(["round must be 1, 2, 3 or 4"])
        if reply_to not in (None, "") and not (isinstance(reply_to, int) and not isinstance(reply_to, bool)):
            raise ValidationError(["reply_to must be a mail message id (integer)"])
        return _json(
            drafts.new_draft(ws, dealer_id, round_number or None, reply_to if reply_to != "" else None), 201
        )
    relative = "/".join(parts[1:])
    if len(parts) in (3, 4) and method == "GET":
        return _json(drafts.show_draft(ws, relative))
    if len(parts) in (3, 4) and method in ("PATCH", "PUT"):
        return _json(drafts.update_draft(ws, relative, _require_object(body)))
    return _error(405, "method not allowed")


def _route_table(ws: Workspace, method: str, parts: list[str], body) -> Response:
    table = parts[0]
    _require_table(table)
    if len(parts) == 1 and method == "GET":
        return _json(ws.read_table(table))
    if len(parts) == 1 and method == "POST":
        return _json(ws.add_row(table, _require_object(body)), 201)
    if len(parts) == 2 and method == "GET":
        _require_row(ws, table, parts[1])
        return _json(next(r for r in ws.read_table(table) if r["id"] == parts[1]))
    if len(parts) == 2 and method in ("PATCH", "PUT"):
        _require_row(ws, table, parts[1])
        return _json(ws.update_row(table, parts[1], _require_object(body)))
    if len(parts) == 2 and method == "DELETE":
        _require_row(ws, table, parts[1])
        ws.delete_row(table, parts[1])
        return _json({"deleted": parts[1]})
    return _error(405, "method not allowed")


def dispatch(
    ws: Workspace, method: str, raw_path: str, body_bytes: bytes = b"", content_type: str = ""
) -> Response:
    """Handle one request. Kept free of socket code so tests call it directly."""
    url = urlsplit(raw_path)
    path = unquote(url.path)
    query = parse_qs(url.query)
    try:
        if not path.startswith("/api/"):
            if method != "GET":
                return _error(405, "method not allowed")
            parts = [p for p in path.split("/") if p]
            if len(parts) == 2 and parts[0] in PAGES_BY_DEALER:
                return _static(PAGES_BY_DEALER[parts[0]])
            if len(parts) == 2 and parts[0] == "pictures":
                return _picture(ws, parts[1])
            return _static(path)
        parts = [p for p in path[len("/api/") :].split("/") if p]
        body = None
        if method in ("POST", "PUT", "PATCH"):
            if content_type.partition(";")[0].strip().lower() != "application/json":
                return _error(415, "send JSON with Content-Type: application/json")
            try:
                body = json.loads(body_bytes.decode("utf-8") or "null")
            except (UnicodeDecodeError, json.JSONDecodeError):
                return _error(400, "request body is not valid JSON")
        if method == "GET":
            return _route_api(ws, method, parts, query, body)
        with WRITE_LOCK:
            return _route_api(ws, method, parts, query, body)
    except ValidationError as exc:
        return _error(400, *exc.errors)
    except KeyError as exc:
        return _error(404, f"not found: {exc.args[0] if exc.args else ''}")
    except (OSError, ValueError) as exc:
        # An unexpected failure becomes a JSON error instead of a dropped connection.
        # An OSError's full text names the file by its path, so only its reason is sent.
        reason = getattr(exc, "strerror", None) or exc
        return _error(500, f"server error: {reason}")


def make_handler(ws: Workspace):
    class Handler(BaseHTTPRequestHandler):
        server_version = "carshop"

        def _handle(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            refusal = check_request_origin(
                self.command, self.headers.get("Host", ""), self.headers.get("Origin"), allowed_hosts()
            )
            if refusal:
                response = refusal
            elif length < 0:
                response = _error(400, "Content-Length must be a non-negative integer")
            elif length > MAX_BODY_BYTES:
                response = _error(413, "request body too large")
            else:
                data = self.rfile.read(length) if length else b""
                response = dispatch(ws, self.command, self.path, data, self.headers.get("Content-Type", ""))
            if self.command == "GET":
                response = _revalidate(response, ",".join(self.headers.get_all("If-None-Match", [])))
            self.send_response(response.status)
            if response.status != 304:
                self.send_header("Content-Type", response.content_type)
                self.send_header("Content-Length", str(len(response.body)))
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(response.body)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

        def log_message(self, format, *args):  # noqa: A002
            pass

    return Handler


class DashboardServer(ThreadingHTTPServer):
    # Each picture takes its own connection, and past the default queue of 5 a burst stalls for a second.
    request_queue_size = 64


def make_server(ws: Workspace, port: int = 8765) -> ThreadingHTTPServer:
    return DashboardServer((HOST, port), make_handler(ws))


def serve(ws: Workspace, port: int = 8765) -> None:
    server = make_server(ws, port)
    print(f"carshop dashboard on http://{HOST}:{server.server_address[1]}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
