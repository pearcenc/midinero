# 0487 — Store and curate versioned playbooks

**Found:** Existing memories store free text and have a read-only API. A
repeatable procedure needs an active version, scope, and user curation.

**Affects:** [Memory validation](../backend/app/memory.py),
[memory store and search index](../docs/database.md#the-memory-search-index), and Settings.

**Depends on:** #0485

## What happens

Provide a per-database playbook store and a Settings view for searching,
creating, reviewing, editing and archiving entries. Reuse existing memory
repositories and FTS5 indexing where they fit. Give each playbook a stable ID
and immutable approved revisions, with at most one active revision. Show the
approved changes, source conversation when available, and last verified use
when there is one. A restored older procedure can be reviewed and published
as a new revision. Use optimistic revision checks for concurrent edits.

Require title, scope, procedure, success checks, and conditions to pause. Allow
aliases and bounded typed references, such as a configured MCP tool or opaque
local account ID. References are identifiers resolved by the app at use time.
Keep approved text short and scoped. Validate permitted fields and payload
size, and apply the existing privacy boundary when recording or reading content.
Exclude raw pages, credentials, personal identifiers, browser state, file
handles, tool arguments from prior runs, and approval decisions. A reference
whose target no longer exists is shown as unresolved.

## Why it matters

The user can see what the agent will remember and correct a stale procedure.
Existing memory content needs no automatic conversion or implicit approval.

## What would close this

- Admins can create, inspect, compare revisions, edit and archive playbooks.
  ReadOnly access cannot change them. Drafts and archived revisions are
  excluded from the active search index after a revision or archive.
- A concurrent stale edit is rejected with the current revision available
  for review. A database switch isolates content. A missing source
  conversation does not invalidate the procedure.
- Legacy memory rows remain available under the existing read contract. They
  do not enter procedural recall. Validation and privacy tests use synthetic
  examples and disposable databases.

## Outcome

Settings supports Admin publication, comparison, archiving and republishing. Immutable revisions, optimistic updates and the active-only FTS5 index share the current database. Legacy memories retain their read API.
