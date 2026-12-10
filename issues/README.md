# Features, stories & bugs

One Markdown file per item — a **feature**, a **story**, or a **bug**. The item
number, type, importance and state are encoded in the **filename**:

```text
NNNN-<type>-<importance>-<state>-<slug>.md   type:       feature | story | bug
                                             importance: low | med | high
                                             state:      new | in-progress | closed
```

**Numbers `0001`–`0249` are inherited from midinero**, the repository this one
was forked from; they mean there what they mean here. This fork allocates its
own numbers from **`0300`**, leaving a deliberate gap so a number is never
ambiguous between the two.

Changing type, importance or state is a `git mv`, except that a bug is deleted
immediately when closed, in the same commit. Its outcome or closing decision
goes in that commit's message, and any changed contract in `docs/`. Features and
stories are pruned after their outcomes are documented. This directory holds the
open work; `ROADMAP.md` lists only planned work. `NEXT_ID` holds the next unused
number — never infer it from the remaining files, since numbers stay reserved
and `git log -- 'issues/NNNN-*'` recovers a pruned file. The grammar, the type
definitions, the dependency convention (a feature issue and its
dependency-ordered stories), the importance rubric, the pruning rule, and the
rule for when a gap belongs on the ROADMAP instead of here are specified in
[`docs/issue-tracking.md`](../docs/issue-tracking.md) — that document is
authoritative; this file is a pointer.

```sh
ls issues/[0-9]*-new-*       # everything untouched
ls issues/[0-9]*-bug-*       # every defect
ls issues/[0-9]*-feature-*   # every capability umbrella
grep -l 'Depends on:.*#0002' issues/[0-9]*.md   # what #0002 blocks
```
