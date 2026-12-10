#!/usr/bin/env python3
"""AC.12 docs gate.

Asserts that the guideline documents exist and contain their required
section headings, that ``AGENTS.md`` links them as authoritative, and that every
relative Markdown link in the repository's documentation resolves to a file that
exists. Keeps the engineering documents from silently going stale (a doc may
drift, but the sections the standard depends on cannot quietly disappear, and a
link cannot quietly point at nothing).

The link check exists because an item's type, importance, and state live in its
**filename** (``docs/issue-tracking.md``), so every ``git mv`` that closes an
item breaks any link still naming the old filename — silently, and in the plan
document a reader consults to decide what to do next.

Exit 0 = pass, 1 = failure, 2 = configuration error.
"""

from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path
from typing import Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs"
AGENTS = REPO_ROOT / "AGENTS.md"

# Required section headings (case-insensitive) per guideline document.
REQUIRED_SECTIONS: Mapping[str, Sequence[str]] = {
    "architecture.md": [
        "Monorepo layout",
        "Layering",
        "Money rules",
        "Single-user, no auth",
        "Derivation functions",
        "Non-goals",
    ],
    "testing.md": [
        "Doctrine: derivations are pure functions, unit-tested",
        "Property testing",
        "Integration tests",
        "Coverage policy",
        "Naming conventions",
        "MS Money import fixtures",
    ],
    "linting.md": [
        "Backend: ruff",
        "Backend: mypy",
        "Frontend: ESLint",
        "Frontend: Prettier",
        "Frontend: vue-tsc",
        "Local gates",
        "CI enforcement mapping",
    ],
    "supply-chain.md": [
        "Vulnerability scanning",
        "Checksum / hash pinning",
        "7-day release cooldown policy",
        "Update cadence",
        "Layered posture",
    ],
    "issue-tracking.md": [
        "Filename grammar",
        "The filename is authoritative",
        "Body format",
        "Importance rubric",
        "When NOT to open an item",
        "Ordering work",
    ],
    "database.md": [
        "The one rule",
        "Where the URLs come from",
        "Decision points",
        "Reset semantics",
        "Provisioning: Docker is optional",
        "CI",
        "Anti-patterns",
    ],
}

# AGENTS.md must link every guideline doc via a doc path reference.
AGENTS_REQUIRED_PATHS = [f"docs/{name}" for name in REQUIRED_SECTIONS]

# Markdown whose relative links must resolve. Top-level entry points plus every
# document and issue file, so a renamed issue cannot leave a dead link behind.
LINKED_MARKDOWN_ROOTS = ("README.md", "AGENTS.md", "CLAUDE.md", "ROADMAP.md")

# ``[text](target)``, optionally followed by a quoted title.
MARKDOWN_LINK = re.compile(r"\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")

# Targets the gate does not resolve on disk: external and in-page links.
EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "#")


def linked_markdown_files() -> list[Path]:
    """Every Markdown document whose relative links this gate resolves."""
    files = [REPO_ROOT / name for name in LINKED_MARKDOWN_ROOTS]
    files += sorted(DOCS_DIR.rglob("*.md"))
    files += sorted((REPO_ROOT / "issues").glob("*.md"))
    return [path for path in files if path.exists()]


def broken_links(path: Path) -> list[str]:
    """Relative link targets in ``path`` that do not exist on disk."""
    missing: list[str] = []
    for match in MARKDOWN_LINK.finditer(path.read_text()):
        target = match.group(1)
        if target.startswith(EXTERNAL_PREFIXES):
            continue
        # A trailing #anchor addresses a section, not a different file.
        relative = urllib.parse.unquote(target.split("#")[0])
        if not relative:
            continue
        if not (path.parent / relative).resolve().exists():
            missing.append(target)
    return missing


def extract_headings(text: str) -> list[str]:
    """Return the lower-cased heading text of every Markdown heading."""
    headings: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            rest = stripped.lstrip("#")
            if rest.startswith(" "):
                headings.append(rest.strip().lower())
    return headings


def missing_sections(
    doc_text: str, required: Sequence[str]
) -> list[str]:
    """Return required headings that are absent from the document."""
    present = set(extract_headings(doc_text))
    return [section for section in required if section.lower() not in present]


def main(argv: Sequence[str] | None = None) -> int:
    problems: list[str] = []

    for filename, required in REQUIRED_SECTIONS.items():
        path = DOCS_DIR / filename
        if not path.exists():
            problems.append(f"missing document: {path.relative_to(REPO_ROOT)}")
            continue
        text = path.read_text()
        missing = missing_sections(text, required)
        if missing:
            problems.append(
                f"{filename}: missing section heading(s): {', '.join(missing)}"
            )

    if not AGENTS.exists():
        problems.append("missing AGENTS.md")
    else:
        agents_text = AGENTS.read_text()
        for doc_path in AGENTS_REQUIRED_PATHS:
            if doc_path not in agents_text:
                problems.append(f"AGENTS.md does not link {doc_path}")

    linked = linked_markdown_files()
    for path in linked:
        for target in broken_links(path):
            problems.append(
                f"{path.relative_to(REPO_ROOT)}: link target does not exist: {target}"
            )

    for problem in problems:
        print(f"docs gate FAILURE: {problem}", file=sys.stderr)

    if problems:
        print(f"docs gate FAILED ({len(problems)} problem(s))", file=sys.stderr)
        return 1

    print(
        f"docs gate OK: {len(REQUIRED_SECTIONS)} guideline doc(s) + "
        f"AGENTS.md links verified; {len(linked)} document(s) link-checked"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
