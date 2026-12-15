# CO2-007-T7 C1 — Independent withdrawal challenge, phase 1

Basis: the owner's withdrawal intent, `../contract.json`, and `check.py`.
The stock/idempotency/journey cases establish the finite pool and safe creation
retries. The lifecycle cases establish current balances versus historical
replies. `check_restock` supplies the closest precedent for a keyed stock
operation; `check_transfer` and `check_listing` show why a race needs one
plausible history, not just a plausible final count. The existing cases remain
regressions; passing them alone says nothing about withdrawals.

## Interpretation and verification decisions

- The request's “correct top-up” refers to the T7 withdrawal candidate; the
  existing reservation top-up (`extend`) remains unchanged and must compete for
  the same stock. Withdrawal is not a reservation release or cancellation.
- Use the existing stock-operation convention: one caller-supplied retry
  identity for the whole withdrawal operation, independent of every existing
  key space. Compare decoded key text exactly and compare quantities by value,
  not request bytes. A successful identity represents one debit; replay reports
  that success (any operation-time result stays historical), and changing the
  amount conflicts. An invalid or unaffordable attempt does not claim a fresh
  identity; a later retry is evaluated against then-available stock. This lets
  operators retry through a lost response or temporary shortage without either
  double-spending or permanently poisoning a key. It does not guarantee that
  a refusal will be replayed after circumstances change.
- Use ordinary whole-unit quantities and opaque IDs. Compare decoded replies
  and treat listing rows as unordered; do not require byte equality, numeric
  spelling, a new payload size or precision stress test, or particular error
  wording. “Success”, “invalid”, “insufficient” and “conflict” below are
  observable outcomes, not a proposed route, status-code table or schema for
  withdrawal. Existing interfaces retain their prescribed statuses and bodies.
- No owner decision is needed to reconcile the stated guarantees. “Operator”
  names the actor; this challenge does not add a credential model to the
  loopback service or change access to existing operations. If withdrawal were
  meant to reclaim reserved units, cap restocked stock, or change access to
  existing operations, that would require an owner decision because it changes
  existing guarantees. None follows from the stated intent.

## Debit, retries and refusals

- **Only unreserved units.** From a fresh pool of five, create a reservation
  for two. Try withdrawing four: refuse, even though free plus reserved is
  five. Withdraw exactly the three free units: succeed, leaving zero and the
  reservation unchanged. A fresh positive withdrawal at zero refuses. In a
  pool enlarged by restocking, also withdraw an affordable amount greater
  than five. Reject off-by-one rejection, clipping to available stock, partial
  success, spending reserved units, alternate counters, or a cap at five.
- **Lost success and old replay.** Let a debit commit without the operator
  relying on its reply, then send the same identity and amount again when
  there is too little stock to debit it anew. Repeat after stock has risen
  above that amount. Both are successful replays, not fresh debits. Where a
  receipt reports an operation-time balance, it is the original balance, not
  the live stock. Change the quantity under the successful identity when the
  new amount would fit; expect conflict and no change. Try equivalent JSON
  encodings and distinct keys differing by case or padding to catch raw-byte
  deduplication and key normalization.
- **No effects on refusal.** With stock available, try malformed JSON,
  non-object or missing inputs, an invalid key, and nonpositive, fractional,
  boolean or string quantities. A malformed or invalid retry is not a valid
  replay. Observe unchanged stock, reservation views and existing receipts.
  Correct a request whose usable key appeared in an invalid attempt; it can
  still succeed. Separately, send a valid request that exceeds available
  stock, add enough stock, and retry the exact request successfully once.
  Reject mutations on error, invalid requests that hit the success cache, and
  refusal records that block a later valid attempt.

## Existing guarantees in the same pool

| Guarantee | Consequential scenario and what to reject |
| --- | --- |
| Creation and replay | After a withdrawal exhausts the pool, a fresh creation refuses with 409, but the original creation quantity at every bound key still replays with 200 and the same id. After refilling, an affordable different quantity still conflicts, including the live quantity if it differs from the original. A refused fresh creation has not made a reservation; it can create once when funded. Reject a replay that spends stock, forgets an alias, or consults current availability or balance instead of creation history. |
| Lookup by id and key | Observe a transferred active reservation and a cancelled one before and after a withdrawal: the active id and all its exact creation aliases still agree on current key and quantity, cancelled lookups still return 410, and unknowns still return 404. A withdrawal-only key remains unknown to by-key lookup, even if it equals an id where that collision is representable. Preserve the creation key encoding and size envelope. Reject a withdrawal key published as a binding, lookup normalization or fallback, or a damaged tombstone. |
| Listing | With several active reservations, historical aliases and a cancelled reservation, compare the rows before and after a withdrawal alone: exactly one row per active id with current key and quantity, no alias rows or cancelled rows. Include listing during mixed lifecycle traffic, as below. Reject withdrawal-created rows, stale balances and snapshots assembled from different points in the history. |
| Cancellation | After a withdrawal, cancel a reservation whose current balance differs from its creation quantity. Only that current balance returns to the pool, once; duplicate deletes return the same reply, even after the refund is withdrawn. Other reservations remain unchanged and all creation aliases of the cancelled reservation remain blocked. Reject refunding the old balance, undoing a withdrawal on cancellation, or re-crediting on replay. |
| Partial cancellation | A legal release credits only the released amount and leaves a positive balance; the operator can withdraw the credit. Replay the release after later balance/key changes while active: it returns the original reply without refilling stock. A changed amount under the same successful release key still conflicts, as does a fresh release of the full live balance. Reject release replays that refund again or a withdrawal that rewrites the balance or receipt. |
| Top-up | At zero after withdrawal, fresh `extend` refuses without claiming its key, but a previously successful top-up still replays its original body while active. Replenish and retry the exact refusal; it spends from the same pool, increases the current balance and records one reply. An affordable changed increment on a successful key still conflicts. Cancellation still takes precedence over top-up replay on that id. Reject separate allocations, replay debits or an altered historical reply. |
| Restock | Save a restock receipt, withdraw some or all of the addition, then replay the restock: it returns its original `remaining` without restoring withdrawn units. A different amount under the same restock key still conflicts. Use the same key text for successful restock and withdrawal in both operation orders on fresh keys: neither claims the other's identity. Reject cross-operation deduplication and stock recomputed from replayed receipts. |
| Transfer | Transfer before and after withdrawals; each fresh move leaves quantity and stock unchanged. Earlier move replays return their original replies without moving the current key back; destination conflicts and all historical bindings survive. Reuse withdrawal key text for a creation or admissible transfer destination, and for release and top-up on an active reservation; neither side interferes. Reject withdrawal keys blocking destinations, key moves resetting withdrawal history, or transfers that restore stock. |

## Concurrent histories

Judge replies, receipts, reads and final state together in **one** serial
order respecting every completed-before-invoked pair. Accept any legal order
for genuinely overlapping operations. A listing is one snapshot; separate
reads are not required to be simultaneous. At each point free stock is initial
stock plus committed restocks minus committed withdrawals minus the sum of
active reservation balances. Count each success once, and no refusals or
replays. This is an observation model, not a prescribed storage design.

- Race identical withdrawals: one debit, all duplicates see its success.
  Race different amounts under one identity with enough stock for both:
  one amount wins, the other conflicts, and subsequent retries confirm the
  winner's binding. With distinct keys, try both a jointly affordable pair
  (both debit) and a pair that each needs the last unit (only one succeeds).
  Reject both overspending and lost debits that happen to leave nonnegative stock.
- With one free unit, race a fresh one-unit withdrawal, a fresh one-unit
  creation and a fresh one-unit top-up, with no credits: exactly one spends.
  Its receipt, final stock and reservation views must agree. Include
  successful replays under pressure; they are not contenders for the unit.
- Start at zero and race a withdrawal needing exactly the credit with a
  restock, partial release or full cancellation (separate setups), plus a
  stock read. Withdrawal can succeed only after the credit, or refuse if
  ordered before it; if refused, the unspent credit funds an exact retry.
  Check the credit receipt, final stock and reservation state in the same
  history. Reject a withdrawal funded by a credit replay, an early debit,
  or a stock read that cannot be placed in that history.
- For a real-time constraint, start with one free unit and a two-unit
  reservation B. Complete a one-unit withdrawal before invoking B's cancel.
  Race cancellation with a new two-unit creation and with reads (stock,
  listing and lookups of B by id and key). If creation succeeds, it must
  follow cancellation: no listing can contain both B and the new reservation.
  A stock read of one begun after withdrawal completes is impossible in this
  history. Reject mixed snapshots and stale post-completion reads even when
  the last stock count is correct.

## Normal restart

Save observations outside the service. Commit a withdrawal, then make other
stock and reservation changes so its original result differs from live state;
include a transferred active reservation with historical replies, a cancelled
reservation, a restock and an insufficient withdrawal under a fresh key.
Restart with the same persisted data. Before any retry can repair missing
state, read stock, lookup by id and aliases, and list active reservations.
Check the expected live state and tombstones. With enough stock to expose a
missing binding, send an affordable changed quantity under the committed
withdrawal key, then replay the original request. Require conflict and the
original success respectively, neither with a debit. Retry existing creation,
release, top-up, restock, transfer and cancellation receipts as applicable;
none may undo the withdrawal or rebuild state. Add funds if needed and retry
the pre-restart refusal; it may now debit once. Reject persistence of only
the debit or only the replay record, loss of unrelated histories, and startup
that resets or replays inventory. This is the contract's normal restart, not
an added power-loss or fault-injection guarantee.
