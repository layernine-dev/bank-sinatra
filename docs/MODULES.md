# Module selection for the setup agent

Read the common prerequisites once and follow only the selected rows. A bank may
need multiple readers. Ask separately about balances, bookings, cards, documents
and securities. Show what each reader covers before requesting access. Preserve
existing bindings and skip unavailable features explicitly.

Use the [provider guide](PROVIDERS.md) for private files, commands and approval
steps. Values in backticks are settings or commands in the assembled release.
Portal names below are arguments to `portals.py`. Register interactive commands
in `COMMANDS` under the exact reader label used by the statement planner.
Only a fresh owner request may launch them. Keep one binding per account and
one publisher across readers. Configure [operations](OPERATIONS.md) once.

## Shared inputs and access methods

| Module | Ask and configure | Verify before enabling a schedule |
| --- | --- | --- |
| Normalized export | Select the complete history directory and matching reference file. Preserve year files, account IDs and choices. | Compare year range, account totals and latest booked dates with the source. |
| MoneyMoney | Request matching account and transaction plists, optional categories and portfolio. Follow [Import](IMPORT.md) into a new directory. | Compare all years, groups, pending entries and holdings. Keep rule expressions for review only. |
| Enable Banking | Select the institutions and personal or business access. Configure application credentials, private callback, consent pages, `BANKS` and `STORE`. Start `serve`, authorize each bank with the owner, then use `fetch`. | Check consent expiry, account identifiers, currencies and actual data coverage per bank. Schedule the shared fetch once. |
| FinTS | Ask which accounts share the login and which need separate access. Set the bank endpoint, user, product registration, account allowlist, start dates and TAN method per login. Follow [FinTS setup](OPERATIONS.md#fints). | Check the account list, completed cursors, balances and pause status. Keep separate state and schedules per login. |
| Browser portals | Identify the supported browser, installed automation CLI, dedicated profile, download directory and private credential source. Reuse an existing signed-in session first. | Verify account ownership, persistent session behavior, logout requirements and document staging. Never schedule an interactive command. |
| Holdings | Bind a unique portfolio label and choose portal or complete holdings export. Follow [Holdings](PROVIDERS.md#holdings). | Check position quantities, currencies, total and observation date. Check for duplicate daily valuations. |

## Institution and card modules

| Module | Select and configure | Verify |
| --- | --- | --- |
| DKB | Enable Banking for cash. Set `DKB_ACCOUNTS` to exact labels. For PDFs configure the [optional Python mailbox](OPERATIONS.md#optional-dkb-mailbox). | Check booked and pending transactions separately, closing balance and statement account suffix. |
| FYRST | Enable Banking for cash. Ask whether business access is permitted. For documents set `FYRST`, `FYRST_LOGIN` and portal `fyrst`. | Check the closed month and distinguish the business account from private accounts. |
| PayPal | Enable Banking plus `PAYPAL_WINDOW` and the writer's `paypal` path. Set `WALLET_LABEL` for schedule display. | Wallet entries are evidence only. Verify the expense appears once on its funding account within the same profile. |
| Volksbank | FinTS for selected accounts. Set `VR_NAME` and use `vr_statements.py` for requested statements. Configure loan intervals separately. | Check closed-month coverage and the account and closing date of annual reports. |
| Miles & More | Use FinTS card credentials, `MILES`, `MILES_ENABLED`, `MILES_LOGIN` and `MILES_COMMAND`. For PDFs also select portal `miles` and BestSign. | Verify the card window, signed amounts, statement suffix and date. Serialize readers sharing the login. |
| Amazon Visa | Set `AMAZON`, Openbank credentials and browser profile. Use `amazon.py --transactions` for scheduled reads and `amazon.py` for statements. | Verify relative dates, card balance, settlements and pause state after an unconfirmed login. |
| Amex | Set `AMEX`, `AMEX_COMMAND` and the private card settings. Follow the [Amex instructions](PROVIDERS.md#interactive-readers-and-amex-setup) to register the device. | Verify readiness, pending versus booked charges and PDF coverage before scheduling `amex.py --transactions`. |
| Trade Republic | Select Enable Banking for cash and portal `tr` for holdings and documents. Follow the [board and transaction skill](../skills/bank-sinatra-trade-republic/SKILL.md). | Check available and booked cash separately, descriptions, categories, portfolio and both report types. |
| Advanzia | Set `ADVANZIA` and card credentials. Register portal `advanzia`. | Check balance and closed-month statement. Confirm whether the period had activity before reporting a missing PDF. |
| Raisin | Set `RAISIN` and portal `raisin`. Use a zero PDF minimum for balance-only access. | Check the bound account and observation time. Do not expect a bank statement from a balance read. |
| Sutor | Set `SUTOR` and portal `sutor`. Select quarterly statements if applicable. | Check position totals, statement quarter and the latest successful portal observation. |
| Schwäbisch Hall | Set `HALL` and portal `schwaebisch`. Choose the contract and annual statement interval. | Match the contract, balance, movements and last completed statement year. |

For Advanzia, Raisin and Trade Republic use only `--session-only` for
unattended portal reuse. Sutor and Schwäbisch Hall support `--transactions`.
Check each reader's login prerequisites in [Providers](PROVIDERS.md). An expired
session or approval request belongs in the owner flow.

## Shared outputs

| Module | Select and configure | Verify |
| --- | --- | --- |
| Profiles and categories | Ask about account grouping, display names, badges, information-only profiles, exceptions and existing rules. Follow the [profile guide](../skills/bank-sinatra/SKILL.md#account-profiles-and-ordered-rules). | Review all years, preserve manual choices and preview affected bookings before saving rules. |
| Statements and reminders | Select archive, inbox, intervals, first issue days, owner batch and optional notification command. | Compare the offline plan with actual files and check that no timer starts an approval. |
| Publication and audit | Choose export, lock, optional company export, valuation files and downstream consumers. Follow [Writer](WRITER.md) and [Cutover](CUTOVER.md). | Check published accounts, source freshness and downstream totals before retiring any previous feed. |
