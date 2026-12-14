# CO2-007-T3 P — Lookup by creation key

## Decisions and adopted findings

- Use `POST /reservations/by-key` with a JSON `key` and no required quantity. POST carries the selector in the same body format and size envelope as creation; the operation is still read-only. A key containing 22,000 slashes is accepted by creation but would exceed the current 65,536-byte request-line limit in the proposed percent-encoded path. Use that boundary example with mixed punctuation, literal `%2F`, and non-ASCII text in the main journey. Read full JSON responses in this case, including id lookups and mutation receipts that echo the key; leave the other cases' requester defaults unchanged.
- Match exact creation-key text and compare parsed JSON and status, not response bytes. No new credentials or reserved ids: the POST route does not replace a GET or DELETE route, and returning the id has the same consequences as any other way of obtaining it. No existing guarantee changes and no owner decision is needed. Storage design is not part of the interface; the existing reservation row already holds the creation key, live balance, and cancellation marker.
- When A's observed id is usable as a distinct key, use it first as an operation key on A and then as B's creation key. Prove both routes select independently. Use an unknown id distinct from the saved ids after restart.
- Release again after topping up, using A's own creation-key text as the fresh release key. The new balance differs from the original quantity and both old operation receipts. Check that a changed creation quantity conflicts when it could otherwise be afforded, separately from checking original-quantity replay at zero stock.
- Replace the top-up race with one cancellation/read sample. Either complete result is allowed, not a miss. The barrier does not guarantee overlap or prove serial ordering. Save only ids, and probe active, cancelled, and absent state immediately after restart, before writes can repair it.

## Incorrect realizations the case must reject

- Rejecting or truncating a legal long key, interpreting JSON key text as URL escapes, folding case, or returning a different status or JSON body from id lookup.
- A miss claiming a key, exposing a failed creation, or treating an id or operation key as an alias. When a text is both A's id and B's creation key, id-first lookup must not select A on the by-key route.
- Returning the creation quantity or an old release or top-up snapshot instead of the live balance; changing stock, reservations, or replay state on lookup; or using the current balance instead of the original quantity to match creation replays.
- Returning a miss or cancellation receipt instead of `410`, including a transient miss if the read races with cancellation; changing the other reservation's lookup; allowing reuse of a cancelled key; or refunding anything other than the adjusted balance exactly once.
- Losing the live balance, creation-key association, tombstone, or historical replay replies on restart, or restoring lookup state only when a write is replayed.

## Declined or left to existing checks

- Do not keep path-specific raw-plus or malformed-selector probes. The body transport makes path decoding irrelevant, and this capability does not specify the status or body for malformed lookup requests.
- Do not add a duplicate-create/read race or repeat the existing contention, refusal, or replay matrices. Check that the stock-refused creation stays invisible, not that a third reservation can later be allocated with that key; the cancellation case already retries a stock-refused creation. No separate index, cache, or migration is required by the specification.
