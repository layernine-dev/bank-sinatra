# Historical FinTS evidence

The writer can corroborate an existing booking with an older FinTS observation
without moving the start of the FinTS overlay. For each successfully composed
account, pass only booked FinTS store entries whose `booking_day` is strictly
before its configured `since` date. Use the same `converted` function and JSON
number handling as the overlay. Keep these observations separate from the
published rows. Call `historical_evidence.annotate(records, direct_rows,
booking_links)` after merging sources and linking decisions.
Both inputs must have the writer's required booking fields and valid decimal
amounts. A missing bucket field is an input error. Dropping malformed rows
could turn an ambiguous group into a false match.

## Matching

* Group by account number, account name, booking day, exact decimal amount
  and currency. Consider only booked records. Require equal group sizes,
  distinct identities, no source conflict and a matching value date per pair.
  Published IDs must be unique within the group. Repeated FinTS IDs within
  the account's supplied booked observations disqualify every affected group.
  Leave groups with malformed `additional_sources` unchanged. The field may
  be absent, null or a list.
* Apply the writer's `booking_links` to each pair in isolation. This includes
  its ordinary name or purpose match when the other field is missing and
  there is no conflict. Its reference, mandate, creditor and counterparty
  checks also apply to the fallback below.
* For a failed comparison, require the same nonempty counterparty account
  and nonempty names on both sides. Require matching nonempty purposes
  under the writer's case and whitespace rules.
  The imported purpose may contain one extra literal `TAN: ` marker with a
  single space. Keep the following token and compare it case-sensitively.
  Names must match under the writer's rules or one name must match a complete
  component of a two-part name separated by ` / ` exactly. Retry only when
  at least one formatting rule applies. Require the writer to confirm the
  resulting pair using comparison copies.
* Every row must have exactly one candidate, and each candidate must be used
  exactly once. Leave the entire group unchanged on any ambiguity. Never use
  file order to resolve a tie.

## Effect

The return value counts records changed in this call. Set `direct_source` to
`FinTS` when absent, or append `FinTS` once to `additional_sources` if another
direct source is primary. Existing evidence remains intact. An integer ID
continues to identify a MoneyMoney import. The helper copies no booking fields
from the observation and leaves `enriched_by` unchanged. Applying it again to
the same records returns zero. If an upstream merge reconstructs a row without
its provenance, the helper can count it again. The writer owns carry-over
between publications and the ledger owns presentation of additional sources.

The helper performs no I/O. It preserves rows, ordering, keys, amounts,
dates, categories and decisions. It has no access to balances or cutoffs.
For operational inspection, compare the records in memory before and after
annotation excluding only those two provenance fields. Report aggregate
counts only. Never log booking text or comparison values.
