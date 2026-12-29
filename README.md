# Bank Sinatra

A self-hosted account browser with read-only bank access. The German interface
supports keyboard navigation, multi-selection, local categories, merchant
rules and light, dark or system appearance. The standalone viewer works
offline with Python 3.11+ including SQLite on Linux or macOS. No bank login,
desktop finance app, background AI agent or private network is required.

## Agent-led setup

Start with the [installation skill](skills/bank-sinatra/SKILL.md). It guides
the local or server decision, history, [module selection](docs/MODULES.md),
profiles and [recurring operation](docs/OPERATIONS.md). The agent performs
setup. The installed services run independently.

## Assemble a release

From a source checkout, use Python 3.11 or later. No package install, network
connection or bank access is needed to assemble the files. Choose a new
directory for each release. Run the remaining commands from that directory.

```sh
umask 077
mkdir -p "$HOME/.local/opt"
release="$HOME/.local/opt/bank-sinatra-1"
python3 build.py "$release"
cd "$release"
```

The source tree separates the German web client in `frontend/web`, the v1
API, ledger and reconciliation in `backend`, optional collectors in
`providers` and offline conversion in `importers`. The build copies only
files listed in `distribution.txt` and places runtime modules together. The
file `REVISION` in each release names the source commit.
For a collector installation, start with the [provider guide](docs/PROVIDERS.md)
and [writer configuration](docs/WRITER.md). The source checkout includes a
synthetic `examples/writer.example`. Keep actual settings outside Git.

## Start with an offline export

Use an unprivileged account. Put the reviewed distribution in its own permanent,
owner-controlled directory and run the commands there. Keep each release,
private state and the export in **separate directories**. Do not put private
files in the distribution. Use a private local disk and keep the original inputs.

### 1. Prepare history

If you already have a normalized export, use its directory as `history` and
skip conversion. It must belong to you, have mode 0700 and contain
`Konten.jsonl` and at least one `YYYY.jsonl`.

For MoneyMoney, place the complete, matching plist exports in a protected
input directory. Adjust these paths. The [importer](docs/IMPORT.md) creates a
**new** output directory under an existing parent. Omit either optional
flag if that export is unavailable.

```sh
umask 077
inputs="$HOME/private/inputs"
history="$HOME/private/history"
python3 import_money.py "$inputs/accounts.plist" "$inputs/transactions.plist" "$history" \
  --categories "$inputs/categories.plist" --portfolio "$inputs/portfolio.plist"
```

Include all accounts and years. Conversion cannot detect a partial time range.
The CLI always writes `reference.json` with the original JSONL text. Optional
inputs add the category catalog, rule text and holdings. Keep the reference
alongside the matching JSONL files. Original
MoneyMoney expressions are displayed for review and never executed. Use
[rule review](docs/RULES.md) to inspect the evidence before explicitly saving
native merchant rules. [Conditional category filters](docs/CATEGORY_FILTERS.md)
can fill uncategorized bookings across all years. Preview the changes before
saving, including conflicts and protected rows.

### 2. Create and run a local instance

```sh
state="$HOME/.local/share/bank-sinatra"
python3 setup_local.py init --export "$history" --port 8083
python3 "$state/current/setup_local.py" serve
```

`init` requires a new state directory. It creates private `config.json` and
`access-token` files (0600) and a `current` link to this release. It never
prints the generated token or overwrites an existing installation. To choose
another state directory pass `--home "$state"` **before** every subcommand.
Use the same Python installation throughout.

Open http://127.0.0.1:8083 and enter the token from the local file using a
password manager. Never put it in a URL, shell argument, chat or log. The
session ends on server restart. Verify the years, account balances by currency,
booked and pending rows, categories, rules and holdings against the inputs.
An unauthenticated request to `/api/v1/data?year=YYYY` must return 403. The
authenticated browser should load the [v1 API](docs/API.md) successfully. Keep
the listener on loopback. For remote use forward the same port over SSH.

### Browser storage

On loopback or trusted HTTPS, the viewer can reuse an encrypted snapshot
from IndexedDB across page loads. It first authenticates with the server to
check the revision and obtain the Web Crypto key. Never log, copy or share
the version response. A server restart invalidates the previous key. Missing
storage or Web Crypto simply requires a fresh download. Browsing an offline
export still requires the local viewer to be running. Use a private browser
profile. Preferences and cached data belong to each origin separately.

During startup you can inspect and copy recent bookings from the active
profile. Search, filters, charts and editing use the complete history.
An early selection marks a booking as read only after the viewer confirms
the same ledger revision and a unique match.

The distribution includes local daisyUI and Tailwind CSS styles. Keep both
MIT notices in `daisy.css` when redistributing it.

### Home screen app

On an iPhone open the viewer in Safari and choose Share, then Add to Home
Screen. Keep Open as Web App enabled. The app opens without browser controls
and needs the same connection to the server as the browser. It does not work
offline.

### 3. Run at login

Stop the foreground viewer with Ctrl+C first. The following command writes
a new user service definition using the current Python executable and the
stable `current` link. It refuses to overwrite an existing definition.

```sh
python3 "$state/current/setup_local.py" install-service
```

On Linux with a systemd user manager, enable and inspect the service.

```sh
systemctl --user daemon-reload
systemctl --user enable --now bank-sinatra.service
systemctl --user status bank-sinatra.service
```

On macOS, run these commands from the owner's logged-in desktop session.

```sh
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/bank-sinatra.plist"
launchctl print "gui/$(id -u)/bank-sinatra"
```

Both services restart the viewer on failure. Verify login and data again.
With another supervisor use the foreground command with absolute paths and
umask 077. No service here schedules a bank refresh or starts an approval.

## Change data or configuration

Stop the viewer first. The two settings in `$state/config.json` are `port`
(an integer from 1024 to 65535) and `export` (an absolute directory path).
Keep mode 0600. To refresh offline, run the importer into a new directory,
compare coverage with the previous complete snapshot and update `export`.
Restart and verify before retiring any source. Never combine snapshots by
appending rows. Missing years drop out of the index on refresh. Keep stable
account names, numbers and booking identifiers so decisions can match.

| Location | What to preserve |
| --- | --- |
| Export | Authoritative transactions, pending items, balances and matching reference data |
| `$state/preferences.json` | Optional [account profiles and ordered rules](skills/bank-sinatra/SKILL.md#account-profiles-and-ordered-rules) |
| `$state/choices.json` | Manual assignments, pending settlement hints, merchant rules and conditional filters |
| `$state/ledger.sqlite` | Transaction index, read status, historical and user-created category paths and observed valuation history |
| `$state/positions/` | Optional [imported holdings](docs/PROVIDERS.md#holdings) |
| `$state/config.json`, `$state/access-token` | Local bindings and viewer credential |

Manual choices apply to individual bookings. A rule fills uncategorized rows
for the same account, currency, direction and normalized merchant. Transfer
suggestions require a known account relationship, opposite amounts and a
unique reciprocal match within three days.

## Upgrade explicitly

1. Place the new reviewed release alongside the old one. Keep the existing
   state directory, token, export and service definition. Never run `init`
   or reimport history for a software upgrade.
2. Stop the viewer with Ctrl+C, `systemctl --user stop bank-sinatra.service`
   or `launchctl bootout "gui/$(id -u)/bank-sinatra"` as applicable.
3. From the **new** release run `python3 setup_local.py upgrade`. This replaces
   only the `current` symlink atomically. The command does not download code,
   run migrations or start services.
4. Run the foreground command through `current`, use
   `systemctl --user start bank-sinatra.service` or repeat the macOS
   `bootstrap` command. Recheck service status, authenticated access, older
   years, manual choices, rules, custom paths and valuation history. Keep
   the previous release until verified. The server rejects a newer database
   schema. Never discard SQLite or force a downgrade to bypass that guard.

## Existing installations and optional providers

Existing `python3 server.py` installations can keep their launch command,
service definitions and environment. Upgrade those by stopping the service,
switching its code path to a reviewed distribution and restarting with all
original bindings. Preserve `STATE_DIRECTORY`, `BANK_EXPORT`, `BANK_REFERENCE`,
`PORT` and the selected authentication method. Direct launch with
`BANK_TOKEN_FILE` uses loopback. Omitting it selects Tailscale with `OWNER`
as the exact login name and optionally `OWNER_TAG` for trusted devices.
Never proxy that listener through another authenticated device. Tailscale
mode authorizes devices, not people or programs. If the server itself runs on
an owner device, every local account and service on that host has the owner's
access. Use a host where you trust all of them.

For HTTPS over Tailscale, configure all three settings together. Set
`BANK_TLS_PORT` to a separate port and
`BANK_TLS_CERT` and `BANK_TLS_KEY` to private runtime paths for the PEM chain
and key. Use a trusted certificate for the node's full DNS name. Renew it
outside the viewer and restart the service after replacement. Open that
name over HTTPS and verify trust and owner access. Make the service wait
for certificate preparation before loading credentials. A nonempty
`BANK_TLS_PORT` requires HTTPS to start successfully or the process exits.
Certificate paths alone leave HTTPS disabled. HTTP runs alongside HTTPS
without redirection. Keep both listeners private. Omit all three settings
for an HTTP-only instance. The standalone launcher
ignores these environment variables.

The standalone launcher supplies only its local configuration. For additional
feeds use direct launch with `BANK_AUDIT`, `BANK_CARDS`, `BANK_HOLDINGS`,
`BANK_VALUATIONS` or `PAYPAL_WINDOW` as appropriate. `BANK_FONT` optionally
selects a local TrueType font. [Collectors](docs/PROVIDERS.md) keep credentials,
permissions and refresh windows separate from the viewer. A single
[locked publisher](docs/WRITER.md) merges history and produces the compatibility
export for downstream consumers. Budget reads published files. The viewer
alone does not publish edits. Provider access, external software, subscription
terms and account approvals are the operator's responsibility.

The [setup skill](skills/bank-sinatra/SKILL.md#statement-directories)
describes protected directories and archive indexing. The optional
[FinTS socket](skills/bank-sinatra/SKILL.md#optional-owner-started-fints-socket)
requires both readers. A confirmed start requests account and Miles & More
data in sequence and may require separate approvals.

Use the [offline audit](docs/CUTOVER.md) to compare saved provider data,
published bookings, account balances and Budget totals. The [setup skill](skills/bank-sinatra/SKILL.md)
guides an agent through installation and verification.

## Contributing and license

Read AGENTS.md in the source checkout. Enable the local privacy check with
`git config core.hooksPath .githooks`. It checks the index, the message and the
author before a commit, and all pushed history before a push. Commit with a
noreply address. GitHub Actions repeats the check, but only after upload. A
pattern cannot recognize every private value. Review every change locally
before pushing. Never include financial records in issue reports.

[MIT](LICENSE). The bundled stylesheet retains the daisyUI and Tailwind CSS
license notices.
