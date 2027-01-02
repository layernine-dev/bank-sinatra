# Bank Sinatra

This repository and its entire history are public. Keep personal and deployment
data out of code, comments, examples, documentation, screenshots, logs, issues,
commit messages and pull requests. Use invented examples only. Never copy or
redact a real export for a fixture. Never commit account identifiers or labels,
merchant history, balances, household rules, real names, contact details, site
paths, hostnames, tokens, cookies, keys, browser profiles or raw bank responses.
Store configuration, identities, commands and secrets outside this checkout.
Never import a private Git history, even on a temporary branch.

Enable the privacy checks with `git config core.hooksPath .githooks`. They
inspect the staged files, the commit message and author, and the complete
history on push. Commit with a noreply address. Run
`python3 -I privacy.py --history HEAD` before publishing in any other way.
Inspect the staged diff and file list before committing. Pattern matching cannot
detect all private data. If a match occurs, remove the data at its source.
Do not paste matches into logs or issues. Report accidental disclosure privately.

Use English for development artifacts and German for the interface. Preserve
the v1 API. Keep source records, pending items, user decisions and projections
distinct. Bank access is read-only. Browsing and reconciliation never start
approvals. Scheduled reads may request an approval and wait for the owner
when explicitly enabled in private settings. For scheduled portal logins
use `SCHEDULED_PORTAL_LOGINS` with `tr` or `raisin`. Each login asks for
approval at most once. Pause an unconfirmed login until an owner read and
report the pause. `SCHEDULED_DOCUMENTS` also fetches missing documents on
schedule. Use it for every reader whose bank does not demand an approval at each
login. Ask the owner only after a missed approval or a rejected login. Keep
other document collection owner-started. Accept all cookies in consent banners. Prefer a
portal's own data service to clicks and page text. FinTS uses the private settings
`SCHEDULED_ACCOUNT_HKTAN` and `SCHEDULED_CARD_HKTAN`, waits for a requested
approval and pauses if it is missed.
Verify a changed reader with one regular read on the owner's installation where
the owner's private instructions allow it. Otherwise do not contact a bank. Never
repeat a rejected login, and leave approvals to the owner. Check syntax and
inspect operational results. Do not run routine automated tests unless requested.

Keep distribution.txt explicit. Assemble releases with build.py outside the
checkout. It refuses modules and page assets missing from the list. Keep
optional provider dependencies out of the offline viewer.
