# Offline audit

The audit compares saved provider data with the published ledger and Budget.
It writes a private report without contacting banks or changing bookings.

```sh
python3 -I reconciliation.py --export "$BANK_EXPORT" --lock "$BANK_LOCK" \
  --output "$BANK_AUDIT" --writer-config "$BANK_WRITER_CONFIG" \
  --holdings "$BANK_HOLDINGS_FILE" --budget "$BUDGET_DATA" \
  --budget-config "$BUDGET_CONFIG" --max-age-hours 36
```

Pass each holdings file separately. Use the same lock as the publisher.
The report is owned by root:banking with mode 0640. For a local installation
use `--local` for an owner-only report (0600). Set `BANK_AUDIT` in the
viewer to enable private diagnostics. Provider settings and source windows
stay outside the viewer.

Checks use the scheduled refresh limits where available and compare each
account with its own source. Booking counts include repeated amounts on the
same day and separate pending entries. Pending entries are compared only if
the source reports them. A direct window covers the requested range where
known or the observed booking span. An empty FinTS window is reported if
bookings exist since its configured start. Of several PSD2 snapshots for one
account only the newest counts. The audit applies the
[writer's rules](WRITER.md#enable-banking-publication) for transaction
states. If the writer cannot use the snapshot, the audit reports
`direct_skipped` and compares nothing, because the ledger still shows the
previous read. If an import is newer than the last direct read,
its balance, pending entries and bookings from the day of that read onwards
are not compared. Older imports remain in the ledger. Uncertain identities
stay available in `coverage` for diagnosis. They do not authorize a merge,
transfer of decisions or change to a booking.

Inspect `checks` for currency and balance differences, missing transactions,
inconsistent valuations, unresolved PayPal funding and Budget differences.
The v1 `cutover.reasons` array lists the distinct active issues. The report
never enables or disables a provider.
