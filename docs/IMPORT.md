# Import saved MoneyMoney history

Use Python 3.11 or later with the standard library. Run from the assembled release directory
with two trusted MoneyMoney exports from the same database and refresh. Keep
both inputs and the new output directory outside the checkout.

```sh
python3 import_money.py /private/export-accounts.plist /private/export-transactions.plist /private/normalized
```

The account plist contains an ordered array of accounts and groups. The history
plist contains a dictionary with a `transactions` array or the array itself.
XML and binary plists retain typed dates, numbers and flags. The importer
does not open MoneyMoney, access the network or read its database.

Supply all accounts and the full booking range. Empty inputs, duplicate account
UUIDs and unmatched transactions fail before writing. A partial date range
cannot be detected. Repeated transaction IDs are kept and reported as a
warning. The destination must be new and its private parent must
exist. The importer writes into a hidden directory beside the destination
(mode 0700, files 0600) and renames it once every file is complete. After an
interrupted run, remove a leftover `.NAME-*` directory. It contains bank data.

- `Konten.jsonl` contains accounts in source order with group paths, balances,
  portfolio status, refresh time and UUID. Groups have no separate rows.
- `YYYY.jsonl` contains booked and pending rows by booking year, ordered by
  booking date, account name, account number and numeric transaction ID.
  Amounts are JSON numbers with two decimals, or with all digits when finer.
  Use decimal parsing for financial calculations.
- `category` is an outermost-first array. Backslashes separate levels.
  Forward slashes inside names survive. Missing categories become `[]`.
  The booking files contain only assigned paths. Rules, unused categories,
  checkmarks, category IDs and window settings are outside this format.
- `reference.json` is written on every command-line import, including imports
  with only the two required plists. Its `files` object stores the original
  normalized text of `Konten.jsonl` and every `YYYY.jsonl`, including pending
  entries and duplicate bookings. Allow space for this second copy of the
  history, including JSON escaping.

For reconciliation in private owner mode, pass this file as `--reference`
and the live JSONL directory as `--export`. Later publication or category changes
leave the embedded import unchanged. Keep the reference private and out of
the publisher's file mapping. To replace a legacy accounts-only reference,
repeat the import from the original matching plists into a new directory.
Reconstructing it from a modified ledger would hide differences.

Use the output as the export folder for the local index. In Python,
`import_money.import_files(accounts_path, transactions_path)` takes two
`pathlib.Path` objects and returns a mapping of filenames to JSONL strings
compatible with the existing bank writer. Treat each import as a complete
source snapshot. Appending snapshots duplicates history and retains obsolete
pending rows. Publication, provider reconciliation and user decisions remain
separate from conversion.

Include optional `--categories FILE` and `--portfolio FILE` from MoneyMoney's
separate plist exports to recover unused category paths, original rule expressions
and portfolio snapshots. These are stored alongside `files` in the reference.
The standalone launcher reads `reference.json` from the export directory.
For direct server launch, set `BANK_REFERENCE` to its path. Original rules
are displayed verbatim and never executed as code.
