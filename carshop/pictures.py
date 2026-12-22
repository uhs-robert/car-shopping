"""Picture files in `<workspace>/pictures/` and their rows in pictures.csv.

A row must never point at nothing, so a file is on disk before its row is saved, and a row is gone
before its file is deleted. The worst a crash leaves is a file no row names.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import stat
import zlib
from datetime import date
from pathlib import Path

from carshop import schema
from carshop.schema import ValidationError
from carshop.workspace import Workspace

# The highest number ever used, so a removed id never comes back: a browser that cached the old
# picture would show it under the new record.
LAST_ID_FILE = ".last_id"
_NUMBERED = re.compile(r"p([0-9]+)(\..*)?")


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
    folder = ws.pictures_dir
    with ws.pictures_lock():
        if folder.is_symlink():
            raise ValidationError([f"{folder} is a symlink; pictures need a real folder"])
        rows = ws.read_table("pictures")
        number = _highest_number(ws, rows) + 1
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
        folder.mkdir(exist_ok=True)
        _write_durably(folder / LAST_ID_FILE, str(number).encode())
        _write_durably(folder / row["file"], data)
        ws.write_table("pictures", [*rows, row])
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
