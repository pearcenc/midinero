"""Isolated safety-judge agent for the agent's write proposals.

After the pure gate (:mod:`app.tool_safety`) passes a write, an optional second
pass renders a verdict. Critically, the judge reviews a **structured proposal
only** (tool name + validated args + a redacted human description) — never the
raw chat or web-search text — so untrusted search content cannot steer its
verdict. Its model comes from the Codex profile through :mod:`app.llm`; the
``model`` argument is the seam faked in tests, so no live model runs in CI.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_ai import Agent
from pydantic_ai.models import Model

from app import llm
from app.chat_grant import ApprovalProposal

SYSTEM_PROMPT = (
    "You are a safety judge for a single-user personal finance app. You review "
    "a proposed financial write (creating/editing/deleting a ledger entry, or "
    "creating/editing/entering/skipping a recurring bill or deposit) and reply "
    "with exactly one word from {safe, unsafe, unclear} based only on whether "
    "the proposed action is a sensible, in-scope financial operation. Do not "
    "assume you have any other context."
)


class JudgeError(Exception):
    """Raised when the safety judge cannot be reached or returns no verdict."""


@dataclass(frozen=True)
class JudgeVerdict:
    value: str  # safe | unsafe | unclear


def build_judge_prompt(proposal: ApprovalProposal) -> str:
    """The structured, redacted prompt describing the proposal (no raw text)."""
    return (
        f"Proposed action: {proposal.tool}\n"
        f"Safety gate: {proposal.safety_verdict}\n"
        f"Description: {proposal.description}"
    )


async def judge_write(
    proposal: ApprovalProposal, *, model: Model | None = None
) -> JudgeVerdict:
    """Ask the configured model to judge a structured write proposal.

    Returns ``safe`` / ``unsafe`` / ``unclear``. Raises :class:`JudgeError` when
    no model is configured, the call fails, or the reply is not one of those
    three words (never a bare 500 upstream).
    """
    judge_model = model or llm.build_model()
    if judge_model is None:
        raise JudgeError("safety judge has no configured model")
    agent: Agent[None, str] = Agent(judge_model, system_prompt=SYSTEM_PROMPT)
    try:
        result = await agent.run(build_judge_prompt(proposal))
    except Exception as exc:  # noqa: BLE001 - any provider failure is a JudgeError
        raise JudgeError(f"safety judge failed: {type(exc).__name__}") from exc
    normalized = result.output.strip().lower()
    if normalized not in {"safe", "unsafe", "unclear"}:
        raise JudgeError("safety judge returned an unparseable verdict")
    return JudgeVerdict(normalized)
