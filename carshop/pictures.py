"""Picture files in `<workspace>/pictures/` and their rows in pictures.csv.

A row must never point at nothing, so a file is on disk before its row is saved, and a row is gone
before its file is deleted. The worst a crash leaves is a file no row names.
"""

from __future__ import annotations

import contextlib
import errno
import http.client
import ipaddress
import os
import re
import socket
import ssl
import stat
import threading
import time
import zlib
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from carshop import schema
from carshop.schema import ValidationError
from carshop.workspace import Workspace

# The highest number ever used, so a removed id never comes back: a browser that cached the old
# picture would show it under the new record.
LAST_ID_FILE = ".last_id"
_NUMBERED = re.compile(r"p([0-9]+)(\..*)?")

# Addresses to download come from listing text, which anyone can write.
_PORTS = (80, 443)
_GLOBAL_IPV6 = ipaddress.ip_network("2000::/3")
_MAX_REDIRECTS = 3
_SOCKET_SECONDS = 10
_DOWNLOAD_SECONDS = 30
_USER_AGENT = "carshop"
_BY_HAND = "Save the picture by hand in your browser and add it with --file."


def add_picture(
    ws: Workspace,
    source: Path | str,
    view: str,
    vin: str = "",
    vehicle_id: str = "",
    source_url: str = "",
    credit: str = "",
    today: date | None = None,
) -> dict[str, str]:
    """Copy `source` into the workspace and record it. The file's content decides its type."""
    data = _read_source(Path(source).expanduser())
    extension = image_type(data)
    if extension is None:
        raise ValidationError([f"{source} is not a complete JPEG, PNG or WebP picture"])
    return _store(ws, data, extension, view, vin, vehicle_id, source_url, credit, today)


def add_picture_from_url(
    ws: Workspace,
    url: str,
    view: str,
    vin: str = "",
    vehicle_id: str = "",
    source_url: str = "",
    credit: str = "",
    today: date | None = None,
) -> dict[str, str]:
    """Download the picture at `url` and record it, with `url` as its source when no page is given."""
    _split_address(url)
    source_url = source_url.strip() or url
    # A mistake should not contact the site. _store checks again under the lock; the number and
    # extension here only stand in for the ones it will choose.
    _new_row(ws, ws.read_table("pictures"), 1, "jpg", view, vin, vehicle_id, source_url, credit, today)
    data = _download(url)
    extension = image_type(data)
    if extension is None:
        raise ValidationError(
            [f"the address did not return a complete JPEG, PNG or WebP picture. {_BY_HAND}"]
        )
    return _store(ws, data, extension, view, vin, vehicle_id, source_url, credit, today)


def _store(
    ws: Workspace,
    data: bytes,
    extension: str,
    view: str,
    vin: str,
    vehicle_id: str,
    source_url: str,
    credit: str,
    today: date | None,
) -> dict[str, str]:
    folder = ws.pictures_dir
    with ws.pictures_lock():
        if folder.is_symlink():
            raise ValidationError([f"{folder} is a symlink; pictures need a real folder"])
        rows = ws.read_table("pictures")
        number = _highest_number(ws, rows) + 1
        row = _new_row(ws, rows, number, extension, view, vin, vehicle_id, source_url, credit, today)
        folder.mkdir(exist_ok=True)
        _write_durably(folder / LAST_ID_FILE, str(number).encode())
        _write_durably(folder / row["file"], data)
        ws.write_table("pictures", [*rows, row])
    return row


def _new_row(
    ws: Workspace,
    rows: list[dict],
    number: int,
    extension: str,
    view: str,
    vin: str,
    vehicle_id: str,
    source_url: str,
    credit: str,
    today: date | None,
) -> dict[str, str]:
    """The record for one more picture, or ValidationError if `rows` cannot take it."""
    row = schema.validate_row(
        "pictures",
        {
            "id": f"p{number}",
            "vehicle_id": vehicle_id,
            "vin": vin,
            "view": view,
            "file": f"p{number}.{extension}",
            "source_url": source_url,
            "credit": credit,
            "saved_on": (today or date.today()).isoformat(),
        },
        vehicle_ids={v["id"] for v in ws.read_table("vehicles")},
    )
    subject = _subject(row)
    if sum(_subject(r) == subject for r in rows) >= schema.MAX_PICTURES:
        raise ValidationError(
            [f"already {schema.MAX_PICTURES} pictures there; remove one before adding another"]
        )
    return row


def remove_picture(ws: Workspace, picture_id: str) -> tuple[dict[str, str], str]:
    """Delete one picture. Returns its row, and a warning when a file was left behind."""
    with ws.pictures_lock():
        rows = ws.read_table("pictures")
        row = next((r for r in rows if r["id"] == picture_id), None)
        if row is None:
            raise ValidationError([f"pictures has no id {picture_id!r}"])
        kept = [r for r in rows if r is not row]
        folder, name = ws.pictures_dir, row["file"]
        # Recorded before the row goes, since hand-written and sample rows have no counter yet.
        if not folder.is_symlink():
            folder.mkdir(exist_ok=True)
            _write_durably(folder / LAST_ID_FILE, str(_highest_number(ws, rows)).encode())
        ws.write_table("pictures", kept)
        if any(r["file"] == name for r in kept):
            return row, ""
        if folder.is_symlink() or not schema.PICTURE_FILE_RE.fullmatch(name):
            return row, f"left {name!r} alone: it is not a file the tool made in {folder}"
        # The row's removal must reach the disk before the file's does.
        _sync(ws.table_path("pictures"))
        _sync(ws.path)
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError as exc:
            return row, f"could not delete {folder / name}: {exc}"
    return row, ""


def stored_file(ws: Workspace, row: dict) -> Path | None:
    """The row's file, or None unless it is a regular file the tool named, directly in the folder.
    pictures.csv can be edited by hand, so nothing should open a path built from it any other way."""
    folder, name = ws.pictures_dir, row["file"]
    if folder.is_symlink() or not schema.PICTURE_FILE_RE.fullmatch(name):
        return None
    path = folder / name
    return path if path.is_file() and not path.is_symlink() else None


def read_picture(ws: Workspace, row: dict) -> tuple[bytes, str] | None:
    """The row's picture and its type as image_type names it, both from the bytes on disk now.
    None when there is no file to use or it is not a picture within the size limit."""
    path = stored_file(ws, row)
    if path is None:
        return None
    try:
        # Refuses a symlink swapped in since the check above, and caps the read.
        data = _read_source(path)
    except ValidationError:
        return None
    extension = image_type(data)
    return None if extension is None else (data, extension)


def list_pictures(ws: Workspace, vin: str = "", vehicle_id: str = "") -> list[dict]:
    """Rows, optionally of one car or model, each with `missing` set when its file cannot be used."""
    rows = ws.read_table("pictures")
    if vin:
        rows = [r for r in rows if schema.car_id(r["vin"]) == schema.car_id(vin)]
    if vehicle_id:
        rows = [r for r in rows if r["vehicle_id"] == vehicle_id]
    return [{**r, "missing": stored_file(ws, r) is None} for r in rows]


def image_type(data: bytes) -> str | None:
    """The extension for a whole JPEG, PNG or WebP picture, else None. This walks the container
    to its end, which catches a cut-off file; it does not decode the pixels."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png" if _complete_png(data) else None
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg" if _complete_jpeg(data) else None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp" if _complete_webp(data) else None
    return None


def _complete_png(data: bytes) -> bool:
    position, kinds = 8, []
    while position + 12 <= len(data):
        length = int.from_bytes(data[position : position + 4], "big")
        end = position + 12 + length
        checksum = zlib.crc32(data[position + 4 : end - 4]).to_bytes(4, "big")
        if end > len(data) or checksum != data[end - 4 : end]:
            return False
        kinds.append(data[position + 4 : position + 8])
        if kinds[-1] == b"IEND":
            return kinds[0] == b"IHDR" and b"IDAT" in kinds
        position = end
    return False


def _complete_jpeg(data: bytes) -> bool:
    """Segments are skipped by their length, so the end marker of an embedded thumbnail does not
    count. Bytes after the end are allowed, since phones and cameras append them."""
    position, scanned = 2, False
    # Within compressed data, FF is followed by 00 or a restart marker; anything else ends it.
    next_marker = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")
    while position + 2 <= len(data) and data[position] == 0xFF:
        marker = data[position + 1]
        if marker == 0xD9:
            return scanned
        if marker == 0xFF:
            position += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            position += 2
            continue
        length = int.from_bytes(data[position + 2 : position + 4], "big")
        if length < 2:
            return False
        position += 2 + length
        if marker == 0xDA:
            found = next_marker.search(data, position)
            if not found:
                return False
            scanned, position = True, found.start()
    return False


def _complete_webp(data: bytes) -> bool:
    end = 8 + int.from_bytes(data[4:8], "little")
    if end > len(data):
        return False
    position, has_image = 12, False
    while position + 8 <= end:
        kind = data[position : position + 4]
        length = int.from_bytes(data[position + 4 : position + 8], "little")
        if position + 8 + length > end:
            return False
        has_image = has_image or (length > 0 and kind in (b"VP8 ", b"VP8L", b"ANMF"))
        # Chunks are padded to an even length.
        position += 8 + length + length % 2
    return has_image and position >= end


def _read_source(path: Path) -> bytes:
    limit = schema.MAX_PICTURE_BYTES
    if path.is_symlink():
        raise ValidationError([f"{path} is a symlink; give the picture itself"])
    # O_NONBLOCK keeps a named pipe from hanging the command before it can be refused.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags | getattr(os, "O_BINARY", 0))
        with open(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValidationError([f"{path} is not a file"])
            data = handle.read(limit + 1)
    except OSError as exc:
        reason = "it is a symlink" if exc.errno == errno.ELOOP else exc.strerror
        raise ValidationError([f"cannot read {path}: {reason}"]) from None
    if not data:
        raise ValidationError([f"{path} is empty"])
    if len(data) > limit:
        raise ValidationError([f"{path} is over {limit // (1024 * 1024)} MB"])
    return data


def _download(url: str) -> bytes:
    """The body at a public web address, within the size and time limits. A site that says no is
    final: nothing here retries or changes what it sends."""
    deadline = time.monotonic() + _DOWNLOAD_SECONDS
    on_https = False
    location = None
    for _ in range(_MAX_REDIRECTS + 1):
        try:
            if location is not None:
                url = _join_address(url, location)
            scheme, host, port, target = _split_address(url)
            if on_https and scheme != "https":
                raise ValidationError(["it goes from https to http"])
            addresses = _public_addresses(host, port)
        except ValidationError as exc:
            if location is None:
                raise
            # The address at fault is the site's, not the one that was typed.
            reason = f"the site redirected to an address the tool does not follow: {exc.errors[0]}"
            raise ValidationError([f"{reason}. {_BY_HAND}"]) from None
        on_https = scheme == "https"
        body, location = _request(scheme, host, port, target, addresses, deadline)
        if location is None:
            return body
    raise ValidationError([f"the site redirected more than {_MAX_REDIRECTS} times. {_BY_HAND}"])


def _join_address(url: str, location: str) -> str:
    """Where a redirect from `url` leads. `location` is checked first, since urljoin drops tabs."""
    _require_printable_ascii(location)
    try:
        return urljoin(url, location)
    except ValueError:
        raise ValidationError(["the site redirected to an address that is not valid"]) from None


def _require_printable_ascii(url: str) -> None:
    if not re.fullmatch(r"[!-~]+", url):
        raise ValidationError(["the address has spaces, control characters or non-ASCII characters"])


def _split_address(url: str) -> tuple[str, str, int, str]:
    """Scheme, host, port and request target. No message quotes the address, which could carry
    terminal control characters."""
    # Checked before parsing, since urlsplit silently drops tabs and newlines.
    _require_printable_ascii(url)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValidationError(["the address is not a valid web address"]) from None
    if parts.scheme not in ("http", "https"):
        raise ValidationError(["only http and https addresses can be downloaded"])
    if "@" in parts.netloc:
        raise ValidationError(["refusing an address with a user name or password in it"])
    host = parts.hostname
    if not host or not re.fullmatch(r"[a-z0-9._:-]+", host):
        raise ValidationError(["the address has no usable host name"])
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if port not in _PORTS:
        raise ValidationError(["only ports 80 and 443 are allowed"])
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return parts.scheme, host, port, target


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        # Several forms carry an IPv4 address that may be private. Mapped and NAT64 addresses are
        # outside the global unicast block; 6to4, Teredo and ISATAP are inside it and need naming.
        isatap = (int(ip) >> 32) & 0xFDFFFFFF == 0x5EFE
        if ip not in _GLOBAL_IPV6 or ip.sixtofour or ip.teredo or isatap:
            return False
    # is_global alone lets multicast through.
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _public_addresses(host: str, port: int) -> list[tuple]:
    """What `host` resolves to, as getaddrinfo entries, only if every one of them is public."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise ValidationError([f"cannot find the host {host}"]) from None
    if not all(_is_public(entry[4][0]) for entry in found):
        raise ValidationError([f"refusing {host}: it is not a public internet address"])
    return found


def _connect(host: str, addresses: list[tuple], deadline: float) -> socket.socket:
    """A socket to one of the checked `addresses`. Connecting to those, not to the name again,
    keeps a second DNS answer from pointing somewhere else."""
    for family, kind, protocol, _, address in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock = None
        try:
            sock = socket.socket(family, kind, protocol)
            sock.settimeout(min(_SOCKET_SECONDS, remaining))
            sock.connect(address)
            sock.settimeout(_SOCKET_SECONDS)
            return sock
        except OSError:
            if sock:
                sock.close()
    raise ValidationError([f"cannot connect to {host}. {_BY_HAND}"])


def _tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _cut_connection(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _request(
    scheme: str, host: str, port: int, target: str, addresses: list[tuple], deadline: float
) -> tuple[bytes, str | None]:
    """One GET: the body, or where the site redirects to. http.client reads no proxy settings and
    keeps no cookies."""
    sock = _connect(host, addresses, deadline)
    # A socket timeout restarts with every byte, so a slow drip is ended from outside. The duplicate
    # still reaches the connection after TLS has wrapped the original.
    duplicate = sock.dup()
    watchdog = threading.Timer(max(0, deadline - time.monotonic()), _cut_connection, [duplicate])
    watchdog.daemon = True
    watchdog.start()
    connection = http.client.HTTPConnection(host, port)
    failure, result = "", (b"", None)
    try:
        if scheme == "https":
            connection.default_port = 443
            sock = _tls_context().wrap_socket(sock, server_hostname=host)
        connection.sock = sock
        connection.request(
            "GET",
            target,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "image/jpeg, image/png, image/webp",
                "Connection": "close",
            },
        )
        result = _read_response(connection.getresponse())
    # First, because it is a ValueError and its message is already the one to show.
    except ValidationError as exc:
        failure = exc.errors[0]
    except ssl.SSLCertVerificationError:
        failure = f"the certificate of {host} could not be verified. {_BY_HAND}"
    except TimeoutError:
        failure = f"{host} took too long to answer. {_BY_HAND}"
    # The exception text can quote the response, so it is not passed on.
    except (OSError, http.client.HTTPException, ValueError):
        failure = f"the download from {host} failed. {_BY_HAND}"
    finally:
        watchdog.cancel()
        watchdog.join()
        duplicate.close()
        connection.close()
        sock.close()
    # A cut connection can look like a normal end of the body.
    if time.monotonic() >= deadline:
        failure = f"the download took longer than {_DOWNLOAD_SECONDS} seconds. {_BY_HAND}"
    if failure:
        raise ValidationError([failure])
    return result


def _read_response(response: http.client.HTTPResponse) -> tuple[bytes, str | None]:
    if response.status in (301, 302, 303, 307, 308):
        location = response.getheader("Location")
        if location:
            return b"", location
    if response.status != 200:
        raise ValidationError([f"the site refused (HTTP {response.status}). {_BY_HAND}"])
    if response.getheader("Content-Encoding", "identity").strip().lower() not in ("", "identity"):
        raise ValidationError([f"the site sent a compressed body, which is not unpacked. {_BY_HAND}"])
    limit = schema.MAX_PICTURE_BYTES
    too_big = f"the picture is over {limit // (1024 * 1024)} MB"
    if response.length is not None and response.length > limit:
        raise ValidationError([too_big])
    body = bytearray()
    while chunk := response.read(64 * 1024):
        body += chunk
        if len(body) > limit:
            raise ValidationError([too_big])
    # What is left of Content-Length never arrived.
    if response.length:
        raise ValidationError([f"the download was cut off. {_BY_HAND}"])
    return bytes(body), None


def _highest_number(ws: Workspace, rows: list[dict]) -> int:
    """Over the counter, the rows and the folder, so a leftover file is never overwritten."""
    names = [r[column] for r in rows for column in ("id", "file")]
    last = 0
    if ws.pictures_dir.is_dir():
        names += [p.name for p in ws.pictures_dir.iterdir()]
        with contextlib.suppress(OSError, ValueError):
            last = int((ws.pictures_dir / LAST_ID_FILE).read_text())
    return max([last, *(int(m[1]) for m in map(_NUMBERED.fullmatch, names) if m)])


def _write_durably(path: Path, data: bytes) -> None:
    """All of `data` under `path`, or nothing there. A symlink at either name is replaced, not followed."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with tmp.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)
    _sync(path.parent)


def _sync(path: Path) -> None:
    # Windows cannot open a folder, and some filesystems refuse to flush one.
    with contextlib.suppress(OSError):
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _subject(row: dict) -> tuple[str, str]:
    return schema.car_id(row["vin"]), row["vehicle_id"]
