# 0462 — Import Money series by handle, with their label, memo and end

**Found:** #0453's review of `bills.build`, `normalize_row` and
`_upsert_series`.
**Affects:** `backend/app/mnymoney/bills.py`, `backend/app/importmoney.py`,
`backend/app/services.py`, `backend/app/schemas.py`,
`frontend/src/views/ImportMoneyView.vue`
**Depends on:** #0453, #0460

## What happens

Series are matched by `(kind, payee, account)`, so two series sharing those
collapse into one. Every series imports as endless, with no label and no memo.
One series with an unsupported frequency, no next due date or an empty payee
fails the whole parse.

## What would close this

- Each Money series (`hbill`) becomes its own app series; a file with two
  series sharing payee, kind and account produces two.
- A series carries its label, through the same category mapping as postings,
  and its memo.
- A finite series imports with its remaining count from `cInstMax` and
  `iinstNextUnpaid`, or its end date from `dtMax`. A test covers a loan with
  five payments left.
- A series that cannot be imported is left out and listed in the preview with
  its payee and the reason; the rest of the file imports. The user acknowledges
  the list before committing.
- The series mapping from Money fields is a pure function with unit tests at
  100% coverage.
