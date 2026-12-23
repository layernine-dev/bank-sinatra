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
distinct. Bank access is read-only. Browsing, reconciliation and unattended jobs
must never start an approval. Require explicit owner action for interactive reads.
One exception requires the owner's private settings `SCHEDULED_ACCOUNT_HKTAN` or
`SCHEDULED_CARD_HKTAN`: scheduled FinTS account or card reads may use the same
login as an owner-started read, so the bank may send an app request. They must
never confirm or poll it, and pause after such a request until an owner starts
the next read.
Verify a changed reader with one regular read on the owner's installation where
the owner's private instructions allow it. Otherwise do not contact a bank. Never
repeat a rejected login, and leave approvals to the owner. Check syntax and
inspect operational results. Do not run routine automated tests unless requested.

Keep distribution.txt explicit. Assemble releases with build.py outside the
checkout. It refuses modules and page assets missing from the list. Keep
optional provider dependencies out of the offline viewer.
