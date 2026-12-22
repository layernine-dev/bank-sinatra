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
| lock | Lock file shared by every writer. Create its parent directory first, on storage that survives a restart. The file also records unfinished steps. |
| paypal | Optional minimized PayPal window. Use the same path for PAYPAL_WINDOW in the web service. |
| owner | Optional OS account to own published files. Omit for an unprivileged single-user setup. |
| after_write | Optional argument array to refresh downstream readers after changes. |
| fints | Optional mapping of account number to name, kind and since (inclusive ISO date). Set require_history to false only for an account with no earlier history. |
| company_export | Optional separate destination for raw company accounts. Only accounts marked company in fints and those in the optional company_only array are copied. |

Initialize from the existing complete export. Run `python3 -c 'import bank_transactions as b; print(b.install(None))'`
in the trusted installation directory after each refresh or category change. Feed
subsequent complete MoneyMoney exports to `install(files)`, a mapping of file names to
UTF-8 text. Do not send a partial set of years. Unrepresented year files are removed.
An import without any booking is refused. Use `compose(files, current())` to inspect
the proposed publication without writing. Bank-specific balances and transaction
histories may cover different periods.

The writer completes and syncs every changed file before it replaces the first one,
so a full disk changes nothing. Published files have mode 0644. If the writer creates
the export folder itself, it uses mode 0750. Grant the viewer's account access to it.

After the replacement the writer updates the valuation file and the company export and
runs `after_write`. Before the replacement it adds a line to the lock file
and empties the file once all steps have succeeded. If a step fails, the remaining ones
still run and the run ends with the error. Every later run repeats all steps until they
succeed, even without a data change. `after_write` can therefore run more than once for
the same change. If the valuation file fails during an import, the additional MoneyMoney
value of a portfolio that a provider also reports follows with the next import. Do not
empty the lock file by hand.

### Corrections and missing windows

- A source may report a booking again under the same id with another day (at most seven
  days apart) or another amount, but not both. The new version replaces the old one if
  the purpose or payment reference matches, nothing else contradicts it and the source
  also reports bookings from the old day or earlier. Otherwise both stay published.
- Trade Republic, the portals and the card readers supply no id. The generated one
  contains the day and amount, so a corrected booking appears next to the old one.
- The replaced version's keys and the owner's decision move along, unless as many similar
  bookings as before remain on the old day. The decision then stays there.
- An import does not contain bookings that only a direct source supplied. While that
  source has no usable window, for example after the account was created again, the
  writer keeps those bookings and a newer balance from the publication.
- If two sources report a different number of equal payments on one day, the larger group
  is published. It is marked `source_conflict` while its evidence is ambiguous.

### Renamed accounts

An account outside `fints` takes the name in the export. Its history, keys and decisions
follow if both sides hold exactly one account with that number, with the same UUID and
bank code, and no other account carries that UUID. Provider settings such as `AMAZON` or
`TR_CASH` select accounts by that name. Update them after a rename. Until then the reader
fails and its published bookings stay as they are.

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
failing. The FinTS accounts job cannot verify that account in the publication. It
reports a failed verification and keeps its read-incomplete marker, which does not stop
later reads. Scheduled reads continue if the saved bank parameters allow a plain read,
and the first one after the next MoneyMoney export verifies the new name. Otherwise they
fail without contacting the bank until that export publishes the new name. If the last
verified read is too old by then, start FinTS once from Bank Sinatra with owner
confirmation.

## Enable Banking publication

The provider setting `BANKS` controls collection. The publisher reads only these AIS
snapshot prefixes from `ais` and uses the newest `fetched_at` per IBAN and BIC.
The IBAN and corresponding BIC must match an existing export account.

| Snapshot | BIC | Data used |
| --- | --- | --- |
| `DKB-*.json` | `BYLADEM1001` | Closing balance, booked and pending transactions |
| `FYRST-*.json` | `PBNKDEFF` | Closing balance, booked and pending transactions |
| `Trade Republic-*.json` | `TRBKDEBB` | Available EUR cash and booked transactions |

For Trade Republic only `BOOK` rows count. Every other state is ignored. For DKB and FYRST,
rows in state `CNCL` or `RJCT` are ignored, and any other state except `BOOK` and `PDNG`
makes the snapshot unusable. A missing balance also makes it unusable, as does a counted
row without a date or debit/credit indicator, or for DKB and FYRST without a reference.
The writer then skips only this account and keeps its last publication and read time. An
import still adds its own bookings. The run names the account and the reason, and the
[audit](CUTOVER.md) reports `direct_skipped`.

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
a missing transfer. A payment that has left the reduced window keeps its links after an
import as long as all of its original bookings are still present. A wallet booking that
an import supplies later takes over the link instead of counting twice. Per-purchase choices
use the provider reference across later imports. A manual funding decision takes precedence and breaks the automatic match.

A published match stays when another equal payment, debit or refund appears within the seven
days, and when sources disagree about the number of equal debits. The new purchase stays under
review until exactly one free debit remains for it. Purchases that become known together
before the first match stay under review, too. A match ends when

- its payment or debit disappears, or the debit no longer fits the amount or the seven days
- the bank's text of the debit names the merchant of another equal payment instead
- the owner decides on the debit or its imported transfer, or sets a rule for that merchant.
  Use this to separate a match that was wrong from the start
- an import supplies the wallet's own bookings only after the match, on a day with several
  equal payments. They cannot be assigned

Review credits, other currencies, balance activity, duplicate amounts and unresolved
funding separately. A provider observation without verified funding is available
for review but adds no spending to the shared export. The published wallet balance
comes from the provider, never from summing this incomplete payment feed.
