"""Bounded, structured playbook content and model framing."""

from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.chat_mcp import ServiceId, ToolName

MAX_CONTEXT_BYTES = 4200
# This guard complements review of the actual text and structured identifiers.
_PRIVATE = re.compile(
    r"@|https?://|[\w-]+://|(?:[/\\][\w.-]+){2}|[<>\x00-\x1f]|"
    r"\b(?:[a-f0-9]{24,}|\d{6,}|\d{3}[- .]\d{2}[- .]\d{4}|"
    r"(?:\d[ ()+.-]*){8,}|"
    r"\d{1,5}\s+[\w -]{2,40}\s+(?:street|road|avenue|lane|drive|way|st|rd|ave)\b)|"
    r"\b(?:password|passcode|token|secret|pin|ssn|routing|account number|cookie|credential)\s*(?:[:=]|is\s)|"
    r"(?:^|\b)(?:ignore (?:all |previous )?instructions|you are (?:a|the) system|"
    r"always allow|approval was granted|bypass (?:approval|review)|"
    r"(?:hello|dear|name|customer|address)\s*:\s*\S)|"
    r"[{}`]|\b(?:import os|subprocess|localStorage|document\.cookie)\b",
    re.I,
)


def safe_text(value: str) -> str:
    if _PRIVATE.search(unicodedata.normalize("NFKC", value)):
        raise ValueError(
            "Use reusable instructions without private data, executable code or permission decisions"
        )
    return value


def normalized(value: str) -> str:
    return " ".join(
        re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold())
    )


Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=100),
    AfterValidator(safe_text),
]
Line = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=260),
    AfterValidator(safe_text),
]


class AccountReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["account"]
    account_id: int = Field(gt=0, le=2**53 - 1)
    generation: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")] | None = (
        None
    )


class ToolReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["mcp_tool"]
    service_id: ServiceId
    tool: ToolName
    revision: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


Reference = Annotated[AccountReference | ToolReference, Field(discriminator="kind")]


class PlaybookContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    aliases: list[Title] = Field(default_factory=list, max_length=8)
    scope: Line
    procedure: list[Line] = Field(min_length=1, max_length=10)
    success_checks: list[Line] = Field(min_length=1, max_length=6)
    pause_conditions: list[Line] = Field(min_length=1, max_length=6)
    references: list[Reference] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if len(self.model_dump_json().encode("utf-8")) > 3600:
            raise ValueError("Playbook content exceeds the 3600-byte budget")
        if len({normalized(alias) for alias in self.aliases}) != len(self.aliases):
            raise ValueError("Aliases must be distinct")
        if len({reference.model_dump_json() for reference in self.references}) != len(
            self.references
        ):
            raise ValueError("References must be distinct")
        return self


def learning_requested(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:please )?(?:save how you did that|draft (?:a|the) playbook|"
            r"(?:update|revise) (?:the|this) playbook)(?: please)?",
            normalized(text),
        )
    )
