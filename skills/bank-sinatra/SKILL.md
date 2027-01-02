---
name: bank-sinatra
description: Interview the owner and set up or upgrade a local or server-based Bank Sinatra installation. Use for offline history, optional read-only collectors and migration checks.
---

# Local setup and upgrades

Work on the owner's machine from a reviewed distribution. Read README.md and the guides in docs/
(IMPORT.md, API.md and CATEGORY_FILTERS.md). Inspect the existing service,
active release, Python installation (3.11+ with SQLite), data paths and
permissions before changing anything. Do not reveal tokens, credentials, raw responses or personal records
in chat or logs. Never upload inputs or publish a distribution during setup.

## First installation interview

Act as the installer. Inspect the machine and any existing configuration first.
Ask in short groups, skip known answers and describe the consequence of each
choice. Never assume a bank, account, deployment model or permission. Keep
the resulting plan and secrets outside the checkout. Use a protected secret
channel or owner-managed files for credentials.

1. Ask where the viewer, collectors and data should live. Offer a local
   single-user viewer or a private server with browser clients. Identify OS,
   service users, client devices, access policy, network, TLS, ports, storage
   and startup preferences. Check access from the intended client.
2. Ask about existing installations, history, migration cutoff, required
   years, currencies and reference data. Preserve existing state on upgrades.
   With no history, agree on the first covered day, obtain verified account
   metadata and seed the normalized export before starting the viewer.
   Never invent accounts, balances or historical coverage.
3. Inventory institutions, accounts, cards, portfolios and shared logins.
   For each, ask which data and documents are needed. Read the selected
   [module rows](../../docs/MODULES.md) and their linked procedures. Explain
   missing capabilities and dependencies. Group shared access methods so
   the owner only authorizes each necessary login once where supported.
4. Ask how accounts should be grouped, which profiles need categories,
   which bookings may stay uncategorized and which historical choices and
   rules to retain. Ask about refresh frequency, permitted login behavior,
   document retention, reminders, exports and downstream services.
5. Summarize selected modules, locations, access, approval steps and recurring
   jobs. Apply the agreed configuration, starting with the offline viewer.
   Use [Operations](../../docs/OPERATIONS.md) for server and collector setup.
   Complete each selected module's checks before enabling its timers.
6. Verify viewer access and denial, counts, source coverage, read state,
   categories, document gaps and the next planned reads. Report the client
   address, installed modules, outstanding owner steps and unsupported data.
   Routine operation must work without the setup agent.

## New offline viewer

1. Use an unprivileged account and umask 077. Keep release directories,
   export and state separate. Use the existing complete normalized export
   or follow IMPORT.md with matching account and transaction plists into a
   new directory. Include categories and portfolio when available. Preserve
   the matching reference.json. Inventory years, active and inactive accounts,
   currencies, booked and pending counts and duplicates. Report coverage gaps.
2. Set `history` to the normalized export directory and
   `state="$HOME/.local/share/bank-sinatra"` for the default location.
   Run `python3 setup_local.py init --export "$history" --port 8083` from the
   permanent release directory. For another state path use `--home "$state"`
   before every subcommand. Never initialize over existing state. Inspect
   owner and modes of the directory (0700), config.json and access-token
   (0600) without displaying the token. Let the owner use the local file
   with a password manager. Keep authentication separate from bank credentials.
3. Run `python3 "$state/current/setup_local.py" serve`. Verify loopback binding,
   denial of unauthenticated API access, authenticated v1 data and source
   coverage. Check that the local scripts and styles load. On loopback or
   trusted HTTPS, verify repeat loading with Web Crypto and IndexedDB where
   available. Inspect request status only. The version response contains a
   private cache key. Never copy browser storage between origins. Follow
   RULES.md for requested merchant rule reviews. Imported
   expressions are reference text only. Never save proposals as a side effect
   of setup. Use the private owner session or a local client that reads the
   token directly from the file. Keep bodies and headers out of logs.
4. Stop the foreground instance. For login startup run
   `python3 "$state/current/setup_local.py" install-service` and follow the
   systemd user or launchd commands in README.md to enable it. Inspect
   service status and verify access again. The native supervisor handles
   restarts without a running AI agent. No collector is needed for browsing.

## Existing installations

For a requested software upgrade, stop the viewer, run
`python3 setup_local.py upgrade` from the newly reviewed release with the
same state path and restart via the existing service or current link.
For direct server.py installations retain the existing command and environment
and change only the release path. Never reinitialize, regenerate tokens,
delete SQLite or reimport as part of an upgrade. Preserve the entire state,
including choices.json, merchant rules, conditional filters, settlement hints,
read status, custom categories, valuations and positions. Verify old years and
known manual decisions in the restarted viewer. Report incompatible schemas
and keep the previous release.

For an offline data refresh, compare a new complete export with the previous
source before switching the export path with the viewer stopped. Preserve
account and booking identities. Recheck reference rules, holdings, manual
choices and coverage after restart. Never append whole snapshots.

## Optional integrations

For direct Tailscale HTTPS follow README.md. Retain the owner's identity
checks and original peer address on both listeners. Verify certificate
renewal and access using the full DNS name. Never use a public endpoint,
proxy or certificate override. Keep keys outside releases and logs.

Only configure requested providers. Read PROVIDERS.md and WRITER.md first.
Use separate collector credentials and direct server configuration for
additional feeds. Derive account bindings from verified local inputs.
Give one locked writer responsibility for publication. Schedule only
noninteractive read-only jobs and publication after feed changes or atomic
choices.json replacement. Use native timers and file events. Never trigger a
challenge during setup, browsing or reconciliation. Configure scheduled
portal logins only with explicit owner consent to possible app or SMS requests.
Use `--scheduled` with the private `SCHEDULED_PORTAL_LOGINS` allowlist for
remembered-device PIN entry (`tr`) or saved credentials (`raisin`).
Offer `SCHEDULED_DOCUMENTS` for every reader whose bank does not demand an
approval at each login. Follow the [automation table](../../docs/MODULES.md#automation-and-approvals).
Require an explicit owner start for interactive collection. Never automate a
payment or retry a rejected approval.

Compare sources and downstream consumers using the offline audit.
Report stale sources, missing evidence and blocked permissions separately.
Keep the previous source active until the owner accepts the migration.

When the owner selects Trade Republic, follow the [Trade Republic setup skill](../bank-sinatra-trade-republic/SKILL.md) for the portal board and cash booking review.

### Statement directories

Before the first batch, resolve the paths in the trusted provider settings.
Create missing directories with umask 077. Preserve existing files and verify
the effective access of each service account.

- The collector needs `STATE.parent` for the state and lock, and `PRIVATE`
  for staged PDFs. Use mode 0700. If the callback runs separately, grant
  only its dedicated group traversal of `STATE.parent` (0710) and read access
  to the state and `challenge` files via `GROUP` (0640).
- `STORE` (0700) holds AIS sessions and snapshots. The callback writes
  `statements.request` and `challenge.reply` there as 0600. The collector
  needs to read and unlink both files, and the publisher must be able to
  list and read snapshots. For a single unprivileged installation use one
  dedicated account for these three roles, separate from the viewer.
  With separate accounts, retain the callback as owner and verify that
  the collector and publisher already have the required access. Group
  traversal alone cannot provide it. Never open up the AIS directory.
- The archive owner needs a private writable `INBOX` (0700), read access
  to `ARCHIVE` and a protected writable parent directory for `INVENTORY`.
  Allow the viewer to read only the required report files.

To index the archive, use the archive owner's account and
`python3 -I "$BANK_LIB/statements.py"`. Export `BANK_LIB` as the absolute
trusted installation directory with the matching modules and site settings.
It and its parents must be real directories owned by root or the running
user without group or other write access. Protect modules, link targets
and bytecode caches as well. Keep code outside writable data directories.
Isolated execution defaults to `/usr/local/lib`.

### Refresh planning

Configure the private schedule per reader. Share one slot for accounts fetched
in one dialog. Record transaction and document approval separately, including
shared logins. Set `ACCOUNT_HOURS` and `CARD_HOURS` in local time (empty disables
unattended calls), with independent freshness limits. Only use `RECENT_CAMT`
for bounded plain reads. Never set the owner flag on a timer.
Use the [bundled planner](../../docs/OPERATIONS.md#scheduling-and-publication) or custom callbacks. For recurring owner reads, map command labels in `WEEKLY` and supply a
`WEEKLY_READS()` callback returning due labels from direct timestamps. Run
`remind` daily. Configure the private `STATEMENT_PLAN()` per account with
its reader, period, verified receipt and optional IBAN. Enable `BUNDLE_WEEKLY`
with the bundled planner to combine every outstanding statement and paused
data source in one owner interaction, even if only statements are due. Match the statement
period independently of the collection date. A completed command with no
matching PDF leaves the document eligible for the next confirmed batch.
Use provider authentication metadata for both approvals. Set
`READ_GRACE_HOURS` separately from the reader cadence.
Publish the [schedule](../../docs/API.md#optional-owner-started-fints-refresh)
atomically to `BANK_REFRESH_DIR/schedule` at least every ten minutes. Point
the audit's `BANK_SCHEDULE` at that file. Keep credentials and approval
links out. Inspect the projection and installed timers offline.

### Optional owner-started FinTS socket

Only enable the [owner refresh](../../docs/API.md#optional-owner-started-fints-refresh)
when both the account and Miles & More readers are configured. Every
confirmed start runs both in order, even if the first fails. Leave
`BANK_REFRESH_DIR` unset on the viewer otherwise.

1. Set the same absolute `BANK_REFRESH_DIR` for the direct viewer and worker.
   Create this volatile directory before the socket starts, for example
   with a `tmpfiles.d` entry `d <BANK_REFRESH_DIR> 2750 <collector> <viewer-group> -`.
   The viewer must be able to read status and connect to the socket
   without replacing files there.
2. In a systemd socket unit use `ListenStream=<BANK_REFRESH_DIR>/request`
   (substitute the actual path), `Accept=yes`, `SocketMode=0660` and
   `SocketGroup=` set to the dedicated viewer group. In the matching
   `@.service` template use `User=<collector>`, `StandardInput=socket`,
   `StandardOutput=journal` and `ExecStart=<python> -I <installation>/owner_refresh.py`.
   Substitute account names and absolute paths. Enable only the socket for activation.
3. Give the worker `BANK_REFRESH_LOCK` pointing to the batch's
   `STATE.parent / 'lock'`. The scheduled reader must take the same exclusive
   lock. Set `BANK_REFRESH_READER` to the absolute path of **one executable
   wrapper** controlled by the operator. It must forward its arguments to
   the installed `fints_sync.py` without taking the lock again. The worker
   passes `--owner-started` and then `--owner-started --miles`. Keep
   `BANK_OWNER_STARTED` out of service settings. The worker supplies it
   only after confirmation.

Inspect unit configuration and permissions without connecting to the socket
or starting a reader. Only the owner may initiate collection.

For the integrated batch, configure the private weekly reader map and callback,
set `BATCH_VIEWER = True` on the collector, `BANK_BATCH=1` on the viewer and
`BANK_BATCH_LIB` to the trusted installed provider directory on the socket
worker. Keep the existing request path unit and separate collector. The
worker can publish one request or answer the current challenge. The viewer
needs no access to the private provider state. Inspect the batch GET and
reader preview without confirming or submitting codes.

## Account profiles and ordered rules

Manage account setup and membership privately. Use authenticated v1 data
to verify current account keys, unique bindings and complete year coverage.
Profiles group existing accounts inside one owner session. They do not
restrict access. Without profiles the viewer shows a single account list.

Read and merge the existing `preferences.json` in the viewer state directory.
Each entry of the optional `profiles` array has a unique nonempty `name`,
an ordered `accounts` array and an optional boolean
`badge` defaulting to true. Put the default profile first. Unassigned and
new accounts fall into it. Each array entry is an opaque account_key string
or an object with `key` (the same opaque key), `label` and `section`. Keep
each section contiguous. Change display labels here without renaming source
accounts or changing booking identities. Assign each key at most once. Never infer a
binding from a partial number or a non-unique label. Badge overrides and
the selected profile are browser preferences.

Set the optional boolean `categorization` on each profile (default true).
Use `"categorization": false` for information-only accounts. Keep their
balances, transaction history and read state available. Category edits,
rules, suggestions and category reports are disabled for that profile.
Existing choices and source categories remain stored. Verify that every
account intended for this mode belongs to the profile, including new cards.

The PayPal wallet is evidence only. Its rows have no category and count in no
total in any profile. The debit on the bank account or card is the expense.
Keep `preferences.json` beside the writer's `choices.json` and verify the
writer can read it. After membership changes, republish from local inputs
under the writer lock without starting collectors.

The sidebar shows whether every booking of the profile has a category, across all
accounts and years. Use the optional `categoryOptional` array of a profile to define
which bookings need none:

```json
"categoryOptional": [
  {"until": "2020-12-31"},
  {"from": "2023-01-01", "any": [[["text", "example cashback"], ["amount", ">0"]]]}
]
```

A booking needs no category if any entry matches. Each entry has at least one of
`from` and `until` (inclusive booking days) and `any` (alternatives with the same
terms as the account rules). All parts of an entry must match. An entry never
assigns or removes a category. Matching bookings remain uncategorized in reports
and in the export. They only stop counting as open. An invalid entry makes the
whole settings file invalid. Ask the owner which bookings may stay
uncategorized instead of deriving entries from the current gaps.

To retire an imported category, review its usage across all years and
profiles first. Remove obsolete ordered rules and add the exact path to
the top-level `retiredCategories` array, for example
`"retiredCategories": [["Archive", "Old group"]]`. This suppresses the
imported category and its reference rule in the viewer. Keep manual
decisions, custom categories and original records intact. Check remaining
assignments and review newly uncategorized transactions in enabled profiles.

For requested rules follow [RULES.md](../../docs/RULES.md#ordered-account-rules).
Translate only reviewed alternatives, resolve account selectors explicitly
and verify the sign, priority and category path. Never activate the whole
import automatically. Save the merged UTF-8 JSON with an atomic replacement
owned by the viewer, mode 0600. Keep it through upgrades. Verify membership,
unread counts, assignment counts and exceptions over all years without
changing read state or starting a collector.

For an existing FinTS company feed, only if every company-only entry is a
verified card, set private provider settings CARD_LABEL and CARD_EXPORT.
The latter is an absolute destination in a protected directory whose
inherited group grants viewer read access. Configure BANK_CARDS on the
viewer to point at that file. Publish from existing local evidence under
the writer lock with publish_cards using the company export directory and
its accounts.json records. The next normal publication updates it. Check
that shared accounts appear once and household exports stay unchanged.
