"""In-process human-approval broker for the agent's write tools.

A write needs an interrupt in the middle of an SSE stream: the write tool
emits an ``approval_request`` (delivered to the browser while the model task is
suspended awaiting the grant) and then awaits a human decision. This module
holds the in-process registry binding a ``grant_id`` to an unresolved
``asyncio.Future``. The grant endpoints resolve the future (approve / deny).

A grant either expires after ``timeout_seconds`` (fail-safe: no write) or, when
``timeout_seconds=None`` (the production "approve whenever" mode), waits
indefinitely for an explicit approve/deny — so a single user can step away for
an hour, come back, and still approve the write, and the agent action then
continues.

In-process + single-user by design (no auth). A dropped SSE connection orphans a
pending grant; without a timeout it stays valid until resolved (approved/denied)
or the process exits, so a late approval still completes the suspended write.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace


# "approved" | "denied" | "timeout"
@dataclass(frozen=True)
class ApprovalDecision:
    decision: str
    selection_ids: tuple[str, ...] | None = None


Decision = str | ApprovalDecision


class ChatTurnAborted(Exception):
    """Raised inside an agent turn after its durable owner has ended it."""

    def __init__(self, error_code: str, detail: str) -> None:
        self.error_code = error_code
        self.detail = detail
        super().__init__(detail)


class WriteDenied(Exception):
    """Raised when a user explicitly denies a gated write mid-turn.

    pydantic-ai runs the tool loop autonomously, so without this a denied write
    is just one more tool result and the model may keep going — re-reading data
    it already has and proposing alternative writes (the observed "it went back
    to work" loop). Raising aborts the whole ``agent.run``; ``chat_service``
    catches it and ends the turn by asking the user what to do next instead of
    letting the agent continue on its own.
    """

    def __init__(
        self,
        *,
        tool: str,
        operation: str,
        decision: Decision = "denied",
        requested_task_mutation: bool = True,
        task_context: str | None = None,
    ) -> None:
        self.tool = tool
        self.operation = operation
        self.decision = decision
        self.requested_task_mutation = requested_task_mutation
        self.task_context = task_context
        super().__init__(
            f"{operation} was {decision} by the user. No write was performed."
        )

    def final_answer(self) -> str:
        """Return an exact user-facing terminal answer for a requested write."""
        context = f" Requested scope: {self.task_context}." if self.task_context else ""
        return (
            f"You denied {self.operation}, so it did not execute. "
            f"I stopped without attempting another mutation.{context} "
            "Tell me what you would like to do next."
        )


@dataclass(frozen=True)
class McpApprovalScope:
    session_id: int
    service_id: str
    revision: str
    tool: str | None = None


@dataclass(frozen=True)
class ApprovalProposal:
    """The structured, redacted proposal a write tool surfaces for approval.

    The safety judge reads *only* this (never raw chat/search text), so
    untrusted web-search content cannot steer its verdict.
    """

    grant_id: str
    tool: str
    description: str
    kind: str = "write"
    safety_verdict: str = "allow"
    requires_care: bool = False
    chat_tool_call_id: int | None = None
    turn_id: int | None = None
    changes: dict[str, object] | None = None
    selection_ids: frozenset[str] | None = None
    mcp_scope: McpApprovalScope | None = None


@dataclass
class _PendingGrant:
    future: asyncio.Future[Decision]
    proposal: ApprovalProposal
    expiry: float  # loop.monotonic() deadline; math.inf when there is no timeout


class PendingApprovalBroker:
    """Map ``grant_id`` -> unresolved approval future for one SSE stream.

    ``timeout_seconds=None`` disables expiry so a grant waits for an explicit
    approve/deny ("approve whenever"); set a number to fail safe to ``timeout``
    after that deadline (used by tests and any non-default configuration).
    """

    def __init__(
        self,
        *,
        timeout_seconds: float | None = None,
        request_decision: Callable[[ApprovalProposal], Awaitable[str]] | None = None,
    ) -> None:
        self._request_decision = request_decision
        self.timeout_seconds = timeout_seconds
        self._grants: dict[str, _PendingGrant] = {}
        self._mcp_approvals: dict[
            int, dict[tuple[str, str | None], McpApprovalScope]
        ] = {}
        self._loop = asyncio.get_running_loop()

    def new_grant_id(self) -> str:
        return uuid.uuid4().hex

    def register(self, grant_id: str, proposal: ApprovalProposal) -> None:
        """Register a pending grant under ``grant_id`` (overwrites an unknown)."""
        self._grants[grant_id] = _PendingGrant(
            future=self._loop.create_future(),
            proposal=proposal,
            expiry=(
                self._loop.time() + self.timeout_seconds
                if self.timeout_seconds is not None
                else math.inf
            ),
        )

    def get_proposal(self, grant_id: str) -> ApprovalProposal | None:
        grant = self._grants.get(grant_id)
        return grant.proposal if grant is not None else None

    async def await_decision(self, grant_id: str) -> Decision:
        """Await the grant's human decision.

        With no ``timeout_seconds`` the grant waits until an explicit approve or
        deny resolves it. With a timeout it resolves ``"timeout"`` on expiry.
        Either way the grant is removed from the registry on completion so an
        orphaned proposal cannot leak.
        """
        grant = self._grants.get(grant_id)
        if grant is None:
            return "timeout"
        try:
            if self._request_decision is not None:
                self.resolve(grant_id, await self._request_decision(grant.proposal))
            if self.timeout_seconds is None:
                return await grant.future
            remaining = grant.expiry - self._loop.time()
            if remaining <= 0 and not grant.future.done():
                grant.future.set_result("timeout")
            return await asyncio.wait_for(grant.future, timeout=max(0.0, remaining))
        except TimeoutError:
            return "timeout"
        finally:
            self._grants.pop(grant_id, None)

    def resolve(
        self,
        grant_id: str,
        decision: Decision,
        *,
        selection_ids: list[str] | None = None,
        approve_for_chat: bool = False,
        approve_tool_for_chat: bool = False,
    ) -> bool:
        """Resolve a pending grant; ``False`` when unknown/already resolved."""
        grant = self._grants.get(grant_id)
        if grant is None or grant.future.done():
            return False
        if selection_ids is not None:
            if not selection_ids or len(selection_ids) != len(set(selection_ids)):
                return False
            allowed = grant.proposal.selection_ids
            if allowed is None or not set(selection_ids).issubset(allowed):
                return False
            decision = ApprovalDecision(str(decision), tuple(selection_ids))
        if approve_for_chat or approve_tool_for_chat:
            scope = grant.proposal.mcp_scope
            if scope is None or decision != "approved":
                return False
            if approve_tool_for_chat and (approve_for_chat or scope.tool is None):
                return False
            approvals = self._mcp_approvals.setdefault(scope.session_id, {})
            if approve_for_chat:
                scope = replace(scope, tool=None)
                for key in tuple(approvals):
                    if key[0] == scope.service_id:
                        del approvals[key]
            approvals[scope.service_id, scope.tool] = scope
        grant.future.set_result(decision)
        return True

    def mcp_approvals(self, session_id: int) -> tuple[McpApprovalScope, ...]:
        return tuple(self._mcp_approvals.get(session_id, {}).values())

    def mcp_approved(self, scope: McpApprovalScope) -> bool:
        approvals = self._mcp_approvals.get(scope.session_id, {})
        return approvals.get((scope.service_id, scope.tool)) == scope or (
            approvals.get((scope.service_id, None)) == replace(scope, tool=None)
        )

    def revoke_mcp_approval(
        self, session_id: int, service_id: str | None = None, tool: str | None = None
    ) -> None:
        if service_id is None:
            self._mcp_approvals.pop(session_id, None)
            return
        approvals = self._mcp_approvals.get(session_id)
        if approvals is not None:
            approvals.pop((service_id, tool), None)
            if not approvals:
                self._mcp_approvals.pop(session_id, None)

    def cancel_turn(self, turn_id: int, decision: Decision = "cancelled") -> int:
        """Make every unresolved grant owned by ``turn_id`` non-actionable."""
        cancelled = 0
        for grant in tuple(self._grants.values()):
            if grant.proposal.turn_id == turn_id and not grant.future.done():
                grant.future.set_result(decision)
                cancelled += 1
        return cancelled
