# 0420 — Copy chat uploads into the Pyvisor sandbox

**Found:** Design discussion for #0411, which ships uploads for the local
Pyodide sandbox only. This story is deferred: it is not part of #0411, and
[`ROADMAP.md`](../ROADMAP.md) records why.
**Affects:** `backend/app/sandbox.py` (`PyvisorSandbox`),
`backend/app/pyvisor_client.py` (`upload_input_file`), `backend/app/agent.py`
(the Pyvisor prompt fragment), the upload chip in
`frontend/src/components/ChatUploadChip.vue`,
[`docs/ai-chat.md`](../docs/ai-chat.md)
**Depends on:** #0413, #0415

## What happens

After #0411, uploads live in the backend-owned chat folder, and the Pyodide
sandbox sees them at `/workspace/uploads/` because it receives the whole
workspace on every run. Pyvisor's container never receives them. A chat on
Pyvisor can still use `view_image` and the Import action, which read the
backend's copy, but `run_bash_cmd` cannot open a data file.

This story gives the container a working copy:

- **Reuse the chunked publisher.** Pyvisor exposes only its job API, so the
  copy uses the code that already sends published inputs
  (`PyvisorClient.upload_input_file`): base64 chunks in shell jobs under
  `pyvisor_max_command_len`, a SHA-256 check, then a move into place. The
  publisher gains a target folder, so uploads land in `/workspace/uploads/`.
- **Copy on first use.** The copy is made before the chat's first
  `run_bash_cmd`, `list_dir` or `read_file` after an upload, not at upload
  time, so the upload stays fast and a chat that never uses the file sends
  nothing.
- **Check before each command.** One `sha256sum` job compares the container's
  `uploads/` with the upload records. A file that is missing or changed, because
  the container was recreated or a command overwrote it, is copied again. The
  container cannot enforce read-only, so this check keeps the agent's view
  matching the original. The backend's copy stays the original.
- **Size.** Each chunk is about 6 KB at the default 8,000-character limit, so a
  10 MB file is roughly 1,700 jobs. The per-file cap under Pyvisor is
  `pyvisor_max_file_bytes` (10 MB by default). The upload chip says when a file
  is larger, and the Pyvisor prompt names the limit.

The alternative is a file upload endpoint in Pyvisor, a change outside this
repository that conflicts with its job-API-only design. Choose between the two
when this story is picked up.

## Why it matters

Without it, a user who chooses Pyvisor in Settings (#0419) loses data-file
analysis on uploads. That matters only if Pyvisor stays in use now that the
local sandbox is the default.

## What would close this

- An upload is visible at `/workspace/uploads/<name>` from `run_bash_cmd` on
  Pyvisor, copied once and not again until it is missing or changed.
- Tests cover the first-use copy, the re-copy after the container's file is
  deleted or edited, and the size cap.
- The Pyvisor variants of #0418's CSV and steering scenarios pass.
- `docs/ai-chat.md` describes the copy and its limits.
