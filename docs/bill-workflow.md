# Using scheduled bills and the cash forecast

## Plan bank cash, then track actual spending

A scheduled bill or deposit represents an estimate or commitment for a bank
account. Future occurrences help project available cash. You do not need to
reconcile every purchase with a scheduled item, especially when a schedule is an
allowance covering several purchases.

Label actual transactions in the ledger or Search for spending analysis. Use
**Budget** to review those purchases. Matching forecast allowances
one-to-one is less useful than keeping actual spending classified.

For a direct bank payment, record the payment when money leaves the account.
If the bank transaction has already been imported, match the scheduled
occurrence to that transaction instead of recording a duplicate.

## One proposal per scheduled payment

An import proposes each scheduled occurrence to at most one transaction. When
several transactions could be its payment, the closest match gets the proposal,
whatever order the bank lists them in. The others are proposed their next-best
bill or manual entry, or nothing. A later import takes a proposal only from a
transaction it matches better. A match you choose yourself with **Match to
bill** is never taken by an import.

## Undoing a wrong match

If you accept the wrong bank transaction for a scheduled occurrence, choose
**Unmatch** beside the row's **matched** badge. The occurrence goes back to
unpaid, at the amount it was due, and the series returns to that date. The
transactions that lost it are considered again and the best match is proposed,
so you can accept the right one. Only a series' latest recorded payment can be
unmatched. If a later payment is already recorded, unmatch that one first.

Deleting a matched transaction also releases its occurrence. The latest one goes
back to unpaid, as with Unmatch. An older one is marked skipped, because the
series has already moved past it.

## What Skip means

**Skip** advances the selected occurrence(s) and removes their scheduled
forecast impact without recording a bank payment. It does not delete actual
spending, assert that no expense occurred, create a card charge, or change a
card balance. Later occurrences remain useful for forecasting.

Choose **Skip the earliest unrecorded occurrence** for one occurrence, or
**Skip all overdue occurrences** to advance every occurrence due before today.
The second choice does not skip today's or future occurrences.

## Three examples

### An overdue utility bill was paid on a credit card

Skip the utility's overdue bank-schedule occurrence. Import the actual card
charge so the card's balance can inform payoff forecasting, and label the charge
for spending analysis. Do not record another bank withdrawal for the utility:
that would invent a second payment. Skipping alone never creates the card
charge or updates its balance.

### An expected expense did not happen

Skip the unused occurrence. Keep future occurrences if the expense is still
expected later. There is no actual transaction to record or match for the
unused occurrence.

### A grocery allowance was spent across several purchases

Create or edit the bill and select **Budget only**. Its Type reads **Budget Only**
in Bills, and it has no Enter action or reconciliation target. Each due date
strictly before local today dismisses automatically; today's date remains current.
Startup catches up after the app was closed, and an open app checks every minute.
Dismissal records the effective amount and consumes finite remaining counts without
creating a ledger entry or changing balances. Future allowances still contribute
to Cash Flow and the recurring Budget plan. Label actual grocery transactions;
Budget actuals come from those purchases, not from dismissal.

Turning Budget Only on also dismisses existing elapsed occurrences. Turning it off
preserves that history and resumes ordinary behavior from the surviving date.
Deposits cannot be Budget Only. Ordinary Skip remains available for a future
allowance you do not want to reserve. Budget Only does not change the card payoff
assumptions below.

## Understand the card payoff line

The current projection assumes full payoff of the known card balance. It uses
imported card balances and payment dates, so keep imports current. It does not
predict unlimited future card purchases or automatically deduct a payoff from a
particular bank account. Review the selected bank accounts as well as the card
payoff line when planning available cash.

## Reopen or dismiss guidance

The question-mark buttons in **Bills & Deposits**, **Forecast**, and the **Skip**
dialog open contextual help. They work with keyboard focus and Enter; Escape
closes help and returns focus. The help button's tooltip is also available on
focus.

**Don't show automatically again** permanently dismisses that topic. Other
topics keep their own preferences, and the question-mark button always reopens
help on demand. Dismissals survive navigation and desktop restarts. If saving a
dismissal fails, the help stays open with an explanation; try again or close it
for now. Reading or dismissing help never records, matches, or skips a payment.
