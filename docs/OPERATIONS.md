# Installing selected modules

Work from an assembled release outside the checkout. The paths, user names
and times below are invented. Substitute the owner's choices. Use a private
collector installation with its own trusted `banking_site.py` and a separate
viewer installation. Keep credentials, raw windows and private commands
inaccessible to the viewer. Keep user-owned data outside both releases.

## Viewer and clients

For a single-user offline installation follow the [local guide](../README.md#start-with-an-offline-export).
For multiple devices run one copy of `server.py` with persistent state and
use a browser on each trusted client. See the [network options](../README.md#existing-installations-and-optional-providers)
for device authorization and certificate renewal. Never forward a trusted
peer's authenticated requests. Keep the collector separate on either topology.

Example systemd service for a private server, after preparing the directories
and configuring the owner identity in a protected environment file:

```ini
[Unit]
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
User=viewer
WorkingDirectory=/opt/example/viewer
EnvironmentFile=/etc/example/viewer.conf
ExecStart=/usr/bin/python3 -B server.py
UMask=0077
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Set `STATE_DIRECTORY`, `BANK_EXPORT`, `BANK_REFERENCE`, `OWNER` and `PORT`.
Add the three TLS options together and order startup after certificate
preparation. Keep the export read-only for the viewer. Give the publisher
read access to choices and preferences. Verify the signed-in client and an
unauthorized device, the oldest and newest years and an unchanged manual
choice after restart. Never expose the viewer to the public internet.

## FinTS

The release includes the fints-backup store and reader in `fints_backup.py`.
No second repository, standalone CLI install or deploy key is required.
Install the optional Python dependency in a collector-only environment:

```sh
python3 -m venv /opt/example/reader
/opt/example/reader/bin/python -m pip install 'fints>=5.0.1,<6'
```

Set `FINTS_PYTHON` to that interpreter and leave `TOOL` unset for the bundled
reader. Set `LOGIN` to a protected file with one KEY=value per line for
`FINTS_BLZ`, `FINTS_SERVER`, `FINTS_USER_ID`, `FINTS_PIN`,
`FINTS_PRODUCT_ID` and optional `FINTS_CUSTOMER_ID`. Use a valid registered
product ID. Configure the [writer](WRITER.md), including exact account
bindings and cutover dates. Reuse existing transaction files and client
state on upgrades. Isolate different logins in separate stores. Never point
independent writers at the same export without a shared lock and coordinated
source configuration.

Use the [interactive setup](PROVIDERS.md) in a private owner terminal.
Check `python3 fints_sync.py --status` offline. Schedule only
`python3 fints_sync.py` after verification. Never schedule the underlying
backup CLI, including its dry run or no-TAN mode. Both can contact the bank.
Leave scheduled HKTAN disabled unless the owner explicitly opts in for that
reader. Never poll an unattended challenge or clear a pause by hand.

## Optional DKB mailbox

Use the [FinTS environment](#fints) with the additional `python-dotenv`
dependency (`python -m pip install python-dotenv` in that environment).
Register the Python reader in the private provider settings:

```python
DKB_ACCOUNTS = {'Example current account'}
COMMANDS['DKB'] = [FINTS_PYTHON, '-IB', '/opt/example/collectors/dkb_statements.py']
```

Set the exact account labels and enable the statement planner below. Use
a persistent private batch directory with an owner-only `.env` containing
`DKB_USER`, `DKB_PASSWORD` and `FINTS_PRODUCT_ID`. The owner batch supplies
the selected IBANs and destination. The reader uses DKB app approval (940)
and PDF mailbox version 2. A first login may require fresh approval.
Cash balances and bookings remain independent.

Preserve `.dkb-kontoauszug.json` across upgrades. The reader understands
the previous receipt ledger and maintains its own `.dkb-client-state`.
Never run two receipt senders. Explain
to the owner that each new PDF is stored, synced and verified before its
receipt is sent. Keep `.dkb-pending` and `.dkb-sending` after interruptions.
If the receipt outcome is uncertain, reconcile the bank's delivery status
with the matching ledger entry and PDF before allowing any further send.
Do not start a second reader as a retry. Verify delivery in the archive and
the confirmed ledger entry after the first real collection.

## Scheduling and publication

Use the [module catalog](MODULES.md) and [provider settings](PROVIDERS.md).
Keep only selected bindings and commands in the private configuration.
Set `BANK_WRITER_CONFIG` to an absolute private file following [Writer](WRITER.md).
For the bundled planner, these example settings select the shared functions:

```python
from pathlib import Path
from bank_planning import statement_plan as STATEMENT_PLAN, weekly_reads as WEEKLY_READS

WINDOWS = Path('/srv/example/collectors')
SCHEDULE_FILE = Path('/run/example/schedule')
HOURS = {'daytime': [7, 15, 21], 'minutes': {'ais': 10, 'amazon': 20}}
DAYTIME = HOURS['daytime']
ACCOUNT_HOURS = CARD_HOURS = DAYTIME
READ_GRACE_HOURS = 24
STATEMENT_MONTHS = {'Example savings contract': 12}
STATEMENT_DAYS = {'Example savings contract': 10}
```

Match `WINDOWS` to the writer store and `STORE` to its AIS directory.
Use positive month intervals dividing twelve, zero to disable, and issue
days 1 through 28. Only configure statement accounts with working readers.
Set `WEEKLY` to the selected owner readers and their window names
(`advanzia`, `raisin`, `positions` for Trade Republic). Set `ACCOUNT_READER`
and `CARD_READER` to the corresponding owner command labels. The planner
groups due reads and observes session markers, approval pauses and grace
periods. Match the service timezone and `SCHEDULE_ZONE`. Run
`python3 bank_schedule.py` every five minutes with read access to configured
inputs. Give the viewer group read access through a setgid parent directory.
Point the audit and viewer at the same schedule. No bank is contacted.

With the bundled planner, set `BUNDLE_WEEKLY = True` to group paused reads
and missing statements into one owner confirmation. The last owner start
sets the next reminder deadline independently of automatic data refreshes.
A reminder can cover documents alone. An empty plan sends nothing. The
viewer checks the archive again before confirmation and keeps completed
readers out of retries. Missing statements count as open from that deadline. Use the same configuration for the planner, reminder
and collector.

Example systemd units for Enable Banking, saved separately as
`example-ais.service` and `example-ais.timer`:

```ini
[Unit]
After=network-online.target

[Service]
Type=oneshot
User=collector
UMask=0077
WorkingDirectory=/opt/example/collectors
EnvironmentFile=/etc/example/collector.conf
ExecStart=/usr/bin/python3 -B enable_banking.py fetch
ExecStopPost=/usr/bin/python3 -B bank_transactions.py
```

```ini
[Unit]
Description=Read authorized accounts

[Timer]
OnCalendar=*-*-* 07,15,21:10:00
Persistent=true

[Install]
WantedBy=timers.target
```

The shared fetch reserves attempts under a lock, including partial failures,
with a maximum of four in a rolling day and at least an hour between starts.
Exit 75 means deferred or refused access. Publish successful windows even
after a partial failure. For FinTS use its scheduled command instead and omit
the extra publication step. Keep slot configuration and timer times aligned.
Verify units with `systemd-analyze verify`, reload systemd, enable only the
selected timers and inspect their next runs and last successful data timestamps.
On macOS use launchd calendar intervals with the same commands and permissions.

For category changes use a systemd path watching the private choices file
and a oneshot publisher running `python3 bank_transactions.py`. For owner
batches use the [request path and socket instructions](../skills/bank-sinatra/SKILL.md#optional-owner-started-fints-socket).
Schedule reminders only. Never put `collect`, `--tan`, `--owner-started`,
a portal login or the owner flag in a timer.
