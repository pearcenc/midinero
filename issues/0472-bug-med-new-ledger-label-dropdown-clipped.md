# 0472 — Ledger entry label dropdown is clipped at the bottom of the page

**Found:** User report on 2026-11-24: opening the label selector in the ledger
entry form shows only the first entry in the list; the rest is clipped at the
bottom of the page. Not independently reproduced yet.
**Affects:** `frontend/src/components/LedgerEditorPanel.vue`,
`frontend/src/components/LabelSelect.vue`, ledger entry form layout

## What happens

When the user opens the label selector in the ledger entry form near the bottom
of the page, the dropdown is cut off. Only the first option is visible, so the
user cannot browse and select the remaining labels normally.

Reproduce with multiple labels available, open the ledger entry form, then open
its label selector near the lower edge of the app window. Check both viewport
positioning and ancestor overflow; the root cause is not yet established.

## Why it matters

This blocks ordinary label selection while entering or editing a transaction.
It is a functional usability defect rather than cosmetic clipping.

## What would close this

- Opening the ledger entry label selector near the bottom of the window keeps
  its options visible and reachable within the available space. Position above
  the field or constrain and scroll the list as needed; neither the viewport
  nor an ancestor container clips it to the first option.
- Users can browse and select labels beyond the first option with both pointer
  and keyboard. Focus, dismissal, filtering and the saved selection continue
  to work as supported by the existing selector.
- Verify the reported placement at supported window sizes, including a short
  window and a long label list, and check other uses of the shared selector
  if its positioning changes.
- A browser-level regression test exercises the bottom-edge placement and
  selects an option beyond the first, checking actual visibility and interaction
  rather than only the presence of options in the DOM.
