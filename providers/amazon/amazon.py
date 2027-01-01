#!/usr/bin/env -S python3 -I
"""Amazon Visa import via Openbank Pay in an Ardia session."""
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from urllib.parse import quote
from urllib.request import urlopen

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
import provider_settings as site
import bank_transactions as bank
from statement_batch import scheduled_delivery, scheduled_targets

ORIGIN = 'https://kunden.openbankpay.com'
LOGIN = ORIGIN + '/amazon/login'
TRANSACTIONS = ORIGIN + '/amazon/transactions'
DOCUMENTS = 'https://prod-de-mbgdcs-documents01.s3.eu-west-1.amazonaws.com/documents/'
CLI = site.BOT + [site.ARDIA]
PAUSED = site.STATE.with_name('amazon-paused')
MONTHS = 'JANUAR FEBRUAR MÄRZ APRIL MAI JUNI JULI AUGUST SEPTEMBER OKTOBER NOVEMBER DEZEMBER'.split()


DATA_AUTH = 'Automatisch'
DOCUMENT_AUTH = 'Gemeinsamer Login'


def browse(*args, script=None):
    cmd = CLI + ['--session', 'banking-amazon', 'browse', *args, '--json']
    response = subprocess.run(cmd, input=script, capture_output=True, text=True, cwd='/var/tmp', timeout=60)
    if response.returncode:
        raise RuntimeError(f'Ardia {args[0]} failed on the Amazon Visa portal')
    return json.loads(response.stdout.strip().split('\n')[-1])['data']


def run(source):
    return browse('script', script=source)['value']


def tabs():
    return {t['tabId']: t['url'] for t in browse('tab', 'list')['tabs']}


def new_tab(existing, prefix):
    for _ in range(40):
        for key, url in tabs().items():
            if key not in existing and url.startswith(prefix):
                browse('tab', key)
                # Another reader's window may cover this one. Input needs a page that counts as visible.
                browse('cdp', 'Emulation.setFocusEmulationEnabled', '--param', 'enabled:=true')
                return key
        time.sleep(.25)
    # A redirect to another host still leaves a tab behind.
    fresh = [t['tabId'] for t in browse('tab', 'list')['tabs'] if t['tabId'] not in existing and not t.get('usedBy')]
    if len(fresh) == 1:
        close(fresh[0])
    raise RuntimeError('Expected Openbank Pay tab did not appear')


def close(tab):
    if tab in tabs():
        browse('tab', tab)
        browse('cdp', 'Page.close')


def login():
    credentials = json.loads(site.CARDS.read_text())
    email = json.dumps(credentials['amazon_user'])
    pin = json.dumps(credentials['amazon_password'])
    run(f"""
      await sleep(1800)
      if(await page.url()!=={json.dumps(LOGIN)}) throw Error('Unexpected login page')
      await page.fill('input[placeholder="E-Mail-Adresse eingeben"]',{email})
      await page.click('text=Weiter')
      await sleep(900)
      if(new URL(await page.url()).origin!=={json.dumps(ORIGIN)}) throw Error('Unexpected origin')
      await page.click('input[type=tel]')
      return true
    """)
    # The PIN field may submit itself. Pause scheduled reads until the portal confirms the login.
    PAUSED.touch(mode=0o600)
    run(f"""
      if(new URL(await page.url()).origin!=={json.dumps(ORIGIN)}) throw Error('Unexpected origin')
      await page.click('input[type=tel]')
      for(const n of {pin}) await page.press(n)
      await page.click('text=Login')
      return true
    """)


def wait_read(source, stage):
    """Retry reads across redirects, never clicks or login submissions."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            result = run(source)
        except RuntimeError:
            result = None  # The previous document may have just been replaced.
        if result and not (stage == 'dashboard' and result == 'login'):
            return result
        time.sleep(.8)
    raise RuntimeError(f'Amazon Visa timed out loading {stage}')


def service(path):
    """Ask the data service that the portal itself uses, with the session of the page."""
    return run("""return await page.evaluate(async path=>{
      if(location.origin!=='https://kunden.openbankpay.com')throw Error('origin')
      for(let attempt=1;;attempt++){
        const token=document.cookie.split('; ').find(c=>c.startsWith('accessToken='))
        const r=token&&await fetch('https://api.kunden.openbankpay.com/'+path,{signal:AbortSignal.timeout(20000),headers:{
          accesstoken:decodeURIComponent(token.slice(12)),'content-type':'application/json',applicationLocale:'de_DE'}})
        if(r?.ok)return r.json()
        // The page replaces its token shortly after loading. The old one is invalid at once.
        if(r&&r.status!==401||attempt===8)throw Error('Data service unavailable')
        await new Promise(resolve=>setTimeout(resolve,1000))
      }
    },""" + json.dumps(path) + ")")


def transactions():
    """Every transaction that the portal lists and the used part of the credit limit."""
    rows = []
    cursor = ''
    for _ in range(21):
        data = service('cb-api-cards/v4/cards/transactions?limit=25&epp=true' + cursor)
        rows += data['elements']
        following = data['metadata'].get('nextCursor')
        if not following:
            break
        cursor = '&cursor=' + quote(following, safe='')
    else:
        raise ValueError('Incomplete transaction window')
    card, = service('cb-api-global-position/v3/global-position')['resource']['cardsInfo']['cards']
    used = exact(card['creditDetails']['currentBalance'])
    return dict(rows=rows, balance=used)


def exact(value):
    """An amount from a data service as an exact number of cents."""
    number = Decimal(str(value))
    cents = number.quantize(Decimal('.01'))
    if number != cents:
        raise ValueError('Unexpected EUR amount')
    return cents


def amount(text):
    if not re.fullmatch(r'[+-]?[\d.]+,\d{2}\s*€', text):
        raise ValueError('Unexpected EUR format')
    return Decimal(text.rstrip('€').strip().replace('.', '').replace(',', '.'))


def publish(data):
    if not data['rows']:
        raise ValueError('Incomplete transaction window')
    account, = (a for a in map(json.loads, bank.lines((bank.TARGET / bank.ACCOUNTS).read_text(encoding='utf-8')))
                if a['name'] == site.AMAZON)
    account['balances'] = [dict(currency='EUR', amount=bank.money(-data['balance']))]
    account['refreshed_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    items = []
    copies = Counter()
    for row in data['rows']:
        if row.get('denialCode') not in (None, '', '0'):
            continue
        pending = {'LIQUIDATED': False, 'SETTLED': False, 'AUTHORIZED': True, 'PENDING_LIQUIDATION': True}[
            row['transactionStatusCode']]
        total, = row['amounts']
        merchant = row['description']
        if total['currency'] != 'EUR' or not merchant:
            raise ValueError('Unexpected transaction')
        day = date.fromisoformat(row['date']).isoformat()
        value = bank.money(exact(total['totalAmount']))
        key = hashlib.sha256(json.dumps([day, merchant, value]).encode()).hexdigest()
        if pending:
            key = 'pending:' + key
        copies[key] += 1
        items.append(dict(booking_date=day, value_date=day, account=account['name'],
                          account_number=account['number'], amount=value, name=merchant, purpose=None,
                          id=f'amazon:{key}:{copies[key]}', currency='EUR', booked=not pending, category=[]))
    path = bank.AMAZON
    path.parent.mkdir(mode=0o700, exist_ok=True)
    bank.write(path, bank.encode(dict(account=account, transactions=items, pending_supported=True)).encode(), 0o600)
    print(f'Amazon Visa: {len(items)} transactions')
    print(bank.install(None))


def statement():
    documents = service('cb-api-doc-manager/v4/documents?limit=10')['documents']
    found = [(m[1], d['id']) for d in documents
             if (m := re.fullmatch(r'Kartenausstellung de (\d{8}) \d+\.pdf', d['fileName']))]
    if not found:
        raise ValueError('No card statement listed')
    latest = max(day for day, _ in found)
    (identifier,) = (i for day, i in found if day == latest)
    day = date.fromisoformat(latest)
    targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
    if targets is not None and targets.get(site.AMAZON) != day.isoformat()[:7]:
        return
    url = service('cb-api-doc-manager/v4/documents/uri/' + quote(identifier, safe=''))['uri']
    if not url.startswith(DOCUMENTS):
        raise ValueError('Unexpected statement host')
    with urlopen(url, timeout=30) as response:
        data = response.read()
    if not data.startswith(b'%PDF-') or b'%%EOF' not in data[-1024:]:
        raise ValueError('Incomplete statement')
    target = Path(f'{day} Openbank Kartenabrechnung Amazon Visa.pdf')
    if target.exists() and target.read_bytes() != data:
        raise ValueError('Conflicting statement')
    bank.write(target, data, 0o600)


def collect(with_statement):
    if with_statement and os.environ.get('BANK_OWNER_STARTED') != '1':
        raise SystemExit('Amazon Visa statements require an owner-started batch')
    existing = tabs()
    subprocess.run(CLI + ['open-visible', TRANSACTIONS], cwd='/var/tmp', capture_output=True, check=True, timeout=30)
    tab = new_tab(existing, ORIGIN + '/')
    try:
        session = """return await page.evaluate(()=>{
          if(location.origin!=='https://kunden.openbankpay.com')return null
          if(location.pathname==='/amazon/login')
            return document.querySelector('input[placeholder="E-Mail-Adresse eingeben"]')?'login':null
          if(location.pathname==='/amazon/transactions'&&document.body.innerText.includes('Verbraucht'))
            return 'transactions'
          if(document.body.innerText.includes('Alle anzeigen')&&document.body.innerText.includes('Abmelden'))
            return 'dashboard'
          return null
        })"""
        page = wait_read(session, 'session')
        if page == 'login':
            if not with_statement and not site.CARD_LOGIN:
                print('Amazon Visa session expired', file=sys.stderr)
                raise SystemExit(75)
            print('Amazon Visa auth=login', flush=True)
            login()
            page = wait_read(session, 'dashboard')
            print('Amazon Visa login=confirmed', flush=True)
        else:
            print('Amazon Visa auth=session', flush=True)
        PAUSED.unlink(missing_ok=True)
        publish(transactions())
        targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
        if with_statement and (targets is None or site.AMAZON in targets):
            statement()
        elif not with_statement and (missing := scheduled_targets('Amazon Visa')):
            with scheduled_delivery('Amazon Visa', missing):
                statement()
    finally:
        # Leave the dedicated profile's session intact for transaction-only reads.
        close(tab)


def stop(*_):
    # Close the tab first. A repeated request must not interrupt that.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit('Amazon Visa read terminated')


if __name__ == '__main__':
    os.umask(0o077)
    signal.signal(signal.SIGTERM, stop)
    scheduled = sys.argv[1:] == ['--transactions']
    if not scheduled and (sys.argv[1:] or os.environ.get('BANK_OWNER_STARTED') != '1'):
        raise SystemExit('Use --transactions or start the statement batch')
    with site.STATE.with_name('amazon.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if scheduled and PAUSED.exists():
            print('Amazon Visa paused until an owner-started read signs in', file=sys.stderr)
            raise SystemExit(75)
        try:
            collect(with_statement=not scheduled)
        except BaseException as error:
            if scheduled and PAUSED.exists():
                print(f'Amazon Visa login not confirmed, paused until an owner-started read ({error})', file=sys.stderr)
                raise SystemExit(75) from None
            raise
