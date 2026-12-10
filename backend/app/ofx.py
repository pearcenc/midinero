"""Parse OFX-SGML (QFX) statement text into pure records.

OFX-SGML files (``OFXHEADER:100`` / ``VERSION:102``) are **not** well-formed XML.
Children like ``<CODE>0<SEVERITY>INFO`` are unclosed: they are implicitly closed
by the next tag rather than by a matching ``</TAG>``. A stock XML parser rejects
them, so this module is a hand-rolled SGML tokenizer (pure function, no I/O).

Layout varies wildly between institutions:

- ``Apple Card…`` is one giant line.
- ``Checking.qfx`` has **no line terminators at all** (header and body jammed).
- Chase/Quicken are pretty-printed with tabs.

The parser therefore finds the first ``<OFX`` and tokenises the body without
assuming anything about newlines in the header or body.

OFX 2.x (XML, every element closed, ``<?xml?>``/``<?OFX?>`` declarations
first) parses through the same scan: the declarations precede ``<OFX``, and
an explicit ``</TAG>`` closes its element (``tests/test_ofx.py``).

Per ``docs/testing.md`` this is a *derivation*: it is a pure string-in/records-out
function, uses only ``Decimal`` for money, and is tested to 100% line coverage in
``tests/test_ofx.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.money import to_decimal

__all__ = ["OfxParseError", "OfxStatement", "OfxTxn", "parse_ofx"]


class OfxParseError(ValueError):
    """Raised when text cannot be interpreted as an OFX-SGML statement."""


STMT_KIND_CREDIT = "credit"
STMT_KIND_BANK = "bank"

# ``BANKACCTFROM/ACCTTYPE`` value that marks a bank-container statement as a
# revolving credit line (a HELOC). The observed 2026 export ships a HELOC in the
# *bank* statement container — not the credit-card one — and distinguishes it
# only by this account type (feature #0175 / story #0177).
ACCT_TYPE_CREDIT_LINE = "CREDITLINE"

# The three *source* kinds a statement can describe, and the account kind family
# each one belongs in. These are strings rather than ``AccountKind`` so this
# derivation stays dependency-free; the values match the enum's members.
SOURCE_BANK = "bank"
SOURCE_CREDIT = "credit"
SOURCE_CREDIT_LINE = "heloc"


@dataclass(frozen=True)
class OfxTxn:
    """One parsed ``STMTTRN`` record (a row in the eventual ledger)."""

    trntype: str
    date: date
    amount: Decimal  # signed: negative = money out / charge
    fitid: str | None
    name: str
    memo: str | None = None
    check_num: str | None = None


@dataclass(frozen=True)
class OfxStatement:
    """A parsed statement plus the identifiers that describe its source account."""

    kind: str  # STMT_KIND_BANK | STMT_KIND_CREDIT
    routing_number: str | None = None
    account_number: str | None = None
    acct_type: str | None = None
    org: str | None = None
    fid: str | None = None
    transactions: tuple[OfxTxn, ...] = ()
    ledger_balance: Decimal | None = None
    available_balance: Decimal | None = None
    ledger_balance_asof: date | None = None

    @property
    def institution_id(self) -> str | None:
        """The FI identifier (FID), falling back to ORG, or None."""
        return self.fid or self.org

    @property
    def is_credit_line(self) -> bool:
        """True when this is a bank-container statement for a revolving line.

        A HELOC arrives as ``BANKMSGSRSV1`` with ``ACCTTYPE=CREDITLINE``. Its
        balances and transactions carry the *credit* sign convention — debt and
        available credit are reported negative, a draw is negative, a payment is
        positive — even though the container is the bank one, so recognizing it
        here is what keeps the importer from filing a draw as a deposit.
        """
        return (
            self.kind == STMT_KIND_BANK
            and (self.acct_type or "").strip().upper() == ACCT_TYPE_CREDIT_LINE
        )

    @property
    def source_kind(self) -> str:
        """Which account family this statement must be imported into.

        ``SOURCE_CREDIT`` for a credit-card container, ``SOURCE_CREDIT_LINE``
        for a ``CREDITLINE`` bank container, and ``SOURCE_BANK`` for every
        ordinary checking/savings statement.
        """
        if self.kind == STMT_KIND_CREDIT:
            return SOURCE_CREDIT
        if self.is_credit_line:
            return SOURCE_CREDIT_LINE
        return SOURCE_BANK


class _Node:
    """A node in the ad-hoc SGML parse tree."""

    __slots__ = ("tag", "text", "children")

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.text = ""
        self.children: list[_Node] = []

    def has_text(self) -> bool:
        """True if this node holds non-whitespace scalar content."""
        return self.text.strip() != ""


def parse_ofx(text: str) -> OfxStatement:
    """Parse OFX-SGML *text* into an :class:`OfxStatement`."""
    root = _tokenize(text)
    if root is None:
        raise OfxParseError("no <OFX> element found")
    return _extract(root)


# ---- tokenizer --------------------------------------------------------------


def _tokenize(text: str) -> _Node | None:
    """Return the root ``<OFX>`` node after a recursive-descent SGML scan.

    Rules:
      * an opening ``<TAG>`` pushes a new node;
      * scalar content accumulates until the next ``<``;
      * a sibling opening tag (or an explicit ``</TAG>``) closes the current
        open leaf whose scalar content is non-empty;
      * an explicit ``</TAG>`` closes everything back to (and including) the
        matching open tag.
    """
    start = text.find("<OFX")
    if start == -1:
        return None
    i = start
    n = len(text)
    stack: list[_Node] = []
    root: _Node | None = None
    while i < n:
        if text[i] != "<":
            i = _consume_text(text, i, stack)
            continue
        end = text.find(">", i)
        if end == -1:
            break
        raw = text[i + 1 : end].strip()
        i = end + 1
        if not raw or raw.startswith("!"):
            continue  # stray '<', comment, or declaration
        if raw.startswith("/"):
            _close_until(stack, raw[1:].strip())
            continue
        if raw.endswith("/"):
            continue  # self-closing tag: no content
        node = _Node(raw)
        # A sibling opening tag implicitly closes an open leaf above it.
        while stack and stack[-1].has_text():
            stack.pop()
        if stack:
            stack[-1].children.append(node)
        else:
            root = node
        stack.append(node)
    return root


def _consume_text(text: str, i: int, stack: list[_Node]) -> int:
    """Append the run of non-tag text beginning at *i* to the current node."""
    nxt = text.find("<", i)
    n = len(text)
    chunk = text[nxt:] if nxt == -1 else text[i:nxt]
    if stack:
        stack[-1].text += chunk
    return n if nxt == -1 else nxt


def _close_until(stack: list[_Node], name: str) -> None:
    """Pop nodes until (and including) the open node named *name*."""
    while stack and stack[-1].tag != name:
        stack.pop()
    if stack:
        stack.pop()


# ---- extraction -------------------------------------------------------------


def _first(node: _Node, tag: str) -> _Node | None:
    for child in node.children or ():
        if child.tag == tag:
            return child
        found = _first(child, tag)
        if found is not None:
            return found
    return None


def _all(node: _Node, tag: str) -> list[_Node]:
    found: list[_Node] = []
    for child in node.children or ():
        if child.tag == tag:
            found.append(child)
        found.extend(_all(child, tag))
    return found


def _child_text(node: _Node, tag: str) -> str | None:
    for child in node.children or ():
        if child.tag == tag:
            return child.text.strip()
    return None


def _extract(root: _Node) -> OfxStatement:
    kind = (
        STMT_KIND_CREDIT
        if _first(root, "CREDITCARDMSGSRSV1") is not None
        else STMT_KIND_BANK
    )
    acct = (
        _first(root, "CCACCTFROM")
        if kind == STMT_KIND_CREDIT
        else _first(root, "BANKACCTFROM")
    )
    account_number = _child_text(acct, "ACCTID") if acct is not None else None
    routing_number = _child_text(acct, "BANKID") if acct is not None else None
    acct_type = _child_text(acct, "ACCTTYPE") if acct is not None else None

    fi = _first(root, "FI")
    org = _child_text(fi, "ORG") if fi is not None else None
    fid = _child_text(fi, "FID") if fi is not None else None

    ledger_balance = _balance_of(root, "LEDGERBAL")
    available_balance = _balance_of(root, "AVAILBAL")
    ledger_balance_asof = _balance_date_of(root, "LEDGERBAL")

    transactions = tuple(_extract_txn(node) for node in _all(root, "STMTTRN"))
    return OfxStatement(
        kind=kind,
        routing_number=routing_number,
        account_number=account_number,
        acct_type=acct_type,
        org=org,
        fid=fid,
        transactions=transactions,
        ledger_balance=ledger_balance,
        available_balance=available_balance,
        ledger_balance_asof=ledger_balance_asof,
    )


def _balance_of(root: _Node, container: str) -> Decimal | None:
    node = _first(root, container)
    if node is None:
        return None
    amount = _child_text(node, "BALAMT")
    return to_decimal(amount) if amount is not None else None


def _balance_date_of(root: _Node, container: str) -> date | None:
    """The ``DTASOF`` date of a balance block (e.g. LEDGERBAL), or None."""
    node = _first(root, container)
    if node is None:
        return None
    asof_raw = _child_text(node, "DTASOF")
    if asof_raw is None:
        return None
    try:
        return _to_date(asof_raw)
    except OfxParseError:
        return None


def _extract_txn(node: _Node) -> OfxTxn:
    trntype = _child_text(node, "TRNTYPE") or ""
    amount_raw = _child_text(node, "TRNAMT")
    if amount_raw is None:
        raise OfxParseError("STMTTRN missing TRNAMT")
    amount = to_decimal(amount_raw)
    date_raw = _child_text(node, "DTPOSTED")
    if date_raw is None:
        raise OfxParseError("STMTTRN missing DTPOSTED")
    return OfxTxn(
        trntype=trntype,
        date=_to_date(date_raw),
        amount=amount,
        fitid=_child_text(node, "FITID"),
        name=_child_text(node, "NAME") or "",
        memo=_child_text(node, "MEMO"),
        check_num=_child_text(node, "CHECKNUM"),
    )


def _to_date(raw: str) -> date:
    """Parse the date portion of an OFX datetime (tolerates ``[TZ]``/fractional)."""
    digits = raw.lstrip()
    if len(digits) < 8 or not digits[:8].isdigit():
        raise OfxParseError(f"unparseable date: {raw!r}")
    return date(int(digits[0:4]), int(digits[4:6]), int(digits[6:8]))
