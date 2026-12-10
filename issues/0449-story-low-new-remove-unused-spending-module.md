# 0449 — Remove the unused `app/spending.py` derivation

**Found:** documentation cleanup review of `docs/architecture.md`, confirmed with
`git grep`
**Affects:** `backend/app/spending.py`, `backend/tests/test_spending.py`,
`scripts/run-backend-tests.sh` (`DERIVATIONS`), `docs/architecture.md`

## What happens

`app/spending.py` (`spending_by_label`, `SpendingTransaction`, `SpendingTotals`)
is imported only by `tests/test_spending.py`. No route, service or agent tool
calls it. Budget actuals come from `app/budget.py`. The module is still listed
in the backend test script's `DERIVATIONS`, so the 100% coverage gate keeps it
alive, and `docs/architecture.md` describes it twice: in the layout and in
*Derivation functions*.

## Why it matters

A pure derivation with its own test and coverage gate reads as a live business
rule. A reader looking for how spending by label is computed may find this one,
which no screen uses, and change or trust the wrong code.

## What would close this

- `backend/app/spending.py` and `backend/tests/test_spending.py` are deleted, and
  nothing else imports them.
- `app/spending.py` is removed from `DERIVATIONS` in `scripts/run-backend-tests.sh`.
- `docs/architecture.md` (and `docs/testing.md`, if it names the module) no
  longer mention it.
- The backend gates pass.
