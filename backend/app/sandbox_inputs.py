"""Neutral metadata for application-provided sandbox input files."""

from __future__ import annotations

import re
import uuid

from pydantic import BaseModel, Field

INPUT_DIRECTORY = "/workspace/inputs"
_INPUT_NAME_RE = re.compile(r"^(ledger|recurring|forecast)_[0-9a-f]{32}\.jsonl$")

# A published input file is aggregated in the sandbox, not read into the model.
# ``read_file`` on one returns at most this many leading lines — enough to learn
# the row schema, never enough to page a bulk export through the conversation
# (#0233); the aggregation itself is the sandbox run tool (``run_bash_cmd``
# or ``run_python``, #0402).
MAX_INPUT_PREVIEW_LINES = 20


class InputFileMetadata(BaseModel):
    """Basic transport metadata returned directly to the model."""

    path: str = Field(min_length=1, max_length=512)
    row_count: int = Field(ge=0)
    byte_count: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    media_type: str = "application/x-ndjson"
    encoding: str = "utf-8"
    queue_wait_ms: int = Field(default=0, ge=0)
    upload_ms: int = Field(default=0, ge=0)


def new_input_filename(kind: str) -> str:
    """Return a collision-resistant filename for an application input."""
    filename = f"{kind}_{uuid.uuid4().hex}.jsonl"
    if _INPUT_NAME_RE.fullmatch(filename) is None:
        raise ValueError("invalid sandbox input kind")
    return filename


def is_input_path(path: str) -> bool:
    """Whether ``path`` names a file the application published for the sandbox."""
    try:
        validate_input_path(path)
    except ValueError:
        return False
    return True


def validate_input_path(path: str) -> None:
    prefix = f"{INPUT_DIRECTORY}/"
    if (
        not path.startswith(prefix)
        or _INPUT_NAME_RE.fullmatch(path[len(prefix) :]) is None
    ):
        raise ValueError("invalid sandbox input path")
