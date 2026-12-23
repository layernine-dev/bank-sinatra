#!/usr/bin/env -S python3 -I
"""Dispatch one explicitly requested portal read in its own process."""
import fcntl
import os
from pathlib import Path
import signal
import sys

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
import provider_settings as site
import portal_session as session
from portal_advanzia import advanzia
from portal_miles import fyrst, miles
from portal_raisin import raisin
from portal_schwaebisch import hall
from portal_sutor import sutor
from portal_trade_republic import tr


def stop(*_):
    # Sign out and close the tabs first. A repeated request must not interrupt that.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit('Portal read terminated')


if __name__ == '__main__':
    readers = {'fyrst': fyrst, 'tr': tr, 'miles': miles, 'schwaebisch': hall, 'sutor': sutor, 'advanzia': advanzia, 'raisin': raisin}
    scheduled = sys.argv[1:] in (['sutor', '--transactions'], ['schwaebisch', '--transactions'])
    if not scheduled and (len(sys.argv) != 2 or sys.argv[1] not in readers):
        raise SystemExit('Expected one supported portal')
    if not scheduled and os.environ.get('BANK_OWNER_STARTED') != '1':
        raise SystemExit('Portal collection requires an owner-started batch')
    os.umask(0o077)
    provider = sys.argv[1]
    if scheduled and provider == 'schwaebisch' and hasattr(site, 'hall_paid') and site.hall_paid():
        sys.exit(0)
    session.provider = provider
    signal.signal(signal.SIGTERM, stop)
    with site.STATE.with_name(provider + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if scheduled and session.unconfirmed_logins() >= 2:
            # One slow page may be retried. More unattended logins could lock the account.
            print(f'{provider} paused until an owner-started read signs in', file=sys.stderr)
            raise SystemExit(75)
        try:
            if scheduled:
                readers[provider](documents=False)
            else:
                readers[provider]()
        finally:
            for tab in reversed(session.owned):
                if tab in session.tabs():
                    session.command('tab', tab)
                    session.command('cdp', 'Page.close')
