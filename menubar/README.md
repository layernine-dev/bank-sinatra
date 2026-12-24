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
browser. Select a profile and expand an account to see recent unread
entries. The compass opens the web viewer. Viewing the menu never marks
entries read or starts a bank connection.

The app reads the overview on launch, wake, open and manual refresh.
Blood schedules a single timer for two minutes after the next planned
start, with an hourly cap and a 15-minute fallback without a schedule.
Failed requests clear the view and retry with exponential backoff.
AppKit handles the interface and Foundation handles HTTPS and formatting.
