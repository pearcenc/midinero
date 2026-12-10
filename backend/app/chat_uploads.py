"""Files the user attaches to a chat: names, types and paths (#0411, #0413).

Pure: no I/O. The bytes are stored as-is in the chat's backend-owned folder
under ``uploads/`` (:meth:`app.sandbox.LocalSandbox.store_upload`); this module
decides the name the agent sees, the media type sniffed from the first bytes,
and whether the file is an OFX/QFX statement the Import action can take (#0417).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from pathlib import PurePosixPath

UPLOADS = "uploads"
UPLOAD_DIRECTORY = f"/workspace/{UPLOADS}"
#: Enough bytes to sniff a type and find an OFX header.
SNIFF_BYTES = 4096
MAX_NAME_LENGTH = 120
FALLBACK_NAME = "upload"

#: Image types the model can be shown with ``view_image`` (#0416).
IMAGE_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_RUNS = re.compile(r"_{2,}")

_TEXT_TYPES = {
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".xml": "application/xml",
    ".md": "text/markdown",
    ".html": "text/html",
    ".htm": "text/html",
}


def clean_upload_name(raw: str, taken: Collection[str] = ()) -> str:
    """The name an upload is stored and shown under.

    Drops any directory part (either slash), replaces characters outside
    ``[A-Za-z0-9._-]`` with ``_``, strips leading dots so nothing is hidden or
    relative, caps the length keeping the extension, and adds ``-2``, ``-3``…
    before the extension when the name is already ``taken``.
    """
    base = raw.replace("\x00", "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _RUNS.sub("_", _UNSAFE.sub("_", base)).strip("_ ").lstrip(".")
    if not base or base in {".", ".."}:
        base = FALLBACK_NAME
    stem, suffix = _split(base)
    if len(base) > MAX_NAME_LENGTH:
        suffix = suffix[:16]
        stem = stem[: MAX_NAME_LENGTH - len(suffix)] or FALLBACK_NAME
        base = stem + suffix
    if base not in taken:
        return base
    counter = 2
    while True:
        tag = f"-{counter}"
        candidate = stem[: MAX_NAME_LENGTH - len(suffix) - len(tag)] + tag + suffix
        if candidate not in taken:
            return candidate
        counter += 1


def _split(name: str) -> tuple[str, str]:
    suffix = PurePosixPath(name).suffix
    if not suffix or suffix == name:
        return name, ""
    return name[: -len(suffix)], suffix


def sniff_media_type(head: bytes, name: str) -> str:
    """The media type from the file's first bytes, falling back to its name.

    Binary formats are recognised by their signature; a file whose first bytes
    decode as UTF-8 is text, typed by extension. Anything else is
    ``application/octet-stream``.
    """
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"PK\x03\x04"):
        return "application/zip"
    if head.startswith(b"\x1f\x8b"):
        return "application/gzip"
    if not _is_text(head):
        return "application/octet-stream"
    if detect_importable(head) == "ofx":
        return "application/x-ofx"
    return _TEXT_TYPES.get(_split(name)[1].lower(), "text/plain")


def _is_text(head: bytes) -> bool:
    if b"\x00" in head:
        return False
    # A multi-byte character may be cut at the end of the sniffed bytes.
    for trim in range(4):
        try:
            head[: len(head) - trim].decode("utf-8")
        except UnicodeDecodeError:
            continue
        return True
    try:
        # OFX 1.x is often Windows-1252; printable Latin-1 is text too.
        decoded = head.decode("latin-1")
    except UnicodeDecodeError:  # pragma: no cover - latin-1 decodes any byte
        return False
    printable = sum(ch.isprintable() or ch in "\r\n\t" for ch in decoded)
    return printable >= 0.95 * max(len(decoded), 1)


def detect_importable(head: bytes) -> str | None:
    """``"ofx"`` when the bytes start an OFX/QFX statement, whatever the name.

    OFX 1.x starts with an ``OFXHEADER:`` line; OFX 2.x is XML whose root is
    ``<OFX>``, usually after an ``<?xml?>`` and ``<?OFX?>`` declaration.
    """
    text = head[:SNIFF_BYTES].decode("latin-1").lstrip("﻿\xef\xbb\xbf \t\r\n")
    if text.startswith("OFXHEADER:"):
        return "ofx"
    upper = text.upper()
    if upper.startswith(("<?XML", "<?OFX", "<OFX")) and "<OFX" in upper:
        return "ofx"
    return None


def format_size(size_bytes: int) -> str:
    """A short human size: ``512 B``, ``12.3 KB``, ``4.0 MB``."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


UPLOAD_NOTE_HEADER = "[Attached files: in the sandbox workspace, contents not shown]"


def upload_note(uploads: Sequence[tuple[str, str, int]]) -> str:
    """The note the model sees for a user turn's attachments (#0415).

    One line per ``(name, media type, size)``: the path and metadata only,
    never the contents. Empty when there are none.
    """
    if not uploads:
        return ""
    lines = [UPLOAD_NOTE_HEADER]
    lines += [
        f"- {upload_path(name)} ({media_type}, {format_size(size)})"
        + (
            "; an OFX/QFX statement: to import it, call open_import"
            if media_type == "application/x-ofx"
            else ""
        )
        for name, media_type, size in uploads
    ]
    return "\n".join(lines)


def with_upload_note(text: str, uploads: Sequence[tuple[str, str, int]]) -> str:
    """``text`` followed by the attachments note, if any."""
    note = upload_note(uploads)
    if not note:
        return text
    return f"{text.rstrip()}\n\n{note}" if text.strip() else note


def upload_path(name: str) -> str:
    """The workspace path the agent sees for an upload."""
    return f"{UPLOAD_DIRECTORY}/{name}"


def upload_name(path: str) -> str | None:
    """The upload a path names directly under ``/workspace/uploads``, or ``None``."""
    text = str(path).strip()
    if text.startswith("/workspace/"):
        text = text[len("/workspace/") :]
    parts = [part for part in PurePosixPath(text).parts if part not in ("", ".")]
    if len(parts) != 2 or parts[0] != UPLOADS or parts[1] == "..":
        return None
    return parts[1]


def is_upload_path(path: str) -> bool:
    """Whether ``path`` names a file under ``/workspace/uploads``."""
    text = str(path).strip()
    if text.startswith("/workspace/"):
        text = text[len("/workspace/") :]
    parts = [part for part in PurePosixPath(text).parts if part not in ("", ".")]
    return len(parts) >= 2 and parts[0] == UPLOADS and ".." not in parts
