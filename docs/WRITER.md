# Transaction publication

For standalone viewing use the [importer](IMPORT.md). To combine bank feeds with a
MoneyMoney export, run the publisher as a separate collector account. The process
loads a private JSON object from `BANK_WRITER_CONFIG` (default
`/etc/banking/writer.json`). Use absolute local paths, mode 0600 for configuration
and 0700 for private directories. This file authorizes commands and paths. Keep it
outside the export and never allow web clients or imports to edit it.

| Key | Value |
| --- | --- |
| export | Dedicated export folder containing Konten.jsonl and one YYYY.jsonl per year. |
| store | FinTS and portal state directory, including adapter subdirectories. |
| ais | Enable Banking snapshot directory (`STORE` in the provider settings). |
| choices | The server's choices.json in STATE_DIRECTORY. It may be absent initially. |
| lock | Lock file shared by every writer. Create its parent directory first. |
| paypal | Optional minimized PayPal window. Use the same path for PAYPAL_WINDOW in the web service. |
| owner | Optional OS account to own published files. Omit for an unprivileged single-user setup. |
| after_write | Optional argument array to refresh downstream readers after changes. |
| fints | Optional mapping of account number to name, kind and since (inclusive ISO date). Set require_history to false only for an account with no earlier history. |
| company_export | Optional separate destination for raw company accounts. Only accounts marked company in fints and those in the optional company_only array are copied. |

Initialize from the existing complete export. Run `python3 -c 'import bank_transactions as b; print(b.install(None))'`
in the trusted installation directory after each refresh or category change. Feed
subsequent complete MoneyMoney exports to `install(files)`, a mapping of file names to
UTF-8 text. Do not send a partial set of years. Unrepresented year files are removed.
Use `compose(files, current())` to inspect the proposed publication without writing.
Bank-specific balances and transaction histories may cover different periods.

### Renamed FinTS accounts

A MoneyMoney rename of an account in `fints` is accepted when the publication and the
export each hold exactly one account with that number, both with the same UUID and bank
code, and no other account carries that UUID. Anything else stays ambiguous: the
published account is kept and the run reports it. The name in `fints` decides the
published name.

- Old name kept in `fints`: the export's rows return to the old name. History, keys,
  rules and decisions stay unchanged.
- `fints` set to the new name: the published account moves to it once. Each row keeps its
  earlier key in `previous_key` and an owner's decision in `decision_origin`, including
  pending rows. Konten.jsonl records the earlier names in `previous_names`, newest
  first. Rules saved under them keep applying, the newest name first, until a rule is
  saved under the new name.

If `fints` already names the new account before MoneyMoney exports the rename, the
writer's FinTS-only refresh keeps the published account and notes it instead of
failing. The FinTS accounts job still cannot verify that account in the publication,
so it reports a failed verification and keeps its read-incomplete marker. Scheduled
reads then stop without contacting the bank. After the next MoneyMoney export
publishes the new name, start FinTS once from Bank Sinatra with owner confirmation.

## Enable Banking publication

The provider setting `BANKS` controls collection. The publisher reads only these AIS
snapshot prefixes from `ais` and uses the newest `fetched_at` per IBAN and BIC.
The IBAN and corresponding BIC must match an existing export account.

| Snapshot | BIC | Data used |
| --- | --- | --- |
| `DKB-*.json` | `BYLADEM1001` | Closing balance, booked and pending transactions |
| `FYRST-*.json` | `PBNKDEFF` | Closing balance, booked and pending transactions |
| `Trade Republic-*.json` | `TRBKDEBB` | Available EUR cash and booked transactions |

Trade Republic available cash stays separate from the booked closing balance.
Adding another bank to `BANKS` alone does not publish its snapshots. FinTS
and portal readers use separate inputs. PayPal follows the path below.

## PayPal

For PayPal, point `paypal` at the reduced `PAYPAL_WINDOW` file produced by
the collector. The publisher never merges raw PayPal AIS snapshots.
One active PayPal account is required. The reduced PSD2 feed includes purchases,
credits and expected balances. A unique EUR purchase can be attributed to a single
booked PayPal debit of the same amount on another account within the following seven
days, including the purchase day. The match must also be unique in reverse.
The purchase inherits the spending category unless explicitly categorized. The
funding debit and an observed matching wallet transfer become Umbuchungen. The
writer preserves their previous categories in paypal_original. It never fabricates
a missing transfer. Per-purchase choices use the provider reference across later
imports. A manual funding decision takes precedence and breaks the automatic match.

Review credits, other currencies, balance activity, duplicate amounts and unresolved
funding separately. A provider observation without verified funding is available
for review but adds no spending to the shared export. The published wallet balance
comes from the provider, never from summing this incomplete payment feed.
