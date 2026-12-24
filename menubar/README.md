# Bank Sinatra for the macOS menu bar

Requires macOS 15 or later, Blood, Xcode Command Line Tools, a signing
certificate and an HTTPS server with device authorization. The app uses
the system trust store. It does not support standalone bearer tokens.

From this directory, set SIGN_IDENTITY to the certificate fingerprint,
run `./build.sh` and configure the server outside the checkout with
`defaults write dev.layernine.bank-sinatra ServerURL -string "$SERVER_URL"`.
Use the HTTPS origin without a path. Launch Bank Sinatra from your user
Applications folder. Add it to Login Items for automatic startup.

The number next to the bank icon counts unread bookings in profiles
with badges enabled on the server. Browser preferences are local to the
browser. Select a profile and expand a section and account to see unread
entries. The envelope filters all unread entries. Only the checkmark sends a read change with a previous-state precondition. The arrow opens the web viewer. Viewing the menu never marks
entries read or starts a bank connection.

The app reads the overview on launch, wake, open and manual refresh.
Blood schedules a single timer for two minutes after the next planned
start, with an hourly cap and a 15-minute fallback without a schedule.
Failed requests clear the view and retry with exponential backoff.
SwiftUI draws the dashboard. AppKit hosts the status item and popover. Foundation handles HTTPS and formatting. Right-click for settings, refresh, browser access and quit. Section expansion is remembered per profile. Amounts are summed separately per currency.

Use the gear to combine a value with an independent unread indicator.
Profile, section and account amounts are balances. Category amounts are
net booked transactions for the exact category in the current server month.
The newest account timestamp and the last successful overview check are
separate options. The menu bar profile is pinned independently of dashboard navigation. The color indicator tints the bank icon itself. Source selections
are stored as hashes per profile and display mode. Unread counts follow
the server badge settings across profiles. Displaying an amount makes it
visible whenever the menu bar is visible, including during screen sharing.
