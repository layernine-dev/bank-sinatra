# Conditional category filters

The API and Budget publisher use the same local decisions and matcher. No bank
request is involved. A filter applies to all saved years and future bookings on
active accounts. The selected year, search and visible accounts do not restrict it.

## Contract

`data.filters` is an ordered array of up to 100 filters. Each has a client-generated
canonical lowercase UUID `id`, an existing `category` path (1–32 parts, excluding
the Umbuchungen tree), `match` set to `all` or `any`, and 1–10 `conditions`.
Each condition has exactly `field`, `op` and a string `value`. Values and category
parts are trimmed, nonempty and at most 200 characters. Only printable
characters and Unicode space separators are accepted. Invisible formatting
characters such as soft hyphens are excluded. Text is literal.

| Field | Operators | Meaning |
| --- | --- | --- |
| name, purpose | contains, equals | Unicode case folding and collapsed whitespace on both sides |
| account_key | equals | Exact opaque key of one active account, 64 lowercase hexadecimal digits |
| amount | equals, gte, lte | Absolute EUR amount, 1–12 ASCII digits and optionally a decimal point and 1–2 digits |
| direction | equals | in for positive and out for negative amounts in any currency |

Zero has no direction. Foreign currency fails an amount condition. In either
case another condition can still satisfy `any`. Comparisons use decimals with
inclusive bounds. There is no expression or regular expression language.

## Precedence and protection

Install `category_filters.py` alongside the ledger
on both the server and publisher. Run `reset(rows)` after merging saved rows
and before settlement and PayPal.
Then resolve PayPal, manual decisions and existing merchant rules as usual.
The viewer also applies its private [account rules](RULES.md#ordered-account-rules)
before filters. The publisher does not know them, so Budget can receive a
filter's category for a booking that an account rule assigns in the viewer.
Run `apply(rows, accounts, choices)` once over all years before serializing.
For the ledger, always pass `summaries` as a set of confirmed row object IDs
(empty if none). Copy `filter_protected`, `filter_conflict`, `filter_ids` and
`filter_id` into API rows when present. Only empty protected rows need the flag.

- Filters only fill empty booked rows. Source categories, manual assignments,
  merchant rules, account rules, source conflicts and ambiguous accounts stay untouched.
  A manual decision sets a nonempty category. Clearing it deletes the decision
  and makes an otherwise eligible row available to filters again.
- Exclude synthetic PayPal observations (`observation_only`) and confirmed
  statement summaries (`statement_summary`) before matching or looking for
  transfer evidence. The ledger marks empty excluded rows as `filter_protected`
  to keep incremental updates from selecting them. Publish the summary flag
  on API rows corresponding to the confirmed IDs.
- Both paths protect possible card closing credits and omit them as transfer
  evidence. Every confirmed summary must pass `is_summary`. Unconfirmed candidates are ordinary protected
  bookings in the preview.
- Protect transfers including pending rows pointing to an active account and
  possible opposite legs within three days at the inverse amount in the same currency.
  This conservative check can also exclude an unrelated equal amount. Both
  paths use only active accounts as evidence. Deleted accounts and their
  transactions are absent from the ledger view.
- Protect PayPal funding, transfers and unresolved observations. This includes
  ordinary bank rows mentioning PayPal in name or purpose. An uncategorized
  matched purchase or an unpaired wallet Payment or Purchase can qualify. A booked
  purchase whose funding is still unmatched stays protected.
- If all matching filters agree, the first supplies `filter_id`. Different
  targets leave the row empty with `filter_conflict: true`. Only these conflicts
  carry `filter_ids`, listing every matching UUID in storage order. The original
  empty category travels with a projection as `original_category`. This field
  preserves the source for reconciliation across all local overrides. Use
  `manual` to identify explicit decisions in the API. Rebuilding drops
  stale projections and conflicts, including after the last filter is removed.

## Preview and save

POST `/api/v1/filters` with integer `year`, exact saved `previous` (null for
creation), proposed `filter` (null for deletion) and `preview: true`. Send
`revision` only on save. Updates keep the same ID and position. A new filter
goes last. Preview writes no choice. Its scope is the union of rows matching
the old or proposed condition set. Rows marked `observation_only` or
`statement_summary` are outside that scope. They are absent from the sample,
all three counters (including `protected`), the normalized cache and the row
data used to compute the revision.

- `count` counts changed category paths, including removals and restored matches.
  `rows` contains the first 100 such changes in ledger order, with booking_date,
  name, account, signed amount, currency, category before and after as `after`.
- `protected` counts matching excluded rows once each. `conflicts` counts
  conflicting eligible rows within that scope after the change. A new conflict can
  also count as a category removal. A change of filter ID alone is not a
  category change.
- Repeat the request with `preview: false` and the returned `revision`. The
  server checks the previous rule and recomputes a process-authenticated
  revision covering the proposal, saved decisions and all affected rows,
  including those outside the sample. Restarting the process invalidates
  previews, as does any saved decision change, even outside the filter scope.
  After HTTP 409, reload and preview again. Invalid inputs return 400.

Preview and save must reach the same server process. It holds its decisions
lock, resolves a complete ledger snapshot and checks source freshness before
replacing choices. The view callback returns that snapshot. It may add or remove
top-level decision aliases in its working copy. Nested values are read-only.
The server can supply a private empty list as `cache` per snapshot to reuse
normalized values across previews and saves. Clear it on category changes and
discard it with the snapshot. Read flags do not affect matching. A different
count or identity of non-informational rows in a populated cache triggers HTTP 409.

The existing atomic writer stores the list under `filters:v1` in `choices.json`
and removes that key on last deletion. Successful writes return `{}` by default.
Refresh the view after saving or apply the optional v1 delta.
Budget receives the projection on the next normal publication. Category paths
are durable decisions validated on save. Neither projection needs a live
category catalog. Malformed stored filters stop projection to avoid silently
changing assignments. The owner must repair malformed entries in `choices.json`
offline before resuming projection.
