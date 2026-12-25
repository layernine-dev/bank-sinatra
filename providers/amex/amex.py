#!/usr/bin/env -S python3 -I
"""Reconcile Amex transactions and statements."""
import base64
from collections import Counter
from contextlib import ExitStack
from datetime import date, datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
import provider_settings as site
import bank_transactions as bank
from amazon import amount
from statement_batch import scheduled_delivery, scheduled_targets


DATA_AUTH = 'Automatisch · App bei Bedarf'
DOCUMENT_AUTH = 'Gemeinsamer Login'


def window(data):
    account, = (a for a in map(json.loads, bank.lines((bank.TARGET / bank.ACCOUNTS).read_text(encoding='utf-8')))
                if a['name'] == site.AMEX)
    today = date.today()
    months = 'jan feb mär apr mai jun jul aug sep okt nov dez'.split()
    copies = Counter()
    items = []
    if data['previous']['rows'] and data['previous']['rows'] == data['current']['rows']:
        # The portal can still show the current period after opening the previous one.
        raise ValueError('Both Amex periods show the same rows')
    for label, status, merchant, price in data['previous']['rows'] + data['current']['rows']:
        if status not in ('', 'Gutschrift', 'Ausstehend'):
            raise ValueError('Unknown Amex transaction status')
        day, name = label.split()
        month = months.index(name.lower()[:3].replace('mrz', 'mär')) + 1
        booked = status != 'Ausstehend'
        stamp = date(today.year - int(month > today.month), month, int(day.rstrip('.')))
        if not 0 <= (today - stamp).days <= 95:
            raise ValueError('Unexpected Amex transaction date')
        value = bank.money(-amount(price))
        key = hashlib.sha256(json.dumps([stamp.isoformat(), merchant, value, booked]).encode()).hexdigest()
        copies[key] += 1
        items.append(dict(booking_date=stamp.isoformat(), value_date=stamp.isoformat(), account=site.AMEX,
                          account_number=account['number'], amount=value, name=merchant, purpose=None,
                          id=f'amex:{key}:{copies[key]}', currency='EUR', booked=booked, category=[]))
    account['balances'] = [dict(currency='EUR', amount=bank.money(-amount(data['current']['balance'])))]
    account['refreshed_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    return dict(account=account, transactions=items)


def content(pdf):
    return subprocess.check_output(site.BOT + [site.PDFTEXT, '-layout', '-', '-'], input=pdf,
                                   cwd='/var/tmp', timeout=20)


def publish(data):
    snapshot = window(data)
    statement(data)
    store(snapshot)


def statement(data):
    day = date.fromisoformat(data['day'])
    pdf = base64.b64decode(data['pdf'], validate=True)
    if not pdf.startswith(b'%PDF-') or b'%%EOF' not in pdf[-1024:]:
        raise ValueError('Invalid Amex PDF')
    target = Path(f'{day} American Express.pdf')
    if target.exists() and target.read_bytes() != pdf:
        # Amex regenerates PDF metadata on each download, also for a file staged by the setup.
        text = content(pdf)
        if not text.strip() or text != content(target.read_bytes()):
            raise ValueError('Conflicting Amex statement')
    bank.write(target, pdf, 0o600)


def store(snapshot):
    bank.AMEX.parent.mkdir(mode=0o700, exist_ok=True)
    bank.write(bank.AMEX, bank.encode(snapshot).encode(), 0o600)
    print(bank.install(None))


def main():
    args = sys.argv[1:]
    if args == ['--transactions']:
        start = None
    elif args == ['--setup']:
        start = 'setup'
    elif not args and os.environ.get('BANK_OWNER_STARTED') == '1':
        start = 'batch'
    else:
        raise SystemExit('Use --transactions, --setup or an owner-started batch')

    ready = site.STATE.with_name('amex-ready')
    with ExitStack() as stack:
        if start == 'setup':
            # A concurrent batch could attribute the setup PDF to another reader.
            batch = stack.enter_context((site.STATE.parent / 'lock').open('a'))
            try:
                fcntl.flock(batch, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit('Statement batch is busy') from None
        lock = stack.enter_context(ready.with_name('amex.lock').open('a'))
        fcntl.flock(lock, fcntl.LOCK_EX)
        if start == 'setup' and ready.exists():
            raise SystemExit('Amex already set up. Use the owner-started batch.')
        if start == 'batch' and not ready.exists():
            raise SystemExit('Amex requires explicit setup before the owner-started batch')
        # Authorize before switching users. The reader needs no inherited batch flag.
        mode = '--transactions'
        payload = {}
        paused = ready.with_name('amex-paused')
        if start is None and paused.exists():
            print('Amex login paused until a confirmed read succeeds', file=sys.stderr)
            raise SystemExit(75)
        targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
        documents = start is not None and (targets is None or site.AMEX in targets)
        missing = scheduled_targets('Amex') if start is None else {}
        # Without a completed setup the device is not registered and a login asks for approval.
        if start is not None or (site.CARD_LOGIN and ready.exists()):
            if documents or missing:
                mode = '--statements'
            credentials = json.loads(site.CARDS.read_text())
            payload = dict(start=start or 'automatic', amex_user=credentials['amex_user'], amex_password=credentials['amex_password'])
            for key in ('openai_api_key', 'openai_model'):
                if key in credentials:
                    payload[key] = credentials[key]
        if start is None and payload:
            # Stays after an interruption and after a login that Amex did not confirm.
            paused.touch(mode=0o600)
        # The reader has to close its tab before the lock is released. It stops when its input ends, which needs no
        # permission to signal another user and also happens if this process is killed. The reader inherits the lock
        # for that case, unless BOT closes extra descriptors as sudo does.
        with subprocess.Popen(site.BOT + [sys.executable, '-I',
                               str(Path(__file__).with_name('amex_reader.py')), mode], cwd='/var/tmp',
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                              pass_fds=[lock.fileno()]) as reader:
            reader.stdin.write(json.dumps(payload) + '\n')
            reader.stdin.flush()
            signal.signal(signal.SIGTERM, lambda *_: reader.stdin.close())
            output = reader.stdout.read()
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        result = subprocess.CompletedProcess(reader.args, reader.returncode, output)
        captcha = ready.with_name('amex-captcha')
        if start is None and result.returncode:
            report = json.loads(output or '{}')
            # Amex completes no login behind an open CAPTCHA. Try a new one once, then wait for the owner.
            again = report.get('unsolved') is True and not captcha.exists()
            if again:
                captcha.touch(mode=0o600)
            if again or report.get('unconfirmed_login') is False:
                paused.unlink(missing_ok=True)
            if paused.exists() or result.returncode == 75 and not again:
                print('Amex needs an owner-started read', file=sys.stderr)
                raise SystemExit(75)
        elif result.returncode == 75:
            ready.unlink(missing_ok=True)
            raise SystemExit(75)
        result.check_returncode()
        paused.unlink(missing_ok=True)
        captcha.unlink(missing_ok=True)
        data = json.loads(result.stdout)
        if not documents:
            snapshot = window(data)
            store(snapshot)
            print(len(snapshot['transactions']), 'Amex transactions from active session')
            if data.get('pdf') and data['day'][:7] in missing.values():
                with scheduled_delivery('Amex', missing):
                    statement(data)
        else:
            publish(data)
            ready.touch(mode=0o600)


if __name__ == '__main__':
    main()
