# Read-only providers

Use a private installation directory outside the source checkout. Copy the required modules
there and add a trusted, operator-owned `banking_site.py` next to `provider_settings.py`.
This optional Python module overrides the documented defaults in `provider_settings.py`.
Keep secrets in separate files readable only by the collector. Never install a site module
from an account export. Directly executed adapters also support `BANK_LIB` pointing to the
trusted installation. Use Python 3.11 or later. Run each collector with the minimum local
permissions for its private state. Keep the web service separate from bank credentials.

In the private site module set the exact unique account names for enabled
collectors only. HALL, MILES, AMEX, AMAZON, ADVANZIA, SUTOR and RAISIN select
accounts from the export. TR_ACCOUNT and TR_CASH select the two brokerage
accounts. Set VR_NAME to the institution label used for statement filenames.
Account selectors are unset in the distribution.

* Enable Banking AIS requires OpenSSL, an active read-only application, a registered
  callback URL ending in `/callback`, and `application-id` plus `private.key` under
  `AIS_CONFIG`. Configure `BANKS` as a mapping from German bank names to their PSU type
  (`personal` or `business`). Create private `STORE` and the parent of `PAYPAL_WINDOW`;
  only the latter window may be shared with the ledger. Run `python3 enable_banking.py serve`
  behind a private TLS proxy to loopback port 18444. Links and callbacks carry secrets
  in their path or query. Keep the proxy from logging request lines for this site.
  Use `authorize BANK` only with the owner present. Treat the result as a secret.
  Schedule `fetch` for existing sessions, with more than two hours between slots.
  Any bank that cannot be read fails the run after all others were read. A
  [repeated run](#repeating-scheduled-reads) skips banks read within the last two
  hours. Refused access (HTTP 401, 403 or 429) alone exits with 75. Observe the
  banks' limit of background reads per day, usually four.
  For optional renewal reminders set `PUBLIC_URL`, `NOTIFY` (argument list reading a
  message from stdin) and the reminder process's private `STATE_DIRECTORY`.
* FinTS uses the [bundled fints-backup reader](OPERATIONS.md#fints). Set `LOGIN` to the FinTS environment
  file and `FINTS_PYTHON` to the Python interpreter in that installation if it
  differs from the writer's interpreter. For Miles also set `MILES_ENABLED = True`,
  `MILES_LOGIN` (JSON with FINTS_USER_ID, FINTS_PIN and medium) and `MILES_COMMAND`
  (Python in the FinTS environment running miles_card.py). Configure the writer
  before running `python3 fints_sync.py`. Initialize each login with the owner present
  using `--tan` for accounts or `--miles --tan` for the card in a private terminal.
  Never schedule these commands or the owner batch commands below.
  The Miles card reader supplies bookings and balance only. For independent
  PDFs, add a Miles & More command running portals.py miles in the owner-started
  statement batch. It requires the same bank login, BestSign and the Ardia browser.
  It selects statements by masked card suffix and date, then signs out.
* Schedule `amazon.py --transactions` only with a dedicated browser profile. It
  opens the transaction view and leaves documents alone unless
  [scheduled documents](#scheduled-documents) are enabled. With the private
  opt-in `CARD_LOGIN`, the registered profile can sign in again on expiry.
  Only enable this for logins that do not initiate an approval.
  The collector closes its own tab and leaves the profile session intact.
  The portal labels recent bookings relative to the current day. A read that
  would start in the last two minutes of a day waits until after midnight.
  Register `amazon.py` without arguments in `COMMANDS` for statements. Only the
  batch sets `BANK_OWNER_STARTED=1` after consuming a fresh owner request.
  Never set that flag in the service environment. A sign-in that the portal does
  not confirm leaves `amazon-paused` beside `STATE`. Scheduled reads then
  stop until an owner-started read signs in.
* For statement collection set `COMMANDS` to a map of bank names to argument lists.
  Each command must write dated PDF files to the working directory `PRIVATE`.
  Set `STATEMENT_MIN_PDFS` by command label in the private site module. The
  default is one. It does not apply with a private `STATEMENT_PLAN`, where a
  missing document stays eligible for the next batch. Set two for Trade Republic.
  Set zero only for data-only
  collectors such as Raisin or incremental readers such as `vr_statements.py`
  that can legitimately finish without files. These commands must exit nonzero
  on incomplete reads. A successful exit below the minimum leaves the bank
  pending for an explicit retry.
  After eight minutes the batch sends a reader SIGTERM and allows one more
  minute to close its tabs before it ends the process. Give the service that runs
  `collect` enough time for all readers.
* Readers run side by side. `amazon.py`, Amex and each `portals.py` portal get
  their own folder below `PRIVATE`. The card reader and `portals.py miles` share
  a login and run one after another. So do all other commands, which work in
  `PRIVATE` itself and may keep a ledger there. A reader finds its progress and
  prompt files through `BANK_BATCH_SLOT`.
* The next owner batch also offers readers whose scheduled runs are paused, even
  if no statement is missing. It recognizes `amazon.py`, `portals.py sutor`,
  `portals.py schwaebisch`, Amex and `FINTS_READERS` in `COMMANDS`. List a
  reader behind a private wrapper script in `WEEKLY` instead. With `BATCH_VIEWER`
  the viewer offers them without a reminder. Otherwise `remind` sends one.
  Portals in `SCHEDULED_PORTAL_LOGINS` count as paused without a session marker.
  A pause younger than five minutes is ignored, because a running read can set its
  marker for a moment. For `FINTS_READERS` the batch and the refresh socket
  worker need the writer's `BANK_WRITER_CONFIG` and read access to its `store`.
  The portal collectors need Ardia and their own browser profile, private
  `CARDS` JSON and a writable download directory. Use
  `python3 statement_batch.py prepare` to stage the current month or add newly configured
  providers to a completed month. Use `remind` to send a private start link. The callback
  service and collector share the batch state and request paths. Have a path watcher
  invoke `collect` on creation of `STORE/statements.request`. Never schedule collection
  directly. Run publication as the owner of `INBOX`, with read access to `ARCHIVE`.
  Optional `PUBLISH` is the privilege-dropping command including the batch script itself.
  Preserve its stdout receipt (`delivered` or `duplicate`). Only newly delivered
  files increment `counts`. State `outcomes` distinguishes `refreshed` (data-only
  FinTS reads), `no_new` (including verified duplicates), `missing`, `staged`,
  `delivered`, `paused` and `failed`. With `STATEMENT_PLAN` a failed
  document check outside `WEEKLY` and `WEEKLY_READS` is stored as `no_new`
  with an entry in `failures`. Both interfaces show it as failed.
  Outstanding delivery receipts survive retries. `SYNC` may queue archive
  ingestion. Completion confirms the configured collection and handoff only.
  It cannot establish that an issuer offered every document or that a queued
  archive sync finished.

## Repeating scheduled reads

`amazon.py --transactions`, `amex.py --transactions`, `portals.py ... --transactions`
and `enable_banking.py fetch` exit with 75 if only the owner can help: a login that
was not confirmed, a requested approval, a refused or expired access. Never repeat
such a run. Banks lock an account after a few wrong logins. Any other failure, such
as a timeout or an incomplete page, permits one more attempt after a pause. Example
for systemd:

```ini
[Unit]
StartLimitBurst=2
StartLimitIntervalSec=3h

[Service]
Type=oneshot
Restart=on-failure
RestartSec=20min
RestartPreventExitStatus=75
```

Keep the limit interval below the distance between two slots and above two
complete runs with two pauses. For `fetch` wait at least an hour. FinTS reads are
excluded because a repeated login can send another app request. They wait for
the next slot.

Watch how long a reader has been failing instead of alerting on every failed run.

## Interactive readers and Amex setup

Register `vr_statements.py` without arguments under the FinTS interpreter.
For each enabled portal register `portals.py` with exactly one of `tr`, `miles`,
`schwaebisch`, `sutor`, `advanzia`, `raisin` or `fyrst`. These commands belong in
`COMMANDS` only. They require the confirmed batch's `BANK_OWNER_STARTED=1`.

Portal reads close their own tabs and leave the profile signed in.
After an owner read, `portals.py advanzia --session-only`, `portals.py raisin --session-only`
and `portals.py tr --session-only` can refresh data in an existing session.
They never submit credentials or request approval. A session probe cannot
disable a configured scheduled login merely because its session expired.
Advanzia reuses the archived statement. A new PDF requires an owner read.
The journal records the authentication path separately from read completion.

For data-only refreshes, `--scheduled` follows the same session policy unless
the owner explicitly opts in through `SCHEDULED_PORTAL_LOGINS`. The supported
entries are `tr` and `raisin`, each with its stored login. A bank may request an app confirmation or SMS. The reader waits up to
three minutes for the owner. Enter a requested SMS code in the batch viewer.
A missed challenge, rejected login or a required login outside the configured
policy stops unattended sign-in. Technical failures exit unsuccessfully for
monitoring and leave the data timer eligible to retry. If submission may have
succeeded, the `-login-pending` marker restricts retries to session probes.
A confirmed dashboard clears it. An unresolved probe fails for monitoring
without resubmitting credentials.
No timer supplies an approval on the owner's behalf.

### Scheduled documents

The private `SCHEDULED_DOCUMENTS` tuple lets scheduled reads also fetch missing
statements where the same unattended login suffices. It supports `Amazon Visa`,
`Amex`, `Sutor`, `Schwäbisch Hall`, `Trade Republic`, `Volksbank`, `DKB`, `FYRST`
and `Miles & More` and needs `STATEMENT_PLAN`. The default is empty. A read opens the document area only while a statement is missing and
delivers it through `PUBLISH` at once. A failed document leaves the finished
data read valid and is tried again at the next slot. The owner batch offers
these documents only while the reader is paused.

The last four readers only collect documents. Leave `Miles & More` in the owner
batch, because its card portal requires BestSign at every login. Run `statement_batch.py
scheduled-documents` after the other reads of each slot. It signs in only for a
missing document and uses the batch lock. A bank may request an approval. The
reader waits for it once. A missed approval or a rejected login leaves
`NAME-documents-paused` beside `STATE` and the owner batch offers the reader.
The pause of a reader with the same login also holds its documents back. A
successful owner start resumes the schedule. If the owner confirmed an approval
but the bank has no new document, the next attempt waits for a week. Technical failures set no pause, except after a portal login was submitted.
They fail the command, as does an overdue document of the other readers.

Sutor's server omits its intermediate certificate. A browser that cannot fetch
it shows a certificate error instead of the login. Give Chromium the issuing
CA through the `CAHintCertificates` policy. It is a hint and adds no trust.

For scheduled data with automatic sign-in, use `portals.py sutor --transactions` or
`portals.py schwaebisch --transactions`. Neither opens the mailbox
without [scheduled documents](#scheduled-documents). The
optional private `hall_paid()` predicate can skip an already booked month.
Both sign in on every run. `sutor-unconfirmed` and `schwaebisch-unconfirmed`
beside `STATE` count sign-ins that the portal did not confirm. The first one
is retried on schedule. After the second one scheduled reads pause, because
repeated logins can lock the account. The next confirmed sign-in removes the
file, usually in an owner batch. Never remove it manually.

If Schwäbisch Hall replaces its login button with a maintenance notice, a
scheduled read logs `read=skipped maintenance-until=DATE` and exits
successfully without signing in or renewing the balance date. This ends with
the announced day. A missing login button without a current notice is a failure.

Install `amex.py` and `amex_reader.py` together. Set `AMEX_COMMAND` to run
`amex.py` without arguments in the confirmed batch. Give the wrapper access to
`amex_user` and `amex_password` in the private `CARDS` JSON. Use `BOT` to run
the internal reader as the owner of the dedicated Ardia `PROFILE`. The wrapper
checks the start before switching users and passes an explicit mode and private
stdin payload. Never invoke or schedule the internal reader directly.

* Run `statement_batch.py report-pauses` after every change of a pause or session
  marker and after the slots. It sends one `NOTIFY` message per new pause.
* With the owner present, run `python3 /path/to/amex.py --setup` as the collector
  from `PRIVATE` for the first collection or after a login pause. Never schedule
  setup. It can sign in, register a trusted device and publish transactions.
  The setup PDF stays in `PRIVATE` for delivery by the next confirmed batch.
  Only a complete collection creates `amex-ready`
  beside `STATE`. A login pause removes it. Never set it manually. Use batch
  preparation to add the ready reader to a completed month.
* Schedule only `amex.py --transactions` for unattended Amex reads. It can
  restore cookies. With `CARD_LOGIN` enabled and `amex-ready` present it can
  also sign in again. Without `amex-ready` the device is not registered, so it
  only uses an existing session. It stops at device approval. Submitted
  credentials that Amex does not confirm leave `amex-paused` beside `STATE`.
  Scheduled reads then stop until an owner-started read succeeds. The first
  unsolved CAPTCHA only leaves `amex-captcha` and permits one more login.
  A second one in a row pauses.
* The profile stays signed in. Successful reads also save Amex cookies in
  `~/.local/share/banking-amex/session.json` (0600) under the **reader's** home.
  An interactive run can restore these cookies before login. Protect the profile
  and this directory as private data.
* Optional external processing applies to sign-in. Without
  `openai_api_key` in `CARDS`, an image challenge pauses collection without
  sending a screenshot to OpenAI. Configure that key only with explicit permission
  to send the reCAPTCHA grid screenshot, task text and selection hints to OpenAI
  for image analysis. `openai_model` optionally selects the model.

## Scheduled DKB transfers

For a single DKB current account, set `DKB_ORDER_ACCOUNT` to its unique export
name and `DKB_ORDER_FILE` to a private, viewer-readable file. Set
`BANK_DKB_ORDERS` to that file in the viewer. Use the existing DKB credentials,
saved app method and lock in `PRIVATE`. Only enable `SCHEDULED_DKB_ORDERS` with
owner consent to possible app requests. Run `dkb_orders.py --scheduled` with
the FinTS interpreter. Register `DKB · Terminüberweisungen` in `COMMANDS`
with `dkb_orders.py --owner-started` for the confirmed batch. A scheduled read
may request an approval and waits for it like the batch does. A missed approval
pauses scheduled reads until the batch succeeds. To read weekly with the other
approvals instead, add the label to `WEEKLY` and do not schedule the reader.

The reader replaces the entire inventory after a complete HKCSB response.
Cancelled or executed orders disappear on the next successful read. The
optional account field `scheduled_transfers` contains the timestamp and orders
across years. These are instructions, never ledger entries or balance changes.
The PDF mailbox and transaction sources remain independent.

## FinTS reads and approval

For an offline check run the installed reader wrapper with `--status` as
the collector, or `python3 fints_sync.py --status` with the same environment.
It checks saved parameters, pauses, login file metadata, private source data
and the matching publication. It cannot confirm live access. It never loads
credentials, creates a client, changes markers or publishes data.

The FinTS 3.0 PIN/TAN specification (Sicherheitsverfahren PIN/TAN, 2020-07-10,
listed under [FinTS specifications](https://www.fints.org/de/spezifikation))
describes decoupled initialization in B.4.3.4 and orders in B.4.2.2.1.
HKTAN version 7 process 4 accompanies HKIDN or a read such as HKCAZ or HKKKU.
It contains no TAN. The bank may grant an exemption (3076) or send an approval
request to the app **before** the reader sees 3955. Process S checks its status.
0030 indicates an outstanding authorization. 9075 rejects weak authentication.
An isolated 9075 at account dialog initialization starts a retry window
of READ_GRACE_HOURS. Only regular slots retry. A further refusal after the
window pauses automatic reads. The first refusal timestamp survives retries
until a new account publication is verified.
An earlier exemption cannot predict the next decision. Neither `--no-tan`
nor a dry run prevents the first request.

* Set `HOURS["slots"]` to local integer pairs `[hour, minute]` to share exact
  times across readers. Keep the enabled hours in sync with those pairs.
  A scheduler may run one follow-up with `BANK_RETRY_INCOMPLETE=1` from
  one to three hours after a slot. Only incomplete, unpaused reads without
  a dialog refusal qualify. Otherwise wait for the next slot. The run reports
  failure only when the published direct data is older than `ACCOUNT_MAX_HOURS`
  or `CARD_MAX_HOURS` plus `READ_GRACE_HOURS`. Until then the journal names
  the deferred read. Owner starts and `--status` always report failures.
* A rejected or locked login (3938, 9330, 9340, 9910, 9930, 9931 or 9942)
  pauses automatic reads after one attempt, because banks block access after
  a few wrong PINs. Correct the saved login before the next owner start.
  Account and statement readers in one batch each use up their own attempt.
* Schedule the reader without arguments under the same exclusive lock as
  the owner batch (`STATE.parent / 'lock'`, also used as `BANK_REFRESH_LOCK`).
  Before loading credentials it checks cached HIPINS separately for each
  enabled source. By default only explicitly TAN-free reads qualify.
  With `RECENT_CAMT` an HKCAZ flag permits a plain request for at most
  90 calendar days. Only with explicit owner authorization for possible
  app notifications, set `SCHEDULED_ACCOUNT_HKTAN` alongside `RECENT_CAMT`
  to offer the saved decoupled method (process 4) at login and on account
  reads. The default is off. Some banks refuse a login without the
  method (9340), which pauses the reader. Scheduled reads never send a typed TAN. They
  wait for a requested app approval like the owner batch. A missed approval
  pauses the reader until an owner start. `SCHEDULED_CARD_HKTAN` does the
  same for the card, whose saved state must come from an owner-started read.
* An explicit HKTAN requirement with a saved decoupled method allows the scheduled
  check to report a skip without contacting the bank. This requires a verified
  direct read within the source age limit plus `READ_GRACE_HOURS`, including matching
  balances or a valid card window, and matching direct export timestamps.
  The published years must cover the booked amounts by account, date and
  currency, including repeated amounts. Company exports must match their
  private source. Published balances must match in amount and currency unless
  a newer import supplies the balance. Neither an import nor a file modification
  can extend the direct read deadline. A skip alone never
  calls the writer. Unknown policy, missing evidence, future timestamps
  and stale data fail the check. After a failed read, which leaves
  `read-incomplete`, the check fails only once the published data is too old.
  Route failures with the service journal to
  operations. For stale data, offer the existing confirmed FinTS start.
* A real attempt sets `read-incomplete` beside its state until both collection
  and publication are verified against that attempt's start time. The hourly
  timer repeats such a read once, in the hour after its slot in `ACCOUNT_HOURS`
  or `CARD_HOURS`. A dialog initialization refusal waits for the next slot, and a
  pause prevents retries. It does not change the last successful timestamp.
  A dialog initialization refusal before the first account leaves the old
  window eligible only with consistent cursors, balances, booking files and
  matching exports. Never clear the marker manually.
* When upgrading an existing owner socket installation, expose its
  `BANK_REFRESH_DIR` to the reader wrapper. Older timers could overwrite
  `last-run.json` with a local policy refusal before any account dialog.
  Only that exact refusal with zero attempted accounts can use the completed
  socket worker's account receipt. All configured balances, sync cursors and
  booking files must fit the confirmed read interval and match the exports.
  Age starts at the oldest direct balance in this case. A missing receipt
  (including after a reboot with volatile state) or any other error fails
  the check. A new read always requires its own successful sync report.
  A recorded failed or interrupted card attempt also blocks a skip until
  a newer verified card window is available.
* Deploy the wrapper and reader together. Run the installed wrapper with
  `--status` as the collector. Verify the policy and direct age for each
  source. For a required HKTAN, check the next scheduled service journal
  for a skip without bank contact and confirm the normal monitor result.
  Verify that the direct timestamps are unchanged. Never start an owner
  read, modify markers or send a manual success ping to verify deployment.
* For sources requiring HKTAN, add **separate** data-only entries to the
  owner-started statement batch. In `COMMANDS` give each a distinct visible
  label for transactions, separate from the PDF commands. Define the two
  commands in `FINTS_READERS` and expand that mapping into `COMMANDS`. Use the installed
  `fints_sync.py --owner-started` for accounts and
  `fints_sync.py --owner-started --miles` for the card. Set each label to
  zero in `STATEMENT_MIN_PDFS`. The batch must consume a fresh single-use
  request and set `BANK_OWNER_STARTED=1` for its children only. Never set it
  in an unattended service. Preparing or viewing the batch cannot start a read.
  The batch restores the selected decoupled method and configured card medium.
  It permits process 4 only for login and the selected reader's commands, then
  polls for app approval within the bank's limits, or for about three minutes
  if the bank sets no maximum. A failed step stays pending.
  For independent, owner-confirmed reads of both sources, see the optional
  [FinTS socket integration](API.md#optional-owner-started-fints-refresh).
* After a successful owner read only that reader clears its pause. Never remove
  a pause manually. Confirm the new fetch time, balances, booked window and
  writer publication independently. A continued HKTAN requirement means
  future refreshes still need an owner start. Provide regular start offers
  and monitor actual source age. Do not count an offline check or a skipped
  read as a successful refresh. A monthly batch alone cannot keep an hourly
  feed current.

The adapters use python-fints 5.0.1 internals and fints-backup's bootstrap
and approval hooks in dedicated processes. Review these when upgrading.

## Holdings

Cash account access does not imply access to a securities account. Import only a complete
snapshot from a verified custodian statement or export. Do not infer holdings from a
rolling cash window, purchase confirmations, or dividend notices.

Run `python3 positions.py import FILE --store DIR` as the owner of the private positions
directory. FILE is a JSON object with a stable `account` label, an RFC 3339 `as_of`
timestamp and a `positions` array. Each entry contains five strings, `isin`, `name`,
`quantity`, `price` (per unit, in the stated currency) and `currency` (three uppercase
letters). Use nonnegative decimals with a dot. Aggregate tax lots per ISIN first.
An empty array explicitly records a verified empty account. No file means no coverage.
Imports retain prior snapshots and reject conflicting values at the same instant.
The latest snapshot per account is exposed independently from spending and cash balances.

### Portfolio valuation history

Keep one primary value per portfolio and calendar day in `BANK_VALUATIONS`.
A verified `Depotauszug` takes precedence over same-day refreshes. Only the
primary value feeds the SQLite index, charts and totals. On the same record,
optional `alternatives` list other documented valuations in the same currency.
Each has a `source` (`MoneyMoney`, `Kontenexport` or `Depotauszug`), a decimal
string `value` and a three-letter `currency`. Include `quote_date` (YYYY-MM-DD)
only when documented and no later than the valuation day. The writer keeps
the latest original MoneyMoney balance per refresh day before provider
overlays. Its private `at` timestamp prevents older imports from replacing it.
The viewer omits this timestamp and hides amounts equal to the primary value.
Never infer holdings from a valuation.

## Trade Republic

Configure TR_ACCOUNT as the unique portfolio account name and TR_LOGIN as an
owner-only JSON file containing phone (German international format) and pin
(strings). Register `portals.py tr` under Trade Republic in the interactive
batch. Schedule only `portals.py tr --scheduled`, see [automation](MODULES.md#automation-and-approvals).
Every read opens a tab on the address of the portal's data service, renews the
session there and asks for share quantities and the last price on the portal's
own venue for each position, dated on the day of that price. An unknown kind of
holding fails the read. The web page is only opened to sign in, which can
require app approval. It locks itself after a while and then asks for the PIN
and an approval again although the session still holds. Never use it to check
the session.
It publishes positions.json next to `INVENTORY`. Set BANK_HOLDINGS and the
reconciliation option --holdings to that file. Set TR_CASH to the linked
cash account name. New portfolio observations do not replace the cash feed.
Missing statements come as PDFs from the same data service. Both cover the last
closed month and carry its last day as their date. The portal creates a new file
on every request, so an existing one in `INBOX` or `ARCHIVE` is kept.

Set TR_AVD to a label of your choice to add the Altersvorsorgedepot. The first
read creates the account with the owner and group of TR_ACCOUNT, also while it
is empty. Its value includes cash that is not yet invested. TR_CASH must be set.
If only this account cannot be read, its previous state stays and ages.

The linked cash feed has no names or descriptions. Every read, scheduled ones
included, therefore loads the portal's own JSON lists of executed and upcoming
transactions. Descriptions go to `tr/timeline.json` in
the writer's store. Only the cash account that belongs to the IBAN of TR_CASH
counts. Each read replaces the days that the list covers completely.

Upcoming debits are written to `planned-payments.json` next to `INVENTORY`. Set
`BANK_PLANNED` in the viewer to that file. A payment is listed under the account
that pays it: the portal names another bank's account by its last four digits,
which must match exactly one account in the export. Otherwise the payment is
skipped and counted in the log. Each successful read replaces the file.
Contributions to the owner's Altersvorsorgedepot are marked as transfers.
A manual category still takes precedence.

An owner-started read, or a scheduled one with `Trade Republic` in
`SCHEDULED_DOCUMENTS`, also stages `DATE Trade Republic Zinsabrechnung.pdf` for
every listed interest payment without a statement in `INBOX` or `ARCHIVE`.
Statements filed by hand under another name count if the name starts with the
booking date and `Trade Republic`. The reader checks IBAN, date and amount.
A failure in these steps never affects the portfolio read.

The same reads deliver the documents that the app shows in its inbox, such as
contracts, tax and cost reports, and the settlements of trades and dividends.
The data service lists them as `timelineActivityLog` and
`timelineTransactions`. Each one from
the last 31 days goes through `PUBLISH` once, and its receipt stays in
`tr/documents.json` in the writer's store. A document that you file yourself
before the read counts as received while it is in `INBOX` or `ARCHIVE`. The
quarterly portfolio statement opens only in the app, so the reader
requests the same statement for the last day of the quarter.

For bookings that still lack a description, the same reads load a
cash statement until today and keep no PDF of it. The reader checks the
account IBAN, every running balance and the totals, then keeps the
descriptions in `tr/details.json` in the writer's store. The writer fills
only bookings without any text, and only if both sources hold the same number
of bookings for that day and signed amount with one common description. Keys,
categories, manual decisions and existing texts stay unchanged. Recognized are
interest, dividends, dividend reinvestments, purchases, sales and transfers.
Other events stay open. Statement texts take precedence over the portal list.
A failed or unknown statement does not affect the portfolio read.

## FYRST

Register `portals.py fyrst` in the owner batch. Set FYRST to the account
label and FYRST_LOGIN to an owner-only JSON file with user and password.
Supply the closed month in BANK_STATEMENT_TARGETS. The portal can send the
BestSign request right after the user ID, without asking for the password. The
reader waits three and a half minutes for it. The mailbox reader
checks the account IBAN and statement end date before staging a PDF.

## Sutor

The Sutor reader verifies the active contract's holdings, totals
and zero separate cash before publishing either the balance or positions.
Both use the same observation time. The positions file is written first next
to `INVENTORY` as sutor-positions.json. The two file replacements are independent.
Include each portfolio file in BANK_HOLDINGS using the OS path separator and repeat
--holdings for each file in the audit command. When a reference omits ISINs,
the comparison requires unique exact fund names and matching quantities.
Any supplied reference ISIN must also match. Quote dates belong to the
individual positions. A statement from an earlier quarter only documents
the holdings on its own date.

## Data services

Prefer the data service that a portal's own page uses. Amounts, dates and states
arrive as data instead of page text, and a changed layout breaks nothing.

| Reader | Page | Data service |
| --- | --- | --- |
| Trade Republic | Login | Holdings, cash, transactions, planned payments, inbox documents, PDFs |
| Raisin | Login | Balance and booked transactions of the last 90 days |
| Amazon Visa | Login | Transactions, credit line, statements |
| Amex | Login | Transactions of two periods, balance, statements |
| Advanzia | Login | Balance and statements. Bookings come from the closed statement. |
| FYRST and Miles & More mailbox | Everything | None usable: the mailbox encrypts its requests in the page. |
| Sutor | Everything | None: the server delivers finished pages. |
| Schwäbisch Hall | Everything | Not examined yet. |

## Adapter contract

Run these commands from the assembled release. Each portal reader exposes
a function registered in `portals.py`. The dispatcher checks the owner-started
batch or scheduled mode, serializes browser access and closes tabs it opened.
The shared `portal_session.py` handles browser operations, prompts and publishing.
Use the same command names in the private configuration after upgrades.

| Command | Reader | Output |
| --- | --- | --- |
| `portals.py schwaebisch` | portal_schwaebisch.py | Balance, bookings, annual statements |
| `portals.py sutor` | portal_sutor.py | Portfolio and statements |
| `portals.py raisin` | portal_raisin.py | Balance and bookings |
| `portals.py advanzia` | portal_advanzia.py | Card activity and statements |
| `portals.py tr` | portal_trade_republic.py | Portfolio, cash and statements |
| `portals.py miles` | portal_miles.py | Statements, separate from FinTS card activity |
| `portals.py fyrst` | portal_miles.py | Statements for the closed month in the plan |

FinTS and Enable Banking use their own transport and consent lifecycle.
Their snapshots and portal windows meet in `bank_transactions.py`, which
validates account bindings and publishes the method, timestamp and observed
capabilities in each account's `direct` field. Keep unavailable data absent.
See [writer mappings](WRITER.md) for supported AIS issuers. Adding a reader
requires reviewing those bindings, its evidence rules and distribution.txt.
