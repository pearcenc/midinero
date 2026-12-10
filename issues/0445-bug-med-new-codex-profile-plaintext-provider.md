# 0445 — Codex profiles can send credentials and private context over HTTP

**Found:** static security hunt #2 at `2e296434`, independently confirmed as
finding 9
**Affects:** `backend/app/codex_profile.py`, `backend/app/llm.py`; Codex-profile
AI provider resolution

## What happens

midinero-managed provider settings validate their URL and allow plaintext HTTP only
for a literal loopback host. The Codex-profile resolver does not apply that
boundary: it accepts a provider table's `base_url`, and `OPENAI_BASE_URL` for
the OpenAI profile, verbatim. `_client` passes the result to `AsyncOpenAI` with
the resolved API key or ChatGPT credential and arbitrary profile headers.

A profile naming a remote `http://` endpoint therefore sends the bearer
credential, financial prompts, model context and permitted upload-derived PII
without transport confidentiality or server authentication. The built-in
remote defaults use HTTPS and the built-in plaintext OSS provider is loopback;
an unsafe profile or environment override is required.

## Why it matters

An attacker on the network path can read a reusable provider credential and
private model context, or alter responses that the app treats as provider
output. This bypasses the transport rule already enforced for providers managed
through midinero's own settings.

## What would close this

- Every Codex-profile and environment-derived base URL uses the same rule as
  midinero-managed endpoints: HTTPS remotely, with plaintext allowed only for the
  explicitly supported loopback forms.
- An unsafe URL fails configuration before an SDK client or request is created,
  with an error that contains no credential or private request content.
- Tests cover custom provider tables and `OPENAI_BASE_URL`, API-key and ChatGPT
  authentication, IPv4/IPv6 loopback, misleading hostnames and remote HTTP.
