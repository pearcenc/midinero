# 0471 — Connect AI and finish one-time setup

**Found:** #0467's final AI connection step and one-time completion requirement.
**Affects:** First-start wizard, shared AI Settings controls, connection status,
app-wide setup completion
**Depends on:** #0467, #0470

## What happens

After backup and Money setup, the user connects AI or explicitly defers it,
then finishes setup. Provider configuration must have the same source of truth
and credential handling as the existing Settings flows.

The presentation is a simplified walkthrough tailored to first-time users,
with screens that can occupy the full app content area. Existing Settings
components and services supply the underlying behavior, while onboarding adds
instructions and focused substeps.

## What would close this

- The last setup step reuses supported Settings provider choices and connection
  controls, including existing Codex sign-in/profile and custom API options.
  Keep existing working configuration. Do not introduce a second credential
  store, expose saved secrets or duplicate provider defaults in the wizard.
- Guide the user through connection choice, sign-in or credentials, model
  selection and a connection test as focused substeps. Explain the choices in
  plain language and where to obtain required credentials; only show fields
  relevant to the chosen path. Reveal advanced configuration on request.
- Provide a Test connection action that exercises a minimal model request
  through the same provider path the app uses, with a fixed non-sensitive test
  message. Reuse existing connection-check behavior where sufficient and extend
  the shared service if necessary. Listing models, saving settings or completing
  sign-in alone does not prove the selected model can respond.
- Show testing, success and actionable failure states, distinguishing invalid
  credentials, unreachable endpoints, unavailable models and provider limits
  where supported. Bound the request time and allow retry. Changing the provider,
  credentials, endpoint or model invalidates the previous success. The wizard
  only claims AI is ready after the current configuration passes; otherwise
  the user must retry or explicitly skip. An AI failure never undoes an import.
- Allow Skip for now. Explain that ordinary finance workflows remain available
  and AI connection can be configured later in Settings. No imported data is
  sent as an automatic connection test.
- Finish shows a concise recap of the backup destination/protection status,
  imported or skipped Money setup, and AI connection state, then persists
  completion through #0468. Subsequent startup does not rerun the wizard,
  including when optional steps were skipped.
- Settings retains entry points for backup configuration, Money import (when
  allowed for the open database), its summary and AI configuration. Users do
  not need to replay onboarding to change one choice.
- Tests use fake providers and disposable settings files to cover connection
  success/failure, timeout, changed configuration, skips, finish and restart
  without transmitting real financial data or credentials. Verify keyboard
  navigation, focused substeps and supported window sizes. Update affected
  configuration/startup documentation.
