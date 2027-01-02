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
    # Close only owned tabs and leave the profile signed in. A repeated request must not interrupt that.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit('Portal read terminated')


if __name__ == '__main__':
    readers = {'fyrst': fyrst, 'tr': tr, 'miles': miles, 'schwaebisch': hall, 'sutor': sutor, 'advanzia': advanzia, 'raisin': raisin}
    scheduled = sys.argv[1:] in (['sutor', '--transactions'], ['schwaebisch', '--transactions'])
    reusable = {'advanzia', 'raisin', 'tr'}
    session_only = len(sys.argv) == 3 and sys.argv[1] in reusable and sys.argv[2] == '--session-only'
    refresh = len(sys.argv) == 3 and sys.argv[1] in reusable and sys.argv[2] == '--scheduled'
    mailbox = {'fyrst': 'FYRST', 'miles': 'Miles & More'}.get(sys.argv[1]) if sys.argv[2:] == ['--scheduled'] else None
    if mailbox and mailbox not in site.SCHEDULED_DOCUMENTS:
        raise SystemExit(f'{mailbox} documents are not scheduled')
    scheduled = scheduled or session_only or refresh or bool(mailbox)
    if not scheduled and (len(sys.argv) != 2 or sys.argv[1] not in readers):
        raise SystemExit('Expected one supported portal')
    if not scheduled and os.environ.get('BANK_OWNER_STARTED') != '1':
        raise SystemExit('Portal collection requires an owner-started batch')
    os.umask(0o077)
    provider = sys.argv[1]
    session.provider = provider
    signal.signal(signal.SIGTERM, stop)
    with site.STATE.with_name(provider + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ready = site.STATE.with_name(provider + '-session')
        if (session_only or refresh) and not ready.exists():
            sys.exit(0)
        if scheduled and session.unconfirmed_logins() >= 2:
            # One slow page may be retried. More unattended logins could lock the account.
            print(f'{provider} paused until an owner-started read signs in', file=sys.stderr)
            raise SystemExit(75)
        try:
            if session_only or refresh:
                configured = provider in ('tr', 'raisin') and provider in site.SCHEDULED_PORTAL_LOGINS
                # A browser failure after submission can hide a successful login.
                # Probe the session without resubmitting credentials.
                probing = session.pending_login().exists()
                try:
                    if refresh and configured and not probing:
                        readers[provider](scheduled=True)
                    else:
                        readers[provider](session_only=True)
                except session.SessionExpired:
                    if probing and ready.exists():
                        raise RuntimeError('Previous portal login still unconfirmed') from None
                    if refresh or not configured:
                        session.require_owner()
                    session.auth('login-required')
                    sys.exit(0)
            elif mailbox:
                readers[provider](scheduled=True)
            elif scheduled:
                readers[provider](documents=False)
            else:
                readers[provider]()
            print(f'{provider} read=complete', flush=True)
        except session.PortalMaintenance as notice:
            # Nothing was submitted. After the announced date the same page counts as a failure again.
            print(f'{provider} read=skipped maintenance-until={notice}', flush=True)
            if not scheduled:
                raise SystemExit(f'{provider} portal is down for maintenance until {notice}') from None
        except session.BrowserCommandError as error:
            if error.code in ('covered', 'element_replaced', 'not_found'):
                site.batch_step('browser_' + error.code)
            raise
        finally:
            for tab in reversed(session.owned):
                if tab in session.tabs():
                    session.command('tab', tab)
                    session.command('cdp', 'Page.close')
