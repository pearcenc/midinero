# Feature & defect tracking — one file per item, type & state in the filename

Features, the stories that build them, and bugs all live in the top-level
[`issues/`](../issues) directory, one Markdown file per item. There is no external
tracker: an item is a file in the repository, so it moves with the branch that
lands it, reviews in the same diff as the code, and cannot drift out of sync with
the tree it describes.

This project tracks its work on `main` (see [`ROADMAP.md`](../ROADMAP.md)), so the
closure lands in the same commit as its fix or the decision to stop pursuing
it. Bugs are deleted immediately on closure; features and stories move to
`-closed-` before pruning, as described below.

## Filename grammar

```text
issues/NNNN-<type>-<importance>-<state>-<slug>.md
```

| Part | Values | Notes |
|---|---|---|
| `NNNN` | `0001`, `0002`, … | Zero-padded to four digits. Allocated once, **never reused**, never renumbered. |
| `<type>` | `feature` · `story` · `bug` | The three item kinds — see [Types](#types). |
| `<importance>` | `low` · `med` · `high` | The only three. See the [rubric](#importance-rubric). |
| `<state>` | `new` · `in-progress` · `closed` | `in-progress` is hyphenated because a filename may not contain a space. |
| `<slug>` | `kebab-case` | Short and descriptive. An item is never resolved by its slug. |

Example: `issues/0027-feature-high-closed-cash-flow-forecast.md`

**A type, importance, or state change is a `git mv`, except that closing a bug
deletes its file immediately.** That is the point of
encoding them in the name:

```sh
ls issues/[0-9]*-new-*            # everything untouched
ls issues/[0-9]*-bug-*            # every defect
ls issues/[0-9]*-feature-*        # every capability umbrella
grep -l 'Depends on:.*#0002' issues/[0-9]*.md   # what #0002 blocks
```

Use `git mv` rather than delete-and-create so the file's history survives the
transition.

A rename changes the filename every existing link to that item names, so
`make check-docs` resolves every relative Markdown link in `README.md`,
`AGENTS.md`, `CLAUDE.md`, `ROADMAP.md`, `docs/` and `issues/` and fails on one
that no longer exists. Referencing an item by **number** in prose avoids the
problem entirely; a link, when you want one, has to move with the file.

## The filename is authoritative

Type, importance and state are recorded in the **filename only**. Do not repeat
them in the body.

This is deliberate and it is the same rule the rest of this repo follows for
derived facts: a duplicated value is a value that will eventually disagree with
itself, and a reader has no way to tell which copy is stale. One writable
location, no reconciliation.

## Closing, then pruning

**A closed bug is deleted immediately, in the same commit that closes it.**
Do not leave a `-bug-…-closed-` file for a later cleanup pass. Record its
outcome or the decision to stop pursuing it in the closing commit message, and
update `docs/` if a contract or invariant changed. Remove or replace every
link to the deleted file. Closing by decision does not imply a code fix.

Closing a feature or story is the `git mv` to `-closed-` that lands with its
implementation or closing decision. Its file is then **deleted** once its
outcome is in the engineering documents — the `issues/` directory holds the
open work, not an archive. Prune features and stories in a deliberate cleanup
pass, never as a side effect of closing something else, and only after checking
that what the file established is written down where the next reader will look:
`docs/` for a contract, an invariant, or a decision that still constrains future
work; the closing commit, citing the number, for the rest of its history.

The number stays reserved forever. That is what makes the deletion safe: a
commit message, a code comment, or a `Depends on:` edge that cites `#0114`
still resolves to a real item, and `git log -- 'issues/0114-*'` recovers the file.

An item's own history is why the deletion is not a loss — the file landed and
moved in the commits that did the work, so it is retrievable by number:

```sh
git log --diff-filter=D --name-only -- 'issues/0114-*'   # where it was pruned
git show <commit>^:issues/0114-...                        # the file itself
```

## Types

Every item is exactly one of three kinds, encoded as `<type>`. The type is a
property of the item, and it is kept in the filename precisely because it
changes readably over the item's life — the same way importance and state do.

- **`feature`** — an umbrella goal: a user-facing capability, described at the
  level of "what the app will be able to do". A feature is realised by its
  stories, not implemented directly. The feature owns the capability's high-level
  acceptance and is closed only when every story attached to it is closed. It is
  not itself a work unit an implementer drives.
- **`story`** — an independently implementable, shippable unit of work that
  delivers a coherent slice of a feature, or a self-contained enhancement with no
  parent. Stories are the working units an implementer drives, and they carry the
  concrete acceptance criteria.
- **`bug`** — a defect: wrong behaviour, a crash, or an incorrect result. A bug
  documents the current wrong answer and the evidence that established it.

A `story` belongs to exactly one `feature` when it is part of a larger
capability; a free-standing enhancement can be a `story` with no parent feature.
A missing capability is a `story`, never a `bug`; a capability that is present
but wrong is a `bug`.

## Body format

```markdown
# NNNN — <one-line title>

**Found:** <how this came to be tracked — a build, a run, a review, a report>
**Affects:** <component, file, or roadmap item>
**Depends on:** #NNNN, #NNNN        (omit the line entirely when there are none)
**Blocks:** #NNNN                    (optional, and only as a convenience — see below)

## What happens
For a defect: the wrong behaviour, with the evidence that established it — numbers,
paths, stack frames. For a feature or story: the current gap and what this slice does.

## Why it matters
The consequence. What is lost, mis-reported, delayed, or made invisible; for a feature
or story, why the capability is worth building.

## What would close this
The condition a reviewer can check. For a defect this is a testable end state; for a
feature or story it is the acceptance criteria. Not a plan.

## Outcome
Optional, and written only when the item closes: what was actually built or decided,
and where the evidence lives. A feature whose purpose was to settle a question titles
this `## Decision` instead. Keep it to what a later reader needs — the result, and the
run, commit, or document that establishes it — not a narrative of the work.
```

## Dependencies form the graph

Items depend on one another, and the `Depends on:` edges **are** the build order.

- A **feature** is the umbrella: its stories carry `Depends on: #<feature>` to
  attach to it, and the feature lists those stories in its optional `Blocks:`.
  The feature has no prerequisite of its own work — it closes when its stories
  are closed.
- **Stories** sequence themselves: a story that needs the result of an earlier
  story lists that story in `Depends on:` (in addition to its feature). Reading
  the `Depends on:` chain of a feature's stories gives the implementation order.
- A **bug** is standalone by default; it depends only on whatever it needs (an
  underlying feature or story whose schema or code it touches).

Dependencies reference **NUMBERS, never filenames**:

`Depends on: #0002` — the number, with a `#`, and nothing else.

A filename carries type, importance and state, so it changes over an item's
life. A dependency written as a filename would break the first time the item it
points at moved. The number is the only stable part of an item's identity, which
is why it is never reused even after an item is closed and its file is deleted.

`Blocks:` is the reverse direction and is optional. It is a convenience
for readers, not a second source of truth: `Depends on:` is authoritative, and
`grep -l 'Depends on:.*#0002' issues/[0-9]*.md` recovers the reverse edge without
it. If the two disagree, `Depends on:` wins.

Feature membership in `Depends on:` is not a completion prerequisite: a story can
start while its feature is open. Other story and bug dependencies must be complete
first.

Dependencies must not form a cycle, and they must not form a cycle with the
roadmap ordering either. If two items genuinely block each other, one of them is
scoped wrong — split it.

## Importance rubric

Importance is about **consequence**, not effort to fix or effort to ship. One
three-level scale spans all types.

- **high** — a defect that silently makes money data wrong, incomplete, or
  invisible (a number that is wrong, a transaction that quietly disappears), or a
  feature/story that is load-bearing to the product's purpose — unblocking it
  gates the rest of a workflow.
- **med** — a defect that is a real, visible gap with a bounded blast radius, or a
  clearly valuable feature/story that improves the workflow but is not
  load-bearing.
- **low** — cosmetic, diagnostic, or an anomaly that is worth explaining but not
  yet shown to cost anything; nice-to-have polish.

A `high` importance is not a promise to do it now — the [ordering
rules](#ordering-work) decide sequence. It is a statement that getting it wrong
or not shipping it is expensive.

## When NOT to open an item

**If [`ROADMAP.md`](../ROADMAP.md) already owns the work, reference the item — do
not duplicate it.** The roadmap is the ordered plan of what the app will do. It
lists only undelivered work: a step leaves the roadmap in the commit that delivers
it, and that commit carries its history. The `issues/` directory is where each
item's detail and acceptance live. The same
gap tracked in both places produces two states that disagree. Open an item only
when it records something the roadmap does not: a defect (a wrong answer, a
crash) or the concrete, independently-implementable detail and acceptance of a
story the roadmap names only at a high level. Cite the roadmap item under
**Affects:** when one exists.

The distinction in one line: the roadmap says what the app will be able to do; an
item says where it is currently wrong (defect) or pins down one shippable piece
of it (story).

## Features are their own plan

There is no separate `plans/` store. When a capability is large enough to need a
breakdown, the **feature issue is the specification** and its **stories are the
breakdown**: the feature names the capability and its high-level acceptance, and
each story pins down one shippable slice, with `Depends on:` edges to the feature
and to one another preserving the build order. The feature issue stays as the
full reference; each story is the working unit an implementer drives.

## Ordering work

Two work sources need one order, and they cannot be merged by comparing an
importance to a position in a plan. Stories are ordered by **dependency** (what
gates what); an item is ranked by **importance** (how badly wrong something is,
or how much shipping it matters).

### The tiers

1. **A defect that silently corrupts or loses money data.** Whatever its size -
   you cannot trust the numbers everything else is built on. Loudness does not
   make a wrong number true.
2. **`high` items.** Silent loss or a wrong answer beats any feature work; a
   load-bearing feature outranks `med`/`low` items.
3. **The features' story dependency order**, so each story lands on the schema,
   derivations, and UI it depends on. A feature is implemented by doing its
   stories in that order.
4. **`med` and `low` items**, folded into whatever step already touches that code
   rather than as standalone work, so a fix or feature landed inside a step's
   change closes in that same change.

### Recording a reordering

When a defect preempts a planned story, say so **in the roadmap, at the step, with
the evidence** — an ordering decision recorded only in an issue file is invisible
to the person reading the plan to decide what to do next.

## ID allocation

`issues/NEXT_ID` holds the next unused four-digit number. Increment it when
allocating an issue, in the same commit. Never infer the next number from remaining
files: closed items are pruned, and their numbers remain permanently reserved.
Numbers `0001`–`0249` are inherited from midinero; this fork allocates from
`0300`, so a number is never ambiguous between the two repositories.
