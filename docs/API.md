# Bank Sinatra HTTP API v1

The browser and native clients use the same JSON API. Reads use saved data.
Only the optional, explicitly confirmed FinTS refresh can request bank
approval. No endpoint initiates a payment.
Native clients should store credentials in the OS credential store.

Every API request requires the configured network identity (owner login or owner
device tag on a private Tailscale interface), or authentication in standalone
loopback mode. In that mode send `Authorization: Bearer <secret>` to 127.0.0.1
with the configured port and matching Host. For remote use forward the same
port over SSH. The web login posts a form to /session and receives an HttpOnly,
SameSite=Strict cookie valid until server restart. Never expose the loopback
HTTP listener to a network. Network mode accepts the node's address, system
name, full DNS name and its first label as Host. It identifies devices, not
programs. Any local account or service on the server host that connects to the
node's own address is authorized as that node. Run it on a host you trust.

Web writes require same-origin Origin. Native writes omit Origin and send
`X-Bank-Sinatra: 1`. Send UTF-8 JSON with `Content-Type: application/json`
(an optional charset must be utf-8) and a Content-Length of at most 2 MiB.
Another media type returns 415. Only GET and POST are supported. All responses
except versioned static files are marked no-store. Browsers may not embed
responses in other sites or guess their type. Never log response bodies or tokens.

An optional second HTTPS listener uses the same bind address and authorization.
Set BANK_TLS_CERT and BANK_TLS_KEY to paths to a certificate chain and its
private key and BANK_TLS_PORT to a distinct port. When BANK_TLS_PORT is set,
invalid credentials or a listener failure stop startup. Omit the TLS settings
for an HTTP-only instance. Restart the service after certificate
or key renewal to load the new pair. The listener checks the actual socket,
Host and Origin and ignores forwarded headers. Clients can request gzip.
Only generic static files with a matching content hash in the URL allow
private immutable caching. The HTML document and APIs always use no-store.
One background worker checks saved inputs every five seconds and prepares
the all-year index and gzip stream. Requests also check freshness directly.
Only the local SQLite index is updated. The worker never contacts a bank.
Every request still requires authorization before its scope is attached.

## GET /api/v1/version

The authenticated response contains integer version 1, opaque strings scope
and revision, and cache_key (32 bytes in standard Base64). A scope is specific
to the server process, authenticated identity, origin and device in network
mode. Scope and key rotate on restart and differ between observation modes.
Both remain stable across revisions in a given scope. The key is for local encryption only.
Never persist or log it. Keep plaintext in memory only. Revalidate online
before reuse, discard the view on authorization failure or scope change, and
reload when the revision changes. Compare both strings against the actual data
response as updates can occur between requests. FinTS status is independent.
If inputs change during import or cannot be read, version and data can return
503. Retry later and revalidate before displaying cached financial data.

The optional `parts` object maps each four-digit booking year to an opaque
content hash, including years with no rows. The `header` hash covers the
all-year response except rows, scope, revision and loaded_years. Treat the
hashes as private and reuse parts only within the same authenticated scope.
Bind each encrypted part to its schema, scope, kind, year and hash using
authenticated additional data. Save the manifest and parts atomically and
remove obsolete parts. Write responses do not include these hashes.

On the initial request only, the viewer uses
`/api/v1/version?observations=1&recent=1`. The optional `recent` object
contains `accounts`, `profiles`, `fints_refresh` and `pages` from the same
revision. Each page contains up to 32 rows in ledger order for the profile
at the same index. Without profiles there is one page for all accounts.
Older servers may omit this object. Requests without both options keep
the usual version response.

Show only the active profile's page, clearly labelled as recent bookings.
Keep this page in memory and separate from year parts, counts, charts,
filter results and edits. The viewer can open details and copy a selection
while history loads. Apply pending read marks only after the complete
ledger confirms the same scope, revision and unambiguous row keys.

## GET /api/v1/data?year=YYYY

The year is always required and selects bookings and PayPal payments.
Available years include PayPal payment years even before the first booking
file for that year exists.
Optional `from_year` and `to_year` override the selection with an inclusive
range of four-digit booking years. Each omitted boundary defaults to `year`.
Category suggestions use all available history regardless of the displayed range.
The response lists available years within this range in `loaded_years`.
To reload changed parts, request the full range from 0001 to 9999 with
`revision` from the version response and a comma-separated `row_years`
selection, for example `row_years=2025,2026`. The response contains the
complete all-year header, including all PayPal payments.
Only rows and loaded_years are restricted to the requested existing years.
An empty `row_years=` returns the header with both arrays empty. Omitting
row_years returns the usual full selection. A stale revision returns 409.

Verify scope and revision before combining parts. Group by the first four
characters of booking_date and preserve server order inside each year.
Concatenate in the order of years (descending), then set loaded_years to
years. Never present incomplete year parts as a ledger. On a race, get a new version and retry
once before falling back to a complete fetch. After a write check the fresh
manifest before persisting a partial update.

The response is a single JSON object. Clients using a normal JSON parser
can ignore the optional `Bank-Sinatra-Rows: years-v1` header. It signals
an LF after the opening bracket of `rows`, then one LF-terminated line
per nonempty booking year. Each line after the first year starts with
the separating comma. An empty selection has a blank line. The final
line closes the array and supplies the scope. A streaming client can parse
one year at a time during download. Check the complete document, scope,
revision and requested years before using or storing the rows.

For a value-date search request all booking years (`0001` through `9999`)
and filter by value date on the client. Current
balances, coverage, holdings, valuation history and rules are independent
of year. The response includes these members.

| Member | Contract |
| --- | --- |
| version, years | Integer 1 and available integer years in descending order |
| scope, revision | Authenticated view identifiers as in the version endpoint |
| filters | Ordered conditional category filters |
| profiles | Optional ordered groups with name, accounts (account keys in display order) and badge default. Optional categorization defaults to true. All groups share one authenticated scope |
| ownerRules | Optional ordered [account rules](RULES.md#ordered-account-rules). A row’s owner_rule is the one-based winning index |
| accounts | Optional display_name and display_group override presentation only. Optional booked_balance indicates support for closing balances. Other fields include name, account_key, group, group_path, updated timestamp or null, balances (amount, currency), nullable direct (method, at), available and available_at |
| rows | Opaque key, account, account_key, group_path, booking_date, booked, amount, currency, name, purpose, category, manual, read, source, sources, enriched_by. Nullable or absent bank details, return_reason and value_date. Optional statement_summary, observation_only, source_conflict, original_category, settled_from, day_balance, pair, pair_key, suggestion, matches, can_rule, rule_id, rule, automatic, filter_id, filter_conflict, filter_ids, filter_protected and category_optional |
| categories | Ordered arrays of category path components. Empty row path means uncategorized unless the row has categorization set to false. A true category_optional marks an uncategorized row that the owner's profile does not expect to have a category. It still accepts one. Rows with categorization set to false reject category writes and remain eligible for read state changes |
| importedRules | MoneyMoney category paths and expression strings for review. Expressions are never executed |
| holdings | Per-source account, as_of, source, positions and history. Each position has name, quantity, price, currency and optional isin, quote_date, value and value_currency |
| statements | Reserved. Always an empty array |
| fints_refresh | Whether the optional owner-started refresh is configured |
| audit | Latest reconciliation report. Without a report, only an empty checks array is returned |
| private_diagnostics | Optional boolean indicating an explicitly configured report |
| paypal | Optional observation window with as_of, payments and balances. Never add to row totals |

Join rows to accounts by `account_key`, an opaque SHA-256 digest encoded as
64 lowercase hexadecimal characters. Treat it as private. `group_path` lists
the export's group names from outermost to innermost, defaulting to
`["Konten"]`. The legacy `group` is the first component. `return_reason` can
contain a bank return code. A true `source_conflict` flags a group of source
records that could not be reconciled reliably. Review before counting them.
Legacy exports must uniquely identify each account by its name and number
even when the number is absent. The computed account_key must also be
unique among active accounts. Ambiguous imports are rejected.

An `observation_only` row belongs to the PayPal wallet. It proves that a payment
went through PayPal, while the debit on the bank account or card is the expense.
Exclude it from booked and pending items, category suggestions, selections and all
totals. It has no category. A category or rule write targeting it rejects the
entire batch with 409. Money moved into the wallet is not listed.
To receive these rows with booked=true, use the query parameter observations=1 consistently
on version, data, read, category, categories and filters. Without this opt-in
they are omitted and the read endpoint rejects their keys. The FinTS endpoints are independent.

`source` names the primary verified direct method when available and the
original import otherwise. `sources` lists supporting sources
for this booking, including an independently matched import when present.
An unrecognized import has source Import and an empty sources list.
`enriched_by` identifies adapters supplying additional fields or categorization.
An enrichment alone does not establish a second observation. An account's
current method is never evidence for a historical row. The publisher preserves
the selected booking multiplicity and uses reciprocal identity, reference or
description matches within an account, date, status, currency and amount.
Never sum sources independently.

A true `statement_summary` marks an original MoneyMoney closing credit whose
individual payments are already in the ledger. Show the source row separately.
It is read-only. A category or rule request targeting it returns 409 and
rejects the entire batch, including any other selected rows.
Exclude it from income, selection totals, cash-flow charts, category analysis
and payment counts. Keep the individual payments and apply normal transfer
rules to them. Never infer this flag from a name, date or amount. A missing
flag means no exclusion. Source rows, categories and bank balances are retained.

Use decimal arithmetic for amounts (decimal strings or JSON numbers), keep
currencies separate and preserve the sign. Dates are calendar dates, timestamps
include offsets. A row's `key` identifies the booking. Pending entries may be
replaced on settlement. A pair may be outside the selected year. The ledger
includes observations for review. Budget consumes the publisher's files.
Ignore unknown fields. Incompatible changes require a new version prefix.

When present, direct.capabilities lists observed adapter features such as
balance, available, bookings, pending, payments, expected_balance, holdings and
documents. A capability does not guarantee historical coverage. day_balance
is a derived end-of-day amount for supported cash accounts and FinTS cards, computed backwards
from the reported balance using booked entries. It excludes pending transactions.

### Optional diagnostics

Only an explicitly configured BANK_AUDIT enables private_diagnostics.
Otherwise audit contains only an empty checks array. An inaccessible or invalid
configured report returns a warning with code audit_unavailable. A valid report
may include generated_at, modified, checks, coverage and cutover.

### Portfolio valuations

Each holdings snapshot has a `history` array of observations with date, value
(decimal string), currency and source, oldest first across all years. Dates
without evidence are omitted. Account values include deposits and withdrawals.
They do not represent performance or daily market quotes.
An unbound snapshot has unbound=true and no account_key. Display it separately
without changing any account balance or joining history by name. Standalone
position imports lack an account identifier and are always unbound.
Reference snapshots require an unambiguous active portfolio with the same
opaque account_key. A direct snapshot can supersede only that portfolio.
A direct snapshot identified only by name stays unbound, without balance or
position takeover, while an archived portfolio or an earlier binding shares
that name.
No name-based history is attached to portfolios sharing a name, including
archived portfolios. The viewer remembers previously observed name bindings
in SQLite so removing the older account cannot reassign its history.
An optional nonempty history[].alternatives array preserves other documented
values for the same day and currency. Entries contain only string fields
source, value, currency and, when supported by evidence, quote_date (ISO
calendar date). Use only the primary observation for charts and totals.
The verified closing statement takes precedence.

The viewer indexes dated portfolio balances in SQLite. To capture observations
when the viewer is closed, set `VALUATIONS` in the writer's private provider
settings and `BANK_VALUATIONS` in the server environment to the same protected
JSON file. The writer owns it. Grant the viewer read-only access. The outer
keys are unique portfolio names, inner keys are ISO calendar dates. Each record
contains date, at (timestamp with offset), value, currency and source.
A verified closing statement may use its calendar date for at and
Depotauszug for source. It takes precedence over same-day refreshes.

## POST /api/v1/read

Send key and boolean read, or keys (a nonempty array) and one boolean read,
or changes (a nonempty array of individual operations). Each operation may
include previous, a boolean optimistic precondition. Keys are unique across
all years. Unknown or ambiguous targets and stale preconditions return 409.
Duplicate targets and malformed values return 400. The entire batch commits
in one SQLite transaction. Summary rows permit read changes.

The first complete view seeds existing entries as read once. New identities
start unread unless linked to an earlier observation. A unique provider
reference can follow a pending payment through changes of date and final
settlement within seven days, including across years. Alternate references
are retained as digests only when the same provider ID, end-to-end reference
or a description other than the merchant name supports the union. A union by
merchant alone combines sources for display but never supplies a reference.
Earlier unversioned reference lists are ignored. An entry with conflicting
sources inherits the read state only from the same entry under an earlier
account name. A key that occurs more than
once inherits no state, and each such row still competes for predecessors
and pending matches. Without a usable reference, only a unique
merchant match on the same account, currency and amount can link a final
booking. Provider placeholders cannot establish identity. Opening a view never
marks entries as read. Responses contain version, scope, revision and
previous_revision. Apply the local change only if the scope and previous
revision still match the displayed data. Otherwise fetch a new view.
Only a publisher with a previous export can establish a new category link
between booking keys. A pending choice requires a unique, uncontested
reference in the preceding publication or an already confirmed link. DKB changes
both the reference and the merchant text when it books a card payment. There the
same account, currency, amount and purchase date also link a category and the read
state for up to 30 days, provided that no equal purchase competes. Between equal
purchases of one day the first four letters or digits of the merchant decide. If
those match too, bookings receive the category only if every pending one had the
same category and none was added or dropped. Their read state is not carried over.
A matching merchant alone cannot transfer a category. An explicit choice
on the current authorization takes precedence over an older link. A standalone viewer
consumes published links and keeps original choices on their original keys.
After a missing or disputed predecessor, verify the booking and apply a new
choice directly as needed. Changing a filter cannot restore a missing link.

Legacy keys based on placeholder IDs such as NOTPROVIDED can describe
unrelated payments. Existing choices and read states under those keys remain
stored. When no reliable link exists, verify the account, date, amount and
counterparty, then set the category and read state on the current row.

## POST /api/v1/filters

Send year, previous (old filter or null), filter (replacement or null) and
preview=true. Each filter has a client-generated canonical lowercase UUID id,
an existing category path excluding transfers, match (all or any), and one
to ten conditions with field, op and string value. Up to 100 filters can exist.

| Field | Operations | Value |
| --- | --- | --- |
| name, purpose | equals, contains | Case and whitespace normalized text |
| account_key | equals | Opaque account key |
| direction | equals | in or out |
| amount | equals, gte, lte | Absolute EUR amount with optional decimal point and up to two fractional digits |

The preview returns count, conflicts, protected, up to 100 changed rows
with category and after, and a revision. Repeat with preview=false and
that revision to save. A stale preview returns 409. Filters apply across all
years in the [order of all rules](RULES.md#which-assignment-wins). Identical destinations use the first filter_id.
Different destinations leave the category empty and set filter_conflict and
filter_ids with the matching IDs. filter_protected marks excluded empty rows.
Categorized rows without filter_id are always protected and included in
the protected count when matched.
rule_id groups rows by the exact merchant rule key.

## POST /api/v1/transfer

The optional boolean `transfer` identifies money moved between the owner's
accounts independently of profile categorization. Use this flag for filtering
and for excluding transfers from income and expenses. Legacy category paths
and account rules remain intact for v1 clients. When the flag is absent on
older snapshots, fall back to the top-level category `Umbuchungen`.

A reciprocal match requires distinct accounts in one profile, the same
booking date and currency, opposite nonzero amounts and a unique match in
both directions. It also needs a matching counterparty account or evidence
of card settlement on both the current account and credit card. A category
can coexist with this flag. Weaker matches only suggest a counterpart.

`transfer_unmatched` is true on a booked, nonzero transfer without an opposite
transfer of the same amount and currency in the same profile within 21
days. The check prefers entries that name each other's account, then the
nearest date, and uses each entry once. It rejects a counterpart if the bank
names another active account. Money passed on from the same account counts as
offset. Entries of archived accounts count as counterparts unless they have a
spending category.
On active accounts the counterpart needs the transfer flag too. The flag is
a review hint across all years and changes no total. It is absent if the bank
names an own account without records for that date, meaning before its first
booking or after the last one of an archived account. It is also absent on
entries with `transfer_one_sided`, which the owner confirmed as transfers
without a counterpart or an account rule with `one_sided` recognized as such.
`transfer_manual` distinguishes the two.

Send `changes` containing up to 5,000 distinct booked entries. Set `pair` to
true to require both ends of a reciprocal pair.
Each entry supplies its key, previous boolean flag as `previous`, previous
`transfer_manual` as `manual` (defaults to false on read), and `transfer`
as true, false or null to restore automatic detection. Add `one_sided` as true
to confirm a transfer without a counterpart. A write without it removes the
confirmation, and `transfer` as true also overrides an account rule with
`one_sided`. Send the previous `transfer_one_sided` as `previous_one_sided`
(defaults to false). Both sides must request
the same value. Changes are atomic. Stale decisions, ambiguous identities,
observations, summaries and conflicting sources return 409. Refresh the
snapshot after a write. Category assignments remain independent.

## POST /api/v1/category

Submit year, key, previous (displayed path), category (path or null to reset).
Choose an existing category or the row's suggestion. Manual assignments support
pending and booked items. When a choice follows a changed booking key after
settlement or a provider change, `settled_from` identifies the earlier key.
Edit or reset using the current key.

Accounts may include `scheduled_transfers` with `as_of` and `orders`. Use the
order's opaque key, execution year and displayed category for a manual choice
when `categorization` is true. Indistinguishable orders disable individual
edits. Scheduled transfers use the same merchant, account and conditional
rules on the available fields. An optional `rule_id` names the matching
merchant rule key. They have no read state and stay outside
booking totals, rule preview counts and year partitions. Reload the header
after editing an order.

Orders that were read elsewhere than at the paying bank also carry `source`,
`booking_text` and their own `as_of`. Without these fields an order is a
scheduled transfer as of the account's `as_of`.

A manual order choice applies to a unique posted debit with the same account,
currency, amount, recipient and purpose when the execution day matches the
booking or value date. Text comparison ignores case and repeated whitespace.
Conflicting sources, ambiguous matches and existing booking choices prevent
automatic inheritance.

For a merchant rule also send rule=true and previousRule (current rule or null).
Include expected_rule_id with the exact rule_id shown during review or null
if absent. A mismatch rejects the entire batch with 409, including when
the booking key is unchanged. Earlier v1 clients may omit this precondition.
Possible card closing credits are excluded from merchant rules.
Merchant rules require a row with can_rule and cannot create transfers. They fill
uncategorized rows across years for the same account, normalized merchant,
currency and direction. The viewer
sends a representative row. No expressions are submitted.
Saved browser filter presets stay in browser storage.

Alternatively submit year and changes, an array of up to 5000 operations
with an optional per-operation year overriding the default. Use the year
of each booking date, including for value-date filters. The entire batch is
atomic across years. Target each row choice or rule at most once. Validation precedes
one atomic file replacement. A missing or ambiguous booking, stale category
or stale rule returns 409. Reload before retrying.

## POST /api/v1/categories

Send category as a nonempty array of up to 32 trimmed names of up to 200
characters each. Text that UTF-8 cannot encode returns 400. Repeating the same path is safe. Category writes and filter
saves return {} by default. With delta=true they can return version, scope,
previous_revision, revision, full replacement rows for changed keys (including
affected suggestions), categories and filters. Apply the whole delta only to
the matching all-year view. Re-fetch if the response is empty or the prior
revision or scope differs. Changes involving settlements, transfer detection
or payment links may require a full refresh. Publication to downstream consumers is
asynchronous. Invalid input returns 400, denied access 403, unknown routes
404, an unsupported request media type 415. Errors may be plain HTTP error
pages. Treat transport failure after a write as indeterminate and reload before deciding whether to repeat it.

## Optional owner-started FinTS refresh

Only when fints_refresh is true, the authenticated GET /api/v1/fints reads
volatile status. The fields accounts and miles are waiting, running, ok or
failed. active is the current step, null on completion or interrupted after
a timeout or restart. Results include completion timestamps accounts_at and miles_at.
Use account direct.at for data freshness. Empty status means no recent run.
An optional `schedule` maps account names to display strings `rhythm`, `auth`
and `documents`, optional flags `paused`, `owner_required`, `weekly_due`, `waiting`, optional `next_at` and either
a `required_since` timestamp or a maximum age in `hours`. A stale projection
returns `schedule_stale` instead. Optional `statement` contains the separate
document `period`, `received` and `overdue` fields, its batch `reader` and, for a missing
document collected with the weekly readers, `due_at`. `automatic` marks a missing document that scheduled reads fetch. `bank` groups accounts for display
and `collector` names the batch reader that refreshes an account at an owner start. Missing documents do not
change the age of the balance. Neither field authorizes a read.

POST /api/v1/fints requires the exact browser Origin even for native clients.
Send {"action":"prepare"} for a single-use nonce bound to the peer and origin.
After explicit confirmation send {"action":"confirm","nonce":"…"} within
60 seconds. An accepted response means the job started. Neither GET nor
preparation starts a bank dialog. On 409, 503 or lost response inspect
status instead of retrying automatically. Each bank may request approval.
The optional socket worker requires a trusted local service manager, a
protected runtime directory and an exclusive lock shared by all schedulers.
Leave BANK_REFRESH_DIR unset on installations without this integration.

With `batch_enabled`, GET `/api/v1/fints?batch=1` includes the shared
collector status, pending readers and any current prompt. The offline
`next` list describes the next start. During a run, `readers` is the fixed
scope and `outcomes` and `failures` describe results and failure phases.
Readers with separate logins run side by side. `running` maps each of them to
its `step` and, if needed, its `prompt`. `active` and `step` name the first of
them, or the delivery that follows. One explicit start click can prepare
and confirm if the proposed list still matches the displayed scope. POST
`{"action":"prepare_batch"}` returns the proposed reader list and a short-lived
nonce. Show the list before sending the existing confirm action. A changed
scope invalidates confirmation. An optional `reader` from the `next` list
limits the start to this reader. `only` names it while it runs. A single
read keeps the deadline of the next complete batch. For an active SMS challenge, POST the action
`answer` with its `challenge` identifier and the six-digit `code` string.
Never persist challenge responses in browser storage or logs. A confirmation
queues collection. Poll for completion and never retry a confirmation on
transport failure. The original prepare action retains its FinTS-only scope.

## GET /api/v1/overview

A read-only, all-year summary for small clients. The response has version,
scope, revision, profiles and next_at. The latter is the earliest future
unpaused scheduled start in Unix seconds, or null when unavailable. It can
change independently of revision and does not guarantee completion.

Profiles contain name, badge and ordered accounts, with a single Konten
profile by default. Each account contains its display name as name, section, opaque account key as key, updated,
balances (amount and currency), unread count and preview. Counts exclude
statement summaries and observations. Preview contains up to five newest
unread entries with key (for POST /api/v1/read), booking_date, booked, name (falling back to purpose,
limited to 100 characters), amount and currency. No read state changes.
Keep this response in memory only. Revalidate on open.

Use `?unread=all` for the interactive view to include every unread entry in preview.

Add `categories=month` to include a monthly array in each profile. Each
element contains a category path and balances by currency. These are signed
sums of booked entries assigned to that exact path in the current calendar
month on the server. Transfers, pending entries, summaries and observations are excluded.
An empty balances array means no matching entries. The month can change
independently of the ledger revision.
