# Replacing the reference feed

Keep MoneyMoney running while the evidence is incomplete. Reconciliation reads
saved data only. It never requests bank access, edits a booking, refreshes Budget
or switches a provider. The only output is the private audit report.

## Run the comparison

After an [offline import](IMPORT.md), use a separate report path in a private
directory. The reference must contain the original JSONL files under `files`.
Local mode requires a regular reference file owned by the caller with mode
0600 and creates the report with the same protection. Use a stationary export
or pass the publisher's `--lock` when a writer is active.

```sh
python3 reconciliation.py --local --export "$BANK_EXPORT" \
  --reference "$BANK_REFERENCE" --output "$BANK_AUDIT" --max-age-hours 36
```

The scheduled installation keeps the existing shared locks, root:banking
ownership and mode 0640 for reference and report. Run the existing hourly
audit after statement analysis and Budget generation. Pass the private
[writer configuration](WRITER.md) to compare saved direct windows.

```sh
python3 -I reconciliation.py --export "$BANK_EXPORT" --lock "$BANK_LOCK" \
  --reference "$BANK_REFERENCE" --output "$BANK_AUDIT" \
  --writer-config "$BANK_WRITER_CONFIG" --holdings "$BANK_HOLDINGS_FILE" \
  --budget "$BUDGET_DATA" --budget-config "$BUDGET_CONFIG" \
  --documents "$BANK_STATEMENTS" --max-age-hours 36 --statement-max-age-days 45
```

To compare archived Miles & More statements, add `--miles-pdfs` with a
private glob for those PDFs. It requires `--writer-config` and, in fleet mode,
`--pdf-user` naming the unprivileged account that opens the PDFs. Earlier
proofs from the previous report are kept when a provider window moves on.

Repeat `--holdings` for each independent position file. Supply both Budget
arguments together. Local mode permits omitting Budget and document inputs.
Missing evidence stays open. Use trusted configuration outside the export.
The audit reads the configured FinTS store, supported card and portal windows,
AIS snapshots and reduced PayPal file. It ignores writer commands and does
not open bank sessions. A missing writer configuration leaves direct coverage
unverified. Keep the matching `ledger.py` beside the script.

Daily freshness applies to provider timestamps and generated reports. File
age cannot establish when a bank refreshed. The monthly limit defaults to
45 days for statement dates, quote dates and statement-based portfolio
snapshots with cash. Choose limits for the installation. A recently rewritten
index can still describe stale statements.

## Read the evidence

Read `audit` in the [v1 data response](API.md) or the report directly.
Check `generated_at` against the hourly schedule first. Missing, stale or
unreadable reports and absent decision fields provide no clearance. A
successful service exit means the report was published. It can contain
warnings. Keep the report private. Account labels are temporary ordinals
within a single run.

* **Accounts.** `coverage` includes the union of active accounts. Reconcile
  the reference and publication across all years, currencies, signed amounts,
  booking dates, booked and pending occurrences, original categories and
  recorded overrides. Inspect source conflicts before relying on projections.
  Declared capabilities describe the adapter. They do not prove delivery.
* **Direct windows.** Compare each independently bound window with both
  `reference` and `published`. `outside_direct` counts target occurrences absent
  from the direct data. [Verified statement summaries](API.md#get-apiv1datayearyyyy)
  are reported separately in `statement_summaries` and excluded from direct
  payment comparisons. `missing_in_window` counts the booked subset inside
  the inferred 90-day request for AIS and the FinTS card, or between the
  first and last observed bookings elsewhere. `missing_pending` is separate.
  `only_direct` counts the reverse difference. `identity_unverified` flags
  overlapping occurrences without reciprocal one-to-one evidence. Within
  each matching day, signed amount, currency and booking status, the audit
  first considers unique typed source IDs, then unique end-to-end references,
  then compatible merchant and purpose fields. Identifier uniqueness is
  required across each account window. Placeholders and generic reference
  numbers provide no evidence. Conflicting counterparty accounts or explicit
  end-to-end references block a match. Repeated amounts can remain partially
  unresolved. This comparison never updates writer IDs or clears stored
  source conflicts. Review merchant and purpose evidence privately. A matching
  amount or a continuous span alone cannot prove completeness. In particular,
  look for omitted statement credits even if the publisher retained them.
  Available cash and expected balances cannot substitute for closing balances.
* **PayPal.** `paypal` checks the whole observation window, including payments
  omitted from publication. A purchase needs a unique booked funding debit
  in both directions under the [writer rules](WRITER.md), a unique purchase,
  correct links and transfer categories on the funding legs. Check refunds
  separately. Resolve ambiguous amounts and manual decisions against the
  source. Never add observations to spending or invent a missing transfer.
* **Holdings.** Compare lots, quantities, dated quotes, recalculated values
  and portfolio balances. Review missing identifiers and cash activity
  separately. Holdings alone cannot establish transaction history.
* **Documents.** `archive_hashes` checks the reference PDFs against the adjacent
  `inventory.json`. `statement_entries` compares entries on available statements
  with bookings. `statement_scope` counts active accounts with a successful
  entry comparison. Reports must match the current card's name and account
  key. A legacy report without a key requires the same card in both exports
  and a unique name across them, including archived accounts. An unbound
  report or a mismatched key leaves the group unresolved. Check errors,
  unmatched entries, duplicate dates and age separately.
  `statement_gaps` counts intervening calendar months without a closing
  date among readable statements for the card. A later statement can include
  bookings from those months. This observation alone cannot establish whether
  bookings or documents are missing. It remains an informational unknown.
  Verify each issuer's schedule and delivery independently.
  `document_delivery` remains open even when all reference files and
  statement entries match.
* **Budget.** Check the configured bank start, tiles, dates, spending years,
  monthly cells, row sums and category totals. Include pending items and
  refunds as the consumer does. Keep account and category views separate.
  Investigate overlapping rules and transfers counted as category spending.
  Aggregate agreement still needs booking-level attribution and an independent
  review of forecasts, card settlements and user decisions.

## Decision and follow-up

Each check has a `scope` and a `blocking` flag. The default scope is
`active`. Comparisons for accounts marked deleted in every available source
are `historical`. Missing historical timestamps and missing positions in
archived portfolios with matching explicit zero balances remain visible as
informational unknowns. Category comparison is `not_applicable` only if both
ledgers have no rows. Historical monetary or booking differences, absent
accounts, and unresolved active evidence continue to block replacement.
`cutover.reasons` lists distinct blocking codes before the final decision
check. Match codes to `checks` for details. With unresolved evidence `cutover.ready` is
false and `cutover.decision` is `keep_reference`. The current inputs cannot
establish independent document delivery, Budget lineage or a complete
parallel cycle. These remain explicit blockers even when numeric checks pass.
The value `review` is reserved for eligibility for manual review.

Observe a full statement cycle with scheduled refreshes and explicitly
owner-started collection. Verify that the next regular run preserves
categories, pending settlements, historical rows and one expense per purchase.
Record verified exceptions and source obligations privately. Keep the original
source available until all gaps have independent evidence and the owner
authorizes a change. If a replacement diverges, retain the reference feed,
pause the switch and reconcile the affected windows before proceeding.
