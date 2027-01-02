"""Enable Banking read-only access."""
import argparse
import base64
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import provider_settings as site
from provider_settings import AIS_CONFIG as CONFIG, STORE, BANKS, PAGES

DATA_AUTH = 'Automatisch'
DKB_DOCUMENT_AUTH = 'App möglich'
CONSENT = threading.Lock()  # One authorization or code exchange at a time.


def save(path, data):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=STORE, delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, path)


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=')


def api(path, body=None):
    now = int(time.time())
    header = dict(typ='JWT', alg='RS256', kid=(CONFIG / 'application-id').read_text().strip())
    claims = dict(iss='enablebanking.com', aud='api.enablebanking.com', iat=now, exp=now+300)
    content = b'.'.join(encode(json.dumps(x).encode()) for x in (header, claims))
    signature = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', CONFIG / 'private.key'], input=content)
    headers = {'Authorization': 'Bearer ' + (content + b'.' + encode(signature)).decode(),
               'Content-Type': 'application/json'}
    request = Request('https://api.enablebanking.com/' + path,
                      data=json.dumps(body).encode() if body else None, headers=headers)
    with urlopen(request, timeout=60) as response:
        return json.load(response)


def authorize(bank):
    app = api('application')
    if not app['active']:
        raise SystemExit('Link an account in the Enable Banking control panel first')
    provider = next(p for p in api('aspsps?country=DE')['aspsps'] if p['name'] == bank)
    until = datetime.now(timezone.utc) + timedelta(seconds=provider['maximum_consent_validity']-600)
    state = secrets.token_hex(32)
    result = api('auth', dict(access={'valid_until': until.isoformat()}, state=state,
                              redirect_url=app['redirect_urls'][0], psu_type=BANKS[bank],
                              aspsp={'name': bank, 'country': 'DE'}))
    save(STORE / (bank + '.pending'), dict(state=state, expires=time.time()+1800))
    return result['url']


def exchange(query):
    for bank in BANKS:
        pending = STORE / (bank + '.pending')
        if not pending.exists():
            continue
        challenge = json.loads(pending.read_text())
        if challenge['expires'] < time.time() or not secrets.compare_digest(
                query.get('state', [''])[0].encode(), challenge['state'].encode()):
            continue
        session = api('sessions', {'code': query['code'][0]})
        if not session['accounts'] or session['aspsp']['name'] != bank:
            raise ValueError('Unexpected bank or empty session')
        save(STORE / (bank + '.session'), session)
        pending.unlink()
        return bank
    raise ValueError('Expired or unknown authorization')


def renewals():
    for bank in BANKS:
        path = STORE / (bank + '.session')
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as stream:
                session = json.load(stream)
        except FileNotFoundError:
            continue
        until = datetime.fromisoformat(session['access']['valid_until']).astimezone(ZoneInfo('Europe/Berlin'))
        # A session-specific link survives restarts and expires when the consent is replaced.
        token = hashlib.sha256(('renew:' + session['session_id']).encode()).hexdigest()
        yield bank, until, '/renew/' + token


def remind():
    directory = Path(os.environ['STATE_DIRECTORY'])
    now = datetime.now(timezone.utc)
    failures = []
    for bank, until, path in renewals():
        remaining = (until - now).total_seconds() / 86400
        if remaining > 7:
            continue
        stage = 'week' if remaining > 1 else 'day' if remaining > 0 else f'expired-{int(-remaining // 7)}'
        receipt = directory / bank
        key = f'{until.isoformat()} {stage}'
        if receipt.exists() and receipt.read_text() == key:
            continue
        try:
            url = site.public_url() + path
            when = f'am {until:%d.%m.%Y} um {until:%H:%M} Uhr'
            expiry = f'läuft {when} ab' if remaining > 0 else f'ist {when} abgelaufen'
            message = f'Bank Sinatra · {bank}\nDie Lesefreigabe {expiry}.\nJetzt erneuern\n{url}'
            subprocess.run(site.NOTIFY,
                           input=message, text=True, stdout=subprocess.DEVNULL, check=True, timeout=45)
            receipt.write_text(key)
            print(f'{bank}: sent renewal reminder ({stage})', flush=True)
        except (OSError, subprocess.SubprocessError) as error:
            failures.append(f'{bank}: {error}')
    if failures:
        raise SystemExit('\n'.join(failures))


class Callback(BaseHTTPRequestHandler):
    timeout = 15  # A proxy may pass on requests that never finish.
    policy = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    error_message_format = ('<!doctype html><html lang="de"><meta charset="utf-8">'
                            '<meta name="viewport" content="width=device-width">'
                            '<title>Bank Sinatra · Fehler %(code)s</title>'
                            '<main><h1>Bank Sinatra</h1><p>%(explain)s</p></main></html>')

    def log_message(self, *args):
        pass  # Never log authorization codes or state.

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', self.policy)
        super().end_headers()

    def form(self):
        """Read one small form. Missing, oversized or malformed input returns None."""
        try:
            size = int(self.headers.get('Content-Length', 0))
            return parse_qs(self.rfile.read(size).decode()) if 0 < size <= 128 else None
        except ValueError:
            return None

    def send_error(self, code, message=None, explain=None):
        if code == 431:
            explain = 'Die Anfrage enthält zu viele oder zu lange Angaben.'
        super().send_error(code, message, explain or 'Die Anfrage konnte nicht verarbeitet werden.')

    def renewal(self, start):
        for bank, until, path in renewals():
            if not secrets.compare_digest(path.encode(), urlsplit(self.path).path.encode()):
                continue
            if start:
                try:
                    with CONSENT:
                        location = authorize(bank)
                except (OSError, ValueError, KeyError, StopIteration, SystemExit, subprocess.SubprocessError):
                    self.send_error(503, explain='Die Freigabe konnte nicht gestartet werden. '
                                                 'Bitte öffne den Link noch einmal.')
                    return
                self.send_response(303)
                self.send_header('Location', location)
                body = b''
            else:
                # A chat preview or a reload must never start or invalidate a bank login.
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                # The form redirects to the provider, so form-action cannot be limited to this site.
                self.policy += "; style-src 'unsafe-inline'"
                validity = 'abgelaufen am' if until <= datetime.now(timezone.utc) else 'gültig bis'
                body = (f'<!doctype html><html lang="de"><meta name="viewport" content="width=device-width">'
                        f'<title>Bank Sinatra · {bank}</title>'
                        '<style>body{font:1.1rem/1.5 system-ui;max-width:28rem;margin:10vh auto;padding:1rem;'
                        'color-scheme:light dark}button{font:inherit;padding:.75em 1em;cursor:pointer}</style>'
                        f'<main>Bank Sinatra<h1>{bank}</h1>'
                        f'<p>Lesefreigabe {validity} {until:%d.%m.%Y, %H:%M} Uhr (Berliner Zeit)</p>'
                        '<form method="post"><button>Lesefreigabe erneuern</button></form></main></html>').encode()
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(410, explain='Dieser Link zur Erneuerung ist nicht mehr gültig.')

    def statements(self, start):
        path = site.STATE
        state = json.loads(path.read_text()) if path.exists() else {}
        if not state or not secrets.compare_digest(
                urlsplit(self.path).path.encode(), ('/statements/' + state['token']).encode()):
            return self.send_error(410, explain='Dieser Link ist ungültig oder abgelaufen.')
        request = STORE / 'statements.request'
        running = state['status'] == 'running' or request.exists()
        challenge = None
        # An SMS code needs an input here, so it comes before a prompt for an app.
        for bank in ('Advanzia', 'Raisin') if running else ():
            try:
                entry = json.loads(site.batch_file('challenge', bank).read_text())
                if bank in state.get('running', ()) and entry['expires'] > time.time():
                    challenge = entry
            except FileNotFoundError:
                pass
        reply = STORE / 'challenge.reply'
        if start:
            if challenge and challenge['provider'] == 'raisin':
                form = self.form()
                if form is None:
                    return self.send_error(400, explain='Die Eingabe konnte nicht gelesen werden. '
                                                        'Bitte öffne den Link zu den Kontoauszügen erneut.')
                code = form.get('code', [''])[0]
                if (not secrets.compare_digest(form.get('nonce', [''])[0].encode(), challenge['nonce'].encode())
                        or len(code) != 6 or not code.isascii() or not code.isdigit() or reply.exists()):
                    return self.send_error(409, explain='Der SMS-Code konnte nicht übernommen werden. '
                                                        'Öffne den Link erneut und prüfe, ob noch ein Code nötig ist.')
                save(reply, dict(nonce=challenge['nonce'], code=code))
            elif not running and state['status'] != 'done':
                form = self.form()
                if form is None:
                    return self.send_error(400, explain='Die Anfrage konnte nicht gelesen werden. '
                                                        'Bitte öffne den Link zu den Kontoauszügen erneut.')
                nonce = form.get('start', [''])[0]
                if not secrets.compare_digest(nonce.encode(), state['nonce'].encode()):
                    return self.send_error(409, explain='Bitte öffne den Link zu den Kontoauszügen erneut, '
                                                        'bevor du es noch einmal versuchst.')
                save(request, nonce)
            self.send_response(303)
            self.send_header('Location', urlsplit(self.path).path)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.policy += "; style-src 'unsafe-inline'; form-action 'self'"
        counts = state.get('counts', {})
        outcomes = state.get('outcomes', {})
        additional = state['status'] == 'ready' and counts.keys() - set(state['pending'])
        recovery = state.get('recovery', {})
        inconsistent = {bank for bank in recovery if type(counts.get(bank)) is not int or counts[bank] <= 0
                        or outcomes.get(bank, 'delivered') != 'delivered'}
        # The collector stores a failed optional check as no_new and keeps the failure separately.
        unchecked = {bank for bank in state.get('failures') or {} if outcomes.get(bank) == 'no_new'}
        if running and state['status'] != 'done':
            if not challenge or challenge['provider'] != 'raisin' or reply.exists():
                self.send_header('Refresh', '2')
            body = 'Bitte prüfe deine Bank-App.' if state.get('active') in state['pending'] else ''
            if challenge:
                body = escape(challenge['message'])
                if challenge['provider'] == 'raisin' and not reply.exists():
                    body += (f'<form method="post"><input type="hidden" name="nonce" value="{challenge["nonce"]}">'
                             '<input type="password" inputmode="numeric" autocomplete="one-time-code" name="code" '
                             'pattern="[0-9]{6}" maxlength="6" required aria-label="6-stelliger SMS-Code (mTAN)" '
                             'placeholder="6-stelliger Code">'
                             '<button>Bestätigen</button></form>')
            elif state.get('active') in site.FINTS_READERS:
                reader = state['active']
                app = 'BestSign' if '--miles' in site.FINTS_READERS[reader] else 'der Bank-App'
                body = f'{escape(reader)} · Bitte prüfe die Lesefreigabe in {app}.'
            elif state.get('active') == 'Trade Republic':
                body = 'Trade Republic · Bitte prüfe die Anmeldung in der App.'
            elif state.get('active') == 'Miles & More':
                body = 'Miles &amp; More · Bitte prüfe die Anmeldung in BestSign.'
            elif state.get('active') == 'Amex':
                body = 'Amex wird abgerufen.'
        elif state['status'] == 'done':
            # Match the results accepted by explicit monthly preparation, including legacy counts.
            inconsistent.update(state['pending'])
            inconsistent.update(state.get('delivery', {}).values())
            inconsistent.update(outcomes.keys() - counts.keys())
            for bank, count in counts.items():
                if count == 'paused':
                    valid = ('paused',)
                elif type(count) is int and count >= 0:
                    valid = ('delivered',) if count else ('refreshed', 'no_new')
                else:
                    inconsistent.add(bank)
                    continue
                if bank in outcomes and outcomes[bank] not in valid:
                    inconsistent.add(bank)
            configured = set(site.COMMANDS)
            if site.AMEX_COMMAND and path.with_name('amex-ready').exists():
                configured.add('Amex')
            month = escape(state.get('month', ''))
            body = f'Monatsabruf {month} abgeschlossen.'
            covered = sum(counts[bank] != 'paused' for bank in (configured & counts.keys()) - inconsistent - unchecked)
            if covered < len(configured) or inconsistent:
                body = f'Monatsabruf {month} · {covered} von {len(configured)} eingerichteten Abrufen abgeschlossen.'
            unplanned = configured - counts.keys() - inconsistent
            if unplanned:
                body += ' Für diesen Monat noch nicht eingeplant · ' + ', '.join(map(escape, sorted(unplanned))) + '.'
            if inconsistent:
                body += ' Widersprüchliche Angaben · ' + ', '.join(map(escape, sorted(inconsistent))) + '.'
            if unchecked - inconsistent:
                body += ' Prüfung fehlgeschlagen · ' + ', '.join(map(escape, sorted(unchecked - inconsistent))) + '.'
            if any(counts[bank] == 'paused' for bank in counts.keys() - inconsistent):
                body += ' Pausierte Banken wurden übersprungen.'
        else:
            body = 'Der Vorgang ist noch nicht abgeschlossen. ' if state['status'] == 'failed' else ''
            try:
                if path.with_name('start-refused').stat().st_mtime_ns >= path.stat().st_mtime_ns:
                    body += 'Ein anderer Abruf lief noch. Bitte versuche es danach erneut. '
            except FileNotFoundError:
                pass
            banks = ', '.join(map(escape, state['pending']))
            if banks:
                if additional:
                    body += f'Zusätzliche Abrufe · {banks}. Deine bisherigen Ergebnisse bleiben erhalten. '
                else:
                    body += f'Offene Abrufe · {banks}. '
                body += 'Halte deine Bank-Apps bereit.'
            else:
                body += 'Bitte versuche erneut, den Monatsabruf abzuschließen.'
            if any(bank in site.FINTS_READERS for bank in state['pending']):
                body += ' Für Kontostände und Umsätze können mehrere Lesefreigaben nötig sein.'
            action = 'Abruf starten' if banks else 'Abschluss erneut versuchen'
            body += (f'<form method="post"><button name="start" value="{state["nonce"]}">'
                     f'{action}</button></form>')
        if counts and (running or additional or state['status'] != 'ready'):
            steps = []
            delivering = running and state.get('active') == 'delivery'
            for bank, count in counts.items():
                outcome = outcomes.get(bank)
                if bank in inconsistent:
                    label = 'Angaben zum Abruf widersprechen sich'
                elif count == 'paused':
                    label = 'Pausiert'
                elif outcome == 'refreshed':
                    label = 'Umsätze aktualisiert'
                elif bank in recovery:
                    label = 'Kontoauszug geprüft · Bisheriger Kontostand übernommen'
                elif bank not in state['pending']:
                    if outcome == 'staged':
                        label = 'Wird gespeichert …' if delivering else 'Abgerufen · Speichern noch offen'
                    elif bank in unchecked:
                        label = 'Prüfung fehlgeschlagen'
                    elif outcome == 'no_new':
                        label = 'Keine neuen Auszüge'
                    elif count == 0:
                        label = 'Abruf abgeschlossen'
                    else:
                        label = '1 PDF gespeichert' if count == 1 else f'{count} PDFs gespeichert'
                elif running and bank in state.get('running', ()):
                    label = 'Wird abgerufen …'
                else:
                    label = 'Wartet' if running else 'Offen'
                steps.append((escape(bank), label))
            done = state['status'] == 'done'
            completed = len(counts.keys() - set(state['pending']) - inconsistent - unchecked)
            if done:
                finish = 'Bitte prüfen' if inconsistent else 'Fertig'
            else:
                finish = 'Läuft …' if delivering else 'Offen'
            steps.append(('Speichern und abschließen', finish))
            completed += int(done and not inconsistent)
            body = (f'<progress aria-label="Fortschritt der eingeplanten Abrufe" value="{completed}" max="{len(steps)}"></progress>'
                    + ''.join(f'<div>{name}<strong>{label}</strong></div>' for name, label in steps)
                    + '<p>' + body + '</p>')
        self.end_headers()
        self.wfile.write(('<!doctype html><html lang="de"><meta name="viewport" content="width=device-width">'
                          '<title>Kontoauszüge · Bank Sinatra</title><style>body{font:1.1rem/1.5 system-ui;max-width:28rem;'
                          'margin:10vh auto;padding:1rem;color-scheme:light dark}button{font:inherit;'
                          'margin-top:1rem;padding:.75em 1em}progress{width:100%;accent-color:#159874}'
                          'div{display:flex;justify-content:space-between;padding:.75rem 0;border-bottom:1px solid #8885}'
                          'strong{font-weight:550}</style><main><h1>Kontoauszüge</h1>'
                          + body + '</main></html>').encode())

    def do_POST(self):
        if self.path.startswith('/statements/'):
            return self.statements(True)
        self.renewal(True)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.startswith('/statements/'):
            return self.statements(False)
        if url.path.startswith('/renew/'):
            return self.renewal(False)
        if url.path in PAGES:
            status, text = 200, PAGES[url.path]
        elif url.path == '/callback':
            try:
                with CONSENT:
                    bank = exchange(parse_qs(url.query))
                status, text = 200, f'{bank} verbunden. Du kannst dieses Fenster schließen.'
            except (ValueError, KeyError, OSError, subprocess.SubprocessError):
                status, text = 400, 'Freigabe fehlgeschlagen oder abgelaufen.'
        else:
            status, text = 404, 'Seite nicht gefunden.'
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.end_headers()
        self.wfile.write(text.encode())


def paypal_window(window_start):
    """Publish only purchase details to the owner-facing ledger. Never expose the AIS session."""
    payments = []
    balances = []
    latest = None
    for account in json.loads((STORE / 'PayPal.session').read_text())['accounts']:
        data = json.loads((STORE / f"PayPal-{account['uid']}.json").read_text())
        latest = max(latest or '', data['fetched_at'])
        balances.extend(x['balance_amount'] for x in data['balances']['balances'] if x['balance_type']=='XPCD')
        for t in data['transactions']:
            day = t['booking_date'] or t['transaction_date'] or t['value_date']
            if day and t['status'] == 'BOOK' and t['credit_debit_indicator'] in ('DBIT', 'CRDT'):
                credit = t['credit_debit_indicator'] == 'CRDT'
                reference = t.get('entry_reference')
                payments.append(dict(day=day, credit=credit,
                                     id=hashlib.sha256(reference.encode()).hexdigest() if reference else None,
                                     code=(t.get('bank_transaction_code') or {}).get('code'),
                                     merchant=(t['debtor' if credit else 'creditor'] or {}).get('name') or 'PayPal',
                                     **t['transaction_amount']))
    target = site.PAYPAL_WINDOW
    # A missing entry inside the current window may have been corrected by the bank.
    if latest and target.exists():
        ids = {row['id'] for row in payments}
        for old in json.loads(target.read_text())['payments']:
            if old.get('id') and old['id'] not in ids and old['day'] < window_start:
                payments.append(old)
                ids.add(old['id'])
    with tempfile.NamedTemporaryFile('w', dir=target.parent, delete=False) as f:
        json.dump(dict(as_of=latest, window_start=window_start, payments=payments, balances=balances), f)
        os.fchmod(f.fileno(), 0o640)
    os.replace(f.name, target)


def recent(bank):
    """Whether every account of the bank was read within the last two hours."""
    try:
        accounts = json.loads((STORE / (bank + '.session')).read_text())['accounts']
        stamps = [datetime.fromisoformat(json.loads((STORE / f"{bank}-{account['uid']}.json").read_text())['fetched_at'])
                  for account in accounts]
        return bool(stamps) and timedelta() <= datetime.now(timezone.utc) - min(stamps) < timedelta(hours=2)
    except (OSError, ValueError, KeyError):
        return False


def fetch(bank, *, repeated=False):
    session = json.loads((STORE / (bank + '.session')).read_text())
    today = datetime.now(timezone.utc).date()
    start = (today - timedelta(days=89)).isoformat()
    # A repeated run only reads what the previous one missed. Banks limit background reads per day.
    for account in [] if repeated and recent(bank) else session['accounts']:
        uid = account['uid']
        prefix = f'accounts/{uid}/'
        balances = api(prefix + 'balances')
        params = dict(date_from=start)
        if bank == 'DKB':
            # Entries booked after the last business day carry the next one as their date.
            # Without an end date DKB omits them, so ask beyond a run of holidays.
            params['date_to'] = (today + timedelta(days=7)).isoformat()
        rows = []
        while True:
            page = api(prefix + 'transactions?' + urlencode(params))
            rows.extend(page['transactions'])
            if not page.get('continuation_key'):
                break
            params['continuation_key'] = page['continuation_key']
        save(STORE / f'{bank}-{uid}.json', dict(account=account, balances=balances,
             transactions=rows, fetched_at=datetime.now(timezone.utc).isoformat()))
        print(bank, len(rows), 'transactions')
    if bank == 'PayPal':
        paypal_window(start)


def reserve_background_read():
    """Charge attempts before network access, including partial failures."""
    import fcntl
    import bank_planning
    with (STORE / 'fetch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        slot = int(time.time() // 60) * 60
        history = [t for t in bank_planning.ais_history() if t > slot - 86400]
        if not bank_planning.allowed(history, slot):
            print('Background read deferred by rolling access limit')
            raise SystemExit(75)
        save(STORE / 'fetch-times.json', history + [slot])


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'serve', 'authorize', 'fetch', 'remind'])
    parser.add_argument('bank', nargs='?', choices=BANKS)
    args = parser.parse_args()
    if args.action == 'serve':
        ThreadingHTTPServer(('127.0.0.1', 18444), Callback).serve_forever()
    elif args.action == 'remind':
        remind()
    elif args.action == 'status':
        info = api('application')
        print({k: info.get(k) for k in ('name', 'environment', 'active', 'redirect_urls', 'services')})
        print('Sessions:', [p.stem for p in STORE.glob('*.session')])
    elif args.action == 'fetch' and not args.bank:
        reserve_background_read()
        failures = []
        for bank in BANKS:
            if (STORE / (bank + '.session')).exists():
                try:
                    fetch(bank, repeated=True)
                except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                    print(f'{bank}: {error}', file=sys.stderr)
                    failures.append(error)
        if failures:
            # Only a new consent or another day helps against a refused access.
            refused = all(isinstance(e, HTTPError) and e.code in (401, 403, 429) for e in failures)
            raise SystemExit(75 if refused else 1)
    elif not args.bank:
        parser.error('Bank required')
    elif args.action == 'authorize':
        print(authorize(args.bank))
    else:
        fetch(args.bank)


if __name__ == '__main__':
    main()
