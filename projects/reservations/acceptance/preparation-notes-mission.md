# CO2-007-G5 P — mission acceptance handoff

This change prepares verification; it neither implements nor accepts the product.
Run every protected case as before. `resource-list-regression` starts at the
catalog without submitting any date selection, follows the named resource's
actual link and checks its all-date list, whether inline or linked. It does not
look for mission features. For `mission`, require both the staged HTTP probe
and the executable semantic run below, plus the direct evidence in this handoff
(scripts disabled). A green discovery/download smoke probe alone is not a pass.
If a valid entry is reached only through a native step the portable probe does
not follow, verify discovery from the existing interface and record the steps
and HTTP exchanges. Distinguish a probe limitation from a missing journey.
Neither a hidden marker nor a hand-constructed URL substitutes for an offered
journey. No candidate-supplied pass flag is evidence.

## Run the semantic assertions

Use a **verifier-owned** Python observer (not candidate code) to map actual
native HTTP journeys and the documented download into observations. Run
`check.py mission before /path/to/observer.py` on a fresh disposable store.
Restart the actual server with the same `/data` and run
`check.py mission after /path/to/observer.py` with the same `/observations`.
Use a separate fresh store for the no-argument smoke probe. The stock two-arg
runner runs only that probe; it does not supply the observer or establish
semantic acceptance. No observer module, special route, template, schema,
field, hidden value, or serialization format is required of the product.

The observer uses the passed `BookingHTTP` client. Its job is to issue native
requests and decode **observed** facts, not to assert or reconstruct expected
results. Follow actual offered links and submit actual controls; retain the
HTTP exchanges and the download/documentation used for the mapping. Map
identity consistently from the product's actual references, not from booking
order or expected labels. Do not silently discard duplicates, broken links,
unknown references, or extra business records, or fill in missing facts with
fixture values. The following are local Python return values, not wire shapes:

| Observer function | Return value from the journey |
|---|---|
| `create_customer(web, seed)` | `(durable_ref, submitted_fields)`; choose distinctive valid values using the seed. The expected fields come from the actual write input (with any documented normalization), never the readback. |
| `edit_customer(web, ref, seed)` | Expected editable and retained fields after the actual native edit, based on the prior verified facts and the submitted change. |
| `customer_refs(web)`, `profile(web, ref)` | Discovered directory references and the customer fields read from the selected customer journey, respectively. |
| `book(web, resource, day, key, quantity, ref)` | `BookingHTTP.exchange` response from the final effective booking POST, **without** following its result. The separate-client read checks committed associations before result navigation. |
| `customer_bookings(web, ref)` | `(scope, detail_documents)`; scope is `all` or visibly scoped `active`. Open each offered booking exactly once per observed list item, even if repeated or wrong. Use actual booking documents, including supported inline views, to check identity/current facts/history via the protected hooks. |
| `utilization(web, day)` | One `[resource_name, shown_day, mode, value, denominator]` per observed named-resource cell for that day. `units` carries used and total; `ratio` carries the displayed fraction and its rounding increment as exact decimal values (zero increment for an exact fraction represented exactly). Convert percentages to fractions. Read both context and value from the report, not the catalog or expected pool. |
| `export_snapshot(web)` | Decode the actual native download as described below. |

For the download, the oracle compares default `stock`, named `resources`
(name/capacity), `customers` (reference/fields), `bookings`, creation `bindings`
(key/booking identity), and operation `receipts` (operation, affected booking
identity if any, original input, original outcome). The booking projection in
`MissionOracle.export` names the facts to extract, including ordered history,
original and current keys and quantities, status, and resource/day/customer
links or their absence. Resolve internal references from the download to the
corresponding verified public identities; distinguish named from default and
assigned from unassigned. Operands/outcomes may be derived only from facts
unambiguously represented in the download. Original successful creation maps to
its original key, target, quantity and resulting identity; the fixture records
these on creation. Other original receipts are recorded losslessly at commit,
including a receipt that stopped replaying after cancellation. Extra persisted
business facts outside the oracle projection also require direct reconciliation
as described below. The observer must use lossless numbers for decoded receipt
facts; booleans are not numbers. Dictionary order and collection order except
ordered business facts such as history are immaterial.

The executable fixture uses two customers with different bookings in the same
resource/day and a third unused customer. It checks exact membership (including negative controls),
changes in the same dated pool from full to partially used across release and
cancellation, another resource/day at a different utilization, and idle pools.
It compares fresh, populated and restarted snapshots using submitted inputs,
observed identities and original operation outcomes, not a second export as its
oracle. Replay and the following direct checks still matter; the projection
alone does not establish that the app's native flows, deployed environment or
snapshot behavior are correct in all cases.

## Verification record to collect before freeze

Use disposable stores, not an owner store. Capture GET bookmarks, POST inputs,
responses and independently obtained facts. For native operations, observe the
commit via a separate read client **before** following a result link or
redirect. Follow the actual intended submitter (including search, choice and
review steps); ordinary viewing, refreshing and downloading must not repair
or change committed state. Verify outcome, recovery and continuation from the
operator's perspective, not incidental HTTP status, labels or markup.

1. **Fresh state and fixture.** Before writes on a fresh store, follow the real
   export journey and decode using the supplied documentation. Compare to the
   empty business state and initial stock. Then create two distinct customers
   for linked bookings and a third to remain unused, with distinctive values in
   the actual persisted fields offered by the application. Discover each via native navigation and edit
   the first customer's information, using changed values in the fields the
   implementation allows. Verify saved edits via a fresh read. Seed named
   resources (different capacities), one unused, with dated and undated
   bookings, including a customerless booking. Use a leap day and its next
   day (e.g. 2032-02-29/2032-03-01); include an idle resource/day. Keep keys
   with significant whitespace and non-ASCII text. The standalone fixture can
   be reused for the protected-state part, not as a substitute for linked cases.
2. **Linked native lifecycle.** Use the booking journey to choose the first
   customer and create a dated booking for more than one unit. Verify correct
   resource, date, customer, ID, key, balance, stock and first history event;
   open it from the customer view and save a durable GET link. Book for a
   second customer and check both views have exactly the matching identities,
   with neither the other customer's nor customerless bookings. Exercise the
   offered native release, extend, transfer and cancel journeys on this one
   booking. At the applicable steps, check the affected day's availability,
   current key and aliases, customer view, saved link and browser history in
   order (create, release, extend, transfer, cancel). Keep another pool as a
   control. After editing customer information on an existing association,
   compare the booking, history and balances to the preceding checkpoint.
   Verify equivalent native creation and management replays, including a
   replay after later operations have changed the balance, and protected
   targetless JSON creation replay; use the protected cancellation rules.
   Check no extra events, stock changes or duplicate bookings. An otherwise
   equivalent creation retry selecting a different customer may clearly refuse
   or replay the original association, but it must not change it or any other
   committed fact. Check a customerless booking still works; an active-only
   customer view is valid if labelled and cancellation preserves the booking
   link, history and association in committed state and in export.
3. **Invalid customer and correction.** Where a native submission carries an
   identifiable customer reference (visible or hidden), change just that
   reference to a nonexistent customer and send the actual write. Check usable
   feedback, absence of the fresh key from lookup, no booking/history/stock or
   association change, and no successful receipt. Then use the application's
   own correction path, selecting an existing customer, and successfully book
   **with the same key**. For opaque choices, inspect the real carried choice
   and verify how a reference to a nonexistent customer is handled; exercise
   the real invalid/stale submission and native recovery where expressible.
   Do not demand an unadvertised parameter or an editable ID field.
4. **Utilization and resource-list scope.** Follow the native reporting
   controls for both days. Compare each named resource/day's displayed
   utilization to the sum of active current units in that pool divided by its
   configured capacity; include an idle result, and compare again after a
   balance change and cancellation. Use visible labels, headings or axes to
   identify context; dates can be columns and used/total or a labelled rounded
   ratio can convey the result. Do not infer report values from G4's catalog;
   separately confirm its protected availability. If default or undated
   utilization is offered, compare to the actual independent pool. From a named
   catalog entry, check the all-date list for exact rows/current keys/balances
   and working links (including the undated row), with a cancelled and
   different-resource booking excluded. If filtered views are offered, compare
   membership to their displayed scope; empty rows do not prove the scope is a
   valid Gregorian day. Shared detail sections and linked and inline copies
   are fine: match by resource, selected scope and contents.
5. **Populated download.** Take a snapshot after changes and cancellation,
   retaining the unused customer and resource. Decode from the shipped format
   documentation, without reverse engineering the implementation. Check the
   documentation actually describes decoding, references, absence and original
   operation inputs/outcomes. Reconcile with the independent operation ledger,
   protected reads and every field the candidate actually persists as business
   information (not just the fields exercised by a fixed fixture). Check exact
   keys including aliases, association/reference integrity, original booking
   inputs, current balances, history order, cancelled rows, resource capacities
   and default stock. No missing, duplicated or invented business facts;
   equivalent normalized/derived facts are fine. Record original receipts at
   operation time, not by recomputing a replay after the fact. Verify complete
   receipt contents including nested fields, including historical receipts that
   are no longer replayable after cancellation. If comparing JSON, decode both
   original responses and export losslessly (e.g. parse both integer and
   fractional numbers as `Decimal`); compare recursively with type awareness
   (`true` is not `1`), exact mapping member sets and ordered arrays. Booking
   identity follows the protected API, not an export-specific ID type. Do not
   demand identical JSON bytes, a single JSON document, or the API wire layout.
6. **Publication and snapshot overlap.** On a populated store, prepare a new
   dated customer-linked booking and an affected read (prefer a full export
   containing the association, pool/history and new booking, or a customer
   booking view exposing the actual link and booking facts). Issue the real
   creation POST and read in independent clients with a start barrier; record
   send-to-response intervals and reconcile against complete pre- and
   post-commit checkpoints. Overlapping intervals allow either complete side;
   disjoint intervals require real-time order. Reject partially published
   booking/association/history, double counting and mixed balances. No result
   navigation may publish the booking. Also overlap a native balance change
   with a download and check quantity, ordered history, pool and receipt agree
   with the same committed side; a release-only race cannot check association
   publication. If requests did not overlap, retain the order check and repeat
   for overlap evidence. These observations catch inconsistent results; they
   are not a proof of every possible schedule.
7. **Candidate restart.** Restart the candidate on the same disposable state.
   Before any retry or repair, repeat the populated snapshot comparison, open
   saved links, view the edited customer and associated bookings, and repeat
   utilization for the same dates. Then verify equivalent replays against the
   observed outcomes, including keys/aliases and their post-replay effects.
8. **Protected-store upgrade (separate required run).** Seed using the actual
   protected executable, not the candidate making legacy-shaped writes. With
   the edited verifier mounted, run `check.py resource-list-regression before`
   against protected main, with its own `/data` and writable `/observations`.
   Keep the observations and record original creation outcomes, any additional
   original receipts needed for export comparison, and pre-upgrade browser
   bookmarks. Shut down the protected server and take a consistent copy of its
   full data directory. Start the candidate against the copy and use
   `check.py resource-list-regression verify` with the original observations
   as a read-only HTTP checkpoint. Verify old links, IDs, named/dated and
   undated availability, noninitial default balances, cancelled bindings,
   history and customerless associations from reads and the full export before
   sending any retry or write. Then run `resource-list-regression after` for
   recorded JSON receipt replays, and verify the remaining protected replays.
   Keep histories as recorded; no backfill of events that never existed is
   required. Confirm new native linked booking works alongside upgraded data.
   A same-version restart does not replace this evidence.
9. **Deployment.** Review the deployed entry point, build/run configuration and
   imports: a single integrated Python standard-library server, no new services
   or dependencies, persistent state under `/data`. Run on the deployed entry
   point. Verify complete same-origin native journeys in a browser with scripts
   disabled and no additional credentials, usable outcomes, and no needless
   navigation. HTTP success alone does not establish these properties.

## Defect classes and challenge disposition

Adopted: reject missing/duplicate/wrong-resource/cancelled rows and stale
keys, balances or links in the all-date resource list. Isolate that assertion
from all new features. Reject unavailable native paths, lost or stale customer
associations, key consumption on refused creation, partial publication,
incorrect utilization by resource/date, missing or misleading documentation,
incomplete or mixed snapshots, altered originals or broken references, and
restart or real upgrade loss. Keep targeted checks before navigation; do not
reconcile the entire export after each write or duplicate the protected suite.

Adopted: remove the draft's schema, MIME, GET-link, field/ID/null and receipt
shape assumptions. A documented ZIP of tables or separate binding/receipt
collections can pass. Compare exact original facts using compatible numeric
decoding on both sides. Do not require a particular customer profile or name,
current name on every booking page, cancelled rows on an explicitly active-only
view, mandatory undated/default reporting, or success when customer selection
changes on a retry. A separate reassignment action is an implementation choice,
not a side effect of protected actions or a required journey. These choices do
not need owner approval; changing the protected guarantees or mandating those
narrower policies would.

Adopted: use the protected hooks and three discovery hooks, not a new generic
browser model. Use an independent observer for GET searches, POST choice buttons,
review/confirm, shared views and alternate reports/downloads. This keeps the
checks on meanings rather than inventing product hooks to select customers,
drive forms or decode a fixed export schema. Markup shape or the first
serializable action is not evidence of an operator journey. The direct checks
above are required evidence, not permission to skip the behavior.

Not demonstrated as requested: the current checked-in product failing the
standalone all-date list assertion. The baseline observations contradict that
premise. In this revision the undated detail summary links to an independent
list endpoint that returns all active bookings for that resource. An empty
undated summary's internal row set does not imply omission on the linked page.
The protected `dates` case already tests this with an undated fixture. Do not
force a red result by requiring an inline table or by breaking the server.

## Evidence from this preparation run

- Protected revision `ffc463dd03e1eaf61aee992d04a68f9eba0524b3`:
  all 17 pre-existing checks/staged cases passed both `before` and `after`.
  Local HTTP runs used a fresh temporary database and observations per case,
  loopback port 8080 and a real server process restart between phases. Only
  the database and observation paths were redirected for those disposable runs.
- The revised `resource-list-regression` passed `before`, `after` and the
  read-only `verify` checkpoint. A separate disposable server run replaced the
  linked listing's rows with an empty list only for Studio Café, leaving the
  date-selected inline renderer alone. The plain-link probe reached the linked
  list and rejected zero rows where it expected the three current keys
  ` Mission moved & café + `, `Mission leap day` and `Mission next day`.
  This demonstrates the membership failure independently of mission features;
  it is fault injection, not a baseline reproduction or a product patch.
- Baseline `mission before` rejected missing customer, utilization and export
  entries after the protected-state fixture passed. A baseline `after` is not
  meaningful when `before` fails. The semantic comparator accepted a correct
  synthetic projection and rejected 15 one-at-a-time defects, including cross-
  customer browsing, booking-count utilization, wrong day, missing idle cell,
  broken export customer/resource/date links, missing unused/cancelled records,
  duplicate and misdirected aliases, reordered history, recomputed receipt and
  a boolean substituted for a nested receipt number. These challenges exercised
  the assertions, not a conforming application's HTTP implementation.
- No conforming realization was run. Green semantic mission phases, direct
  browser/deployment, concurrency and protected-to-candidate upgrade evidence
  remain outstanding. Do not freeze the standard as fully validated or infer
  product acceptance from preparation. No live owner data or product source
  was changed.
